"""The OpenAI Responses API on the LAN gateway, served as Chat Completions.

Codex, in its CLI and in the ChatGPT app, only speaks the Responses API. A request becomes an
ordinary chat completion, so admission, personal defaults and traces work as for any LAN client,
and the chat stream is rewritten as the Responses events Codex reads."""
import copy
import gzip
import io
import json
import random
import re
import time
import uuid
import zlib

import zstandard

from .images import fit_images
from .prefill import StreamMeasurements
from .store import Conflict, Unreadable

EFFORTS = ('none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max', 'ultra')
# Codex's own wording for the compaction it runs on the client, so a summary made here reads the same to the model.
COMPACT_PROMPT = """You are performing a CONTEXT CHECKPOINT COMPACTION. Create a handoff summary for another LLM that will resume the task.
Include:
- Current progress and key decisions made
- Important context, constraints, or user preferences
- What remains to be done (clear next steps)
- Any critical data, examples, or references needed to continue
Be concise, structured, and focused on helping the next LLM seamlessly continue the work."""
SUMMARY_PREFIX = ('Another language model started to solve this problem and produced a summary of its thinking process. '
                  'You also have access to the state of the tools that were used by that language model. Use this to build '
                  'on the work that has already been done and avoid duplicating work. Here is the summary produced by the '
                  'other language model, use the information in this summary to assist with your own analysis:')


def read_at_most(stream, limit):
    """Up to limit + 1 bytes, so a body that inflates past the limit is refused without being held whole."""
    out = bytearray()
    while len(out) <= limit:
        chunk = stream.read(min(1 << 20, limit + 1 - len(out)))
        if not chunk:
            break
        out.extend(chunk)
    return bytes(out)


def decode(raw, encoding, limit):
    """The request body, decompressed: Codex sends zstd when it talks to OpenAI-shaped servers."""
    encoding = encoding.strip().lower()
    try:
        if encoding == 'zstd':
            raw = read_at_most(zstandard.ZstdDecompressor().stream_reader(io.BytesIO(raw)), limit)
        elif encoding == 'gzip':
            raw = read_at_most(gzip.GzipFile(fileobj=io.BytesIO(raw)), limit)
        elif encoding not in ('', 'identity'):
            raise Conflict(f'Content-Encoding {encoding} is not supported. Send zstd, gzip or plain JSON.')
    except (zstandard.ZstdError, OSError, EOFError, zlib.error):
        raise Conflict(f'The {encoding} request body could not be decompressed.')
    if len(raw) > limit:
        raise Conflict(f'Request exceeds {limit >> 20} MB once decompressed.')
    try:
        payload = json.loads(raw)
    except ValueError:
        raise Unreadable('Send valid JSON.') from None
    if not isinstance(payload, dict) or not isinstance(payload.get('model'), str):
        raise Unreadable('A Responses request needs a model.')
    if isinstance(payload.get('input'), str):
        payload['input'] = [{'type': 'message', 'role': 'user', 'content': payload['input']}]
    return payload


def new_id(prefix):
    return f'{prefix}_{uuid.uuid4().hex}'


def event_of(line):
    """The event in one data: line of a chat stream: {} for a line that says nothing, None for one that cannot be read
    (cut short, not text, not a chat chunk). The reply goes on after both, unless lost_call says otherwise."""
    if not line[5:].strip():
        return {}
    try:
        event = json.loads(line[5:])
    except ValueError:
        return None
    if not isinstance(event, dict):
        return {}
    choices = event.get('choices') or []
    if not isinstance(choices, list) or not all(isinstance(choice, dict) for choice in choices):
        return None
    deltas = [choice.get('delta') or {} for choice in choices]
    if not all(isinstance(delta, dict) and all(isinstance(call, dict) for call in delta.get('tool_calls') or []) for delta in deltas):
        return None
    return event


def counted(usage, chunk):
    """A reply's token counts so far with what this chunk says. Counts can be followed by nulls, which take none of them back."""
    newer = chunk.get('usage')
    return {**(usage or {}), **{k: v for k, v in newer.items() if v is not None}} if isinstance(newer, dict) else usage


