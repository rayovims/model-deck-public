"""Bounded, encrypted personal API inspection. Never receives HTTP headers.

Each of at most six rounds retains 16 KiB of request/response preview and four
small stream events. Customer traces never instantiate a payload recorder.
"""
import copy
import json
import math
import re
import time

PREVIEW_BYTES = 16 * 1024
SECRET = re.compile(r"^(authorization|proxy.authorization|cookie|set.cookie|api.?key|access.?token|refresh.?token|password|secret|credentials)$", re.I)


def preview(value, maximum=PREVIEW_BYTES):
    remaining, clipped = maximum, False

    def walk(item, depth=0):
        nonlocal remaining, clipped
        if remaining < 32 or depth > 16:
            clipped = True
            return "[preview truncated]"
        remaining -= 16
        if isinstance(item, str):
            if item.startswith('data:') and ';base64,' in item[:100]:
                return f"[inline {item[5:].split(';', 1)[0]} omitted: {len(item)} encoded characters]"
            raw = item.encode('utf-8')
            size = min(len(raw), max(0, remaining - 32))
            remaining -= size
            if size < len(raw):
                clipped = True
                return raw[:size].decode('utf-8', 'ignore') + '\n[preview truncated]'
            return item
        if isinstance(item, dict):
            result = {}
            for key, val in item.items():
                if remaining < 64 or len(result) >= 128:
                    result['_preview'] = '[preview truncated]'; clipped = True; break
                key = str(key)[:128]
                remaining -= len(key.encode('utf-8'))
                result[key] = '[redacted]' if SECRET.fullmatch(key) else walk(val, depth + 1)
            return result
        if isinstance(item, list):
            result = []
            for val in item:
                if remaining < 64 or len(result) >= 256:
                    result.append('[preview truncated]'); clipped = True; break
                result.append(walk(val, depth + 1))
            return result
        if item is None or type(item) in (bool, int): return item
        if type(item) is float and math.isfinite(item): return item
        return '[unsupported value]'

    return walk(value), clipped


def api_name(path):
    if path == '/v1/chat/completions': return 'OpenAI Chat Completions'
    if path == '/v1/completions': return 'OpenAI Completions'
    if path == '/v1/messages': return 'Anthropic Messages'
    if path.startswith('/api/v1/'): return 'LM Studio'
    if path.startswith('/api/'): return 'Ollama'
    return 'Model API'


def merge_delta(target, delta):
    """Join protocol deltas, including indexed OpenAI tools/choices."""
    for key, value in delta.items():
        if isinstance(value, str) and isinstance(target.get(key), str) and key in (
            'content', 'reasoning', 'reasoning_content', 'thinking', 'text', 'arguments', 'partial_json', 'response', 'name'
        ):
            target[key] += value
        elif isinstance(value, dict):
            if not isinstance(target.get(key), dict): target[key] = {}
            merge_delta(target[key], value)
        elif isinstance(value, list) and key in ('tool_calls', 'choices'):
            items = target.setdefault(key, [])
            for item in value[:16]:
                if not isinstance(item, dict): continue
                index = item.get('index', 0)
                if type(index) is not int or not 0 <= index < 16: continue
                found = next((v for v in items if v.get('index') == index), None)
                if found is None: found = {'index': index}; items.append(found)
                merge_delta(found, item)
        else:
            target[key] = copy.deepcopy(value)


class Capture:
    def __init__(self):
        self.rounds = []

    def begin(self, path, payload, engine):
        if len(self.rounds) >= 6: return
        body, truncated = preview(payload)
        self.rounds.append(dict(number=len(self.rounds) + 1, startedAt=time.time(),
                                endpoint=path, method='POST', engine=engine,
                                stream=bool(payload.get('stream', path in ('/api/chat', '/api/generate'))),
                                request=body, response=None, events=[], eventCount=0,
                                requestTruncated=truncated, responseTruncated=False))

    def event(self, event):
        if not self.rounds: return
        row = self.rounds[-1]
        row['eventCount'] += 1
        body, clipped = preview(event)
        row['responseTruncated'] |= clipped
        small, _ = preview(event, 1024)
        row['events'] = (row['events'] + [{'at': time.time(), 'data': small}])[-4:]
        if not row['stream']:
            row['response'] = body
            return
        result = row['response'] or {}
        kind = event.get('type')
        if kind == 'message_start' and isinstance(body.get('message'), dict):
            result = body['message']
        elif kind == 'content_block_start':
            blocks = result.setdefault('content', [])
            if isinstance(blocks, list) and len(blocks) < 16:
                blocks.append({'index': body.get('index', 0), **body.get('content_block', {})})
        elif kind == 'content_block_delta':
            for block in result.get('content', []):
                if isinstance(block, dict) and block.get('index') == body.get('index'):
                    merge_delta(block, {k: v for k, v in body.get('delta', {}).items() if k != 'type'})
        elif kind == 'message_delta':
            merge_delta(result, body.get('delta', {}))
            if body.get('usage'): merge_delta(result.setdefault('usage', {}), body['usage'])
        else:
            if isinstance(body.get('choices'), list):
                for choice in body['choices']:
                    if isinstance(choice, dict) and isinstance(choice.get('delta'), dict):
                        choice['message'] = choice.pop('delta')
            merge_delta(result, {k: v for k, v in body.items() if k not in ('prompt_progress', 'type')})
        row['response'], clipped = preview(result)
        row['responseTruncated'] |= clipped

    def headers(self, status):
        if self.rounds: self.rounds[-1]['httpStatus'] = status

    def end(self):
        if self.rounds: self.rounds[-1].setdefault('completedAt', time.time())

    def public(self):
        return {'rounds': self.rounds, 'previewBytes': PREVIEW_BYTES}


