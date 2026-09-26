import { test } from 'node:test';
import assert from 'node:assert/strict';
import { DatabaseSync } from 'node:sqlite';
import { readFileSync } from 'node:fs';
import { createLocalJWKSet, exportJWK, generateKeyPair, SignJWT } from 'jose';
import { authReturnTo } from '../lib/auth-paths';
import {
  createAuth,
  cookieValue,
  tokenHash,
  type AuthSettings,
} from '../lib/auth-service';
import { platformUser } from '../lib/platform-identity';

const origin = 'https://models.example';
const owner = 'owner@gmail.com';
const stamp = () => Math.floor(Date.now() / 1000);
function request(path: string, body?: unknown, cookie = '', headers = {}) {
  return new Request(origin + '/api/auth/' + path, {
    method: body === undefined ? 'GET' : 'POST',
    headers: { origin, 'content-type': 'application/json', cookie, ...headers },
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
  });
}
function cookie(response: Response, name = 'session') {
  return (
    response.headers
      .getSetCookie()
      .find((value) => value.startsWith('__Host-ownlight_' + name + '='))
      ?.split(';')[0] || ''
  );
}
function fixture(overrides: Partial<AuthSettings> = {}) {
  const sqlite = new DatabaseSync(':memory:');
  sqlite.exec(
    readFileSync(
      new URL('../drizzle/0000_classy_fixer.sql', import.meta.url),
      'utf8',
    ),
  );
  const db = {
    prepare(sql: string) {
      return {
        bind(...values: (string | number)[]) {
          return {
            async run() {
              return {
                meta: {
                  changes: Number(sqlite.prepare(sql).run(...values).changes),
                },
              };
            },
            async first() {
              const row = sqlite.prepare(sql).get(...values);
              return row ? { ...row } : null;
            },
          };
        },
      };
    },
  } as unknown as D1Database;
  const mail: { to: string[]; subject: string; text: string }[] = [];
  const auth = createAuth({
    db,
    owner,
    origin,
    resendKey: 'test-key',
    emailFrom: 'Bench Rig <auth@example.com>',
    name: 'Bench Rig',
    googleId: 'test-google-client',
    googleSecret: 'test-google-secret',
    fetch: (async (_url, init) => {
      mail.push(JSON.parse(init?.body as string));
      return Response.json({ id: 'test-delivery' });
    }) as typeof fetch,
    ...overrides,
  });
  const call = (path: string, body?: unknown, cookies = '', headers = {}) =>
    auth.handle(request(path, body, cookies, headers), path.split('?')[0]);
  return { sqlite, auth, mail, call };
}
function mailToken(mail: { text: string }[]) {
  return mail.at(-1)!.text.match(/#token=([a-f0-9]{64})/)![1];
}

void test('return paths stay on the app and cannot loop through auth', () => {
  assert.equal(authReturnTo('/?view=library'), '/?view=library');
  for (const path of [
    'https://evil.example',
    '//evil.example',
    '/\\evil.example',
    '/%2f%2fevil.example',
    '/api/deck/state',
    '/sign-in/confirm',
    '/callback',
    '/signin-with-chatgpt',
    '/%0d%0aLocation:evil',
    '/%',
  ])
    assert.equal(authReturnTo(path), '/', path);
});
void test('email is owner-only, normalized, and tokens are stored only as hashes', async () => {
  const f = fixture();
  const outsider = await f.call('magic-link', { email: 'other@example.com' });
  assert.equal(outsider.status, 200);
  assert.equal(f.mail.length, 0);
  const sent = await f.call('magic-link', {
    email: ' OWNER@GMAIL.COM ',
    returnTo: '/?view=library',
  });
  assert.deepEqual(await sent.json(), await outsider.json());
  assert.deepEqual(f.mail[0].to, [owner]);
  const token = mailToken(f.mail);
  assert.match(
    f.mail[0].text,
    /^Sign in to Bench Rig:\nhttps:\/\/models.example\/sign-in\/confirm#token=/,
  );
  assert.equal(f.mail[0].subject, 'Your Bench Rig sign-in link');
  const row = f.sqlite.prepare('SELECT * FROM auth_links').get()!;
  assert.equal(row.hash, await tokenHash(token));
  assert.notEqual(row.hash, token);
  assert.equal(row.returnTo, '/?view=library');
  const before = await f.call('verify?token=' + token);
  assert.equal(before.status, 405);
  assert.equal(
    f.sqlite.prepare('SELECT count(*) n FROM auth_links').get()!.n,
    1,
  );
});
void test('redemption is single-use, owner-only, secure, and revocable', async () => {
  const f = fixture();
  await f.call('magic-link', { email: owner });
  const token = mailToken(f.mail);
  const responses = await Promise.all([
    f.call('verify', { token }),
    f.call('verify', { token }),
  ]);
  assert.deepEqual(
    responses.map((r) => r.status).sort((a, b) => a - b),
    [200, 400],
  );
  const success = responses.find((r) => r.status === 200)!;
  const session = cookie(success);
  assert.match(
    success.headers.getSetCookie().find((v) => v.startsWith(session))!,
    /Path=\/; HttpOnly; SameSite=Lax; Max-Age=2592000; Secure/,
  );
  assert.deepEqual(
    await f.auth.identity(request('options', undefined, session)),
    { email: owner },
  );
  const logout = await f.call('logout', {}, session);
  assert.equal(logout.status, 200);
  assert.match(cookie(logout, 'signed_out'), /=1$/);
  assert.deepEqual(await logout.json(), { redirect: '/sign-in' });
  assert.equal(
    await f.auth.identity(request('options', undefined, session)),
    null,
  );
});
void test('expired links, expired sessions and changed owners fail closed', async () => {
  const f = fixture();
  await f.call('magic-link', { email: owner });
  f.sqlite.exec('UPDATE auth_links SET expiresAt=1');
  assert.equal(
    (await f.call('verify', { token: mailToken(f.mail) })).status,
    400,
  );
  const raw = 'f'.repeat(64);
  f.sqlite
    .prepare('INSERT INTO auth_sessions VALUES(?,?,?)')
    .run(await tokenHash(raw), owner, stamp() - 1);
  assert.equal(
    await f.auth.identity(
      request('options', undefined, '__Host-ownlight_session=' + raw),
    ),
    null,
  );
  f.sqlite
    .prepare('UPDATE auth_sessions SET email=?, expiresAt=?')
    .run('old-owner@gmail.com', stamp() + 100);
  assert.equal(
    await f.auth.identity(
      request('options', undefined, '__Host-ownlight_session=' + raw),
    ),
    null,
  );
  f.sqlite
    .prepare('UPDATE auth_links SET email=?, expiresAt=?')
    .run('old-owner@gmail.com', stamp() + 100);
  assert.equal(
    (await f.call('verify', { token: mailToken(f.mail) })).status,
    403,
  );
});
void test('CSRF, body limits, and atomic email rate limits are enforced', async () => {
  const f = fixture();
  for (const path of ['magic-link', 'verify', 'logout', 'chatgpt']) {
    assert.equal(
      (await f.call(path, {}, '', { origin: 'https://evil.example' })).status,
      403,
    );
    assert.equal(
      (await f.call(path, {}, '', { 'content-type': 'text/plain' })).status,
      415,
    );
  }
  assert.equal(
    (await f.call('magic-link', { email: 'x'.repeat(3000) })).status,
    413,
  );
  const requests = await Promise.all(
    Array.from({ length: 8 }, () => f.call('magic-link', { email: owner })),
  );
  assert.equal(requests.filter((r) => r.status === 200).length, 5);
  assert.equal(requests.filter((r) => r.status === 429).length, 3);
  assert.equal(f.mail.length, 5);
});
void test('delivery failures invalidate the link and do not expose upstream errors', async () => {
  for (const send of [
    async () => new Response('secret-provider-error', { status: 500 }),
    async () => {
      throw new Error('secret-network-error');
    },
  ]) {
    const f = fixture({ fetch: send as typeof fetch });
    const result = await f.call('magic-link', { email: owner });
    assert.equal(result.status, 503);
    assert.doesNotMatch(await result.text(), /secret/);
    assert.equal(
      f.sqlite.prepare('SELECT count(*) n FROM auth_links').get()!.n,
      0,
    );
  }
});
void test('unconfigured providers are unavailable and cookies cannot forge an identity', async () => {
  const f = fixture({ db: undefined });
  assert.deepEqual(await (await f.call('options')).json(), {
    google: false,
    magicLink: false,
    origin,
  });
  assert.equal((await f.call('magic-link', { email: owner })).status, 503);
  assert.equal((await f.call('google/start')).status, 503);
  assert.equal(
    (await f.call('chatgpt', { returnTo: '//evil.example' })).status,
    404,
  );
  assert.equal(
    await f.auth.identity(
      request('options', undefined, '__Host-ownlight_session=owner@gmail.com'),
    ),
    null,
  );
  assert.equal(
    cookieValue(
      request('options', undefined, 'ownlight_session=' + 'a'.repeat(64)),
      'session',
    ),
    '',
  );
});

void test('Google uses canonical origin, browser state, PKCE, cancellation and one-time attempts', async () => {
  const f = fixture();
  const alias = await f.auth.handle(
    new Request(
      'https://alias.example/api/auth/google/start?return_to=/?view=library',
    ),
    'google/start',
  );
  assert.match(
    alias.headers.get('location')!,
    /^https:\/\/models.example\/api\/auth\/google\/start/,
  );
  assert.equal(
    f.sqlite.prepare('SELECT count(*) n FROM auth_oauth').get()!.n,
    0,
  );
  const start = await f.call('google/start?return_to=/?view=library');
  const url = new URL(start.headers.get('location')!);
  const state = url.searchParams.get('state')!;
  assert.equal(url.origin, 'https://accounts.google.com');
  assert.equal(
    url.searchParams.get('redirect_uri'),
    origin + '/api/auth/google/callback',
  );
  assert.equal(url.searchParams.get('code_challenge_method'), 'S256');
  assert.ok(url.searchParams.get('nonce'));
  const cookieState = cookie(start, 'google_state');
  assert.ok(cookieState.endsWith(state));
  const cancel = await f.call(
    'google/callback?state=' + state + '&error=access_denied',
    undefined,
    cookieState,
  );
  assert.match(cancel.headers.get('location')!, /google_cancelled/);
  const replay = await f.call(
    'google/callback?state=' + state + '&code=unused',
    undefined,
    cookieState,
  );
  assert.match(replay.headers.get('location')!, /google_expired/);
  const mismatch = await f.call(
    'google/callback?state=' + '0'.repeat(64) + '&code=unused',
  );
  assert.match(mismatch.headers.get('location')!, /google_expired/);
  assert.equal(
    f.sqlite.prepare('SELECT count(*) n FROM auth_sessions').get()!.n,
    0,
  );
});
void test('Google validates real signed JWTs and admits only the verified owner', async () => {
  const { privateKey, publicKey } = await generateKeyPair('RS256');
  const jwk = await exportJWK(publicKey);
  const keys = createLocalJWKSet({
    keys: [{ ...jwk, kid: 'test', alg: 'RS256' }],
  });
  for (const [claims, expected] of [
    [{}, 'success'],
    [{ email: 'other@gmail.com' }, 'owner_only'],
    [{ email_verified: false }, 'google_failed'],
    [{ nonce: 'wrong' }, 'google_failed'],
    [{ aud: 'wrong' }, 'google_failed'],
    [{ iss: 'https://evil.example' }, 'google_failed'],
    [{ azp: 'wrong' }, 'google_failed'],
    [{ exp: 1 }, 'google_failed'],
    [{ email: 'owner@external.example' }, 'google_email'],
  ] as const) {
    let nonce = '';
    let verifier = '';
    const f = fixture({
      googleKeys: keys,
      fetch: (async (_url, init) => {
        const sent = init?.body as URLSearchParams;
        assert.equal(sent.get('code_verifier'), verifier);
        const jwt = await new SignJWT({
          email: owner,
          email_verified: true,
          nonce,
          sub: 'google-owner',
          iss: 'https://accounts.google.com',
          aud: 'test-google-client',
          iat: stamp(),
          exp: stamp() + 120,
          ...claims,
        })
          .setProtectedHeader({ alg: 'RS256', kid: 'test' })
          .sign(privateKey);
        return Response.json({ id_token: jwt });
      }) as typeof fetch,
    });
    const start = await f.call('google/start?return_to=/?view=library');
    const url = new URL(start.headers.get('location')!);
    nonce = url.searchParams.get('nonce')!;
    verifier = String(
      f.sqlite.prepare('SELECT verifier FROM auth_oauth').get()!.verifier,
    );
    const callback = await f.call(
      'google/callback?' +
        new URLSearchParams({
          state: url.searchParams.get('state')!,
          code: 'test-code',
        }),
      undefined,
      cookie(start, 'google_state'),
    );
    if (expected === 'success') {
      assert.equal(callback.headers.get('location'), origin + '/?view=library');
      assert.deepEqual(
        await f.auth.identity(request('options', undefined, cookie(callback))),
        { email: owner },
      );
    } else {
      assert.ok(callback.headers.get('location')!.includes(expected), expected);
      assert.equal(
        f.sqlite.prepare('SELECT count(*) n FROM auth_sessions').get()!.n,
        0,
      );
    }
  }
});
void test('platform identity headers count only when Sites is trusted', () => {
  const forged = new Headers({
    'oai-authenticated-user-id': 'user-1',
    'oai-authenticated-user-email': owner,
    'oai-authenticated-user-full-name': 'Ray%20O',
    'oai-authenticated-user-full-name-encoding': 'percent-encoded-utf-8',
  });
  assert.equal(platformUser(forged, false), null);
  assert.deepEqual(platformUser(forged, true), {
    userId: 'user-1',
    displayName: 'Ray O',
    email: owner,
    fullName: 'Ray O',
  });
  assert.equal(
    platformUser(new Headers({ 'oai-authenticated-user-email': owner }), true),
    null,
  );
});
void test('a loopback IPv6 preview origin is accepted', async () => {
  const f = fixture({ origin: 'http://[::1]:4310' });
  const options = await f.auth.handle(
    new Request('http://[::1]:4310/api/auth/options'),
    'options',
  );
  assert.equal(options.status, 200);
  assert.deepEqual(await options.json(), {
    google: true,
    magicLink: true,
    origin: 'http://[::1]:4310',
  });
});

void test('ChatGPT sign-in and sign-out go through Sites only when it is trusted', async () => {
  const sites = fixture({ chatgpt: true });
  const chatgpt = await sites.call('chatgpt', { returnTo: '//evil.example' });
  assert.equal(chatgpt.status, 200);
  assert.deepEqual(await chatgpt.json(), {
    redirect: '/signin-with-chatgpt?return_to=%2F',
  });
  assert.deepEqual(await (await sites.call('logout', {})).json(), {
    redirect: '/signout-with-chatgpt?return_to=%2Fsign-in',
  });
});

void test('renaming cookies preserves old sessions without overriding Ownlight cookies', () => {
  assert.equal(
    cookieValue(
      request('options', undefined, '__Host-talos_session=previous'),
      'session',
    ),
    'previous',
  );
  assert.equal(
    cookieValue(
      request(
        'options',
        undefined,
        '__Host-talos_session=previous; __Host-ownlight_session=current',
      ),
      'session',
    ),
    'current',
  );
  assert.equal(
    cookieValue(
      request(
        'options',
        undefined,
        '__Host-talos_session=previous; __Host-ownlight_session=',
      ),
      'session',
    ),
    '',
  );
  assert.equal(
    cookieValue(
      request('options', undefined, '__Host-talos_signed_out=1'),
      'signed_out',
    ),
    '1',
  );
});