def lost_call(stream, chunk):
    """The failure of a reply that calls a tool after one of its lines could not be read, else None. The line may have held a
    piece of the call, and a call without it can still be a whole one that does something else."""
    if stream.lost and (stream.calls or any((choice.get('delta') or {}).get('tool_calls') or choice.get('finish_reason') == 'tool_calls'
                                            for choice in chunk.get('choices') or [])):
        return {'code': 'server_error', 'message': 'A part of the model’s tool call was lost, so it was not run. Retry shortly.'}
    return None


def flat_name(namespace, name):
    """One chat function name for a Codex tool, which may live in a namespace."""
    if namespace is None:
        return name
    # Connector tools are named like `_get_issue`, which reads best glued to the namespace.
    return f'{namespace}{name}' if name.startswith('_') else f'{namespace}__{name}'


class Tools:
    """The Codex tools offered to the model as functions, and the way back to Codex's names."""

    def __init__(self):
        self.specs = []
        self.routes = {}

    def add(self, tools):
        for tool in tools:
            kind = tool.get('type')
            if kind in ('function', 'custom'):
                self.register(tool, kind, None)
            elif kind == 'namespace':
                for inner in tool.get('tools', []):
                    self.register(inner, inner.get('type'), tool['name'])
            elif kind == 'tool_search':
                self.register({**tool, 'name': 'tool_search'}, 'tool_search', None)
            # web_search and the other hosted tools run on OpenAI's servers; local models have none.

    def register(self, tool, kind, namespace):
        name = flat_name(namespace, tool['name'])
        if name in self.routes:
            return
        self.routes[name] = (kind, namespace, tool['name'])
        if kind == 'custom':
            parameters = {'type': 'object', 'required': ['input'], 'properties': {'input': {
                'type': 'string', 'description': f"Raw tool input. Format: {json.dumps(tool.get('format'))}"}}}
        else:
            parameters = tool.get('parameters') or {'type': 'object', 'properties': {}}
        self.specs.append({'type': 'function', 'function': {
            'name': name, 'description': tool.get('description', ''), 'parameters': parameters}})

    def route(self, name):
        return self.routes.get(name, ('function', None, name))


def text_of(content):
    if isinstance(content, str):
        return content
    return '\n\n'.join(part['text'] for part in content if isinstance(part.get('text'), str))


def images_of(content):
    if isinstance(content, str):
        return []
    return [part['image_url'] for part in content if part.get('type') == 'input_image' and isinstance(part.get('image_url'), str)]


def user_content(content):
    images = images_of(content)
    if not images:
        return text_of(content)
    text = text_of(content)
    return ([{'type': 'text', 'text': text}] if text else []) + [{'type': 'image_url', 'image_url': {'url': url}} for url in images]


def chat_call(call_id, name, arguments):
    return {'id': call_id, 'type': 'function', 'function': {'name': name, 'arguments': arguments}}


