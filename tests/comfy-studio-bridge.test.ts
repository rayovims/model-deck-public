import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createRequire } from 'node:module';
const require = createRequire(import.meta.url);
const {
  createBridge,
} = require('../server/integrations/comfy-studio-deck.cjs');

void test('Studio routes only configured submissions and controls through Deck', async () => {
  const bridge = createBridge({
    url: 'http://deck.invalid/bridge/model-deck',
    key: 'fixture-only',
    backends: new Map([
      [
        'gpu',
        {
          id: 'gpu',
          modelDeckInstance: 'fixture-gpu',
          comfyUrl: 'http://gpu.invalid:8188',
        },
      ],
    ]),
  });
  const graph = { '1': { class_type: 'Fixture', inputs: {} } };
  const routed = bridge.route('http://gpu.invalid:8188/prompt', {
    method: 'POST',
    body: JSON.stringify({ prompt: graph, client_id: 'studio-fixture' }),
  });
  assert.equal(
    routed.url,
    'http://deck.invalid/bridge/model-deck/images/instances/fixture-gpu/submit',
  );
  assert.equal(routed.options.headers.Authorization, 'Bearer fixture-only');
  assert.equal(routed.options.redirect, 'manual');
  const body = JSON.parse(routed.options.body);
  assert.deepEqual(body.prompt, graph);
  assert.equal(body.client_id, 'studio-fixture');
  assert.match(body.prompt_id, /^[a-f0-9-]{36}$/);
  assert.equal(bridge.route('http://gpu.invalid:8188/history', {}), null);
  assert.equal(
    bridge.route('http://other.invalid/prompt', { method: 'POST' }),
    null,
  );
  assert.ok(
    bridge
      .route('http://gpu.invalid:8188/free', { method: 'POST' })
      .url.endsWith('/free'),
  );
});

void test('Configured Studio integration fails closed without credentials', () => {
  const bridge = createBridge({
    backends: new Map([
      [
        'gpu',
        {
          id: 'gpu',
          modelDeckInstance: 'fixture-gpu',
          comfyUrl: 'http://gpu.invalid',
        },
      ],
    ]),
  });
  assert.throws(
    () => bridge.route('http://gpu.invalid/free', { method: 'POST' }),
    /not configured/,
  );
});

void test('Studio reports admission refusal without retrying', async () => {
  let calls = 0;
  const bridge = createBridge(
    {
      url: 'http://deck.invalid',
      key: 'fixture-only',
      backends: new Map([['gpu', { modelDeckInstance: 'fixture-gpu' }]]),
    },
    async () => {
      calls++;
      return new Response(
        JSON.stringify({ error: { message: 'Machine is busy' } }),
        { status: 409 },
      );
    },
  );
  await assert.rejects(bridge.control('gpu', 'start'), /Machine is busy/);
  assert.equal(calls, 1);
});