def parse_prometheus(text):
    values = {}
    for line in text.splitlines():
        if not line or line.startswith('#'): continue
        name, _, rest = line.partition(' ')
        try: values[name.split('{', 1)[0]] = float(rest.split()[0])
        except (ValueError, IndexError): continue
    return values


def mlx_counters(text):
    """mlx_vlm reports JSON; mlx-serve exposes Prometheus counters and live generation totals."""
    try: report = json.loads(text)
    except ValueError:
        values = parse_prometheus(text)
        return {'prompt': values.get('mlx_serve:prefill_tokens_total', values.get('vllm:prompt_tokens_total')),
                'predicted': values.get('mlx_serve:generation_tokens_live', values.get('vllm:generation_tokens_total')),
                'running': int(values.get('vllm:num_requests_running', 0)),
                'waiting': int(values.get('vllm:num_requests_waiting', 0))}
    summary = report.get('summary') if isinstance(report, dict) and isinstance(report.get('summary'), dict) else {}
    server = report.get('server') if isinstance(report, dict) and isinstance(report.get('server'), dict) else {}
    number = lambda v: float(v) if type(v) in (int, float) else None
    return {'prompt': number(summary.get('prompt_tokens_total')), 'predicted': number(summary.get('generated_tokens_total')),
            'running': int(summary.get('in_flight') or 0), 'waiting': int(server.get('request_queue_depth') or 0)}


def runtime_metrics(model, engine, text, previous=None, slots=None):
    """One runtime's live counters in Model Deck's vocabulary; token rates come from the backend or from counter deltas."""
    values = parse_prometheus(text) if engine != 'mlx' else {}
    at = time.time()
    finite = lambda v: v if isinstance(v, float) and math.isfinite(v) else None
    if engine == 'llama.cpp':
        return dict(model=model, engine=engine, at=at, slotsTotal=slots,
                    requestsProcessing=int(values.get('llamacpp:requests_processing', 0)),
                    requestsDeferred=int(values.get('llamacpp:requests_deferred', 0)),
                    busySlots=finite(values.get('llamacpp:n_busy_slots_per_decode')),
                    kvCacheUsage=finite(values.get('llamacpp:kv_cache_usage_ratio')),
                    kvCacheTokens=finite(values.get('llamacpp:kv_cache_tokens')),
                    # Averages over the replies that ended since the last read: 0 means none did, not that nothing runs.
                    promptTps=finite(values.get('llamacpp:prompt_tokens_seconds')) or None,
                    decodeTps=finite(values.get('llamacpp:predicted_tokens_seconds')) or None,
                    promptTokensTotal=finite(values.get('llamacpp:prompt_tokens_total')),
                    predictedTokensTotal=finite(values.get('llamacpp:tokens_predicted_total')))
    if engine == 'mlx':
        counters = mlx_counters(text)
        prompt_total, predicted_total = finite(counters['prompt']), finite(counters['predicted'])
        running, waiting, usage = counters['running'], counters['waiting'], None
    else:
        # A two-Spark SGLang recipe runs under the same engine label.
        prompt_total = finite(values.get('vllm:prompt_tokens_total', values.get('sglang:prompt_tokens_total')))
        predicted_total = finite(values.get('vllm:generation_tokens_total', values.get('sglang:generation_tokens_total')))
        running = int(values.get('vllm:num_requests_running', values.get('sglang:num_running_reqs', 0)))
        waiting = int(values.get('vllm:num_requests_waiting', values.get('sglang:num_queue_reqs', 0)))
        usage = values.get('vllm:kv_cache_usage_perc', values.get('vllm:gpu_cache_usage_perc', values.get('sglang:token_usage')))
    prompt_tps = decode_tps = None
    if previous and at > previous['at']:
        seconds = at - previous['at']
        if prompt_total is not None and previous.get('promptTokensTotal') is not None:
            prompt_tps = max(0.0, prompt_total - previous['promptTokensTotal']) / seconds
        if predicted_total is not None and previous.get('predictedTokensTotal') is not None:
            decode_tps = max(0.0, predicted_total - previous['predictedTokensTotal']) / seconds
    return dict(model=model, engine=engine, at=at, slotsTotal=slots,
                requestsProcessing=running, requestsDeferred=waiting,
                busySlots=None, kvCacheUsage=finite(usage), kvCacheTokens=None, promptTps=prompt_tps, decodeTps=decode_tps,
                promptTokensTotal=prompt_total, predictedTokensTotal=predicted_total)