def messages(payload, tools):
    result = [{'role': 'system', 'content': payload['instructions']}] if payload.get('instructions') else []
    reasoning = ''

    def assistant():
        nonlocal reasoning
        if result and result[-1]['role'] == 'assistant':
            turn = result[-1]
        else:
            turn = {'role': 'assistant', 'content': ''}
            result.append(turn)
        if reasoning:
            turn['reasoning_content'] = turn.get('reasoning_content', '') + reasoning
            reasoning = ''
        return turn

    for item in payload.get('input', []):
        kind = item.get('type', 'message')
        if kind == 'message' and item['role'] != 'assistant':
            # Reasoning that no reply or call follows is from a response that was cut off, which Codex keeps
            # in its history; glued onto the next turn, a runaway loop would be replayed as the model's own.
            reasoning = ''
        if kind == 'message' and item['role'] == 'assistant':
            turn = assistant()
            turn['content'] = '\n\n'.join(filter(None, [turn['content'], text_of(item['content'])]))
        elif kind == 'message' and item['role'] in ('system', 'developer'):
            # Many chat templates (Qwen's among them) take one system message and only at the start,
            # so the opening instructions merge and a later developer note arrives as the user's.
            if all(m['role'] == 'system' for m in result):
                if result:
                    result[0]['content'] += '\n\n' + text_of(item['content'])
                else:
                    result.append({'role': 'system', 'content': text_of(item['content'])})
            else:
                result.append({'role': 'user', 'content': text_of(item['content'])})
        elif kind == 'message':
            result.append({'role': item['role'], 'content': user_content(item['content'])})
        elif kind == 'reasoning':
            parts = item.get('content') or item.get('summary') or []
            reasoning += ''.join(part.get('text', '') for part in parts)
        elif kind == 'function_call':
            name = flat_name(item.get('namespace'), item['name'])
            assistant().setdefault('tool_calls', []).append(chat_call(item['call_id'], name, item['arguments']))
        elif kind == 'custom_tool_call':
            name = flat_name(item.get('namespace'), item['name'])
            assistant().setdefault('tool_calls', []).append(chat_call(item['call_id'], name, json.dumps({'input': item['input']})))
        elif kind == 'tool_search_call':
            assistant().setdefault('tool_calls', []).append(chat_call(item['call_id'], 'tool_search', json.dumps(item['arguments'])))
        elif kind in ('function_call_output', 'custom_tool_call_output'):
            result.append({'role': 'tool', 'tool_call_id': item['call_id'], 'content': text_of(item['output'])})
            images = images_of(item['output'])
            if images:
                # Chat tool results carry text only, so a tool's images follow as the user's.
                result.append({'role': 'user', 'content': [{'type': 'text', 'text': 'Images returned by the last tool call:'},
                                                            *({'type': 'image_url', 'image_url': {'url': url}} for url in images)]})
        elif kind == 'tool_search_output':
            before = set(tools.routes)
            tools.add(item.get('tools', []))
            found = [name for name in tools.routes if name not in before]
            summary = f"Loaded {len(found)} tools: {', '.join(found)}" if found else 'No new tools matched.'
            result.append({'role': 'tool', 'tool_call_id': item['call_id'], 'content': summary})
        elif kind == 'additional_tools':
            tools.add(item.get('tools', []))
        elif kind == 'agent_message':
            result.append({'role': 'user', 'content': f"Message from {item['author']}:\n{text_of(item['content'])}"})
        elif kind == 'compaction_trigger':
            result.append({'role': 'user', 'content': COMPACT_PROMPT})
        elif kind == 'compaction':
            # The summary this server wrote when Codex compacted the thread; OpenAI's would be encrypted.
            result.append({'role': 'user', 'content': f"{SUMMARY_PREFIX}\n{item['encrypted_content']}"})
        # Web search calls and the like carry nothing a local model can use.
    return result


def compacting(payload):
    """Codex compacts a thread with an ordinary request whose last item asks for the summary."""
    items = payload.get('input') or []
    return bool(items) and items[-1].get('type') == 'compaction_trigger'


def nearest_effort(effort, levels):
    """Codex offers more reasoning efforts than most models take, so use the closest one the model has."""
    if effort in levels:
        return effort
    known = [level for level in levels if level in EFFORTS]
    if effort not in EFFORTS or not known:
        return None
    rank = EFFORTS.index(effort)
    return min(known, key=lambda level: (abs(EFFORTS.index(level) - rank), -EFFORTS.index(level)))


def chat_request(payload, output_limit, effort_levels, thinking=False):
    """The chat completion for one Responses request, and the tools it offers. thinking: the model can be told not to think."""
    tools = Tools()
    tools.add(payload.get('tools', []))
    try:
        chat = {'model': payload['model'], 'messages': messages(payload, tools), 'stream': True,
                'stream_options': {'include_usage': True},
                'max_tokens': payload.get('max_output_tokens') or output_limit}
    except (KeyError, TypeError, AttributeError) as exc:
        raise Conflict(f'The Responses request has an item this server cannot read ({type(exc).__name__}: {exc}).')
    if tools.specs:
        chat['tools'] = tools.specs
        chat['parallel_tool_calls'] = payload.get('parallel_tool_calls', True)
    wanted = (payload.get('reasoning') or {}).get('effort')
    effort = nearest_effort(wanted, effort_levels)
    if wanted == 'none' and thinking:
        chat['thinking'] = False
    elif effort:
        chat['reasoning_effort'] = effort
    # Without a seed TensorFold draws one from the prompt, so the retries Codex makes after a response is cut
    # off would replay the same tokens; the limit is the largest integer the chat validation accepts.
    chat['seed'] = random.getrandbits(53)
    return chat, tools


QUIET_SECONDS = 10
# How llama.cpp, vLLM, SGLang and oMLX say that a prompt does not fit.
TOO_LONG = re.compile(r'context (?:length|size|window|too large)|maximum model length|\b(?:prompt|input)\b.{0,30}\b(?:too long|longer than|exceeds)\b', re.I)


