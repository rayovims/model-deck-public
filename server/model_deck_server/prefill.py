"""Live prompt processing for translated streams and vLLM scheduler counters.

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

The counters belong to the model, not to one request, so progress is measured
only while a single request of that model is in flight.
"""
import asyncio
import time

from .insights import parse_prometheus

QUERIES = 'vllm:prefix_cache_queries_total'
HITS = 'vllm:prefix_cache_hits_total'
USAGE = 'vllm:kv_cache_usage_perc'
RUNNING = 'vllm:num_requests_running'
WAITING = 'vllm:num_requests_waiting'
COUNTERS = (QUERIES, HITS, USAGE, RUNNING, WAITING)
INTERVAL = 0.4
ADMISSION_LIMIT = 120


class StreamMeasurements:
    """Forward numeric measurements only. A cursor is local to one prompt."""

    def __init__(self):
        self.timings = {}
        self.last = None
        self.started = False

    def observe(self, chunk):
        timings = chunk.get('timings')
        if isinstance(timings, dict):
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


def counters(text):
    """The scheduler counters this measurement needs, or None when the runtime omits one."""
    values = parse_prometheus(text)
    if any(k not in values for k in COUNTERS):
        return None
    return {k: values[k] for k in COUNTERS}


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
    """One vLLM request's prompt processing, sampled from its model's counters."""

    def __init__(self, trace, read, alone, scale, interval=INTERVAL):
        self.trace = trace
        self.read = read
        self.alone = alone
        self.scale = scale
        self.interval = interval
        self.base = None
        self.total = None
        self.cache = 0
        self.usage = 0.0
        self.started = None

    def open(self):
        """Sampling continues one phase past the prompt, to read the cache it filled."""
        return not self.trace.terminal and self.trace.data['status'] in ('loading', 'processing', 'generating')

    def prefilled(self):
        """The first token has been produced, so this prompt is fully processed."""
        return self.trace.first is not None

    def sample(self, now):
        """One counter reading. Returns False when the measurement can no longer be attributed.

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
            text = await self.read()
            if text is None:
                return  # The runtime stopped answering; elapsed time still updates.
            now = counters(text)
            if now is None or not self.sample(now):
                return
            if self.started and self.total is None and time.monotonic() - self.started > ADMISSION_LIMIT:
                self.trace.prefill_unmeasured()  # Nothing was ever admitted for this request.
                return
            await asyncio.sleep(self.interval)
