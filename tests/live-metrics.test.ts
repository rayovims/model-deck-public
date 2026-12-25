import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  averageRate,
  contextUse,
  generationRate,
  percent,
  promptRate,
  requestLog,
  sourceLabel,
} from '../lib/live-metrics';
import type { RequestTrace } from '../lib/deck-types';

function trace(extra: Partial<RequestTrace>): RequestTrace {
  return {
    id: 'a'.repeat(24),
    model: 'm',
    source: 'personal',
    status: 'generating',
    startedAt: 100,
    updatedAt: 100,
    completedAt: null,
    cold: false,
    promptTokens: null,
    completionTokens: null,
    ttftMs: null,
    decodeTps: null,
    promptTps: null,
    promptProgress: null,
    finishReason: null,
    error: null,
    ...extra,
  };
}
void test('generation rate sums live requests and falls back to runtime counters', () => {
  const a = trace({ decodeTps: 30 }),
    b = trace({
      id: 'b'.repeat(24),
      decodeTps: 12.5,
      decodeTpsEstimated: true,
    });
  assert.deepEqual(generationRate([a, b], []), {
    value: 42.5,
    estimated: true,
    requests: 2,
  });
  const counters = [
    {
      model: 'm',
      engine: 'llama.cpp',
      at: 1,
      slotsTotal: 4,
      requestsProcessing: 1,
      requestsDeferred: 0,
      kvCacheUsage: 0.1,
      kvCacheTokens: 10,
      promptTps: 800,
      decodeTps: 38,
    },
  ];
  assert.equal(generationRate([trace({})], counters).value, 38);
  assert.equal(
    generationRate([trace({ status: 'processing' })], counters).value,
    null,
  );
});
void test('an average is tokens over time, never a mean of speeds', () => {
  const short = trace({ decodeTokenSum: 10, decodeMsSum: 1000 }),
    long = trace({
      decodeTokenSum: 990,
      decodeMsSum: 9000,
      prefillTokenSum: 4000,
      prefillMsSum: 2000,
    });
  assert.equal(averageRate([short, long], 'decode'), 100);
  assert.equal(averageRate([short, long], 'prefill'), 2000);
  assert.equal(averageRate([short], 'prefill'), null);
  assert.equal(averageRate([trace({ decodeTps: 30 })], 'decode'), null);
});
void test('a short prompt shows the least its prefill speed was, once it is read', () => {
  const short = {
    status: 'completed',
    promptTokens: 9020,
    cacheTokens: 9000,
    promptTpsAtLeast: 151.24,
  };
  assert.equal(promptRate(trace(short)), '≥ 151.2 tok/s');
  assert.equal(promptRate(trace({ ...short, status: 'processing' })), null);
  assert.equal(
    promptRate(trace({ ...short, promptTps: 2000, promptTpsAtLeast: null })),
    '2000.0 tok/s',
  );
  assert.equal(promptRate(trace({ status: 'completed' })), null);
  assert.equal(promptRate(undefined), null);
  assert.equal(
    requestLog([trace(short)], (m) => m, 'Model Deck')[1].text,
    'prompt 9,020 tokens, 9,000 cached at ≥ 151.2 tok/s',
  );
});
void test('context use is bounded and formatted', () => {
  assert.equal(contextUse(trace({})), null);
  const use = contextUse(trace({ contextUsed: 9000, contextTotal: 8192 }));
  assert.equal(use?.used, 8192);
  assert.equal(percent(use?.percent), '100%');
  assert.equal(percent(7.25), '7.3%');
  assert.equal(percent(null), '—');
});
void test('request log tells the story of each request in order', () => {
  const done = trace({
    status: 'completed',
    source: 'ownlight',
    admittedAt: 101,
    queuedMs: 1000,
    promptTokens: 1200,
    promptProgress: { total: 1200, processed: 1200, cache: 200, time_ms: 500 },
    promptTps: 2000,
    ttftMs: 900,
    completedAt: 110,
    completionTokens: 145,
    decodeTps: 34.5,
    finishReason: 'stop',
  });
  const waiting = trace({
    id: 'c'.repeat(24),
    status: 'queued',
    startedAt: 105,
  });
  const failed = trace({
    id: 'd'.repeat(24),
    status: 'rejected',
    startedAt: 120,
    completedAt: 120,
    error: 'Request rejected (HTTP 409).',
  });
  const lines = requestLog(
    [failed, waiting, done],
    (m) => m.toUpperCase(),
    'Bench Rig',
  );
  assert.deepEqual(
    lines.map((l) => l.kind),
    [
      'request',
      'queue',
      'prompt',
      'first',
      'request',
      'queue',
      'done',
      'request',
      'failed',
    ],
  );
  assert.equal(
    lines[0].text,
    'POST /v1/chat/completions from Bench Rig chat for M',
  );
  assert.equal(lines[1].text, 'waited 1.0 s for a free sequence');
  assert.equal(
    lines[2].text,
    'prompt 1,200 tokens, 200 cached at 2000.0 tok/s',
  );
  assert.equal(
    lines[6].text,
    'finished 145 tokens at 34.5 tok/s in 9.0 s, stop reason stop',
  );
  assert.equal(lines[8].text, 'rejected: Request rejected (HTTP 409).');
  assert.equal(requestLog([done], (m) => m, 'Model Deck', 2).length, 2);
});
void test('request log counts every model call and names the last call rate', () => {
  const searched = trace({
    status: 'completed',
    round: 3,
    completedAt: 138.2,
    completionTokens: 45,
    totalCompletionTokens: 1200,
    decodeTps: 27,
    finishReason: 'stop',
  });
  assert.equal(
    requestLog([searched], (m) => m, 'Model Deck').at(-1)?.text,
    'finished 1,200 tokens in 38.2 s over 3 model calls, the last at 27.0 tok/s, stop reason stop',
  );
  const unmeasured = trace({
    status: 'completed',
    completedAt: 104,
    completionTokens: 12,
  });
  assert.equal(
    requestLog([unmeasured], (m) => m, 'Model Deck').at(-1)?.text,
    'finished 12 tokens in 4.0 s',
  );
});

void test('request sources carry the configured name and a neutral fallback', () => {
  assert.equal(sourceLabel('model-deck', 'Bench Rig'), 'Bench Rig chat');
  assert.equal(sourceLabel('gateway', 'Bench Rig'), 'Gateway');
  assert.equal(sourceLabel('personal', 'Bench Rig'), 'Personal API');
  assert.equal(sourceLabel('customer', 'Bench Rig'), 'Other client');
});
