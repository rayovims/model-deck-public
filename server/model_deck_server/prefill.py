"""Live prompt processing for translated streams and for runtimes that publish it beside the reply.

A runtime that streams ``prompt_progress`` is measured from its own stream. The rest are read while the prompt is
processed, by whichever figures their ``/metrics`` holds:

dgpp lists each prompt it is reading with exact counts, the reused prefix included.

SGLang started with ``--enable-metrics`` counts reused and computed prompt tokens as each chunk finishes, and
``/v1/loads`` says how many tokens of the prompt are still to come.

vLLM publishes no per-request prefill progress, and most of its counters only
move when a request produces output: measured on the fleet, a 129k-token prompt
left ``iteration_tokens_total`` and ``prompt_tokens_total`` at zero for all 41
seconds of its prefill, then filled them in at the first token.

Two things do move while a prompt is being processed. Admitting a request adds
its whole prompt length to ``prefix_cache_queries_total`` and its reused prefix
to ``prefix_cache_hits_total``, which gives an exact total. Then
``kv_cache_usage_perc`` climbs as each chunked-prefill step writes its blocks,
linearly in the tokens computed. That gauge is a fraction of a cache whose token
capacity the runtime never reports, so the scale is learned from a finished
prefill on the same model and reused; until one has been seen, a request shows
its size but no percentage.

The counters belong to the model, not to one request, so vLLM is measured only
while a single request of that model is in flight. dgpp and SGLang count prompt
work apart from generation, so there it is enough that no other request of the
model is still reading its prompt.
"""
import asyncio
import json
import re
import time

from .insights import parse_prometheus

QUERIES = 'vllm:prefix_cache_queries_total'
HITS = 'vllm:prefix_cache_hits_total'
USAGE = 'vllm:kv_cache_usage_perc'
RUNNING = 'vllm:num_requests_running'
WAITING = 'vllm:num_requests_waiting'
COUNTERS = (QUERIES, HITS, USAGE, RUNNING, WAITING)
SGLANG_PREFILL = re.compile(r'^sglang:realtime_tokens_total\{[^}]*\bmode="(prefill_cache|prefill_compute)"[^}]*\} (\S+)', re.M)
SGLANG_LOADS = '/v1/loads?include=core'
INTERVAL = 0.4
ADMISSION_LIMIT = 120


def reported_timings(chunk):
    """The runtime's own timing of a reply in llama.cpp's terms, or None: its ``timings``, or the seconds and speeds
    oMLX adds to the usage of its last chunk."""
    timings, usage = chunk.get('timings'), chunk.get('usage')
    if isinstance(timings, dict) or not isinstance(usage, dict):
        return timings if isinstance(timings, dict) else None
    counted = lambda n: type(n) in (int, float) and 0 < n < 2**53
    details = usage.get('prompt_tokens_details')
    prompt, cached = usage.get('prompt_tokens'), details.get('cached_tokens') if isinstance(details, dict) else None
    known = type(prompt) is int and type(cached) is int and 0 <= cached <= prompt
    timings = {}
    for name, tokens, seconds, speed in (('prompt', prompt - cached if known else None, 'prompt_eval_duration', 'prompt_tokens_per_second'),
                                         ('predicted', usage.get('completion_tokens'), 'generation_duration', 'generation_tokens_per_second')):
        seconds, speed = usage.get(seconds), usage.get(speed)
        if not counted(tokens) or not counted(seconds):
            continue
        ms = seconds * 1000
        # It rounds the seconds to 10 ms and the speed hardly at all, so the speed gives the time more finely, unless
        # it counts other tokens than these.
        if counted(speed) and abs(tokens * 1000 / speed - ms) <= 5 + ms / 1000:
            ms = tokens * 1000 / speed
        timings.update({name + '_n': tokens, name + '_ms': round(ms, 3), name + '_per_second': round(tokens * 1000 / ms, 2)})
    return {'cache_n': cached, **timings} if timings and known else timings or None