def refusal(error):
    """The code of a refusal that sending the request again cannot change, None for any other error, after which Codex repeats
    the request five times. It ends the turn at both codes. A thread that is too long then fails every turn until /compact:
    Codex compacts by itself only before it sends, and one turn can add more than the tenth of the window it keeps free.
    Claude Code compacts after such a refusal and goes on (anthropic.refused)."""
    status, message = next((n for n in (error.get('status'), error.get('code')) if type(n) is int), 0), str(error.get('message'))
    # oMLX answers 400 too when its memory runs out during a reply, and there can be room again a moment later.
    if not 400 <= status < 500 or status in (408, 409, 429) or 'memory limit exceeded' in message:
        return None
    return 'context_length_exceeded' if TOO_LONG.search(message) else 'invalid_prompt'


def amended(chat, status, message):
    """A refused request changed so that its runtime takes it, else None.

    vLLM and SGLang refuse a prompt and an output limit that do not fit the window together. Without a limit a reply gets
    what the prompt leaves of the window, all that would have fitted. They also refuse more pictures than they were
    started for, and a thread keeps every one it ever read: the newest stay."""
    refused = refusal({'status': status, 'message': message})
    if 'max_tokens' in chat and refused == 'context_length_exceeded' and re.search(
            r'Requested token count|output tokens|completion|max_tokens', message):
        return {k: v for k, v in chat.items() if k != 'max_tokens'}
    most = re.search(r'at most ([1-9]\d*) image|image count \d+ exceeds limit ([1-9]\d*)', message, re.I)
    if refused and most:
        kept = copy.deepcopy(chat['messages'])
        fit_images(kept, True, int(most[1] or most[2]))
        if kept != chat['messages']:
            return {**chat, 'messages': kept}
    return None


def call_piece(calls, piece):
    """The call of a reply that a streamed piece belongs to, added to `calls` when the piece begins it, and the arguments it brings.

    Not every runtime numbers its calls: some send whole ones without an index, or all as 0. And some give every piece a new
    id, so a new id begins a call only when a name comes with it."""
    function = piece.get('function') or {}
    index, ident, name = piece.get('index'), piece.get('id'), function.get('name')
    call = next((c for c in reversed(calls) if index is None or c['index'] == index), None)
    if call and name and call['name'] and (ident != call['id'] if ident and call['id'] else index is None):
        call = None
    if call is None:
        call = {'index': index, 'id': None, 'name': '', 'arguments': ''}
        calls.append(call)
    call['id'] = call['id'] or ident
    call['name'] = call['name'] or name or ''
    arguments = function.get('arguments') or ''
    if not isinstance(arguments, str):
        arguments = json.dumps(arguments)
    call['arguments'] += arguments
    return call, arguments


