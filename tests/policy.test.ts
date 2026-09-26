import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  authorize,
  boundedBody,
  permittedPath,
  PolicyError,
  studioMediaPath,
  upstreamError,
} from '../lib/proxy-policy';
const origin = 'https://ownlight.example';
const name = 'Bench Rig';
function request(
  method = 'GET',
  headers: Record<string, string> = {},
  body?: string,
) {
  return new Request(origin + '/api/deck/state', {
    method,
    headers,
    ...(body ? { body } : {}),
  });
}
void test('only the authenticated owner is admitted', () => {
  assert.throws(
    () => authorize(null, 'owner@example.com', request(), origin, name),
    {
      status: 401,
      message: 'Sign in to your private Bench Rig workspace.',
    },
  );
  assert.throws(
    () =>
      authorize(
        { email: 'other@example.com' },
        'owner@example.com',
        request(),
        origin,
        name,
      ),
    { status: 403 },
  );
  assert.throws(
    () =>
      authorize({ email: 'owner@example.com' }, '', request(), origin, name),
    { status: 403 },
  );
  authorize(
    { email: 'OWNER@example.com' },
    'owner@example.com',
    request(),
    origin,
    name,
  );
});
void test('all mutations require the expected Origin and JSON', () => {
  for (const method of ['POST', 'PUT', 'DELETE']) {
    assert.throws(
      () => authorize({ email: 'o' }, 'o', request(method), origin, name),
      { status: 403 },
    );
    assert.throws(
      () =>
        authorize(
          { email: 'o' },
          'o',
          request(method, { origin: 'https://evil.example' }),
          origin,
          name,
        ),
      { status: 403 },
    );
    authorize(
      { email: 'o' },
      'o',
      request(method, { origin, 'content-type': 'application/json' }),
      origin,
      name,
    );
  }
  assert.throws(
    () =>
      authorize(
        { email: 'o' },
        'o',
        request('POST', { origin, 'content-type': 'text/plain' }),
        origin,
        name,
      ),
    { status: 415 },
  );
});
void test('proxy cannot call customer, lease, shell, or arbitrary bridge routes', () => {
  for (const path of [
    '../status',
    '/state',
    'bridge/operator',
    'models/../../reservations',
    'reservations',
    'lockdown',
    'operator',
    'chats/' + 'a'.repeat(24) + '/../stop',
    'requests/' + 'a'.repeat(24) + '/sealed',
    'requests/../../status',
    'requests/not-a-trace',
  ])
    for (const method of ['GET', 'POST', 'PUT', 'DELETE'])
      assert.equal(permittedPath(method, path), false, path);
  for (const [method, path] of [
    ['GET', 'state'],
    ['GET', 'hub/search'],
    ['GET', 'requests/' + 'a'.repeat(24)],
    ['POST', 'models/configure'],
    ['POST', 'models/tune'],
    ['PUT', 'chats/' + 'a'.repeat(24) + '/settings'],
    ['DELETE', 'artifacts/' + 'a'.repeat(24)],
  ])
    assert.equal(permittedPath(method, path), true);
});
void test('bodies are valid bounded JSON objects', async () => {
  assert.equal(await boundedBody(request('POST', {}, '{"a":1}')), '{"a":1}');
  for (const body of ['[]', 'null', '"text"', '{bad'])
    await assert.rejects(boundedBody(request('POST', {}, body)), PolicyError);
  await assert.rejects(
    boundedBody(request('POST', {}, '{"large":"12345"}'), 8),
    { status: 413 },
  );
});
void test('a rejected bridge credential names the key, not the owner sign-in', () => {
  for (const status of [401, 403]) {
    const failure = upstreamError(status, 'Authentication required.', name);
    assert.equal(failure.status, 502);
    assert.match(failure.message, /Bench Rig’s bridge credential/);
    assert.match(failure.message, /OWNLIGHT_BRIDGE_KEY/);
  }
  assert.deepEqual(upstreamError(409, 'Unload a model first.', name), {
    status: 409,
    message: 'Unload a model first.',
  });
  assert.deepEqual(upstreamError(500, undefined, name), {
    status: 500,
    message: 'The machine rejected this operation.',
  });
});

void test('resuming after a failed cleanup is permitted only as POST', () => {
  assert.equal(permittedPath('POST', 'recovery/resume'), true);
  for (const method of ['GET', 'PUT', 'DELETE'])
    assert.equal(permittedPath(method, 'recovery/resume'), false);
  assert.equal(permittedPath('POST', 'recovery'), false);
  assert.equal(permittedPath('POST', 'recovery/pause'), false);
});

void test('machine power actions are permitted only as POST on a registry id', () => {
  assert.equal(permittedPath('POST', 'machines/dual-5090/wake'), true);
  assert.equal(permittedPath('POST', 'machines/m3-ultra/sleep'), true);
  assert.equal(permittedPath('GET', 'machines/dual-5090/wake'), false);
  assert.equal(permittedPath('POST', 'machines/Dual 5090/wake'), false);
  assert.equal(permittedPath('POST', 'machines/dual-5090/restart'), false);
});
void test('studio paths are narrow and media stays inside a project', () => {
  for (const path of [
    'studio/projects',
    'studio/projects/jensen-lisa',
    'studio/job',
    'studio/machines',
  ])
    assert.ok(permittedPath('GET', path), path);
  for (const path of [
    'studio/projects/jensen-lisa/run',
    'studio/job/stop',
    'studio/deepseek/start',
    'studio/deepseek/stop',
  ])
    assert.ok(permittedPath('POST', path), path);
  for (const path of [
    'studio/file/duo/shots/shot01.mp4',
    'studio/thumb/duo/keyframes/shot01.png',
    'studio/poster/duo',
  ]) {
    assert.ok(studioMediaPath('GET', path), path);
    assert.ok(permittedPath('GET', path), path);
  }
  for (const path of [
    'studio/file/duo/../secret.png',
    'studio/file/duo/./shot.png',
    'studio/file/duo/shots/..',
    'studio/file/duo//shot.png',
    'studio/file/.hidden/shot.png',
    'studio/file/duo',
    'studio/poster/duo/extra',
    'studio/projects/bad name',
    'studio/projects/duo/delete',
    'studio/elsewhere',
  ])
    assert.ok(!permittedPath('GET', path), path);
  assert.ok(!permittedPath('POST', 'studio/projects/duo'));
  assert.ok(!permittedPath('POST', 'studio/file/duo/shot.png'));
  assert.ok(!permittedPath('DELETE', 'studio/job/stop'));
  assert.ok(!studioMediaPath('POST', 'studio/poster/duo'));
});
