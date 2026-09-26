"""Launch settings tuned for this fleet, computed from the checkpoint and optionally reviewed by Claude.

The arithmetic is the authority. Weight bytes, KV bytes per token and the
machines' own memory readings decide what fits; the result is clamped to the
same bounds a hand-written profile must satisfy. When the configuration names a
Claude command line, Claude reads those facts and may move settings inside the
bounds and explain the trade, so an unreachable Claude, a wrong answer or a
hostile one can never produce a profile the Sparks cannot hold.
"""
import asyncio
import json
import time
from pathlib import Path

from .capabilities import artifact_capabilities, gguf_metadata, json_file
from .tasks import OwnedTask
from . import recipes
from helpers.deck_transfer import inside
from .store import Conflict

GIB = 1024 ** 3
# The share of a machine a runtime may hold. The audited two-Spark recipe runs at
# this share alongside the head's other services, so it is what "maximum" means
# here; the rest of the machine stays with the host, its page cache and the loader.
RUNTIME_SHARE = 0.72
# Weights and the KV cache are not all a runtime holds: activations, CUDA graphs
# and the multi-modal encoder come out of the same budget.
ACTIVATION_GIB = 8
CONTEXT_MIN, CONTEXT_MAX = 512, 262144
PARALLEL_MIN, PARALLEL_MAX = 1, 16
FRACTION_MIN, FRACTION_MAX = 0.10, 0.85
# Below this, parallel requests are worth less than the window they cost, so
# parallelism is halved until each sequence gets a usable window.
USABLE_CONTEXT = 8192
# Above this the default loader's one-tensor-at-a-time copy dominates startup.
STREAMER_GIB = 20
LOADERS = ('auto', 'runai_streamer')
# Older vLLM images do not ship the streamer, and a profile that names a loader
# the image lacks fails to start. The image is asked once.
STREAMER_PROBE_SECONDS = 180
# A per-request cap, not a startup cost: this vLLM build sizes its encoder cache
# from the batch-token budget and profiles one image whatever the limit says, so
# a vision model is offered the whole range.
IMAGE_MIN, IMAGE_MAX = 1, 64
CLAUDE_TIMEOUT = 120
ELEMENT_BYTES = {'float32': 4, 'bfloat16': 2, 'float16': 2, 'float8_e4m3fn': 1, 'int8': 1, 'uint8': 1}
# A quantised checkpoint still keeps its KV cache at the attention dtype unless
# the runtime is told otherwise, so cache arithmetic uses the compute dtype.
GGUF_CACHE_BYTES = 1  # llama.cpp Deck profiles launch with q8_0 K and V.


def element_bytes(dtype):
    return ELEMENT_BYTES.get(str(dtype), 2)


def attention_layers(text):
    """Layers that keep a per-token KV cache.

    A hybrid checkpoint lists its layers: the linear-attention ones hold a small
    fixed state instead of growing with the prompt, so counting them would put
    the cache several times over its real size.
    """
    kinds = text.get('layer_types')
    if isinstance(kinds, list) and kinds and all(isinstance(k, str) for k in kinds):
        counted = sum(1 for k in kinds if 'attention' in k and 'linear' not in k)
        if counted:
            return counted
    return text.get('num_hidden_layers')