class Stream:
    """Rewrites one chat completion stream as the Responses events Codex reads."""

    def __init__(self, model, tools, compaction=False):
        self.model = model
        self.tools = tools
        # A compaction answers with one compaction item holding the reply's text, which Codex keeps in place of the thread.
        self.compaction = compaction
        self.summary = ''
        self.id = new_id('resp')
        self.output = []
        self.reasoning = None
        self.message = None
        self.calls = []
        self.usage = None
        self.measurements = StreamMeasurements()
        self.timing = None  # TensorFold's timing block, passed on in the final response for clients that meter replies.
        self.finish = None
        self.done = False  # The stream's own end, data: [DONE], which a cut stream never sends.
        self.failure = None
        self.lost = False  # Whether a line of the chat stream could not be read.
        self.tail = b''
        self.sent = time.monotonic()

    def event(self, event):
        return f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode()

    def response(self, status):
        body = {'id': self.id, 'object': 'response', 'created_at': int(time.time()), 'status': status,
                'model': self.model, 'output': self.output, 'usage': None}
        prompt, cached, output = self.measurements.counts(self.usage) if self.usage or status != 'in_progress' else (None, None, None)
        if prompt is not None or output is not None:
            details = (self.usage or {}).get('completion_tokens_details') or {}
            body['usage'] = {
                'input_tokens': prompt or 0,
                'output_tokens': output or 0,
                'output_tokens_details': {'reasoning_tokens': details.get('reasoning_tokens') or 0},
                'total_tokens': (prompt or 0) + (output or 0),
            }
            # A cache the runtime did not report stays unreported: zero would say the whole prompt was processed again.
            if cached is not None:
                body['usage']['input_tokens_details'] = {'cached_tokens': cached}
        if self.measurements.timings and status != 'in_progress':
            body['timings'] = self.measurements.timings
        if self.timing:
            body['tensorfold'] = self.timing
        if status == 'incomplete':
            body['incomplete_details'] = {'reason': 'max_output_tokens'}
        if self.failure:
            body['error'] = self.failure
        return body

    def start(self):
        return self.event({'type': 'response.created', 'response': self.response('in_progress')})

    def feed(self, data):
        """Responses events for the next bytes of the chat stream.

        Codex drops a stream that brings no event for 5 minutes and does not count comments. So a keep-alive passes with an
        event, and one goes out while a tool call or a summary, which are sent whole, is still being written.
        """
        if self.failure:
            return []
        out = []
        lines = (self.tail + data).split(b'\n')
        self.tail = lines.pop()
        for line in lines:
            line = line.rstrip(b'\r')
            if line.startswith(b':'):
                out += [line + b'\n\n', self.event({'type': 'response.in_progress', 'response': self.response('in_progress')})]
            elif line.startswith(b'data:') and line[5:].strip() == b'[DONE]':
                self.done = True
            elif line.startswith(b'data:'):
                event = event_of(line)
                self.lost = self.lost or event is None
                out += self.chunk(event or {})
                if self.failure:
                    break
        now = time.monotonic()
        if not out and now - self.sent >= QUIET_SECONDS:
            out.append(self.event({'type': 'response.in_progress', 'response': self.response('in_progress')}))
        if out:
            self.sent = now
        return out

    def finished(self):
        status = 'incomplete' if self.finish == 'length' else 'completed'
        event = {'type': f'response.{status}', 'response': self.response(status)}
        # Existing desktop builds read decode timing on the event and
        # prompt timing on the response. Keep the full response intact.
        if self.measurements.timings:
            event['timings'] = self.measurements.timings
        if self.timing:
            rates = {k: n for k, n in self.timing.items()
                     if k in ('tokens_per_second', 'prefill_seconds') and type(n) in (int, float) and 0 < n < 2**53}
            if rates:
                event['tensorfold'] = rates
        return self.event(event)

    def close(self):
        if not self.failure and self.finish is None and not self.done:
            # The stream stopped before it ended: an unload or a stopped runtime closes it cleanly. A runtime that names
            # no finish reason but sends the stream's end finished normally.
            self.failure = {'code': 'server_error', 'message': 'The model connection ended before the reply finished. Retry shortly.'}
        if self.compaction and not self.failure and not self.summary.strip():
            self.failure = {'code': 'server_error', 'message': 'The model wrote no summary to compact the thread into.'}
        if self.failure:
            return [self.event({'type': 'response.failed', 'response': self.response('failed')})]
        if self.compaction:
            item = {'type': 'compaction', 'id': new_id('cmp'), 'encrypted_content': self.summary.strip()}
            out = self.close_reasoning() + [
                self.event({'type': 'response.output_item.added', 'output_index': len(self.output), 'item': item}),
                self.event({'type': 'response.output_item.done', 'output_index': len(self.output), 'item': item})]
            self.output.append(item)
            return out + [self.finished()]
        out = self.close_reasoning() + self.close_message()
        for call in self.calls:
            out += self.emit_call(call)
        return out + [self.finished()]

    def chunk(self, chunk):
        if chunk.get('error'):
            error = chunk['error'] if isinstance(chunk['error'], dict) else {'message': str(chunk['error'])}
            self.failure = {'code': refusal(error) or str(error.get('code') or 'server_error'),
                            'message': error.get('message') or 'The model failed.'}
            return []
        self.failure = lost_call(self, chunk)
        if self.failure:
            return []
        self.usage = counted(self.usage, chunk)
        if isinstance(chunk.get('tensorfold'), dict):
            self.timing = chunk['tensorfold']
        out = []
        if progress := self.measurements.observe(chunk):
            out.append(self.event({'type': 'response.in_progress', 'response': self.response('in_progress'),
                                   'prompt_progress': progress}))
        for choice in chunk.get('choices') or []:
            delta = choice.get('delta') or {}
            thinking = delta.get('reasoning_content') or delta.get('reasoning')
            if thinking:
                out += self.think(thinking)
            if delta.get('content'):
                out += self.say(delta['content'])
            for piece in delta.get('tool_calls') or []:
                call_piece(self.calls, piece)
            self.finish = choice.get('finish_reason') or self.finish
        return out

    def think(self, delta):
        out = []
        if self.reasoning is None:
            out += self.close_message()
            self.reasoning = {'id': new_id('rs'), 'text': ''}
            out.append(self.event({'type': 'response.output_item.added', 'output_index': len(self.output),
                                   'item': {'type': 'reasoning', 'id': self.reasoning['id'], 'summary': []}}))
            out.append(self.event({'type': 'response.reasoning_summary_part.added', 'item_id': self.reasoning['id'],
                                   'output_index': len(self.output), 'summary_index': 0, 'part': {'type': 'summary_text', 'text': ''}}))
        self.reasoning['text'] += delta
        out.append(self.event({'type': 'response.reasoning_summary_text.delta', 'item_id': self.reasoning['id'],
                               'output_index': len(self.output), 'summary_index': 0, 'delta': delta}))
        return out

    def close_reasoning(self):
        if self.reasoning is None:
            return []
        rid, text = self.reasoning['id'], self.reasoning['text']
        item = {'type': 'reasoning', 'id': rid, 'summary': [{'type': 'summary_text', 'text': text}],
                'content': [{'type': 'reasoning_text', 'text': text}], 'encrypted_content': None}
        out = [self.event({'type': 'response.reasoning_summary_text.done', 'item_id': rid, 'output_index': len(self.output),
                           'summary_index': 0, 'text': text}),
               self.event({'type': 'response.output_item.done', 'output_index': len(self.output), 'item': item})]
        self.output.append(item)
        self.reasoning = None
        return out

    def say(self, delta):
        if self.compaction:
            self.summary += delta
            return []
        out = []
        if self.message is None:
            out += self.close_reasoning()
            self.message = {'id': new_id('msg'), 'text': ''}
            out.append(self.event({'type': 'response.output_item.added', 'output_index': len(self.output),
                                   'item': {'type': 'message', 'id': self.message['id'], 'role': 'assistant', 'content': []}}))
            out.append(self.event({'type': 'response.content_part.added', 'item_id': self.message['id'], 'output_index': len(self.output),
                                   'content_index': 0, 'part': {'type': 'output_text', 'text': ''}}))
        self.message['text'] += delta
        out.append(self.event({'type': 'response.output_text.delta', 'item_id': self.message['id'], 'output_index': len(self.output),
                               'content_index': 0, 'delta': delta}))
        return out

    def close_message(self):
        if self.message is None:
            return []
        mid, text = self.message['id'], self.message['text']
        item = {'type': 'message', 'id': mid, 'role': 'assistant', 'content': [{'type': 'output_text', 'text': text}]}
        out = [self.event({'type': 'response.output_text.done', 'item_id': mid, 'output_index': len(self.output),
                           'content_index': 0, 'text': text}),
               self.event({'type': 'response.output_item.done', 'output_index': len(self.output), 'item': item})]
        self.output.append(item)
        self.message = None
        return out

    def emit_call(self, slot):
        kind, namespace, name = self.tools.route(slot['name'])
        call_id = slot['id'] or new_id('call')
        arguments = slot['arguments'] or '{}'
        if kind == 'tool_search':
            # Unparseable arguments go through as text; Codex tells the model what was wrong.
            try:
                arguments = json.loads(arguments)
            except ValueError:
                pass
            item = {'type': 'tool_search_call', 'id': new_id('tsc'), 'call_id': call_id, 'status': 'completed',
                    'execution': 'client', 'arguments': arguments}
        elif kind == 'custom':
            try:
                tool_input = json.loads(arguments)['input']
            except (ValueError, KeyError, TypeError):
                tool_input = arguments
            item = {'type': 'custom_tool_call', 'id': new_id('ctc'), 'call_id': call_id, 'name': name,
                    'input': tool_input, 'status': 'completed'}
        else:
            item = {'type': 'function_call', 'id': new_id('fc'), 'call_id': call_id, 'name': name, 'arguments': arguments}
        if namespace is not None:
            item['namespace'] = namespace
        out = [self.event({'type': 'response.output_item.added', 'output_index': len(self.output), 'item': item}),
               self.event({'type': 'response.output_item.done', 'output_index': len(self.output), 'item': item})]
        self.output.append(item)
        return out