class StreamMeasurements:
    """Forward numeric measurements only. A cursor is local to one prompt."""

    def __init__(self):
        self.timings = {}
        self.last = None
        self.started = False

    def observe(self, chunk):
        timings = reported_timings(chunk)
        if timings is not None:
            self.timings = {k: n for k, n in timings.items()
                            if k in ('prompt_n', 'cache_n', 'prompt_ms', 'prompt_per_second',
                                     'predicted_n', 'predicted_ms', 'predicted_per_second')
                            and type(n) in (int, float) and 0 <= n < 2**53}
        if self.started:
            return None
        for choice in chunk.get('choices') or []:
            delta = choice.get('delta') or {}
            if choice.get('finish_reason') or any(delta.get(k) for k in (
                    'content', 'reasoning', 'reasoning_content', 'tool_calls')):
                self.started = True
                return None
        p = chunk.get('prompt_progress')
        if not isinstance(p, dict):
            return None
        total, cache, processed = (p.get(k) for k in ('total', 'cache', 'processed'))
        if not all(type(n) is int for n in (total, cache, processed)):
            return None
        if not (0 <= cache <= processed <= total < 2**53 and total > cache):
            return None
        if self.last and (self.last[:2] != (total, cache) or processed <= self.last[2]):
            return None
        self.last = total, cache, processed
        cursor = dict(total=total, cache=cache, processed=processed)
        ms = p.get('time_ms')
        if type(ms) in (int, float) and 0 <= ms < 2**53:
            cursor['time_ms'] = ms
        return cursor

    def counts(self, usage):
        """The reply's prompt, cached and generated tokens, None for each the runtime never said. Some send no usage, or
        one of nulls, beside timings and progress that hold the same counts."""
        def count(source, key):
            value = source.get(key) if isinstance(source, dict) else None
            return value if type(value) is int and value >= 0 else None
        first = lambda *counts: next((n for n in counts if n is not None), None)
        total, cache, _ = self.last or (None, None, None)
        read = count(self.timings, 'prompt_n')
        cached = first(count((usage or {}).get('prompt_tokens_details'), 'cached_tokens'), count(self.timings, 'cache_n'), cache)
        prompt = first(count(usage, 'prompt_tokens'), None if read is None else read + (cached or 0), total)
        if prompt is None or cached is not None and cached > prompt: cached = None
        return prompt, cached, first(count(usage, 'completion_tokens'), count(self.timings, 'predicted_n'))


def counters(text):
    """The scheduler counters this measurement needs, or None when the runtime omits one."""
    values = parse_prometheus(text)
    if any(k not in values for k in COUNTERS):
        return None
    return {k: values[k] for k in COUNTERS}


def listed_prompts(text):
    """The prompts dgpp is reading, as (total, processed, cached, milliseconds), or None for any other runtime."""
    try:
        return [tuple(row[k] for k in ('prompt_tokens', 'processed_tokens', 'cached_tokens', 'elapsed_ms'))
                for row in json.loads(text)['prefill']['requests']]
    except (ValueError, KeyError, TypeError):
        return None


def sglang_totals(text):
    """The prompt tokens SGLang has reused and computed since it started, or None for any other runtime."""
    if 'sglang:' not in text:
        return None
    totals = dict(prefill_cache=0, prefill_compute=0)  # A mode with no tokens yet is left out of the metrics.
    for mode, value in SGLANG_PREFILL.findall(text):
        totals[mode] += int(float(value))
    return totals['prefill_cache'], totals['prefill_compute']


def sglang_left(text):
    """How many tokens of the prompt SGLang is reading it has not started on, or None when it does not say."""
    try:
        return sum(row['num_waiting_uncached_tokens'] for row in json.loads(text)['loads'])
    except (ValueError, KeyError, TypeError):
        return None


class CacheScale:
    """How many prompt tokens one unit of a model's KV-usage gauge stands for."""

    def __init__(self):
        self.tokens_per_unit = None

    def learn(self, tokens, usage):
        if tokens > 0 and usage > 0:
            self.tokens_per_unit = tokens / usage

    def tokens(self, usage):
        """Tokens the gauge stands for, or None while this model has no scale yet."""
        if self.tokens_per_unit is None:
            return None
        return round(max(0.0, usage) * self.tokens_per_unit)