def shape_from_config(config):
    text = config.get('text_config') if isinstance(config.get('text_config'), dict) else config
    layers = attention_layers(text)
    heads = text.get('num_attention_heads')
    kv_heads = text.get('num_key_value_heads', heads)
    hidden = text.get('hidden_size')
    head_dim = text.get('head_dim') or (hidden // heads if hidden and heads else None)
    if not all(type(v) is int and v > 0 for v in (layers, kv_heads, head_dim)):
        return None
    quant = config.get('quantization_config') or {}
    dtype = text.get('dtype') or text.get('torch_dtype') or config.get('dtype') or config.get('torch_dtype')
    return {'layers': layers, 'kvHeads': kv_heads, 'headDim': head_dim,
            'contextMax': text.get('max_position_embeddings'),
            'architecture': text.get('model_type', ''),
            'quantization': quant.get('quant_method') or quant.get('quant_algo'),
            'cacheBytes': element_bytes(dtype)}


def shape_from_gguf(meta):
    arch = meta.get('general.architecture', '')
    layers = meta.get(arch + '.block_count')
    kv_heads = meta.get(arch + '.attention.head_count_kv') or meta.get(arch + '.attention.head_count')
    embedding = meta.get(arch + '.embedding_length')
    heads = meta.get(arch + '.attention.head_count')
    head_dim = meta.get(arch + '.attention.key_length') or (embedding // heads if embedding and heads else None)
    if not all(type(v) is int and v > 0 for v in (layers, kv_heads, head_dim)):
        return None
    return {'layers': layers, 'kvHeads': kv_heads, 'headDim': head_dim,
            'contextMax': meta.get(arch + '.context_length'),
            'architecture': arch, 'quantization': 'GGUF', 'cacheBytes': GGUF_CACHE_BYTES}


def checkpoint_shape(root, artifact):
    """The attention shape the KV cache arithmetic needs, or None when the files do not state it."""
    try:
        folder = inside(root, artifact['id'])
        if artifact['format'] == 'gguf':
            first = next(f['name'] for f in artifact['files']
                         if f['name'].endswith('.gguf') and 'mmproj' not in f['name'].lower())
            return shape_from_gguf(gguf_metadata(inside(folder, first)))
        return shape_from_config(json_file(inside(folder, 'config.json')))
    except (OSError, ValueError, KeyError, StopIteration, TypeError, ZeroDivisionError):
        return None


def kv_bytes_per_token(shape):
    """Key and value bytes one token occupies across every layer, on one machine."""
    return 2 * shape['layers'] * shape['kvHeads'] * shape['headDim'] * shape['cacheBytes']


def fleet_memory_gib(machines, nodes):
    """The smallest machine's size and free memory, in that order.

    A tensor-parallel runtime loads the same shape on every machine, so the
    smallest one decides. Capacity, not the free reading of the moment, sets the
    budget: a model already loaded would otherwise shrink its own replacement.
    """
    usable = [(m.get('memoryTotalGiB'), m.get('memoryAvailableGiB')) for m in machines
              if m.get('online') and type(m.get('memoryTotalGiB')) in (int, float)]
    if len(usable) < nodes:
        return None, None
    total, free = min(sorted(usable, reverse=True)[:nodes])
    return total, (free if type(free) in (int, float) else None)


def round_context(value):
    """Runtimes allocate the cache in blocks, so settle on the largest power of two that fits."""
    for size in (262144, 131072, 65536, 32768, 16384, 8192, 4096, 2048, 1024, 512):
        if value >= size:
            return size
    return CONTEXT_MIN


def recommend(shape, size_bytes, memory_gib, engine, vision, nodes=1, requested_parallel=4,
              parallel_max=PARALLEL_MAX, pinned=False, free_gib=None, streamer=False):
    """The largest context and parallelism the arithmetic says these machines hold.

    A pinned runtime ships its own memory fraction, image limit and loader, so
    only the window and the number of sequences are open to recommend.
    """
    weights = size_bytes / nodes / GIB
    runtime_gib = memory_gib * RUNTIME_SHARE
    budget = max(0.0, runtime_gib - weights - ACTIVATION_GIB)
    parallel = max(PARALLEL_MIN, min(parallel_max, requested_parallel))
    per_token = kv_bytes_per_token(shape) / nodes / GIB
    ceiling = min(CONTEXT_MAX, shape['contextMax'] if type(shape['contextMax']) is int else CONTEXT_MAX)
    context = CONTEXT_MIN
    if per_token > 0 and budget > 0:
        # One sequence's context has to fit; parallel requests share the same cache pool.
        context = round_context(min(ceiling, int(budget / per_token / parallel)))
    while context < USABLE_CONTEXT and parallel > PARALLEL_MIN:
        parallel //= 2
        context = round_context(min(ceiling, int(budget / per_token / parallel)))
    cache_gib = context * parallel * per_token
    settings = {'context': max(CONTEXT_MIN, min(ceiling, context)), 'parallel': parallel}
    if engine == 'vllm' and not pinned:
        settings['memoryFraction'] = round(min(FRACTION_MAX, max(FRACTION_MIN, RUNTIME_SHARE)), 2)
        settings['loadFormat'] = 'runai_streamer' if streamer and weights >= STREAMER_GIB else 'auto'
        if vision:
            settings['maxImages'] = IMAGE_MAX
    facts = {'weightsGiBPerMachine': round(weights, 1), 'machineGiB': round(memory_gib, 1),
             'runtimeGiB': round(runtime_gib, 1), 'freeGiBNow': round(free_gib, 1) if free_gib is not None else None,
             'kvBytesPerToken': kv_bytes_per_token(shape),
             'kvCacheGiB': round(cache_gib, 1), 'contextCeiling': ceiling, 'machines': nodes,
             'architecture': shape['architecture'], 'quantization': shape['quantization'],
             'attentionLayers': shape['layers'], 'kvHeads': shape['kvHeads'], 'headDim': shape['headDim']}
    return settings, facts


def bounds(facts, engine, vision, parallel_max=PARALLEL_MAX, pinned=False):
    limits = {'context': [CONTEXT_MIN, facts['contextCeiling']], 'parallel': [PARALLEL_MIN, parallel_max]}
    if engine == 'vllm' and not pinned:
        limits['memoryFraction'] = [FRACTION_MIN, FRACTION_MAX]
        if vision:
            limits['maxImages'] = [IMAGE_MIN, IMAGE_MAX]
    return limits


def loader_choice(settings, computed):
    value = settings.get('loadFormat') if isinstance(settings, dict) else None
    if 'loadFormat' not in computed or value not in LOADERS:
        return computed.get('loadFormat')
    return value


def clamp(settings, computed, limits):
    """Only the named settings, only inside their bounds, only as numbers."""
    result = dict(computed)
    if not isinstance(settings, dict):
        return result
    if 'loadFormat' in computed:
        result['loadFormat'] = loader_choice(settings, computed)
    for key, (low, high) in limits.items():
        value = settings.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        if key == 'memoryFraction':
            result[key] = round(min(high, max(low, float(value))), 2)
        else:
            result[key] = int(min(high, max(low, int(value))))
    return result


PROMPT = """You are tuning one model's launch settings for a fixed pair of NVIDIA DGX Spark machines with unified memory.

Facts measured on the machines and read from the checkpoint:
{facts}

Runtime: {engine}. Vision model: {vision}.
Settings computed from that arithmetic, all of which fit:
{computed}

Allowed range for each setting:
{limits}
{loaders}

Reply with one JSON object and nothing else:
{{"settings": {{...only settings you would change, inside their range...}},
  "note": "one sentence, under 200 characters, saying what you traded and why"}}

Prefer the computed settings unless this architecture has a specific reason to differ.
The image limit is the most images one prompt may carry. It costs nothing until a
request uses it, so lower it only when this model handles many images badly."""


async def ask_claude(review_config, facts, computed, limits, engine, vision, timeout=CLAUDE_TIMEOUT):
    """Claude's opinion on the computed settings. Any failure leaves the arithmetic untouched."""
    loaders = ('loadFormat: one of ' + ', '.join(LOADERS) if 'loadFormat' in computed else '')
    prompt = PROMPT.format(facts=json.dumps(facts, indent=2), computed=json.dumps(computed, indent=2),
                           limits=json.dumps(limits, indent=2), loaders=loaders, engine=engine,
                           vision='yes' if vision else 'no')
    try:
        process = await asyncio.create_subprocess_exec(
            review_config['claudeBinary'], '-p', prompt, '--model', review_config['model'], '--output-format', 'text',
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            cwd=str(Path.home()))
    except (OSError, ValueError):
        return None, 'Claude is not installed on this machine, so the arithmetic stands on its own.'
    try:
        out, _ = await asyncio.wait_for(process.communicate(), timeout)
    except (asyncio.TimeoutError, asyncio.CancelledError):
        process.kill()
        await process.wait()
        return None, 'Claude did not answer in time, so the arithmetic stands on its own.'
    if process.returncode != 0:
        return None, 'Claude could not be reached, so the arithmetic stands on its own.'
    text = out.decode('utf-8', 'replace')
    start, end = text.find('{'), text.rfind('}')
    if start < 0 or end <= start or end - start > 8192:
        return None, 'Claude answered in a form this could not read, so the arithmetic stands on its own.'
    try:
        answer = json.loads(text[start:end + 1])
    except ValueError:
        return None, 'Claude answered in a form this could not read, so the arithmetic stands on its own.'
    if not isinstance(answer, dict):
        return None, 'Claude answered in a form this could not read, so the arithmetic stands on its own.'
    note = answer.get('note')
    settings = answer.get('settings')
    return (settings if isinstance(settings, dict) else {}), (note[:200] if isinstance(note, str) else None)


REVIEWS = 20
# The machines' free memory moves between polls, so a finished review is reused
# and only recomputed once the fleet reading is genuinely old.
REVIEW_AGE = 900


class RuntimeTuning:
    """Ownlight's maximum-setting recommendation for a downloaded checkpoint.

    The arithmetic answers at once. Claude's review of it, when configured, runs
    behind the call, because the browser reaches this through a proxy with its
    own deadline; the next call for the same checkpoint returns the review once
    it has finished.
    """

    async def tune_profile(self, data):
        artifact = self.db.get('artifacts', data.get('artifactId', ''))
        if not artifact:
            raise Conflict('Downloaded model not found.')
        if artifact['format'] == 'mlx':
            raise Conflict('Automatic settings are not available for MLX profiles yet. Choose context and parallel requests by hand.')
        if 'head' not in artifact['destinations']:
            raise Conflict(f"Automatic settings are computed for the Sparks, and this model is not on {self.s.FLEET.head['label']}. Choose context and parallel requests by hand.")
        engine = 'llama.cpp' if artifact['format'] == 'gguf' else 'vllm'
        shape = checkpoint_shape(self.root, artifact)
        if not shape:
            raise Conflict('This checkpoint does not state its attention shape, so settings cannot be computed. Choose them by hand.')
        # Only a verified two-Spark recipe spans both machines; every other profile runs on the head.
        pinned = recipes.usable(artifact)
        recipe = bool(pinned)
        nodes = 2 if recipe else 1
        readings = self.s.fleet_readings((await self.s.status()).get('machines', []), {})
        pair = self.s.FLEET.pair
        machines = [readings[m] for m in (pair['members'] if pair else ['head']) if m in readings]
        memory, free = fleet_memory_gib(machines, nodes)
        if memory is None:
            raise Conflict('The machines did not report their memory. Retry when both Sparks are online.')
        vision = bool(artifact_capabilities(self.root, artifact).get('vision'))
        parallel_max = pinned['maxParallel'] if recipe else PARALLEL_MAX
        streamer = engine == 'vllm' and not recipe and self.streaming_loader()
        computed, facts = recommend(shape, artifact['total'], memory, engine, vision, nodes,
                                    parallel_max=parallel_max, pinned=recipe, free_gib=free,
                                    streamer=streamer)
        limits = bounds(facts, engine, vision, parallel_max=parallel_max, pinned=recipe)
        review = self.claude_review(artifact['id'], computed, facts, limits, engine, vision)
        reviewed = review['done'] and review['answer'] is not None
        pending = not review['done'] or self.streaming_loader_task is not None
        return {'engine': engine, 'machines': nodes, 'facts': facts, 'limits': limits,
                'computed': computed, 'reviewed': reviewed, 'reviewing': pending,
                'settings': clamp(review['answer'], computed, limits) if reviewed else computed,
                'note': review['note']}

    def streaming_loader(self):
        """Whether the vLLM image ships the Run:ai streamer, asked once behind the call."""
        if self.streaming_loader_seen is None and self.vllm_image and not self.streaming_loader_task:
            self.streaming_loader_task = OwnedTask(self.probe_streaming_loader())
        return bool(self.streaming_loader_seen)

    async def probe_streaming_loader(self):
        try:
            await self.command('/usr/bin/docker', 'run', '--rm', '--entrypoint', 'python3',
                               self.vllm_image, '-c', 'import runai_model_streamer',
                               timeout=STREAMER_PROBE_SECONDS)
            self.streaming_loader_seen = True
        except asyncio.CancelledError:
            raise
        except Exception:
            self.streaming_loader_seen = False  # An image without it keeps the default loader.
        finally:
            self.streaming_loader_task = None

    def claude_review(self, artifact_id, computed, facts, limits, engine, vision):
        """This checkpoint's review, starting one when there is none or the last is old.

        Claude's answer is kept as it came back and re-clamped against whatever
        the machines report now, so a few free gigabytes moving between polls
        never restarts a review that is already running.
        """
        review = self.tuning_reviews.get(artifact_id)
        if review and (not review['done'] or time.monotonic() - review['at'] < REVIEW_AGE):
            return review
        if len(self.tuning_reviews) >= REVIEWS:
            self.tuning_reviews.clear()
        if not self.s.SETTINGS['tuningReview']:
            return {'answer': None, 'note': None, 'done': True, 'at': time.monotonic(), 'task': None}
        review = {'answer': None, 'note': None, 'done': False, 'at': time.monotonic(), 'task': None}
        self.tuning_reviews[artifact_id] = review
        review['task'] = OwnedTask(self.run_claude_review(review, dict(computed), facts, limits, engine, vision))
        return review

    async def run_claude_review(self, review, computed, facts, limits, engine, vision):
        try:
            review['answer'], review['note'] = await ask_claude(self.s.SETTINGS['tuningReview'], facts, computed, limits, engine, vision)
        except asyncio.CancelledError:
            raise
        except Exception:
            review['note'] = 'Claude could not be reached, so the arithmetic stands on its own.'
        finally:
            review['done'], review['at'] = True, time.monotonic()
            review['task'] = None