class PrefillProgress:
    """One request's prompt processing, sampled from its model's own figures.

    ``read(path)`` answers with the runtime's text or None. ``alone()`` is whether the model has no other request, and
    ``only_prompt()`` whether it has no other that is still reading its prompt.
    """

    def __init__(self, trace, read, alone, only_prompt, scale, interval=INTERVAL):
        self.trace = trace
        self.read = read
        self.alone = alone
        self.only_prompt = only_prompt
        self.scale = scale
        self.interval = interval
        self.base = None
        self.total = None
        self.cache = 0
        self.usage = 0.0
        self.started = None

    def open(self):
        """Sampling continues one phase past the prompt, to read the cache it filled. A runtime that streams its own
        progress needs none."""
        return (not self.trace.terminal and self.trace.data['status'] in ('loading', 'processing', 'generating')
                and self.trace.data['promptProgressSource'] != 'stream')

    def prefilled(self):
        """The first token has been produced, so this prompt is fully processed."""
        return self.trace.first is not None

    def listed(self, prompts):
        """dgpp's list. It names prompts by ids the client only sees with the first token, so a prompt is this
        request's while it is the only one. The counts are absolute, so they apply again once the others are done."""
        if not self.trace.estimating():
            return False
        # A cancelled prompt stays listed until its chunk ends. One older than this request is never this request's.
        age = (time.time() - self.trace.data['admittedAt']) * 1000
        prompts = [p for p in prompts if p[3] <= age]
        if len(prompts) > 1 or not self.only_prompt():
            self.trace.prefill_shared()
        elif prompts:
            self.trace.measured_prefill(*prompts[0], source='runtime')
        return True

    def counted(self, totals, left):
        """SGLang's totals since this request was sent, and the tokens it has still to start on."""
        if not self.trace.estimating():
            return False
        if not self.only_prompt():
            self.trace.prefill_shared()  # From here on the totals hold another prompt's tokens too.
            return False
        if self.base is None:
            if left:
                self.trace.prefill_unmeasured()  # It was already reading a prompt, so the totals start partway through one.
                return False
            self.base, self.started = totals, time.monotonic()
            return True
        cache, computed = (now - before for now, before in zip(totals, self.base))
        # Nothing is left once the last chunk starts, so that chunk is reported by the first token instead.
        if computed > 0 and left > 0:
            total = cache + computed + left
            # The totals and the rest are two answers, and a chunk can finish between them. That changes their sum,
            # so a sum is believed when two readings in a row agree on it.
            if total == self.total:
                self.trace.measured_prefill(total, cache + computed, cache, (time.monotonic() - self.started) * 1000, source='runtime')
            self.total = total
        return True

    def sample(self, now):
        """One vLLM counter reading. Returns False when the measurement can no longer be attributed.

        The server admits every request, so one of its own is the only work the
        model can be doing. A second one, or anything the server did not admit,
        ends the measurement rather than counting another request's tokens here.
        """
        if now[RUNNING] + now[WAITING] > 1 or not self.alone():
            self.trace.prefill_shared()
            return False
        if self.base is None:
            if now[RUNNING]:
                # The scheduler admitted this request before the first reading,
                # so its prompt length is already behind the baseline.
                self.trace.prefill_unmeasured()
                return False
            self.base = now
            self.started = time.monotonic()
            return True
        total = int(now[QUERIES] - self.base[QUERIES])
        if total <= 0:
            return True  # The scheduler has not admitted this request yet.
        if self.total is None:
            self.total = total
            self.cache = max(0, int(now[HITS] - self.base[HITS]))
        elif total != self.total:
            self.trace.prefill_shared()  # A second request was admitted between samples.
            return False
        self.usage = max(0.0, now[USAGE] - self.base[USAGE])
        if self.prefilled():
            # The prompt is done; this reading is what its tokens cost in cache.
            self.scale.learn(self.total - self.cache, self.usage)
            return False
        computed = self.scale.tokens(self.usage)
        if computed is None:
            # This model's cache scale is not known yet, so the prompt's size is
            # reported without a percentage rather than a number that could be wrong.
            self.trace.prefill_size(self.total, self.cache)
            return True
        processed = min(self.total, self.cache + computed)
        self.trace.measured_prefill(self.total, processed, self.cache,
                                    (time.monotonic() - self.started) * 1000)
        return processed < self.total

    async def run(self):
        while self.open():
            text = await self.read('/metrics')
            if text is None:
                return  # The runtime stopped answering; elapsed time still updates.
            prompts, totals = listed_prompts(text), sglang_totals(text)
            if prompts is not None:
                going = self.listed(prompts)
            elif totals:
                left = sglang_left(await self.read(SGLANG_LOADS))
                going = left is not None and self.counted(totals, left)
            else:
                now = counters(text)
                going = now is not None and self.sample(now)
            if not going:
                return
            if self.started and self.total is None and time.monotonic() - self.started > ADMISSION_LIMIT:
                self.trace.prefill_unmeasured()  # Nothing was ever admitted for this request.
                return
            await asyncio.sleep(self.interval)
