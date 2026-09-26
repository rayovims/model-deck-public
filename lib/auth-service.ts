import {
  base64url,
  createRemoteJWKSet,
  jwtVerify,
  type JWTVerifyGetKey,
} from 'jose';
import { authReturnTo } from './auth-paths';
import { productName } from './product-name';
import { boundedBody, PolicyError } from './proxy-policy';

const SESSION_SECONDS = 30 * 24 * 60 * 60;
const LINK_SECONDS = 60 * 60;
const ATTEMPT_SECONDS = 10 * 60;
const CALLBACK = '/api/auth/google/callback';
const TOKEN = /^[a-f0-9]{64}$/;
const googleKeys = createRemoteJWKSet(
  new URL('https://www.googleapis.com/oauth2/v3/certs'),
);
const normalize = (value: string) => value.trim().toLowerCase();
const now = () => Math.floor(Date.now() / 1000);

export async function tokenHash(value: string) {
  const bytes = await crypto.subtle.digest(
    'SHA-256',
    new TextEncoder().encode(value),
  );
  return Array.from(new Uint8Array(bytes), (byte) =>
    byte.toString(16).padStart(2, '0'),
  ).join('');
}
function randomToken() {
  return Array.from(crypto.getRandomValues(new Uint8Array(32)), (byte) =>
    byte.toString(16).padStart(2, '0'),
  ).join('');
}
export function cookieName(request: Request, name: string) {
  return (
    (new URL(request.url).protocol === 'https:' ? '__Host-' : '') +
    'ownlight_' +
    name
  );
}
export function cookieValue(request: Request, name: string) {
  const key = cookieName(request, name) + '=';
  const entries = (request.headers.get('cookie') || '')
    .split(';')
    .map((value) => value.trim());
  const current = entries.find((value) => value.startsWith(key));
  if (current !== undefined) return current.slice(key.length);
  // Keep existing sessions and signed-out markers valid during the rename.
  const legacy = key.replace('ownlight_', 'talos_');
  return (
    entries.find((value) => value.startsWith(legacy))?.slice(legacy.length) ||
    ''
  );
}
function setCookie(
  response: Response,
  request: Request,
  name: string,
  value: string,
  seconds: number,
) {
  response.headers.append(
    'Set-Cookie',
    `${cookieName(request, name)}=${value}; Path=/; HttpOnly; SameSite=Lax; Max-Age=${seconds}` +
      (new URL(request.url).protocol === 'https:' ? '; Secure' : ''),
  );
  response.headers.append(
    'Set-Cookie',
    `${cookieName(request, name).replace('ownlight_', 'talos_')}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0` +
      (new URL(request.url).protocol === 'https:' ? '; Secure' : ''),
  );
}
const responseHeaders = {
  'Cache-Control': 'private, no-store',
  'Referrer-Policy': 'no-referrer',
  'X-Content-Type-Options': 'nosniff',
};
function json(value: unknown, status = 200) {
  return Response.json(value, { status, headers: responseHeaders });
}
function redirect(location: string) {
  return new Response(null, {
    status: 303,
    headers: { ...responseHeaders, Location: location },
  });
}

export type AuthSettings = {
  db?: D1Database;
  owner: string;
  origin: string;
  googleId?: string;
  googleSecret?: string;
  resendKey?: string;
  emailFrom?: string;
  name?: string;
  // Only OpenAI Sites serves the ChatGPT sign-in and sign-out endpoints.
  chatgpt?: boolean;
  fetch?: typeof fetch;
  googleKeys?: JWTVerifyGetKey;
};

// The only persistent identity is the configured owner. No signup, customer
// account, prompt, or machine data enters this database.
export function createAuth(settings: AuthSettings) {
  const owner = normalize(settings.owner);
  const send = settings.fetch || fetch;
  const name = productName(settings.name);
  function origin() {
    try {
      const url = new URL(settings.origin);
      if (
        url.protocol === 'https:' ||
        (url.protocol === 'http:' &&
          ['localhost', '127.0.0.1', '[::1]'].includes(url.hostname))
      )
        return url.origin;
    } catch {
      /* Report configuration failure without echoing values. */
    }
    throw new PolicyError('Sign-in is unavailable. Try again later.', 503);
  }
  function statement(sql: string, ...values: (string | number)[]) {
    if (!settings.db)
      throw new PolicyError('Sign-in is unavailable. Try again later.', 503);
    return settings.db.prepare(sql).bind(...values);
  }
  async function run(sql: string, ...values: (string | number)[]) {
    return statement(sql, ...values).run();
  }
  async function one<T>(sql: string, ...values: (string | number)[]) {
    return statement(sql, ...values).first<T>();
  }
  function isOwner(email: string) {
    return !!owner && normalize(email) === owner;
  }
  function checkOwner(email: string) {
    if (!isOwner(email))
      throw new PolicyError(
        'This workspace is available only to its owner.',
        403,
      );
  }
  function options() {
    return {
      google: !!(
        settings.db &&
        owner &&
        settings.googleId &&
        settings.googleSecret
      ),
      magicLink: !!(
        settings.db &&
        owner &&
        settings.resendKey &&
        settings.emailFrom
      ),
    };
  }
  function csrf(request: Request) {
    if (
      new URL(request.url).origin !== origin() ||
      request.headers.get('origin') !== origin()
    )
      throw new PolicyError('Refresh the sign-in page and try again.', 403);
    if (!request.headers.get('content-type')?.startsWith('application/json'))
      throw new PolicyError('Send a JSON request.', 415);
  }
  async function body(request: Request) {
    return JSON.parse(await boundedBody(request, 2048)) as Record<
      string,
      unknown
    >;
  }
  async function cleanExpired() {
    // Fixed table names; each prepared statement contains exactly one query.
    for (const table of [
      'auth_links',
      'auth_sessions',
      'auth_oauth',
      'auth_limits',
    ])
      await run(`DELETE FROM ${table} WHERE expiresAt<=?`, now());
  }
  async function rateLimit(key: string, max: number, seconds: number) {
    const stamp = now();
    const result = await run(
      `INSERT INTO auth_limits(key,count,expiresAt) VALUES(?,1,?)
       ON CONFLICT(key) DO UPDATE SET
         count=CASE WHEN expiresAt<=? THEN 1 ELSE count+1 END,
         expiresAt=CASE WHEN expiresAt<=? THEN excluded.expiresAt ELSE expiresAt END
       WHERE expiresAt<=? OR count<?`,
      key,
      stamp + seconds,
      stamp,
      stamp,
      stamp,
      max,
    );
    if (!result.meta.changes)
      throw new PolicyError('Too many sign-in attempts. Try again later.', 429);
  }
  async function limits(request: Request, kind: 'email' | 'google') {
    await cleanExpired();
    const google = kind === 'google';
    const seconds = google ? ATTEMPT_SECONDS : LINK_SECONDS;
    await rateLimit(kind + ':global', google ? 200 : 100, seconds);
    const ip = await tokenHash(
      request.headers.get('cf-connecting-ip') || 'unknown',
    );
    await rateLimit(kind + ':ip:' + ip, google ? 30 : 20, seconds);
  }
  async function identity(request: Request) {
    const token = cookieValue(request, 'session');
    if (!TOKEN.test(token)) return null;
    const row = await one<{ email: string }>(
      'SELECT email FROM auth_sessions WHERE hash=? AND expiresAt>?',
      await tokenHash(token),
      now(),
    );
    return row && isOwner(row.email) ? row : null;
  }
  async function revoke(request: Request) {
    const token = cookieValue(request, 'session');
    if (TOKEN.test(token))
      await run(
        'DELETE FROM auth_sessions WHERE hash=?',
        await tokenHash(token),
      );
  }
  async function clearAttempt(
    request: Request,
    response: Response,
    clearCookie = true,
  ) {
    const state = cookieValue(request, 'google_state');
    if (TOKEN.test(state))
      await run('DELETE FROM auth_oauth WHERE hash=?', await tokenHash(state));
    if (clearCookie) setCookie(response, request, 'google_state', '', 0);
    return response;
  }
  async function startSession(
    request: Request,
    email: string,
    response: Response,
  ) {
    checkOwner(email);
    const token = randomToken();
    await run(
      'INSERT INTO auth_sessions(hash,email,expiresAt) VALUES(?,?,?)',
      await tokenHash(token),
      owner,
      now() + SESSION_SECONDS,
    );
    await revoke(request);
    setCookie(response, request, 'session', token, SESSION_SECONDS);
    setCookie(response, request, 'signed_out', '', 0);
    return clearAttempt(request, response);
  }
  async function googleFailure(
    request: Request,
    error: string,
    returnTo?: string,
  ) {
    const query = new URLSearchParams({
      error,
      return_to: authReturnTo(returnTo),
    });
    return clearAttempt(request, redirect(origin() + '/sign-in?' + query));
  }
  async function google(request: Request, path: string) {
    if (!options().google)
      throw new PolicyError(
        'Google sign-in is unavailable. Use another option.',
        503,
      );
    const url = new URL(request.url);
    if (request.method !== 'GET')
      return json(
        { error: 'Use a full page navigation for Google sign-in.' },
        405,
      );
    if (path === 'google/start') {
      const returnTo = authReturnTo(url.searchParams.get('return_to'));
      if (url.origin !== origin())
        return redirect(
          origin() +
            '/api/auth/google/start?' +
            new URLSearchParams({ return_to: returnTo }),
        );
      await limits(request, 'google');
      const state = randomToken(),
        verifier = randomToken(),
        nonce = randomToken();
      const challenge = base64url.encode(
        new Uint8Array(
          await crypto.subtle.digest(
            'SHA-256',
            new TextEncoder().encode(verifier),
          ),
        ),
      );
      const query = new URLSearchParams({
        client_id: settings.googleId!,
        redirect_uri: origin() + CALLBACK,
        response_type: 'code',
        scope: 'openid email',
        state,
        nonce,
        code_challenge: challenge,
        code_challenge_method: 'S256',
        prompt: 'select_account',
      });
      const response = await clearAttempt(
        request,
        redirect('https://accounts.google.com/o/oauth2/v2/auth?' + query),
        false,
      );
      await run(
        'INSERT INTO auth_oauth(hash,verifier,nonce,returnTo,expiresAt) VALUES(?,?,?,?,?)',
        await tokenHash(state),
        verifier,
        nonce,
        returnTo,
        now() + ATTEMPT_SECONDS,
      );
      setCookie(response, request, 'google_state', state, ATTEMPT_SECONDS);
      return response;
    }
    if (path !== 'google/callback') return json({ error: 'Not found.' }, 404);
    if (url.origin !== origin())
      return googleFailure(request, 'google_expired');
    const state = url.searchParams.get('state') || '';
    if (!TOKEN.test(state) || state !== cookieValue(request, 'google_state'))
      return googleFailure(request, 'google_expired');
    const attempt = await one<{
      verifier: string;
      nonce: string;
      returnTo: string;
    }>(
      'DELETE FROM auth_oauth WHERE hash=? AND expiresAt>? RETURNING verifier,nonce,returnTo',
      await tokenHash(state),
      now(),
    );
    if (!attempt) return googleFailure(request, 'google_expired');
    if (url.searchParams.has('error'))
      return googleFailure(request, 'google_cancelled', attempt.returnTo);
    const code = url.searchParams.get('code');
    if (!code || code.length > 4096)
      return googleFailure(request, 'google_failed', attempt.returnTo);
    try {
      const result = await send('https://oauth2.googleapis.com/token', {
        method: 'POST',
        redirect: 'manual',
        headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
        body: new URLSearchParams({
          client_id: settings.googleId!,
          client_secret: settings.googleSecret!,
          code,
          code_verifier: attempt.verifier,
          grant_type: 'authorization_code',
          redirect_uri: origin() + CALLBACK,
        }),
        signal: AbortSignal.timeout(10000),
      });
      if (!result.ok) throw new Error();
      const tokens = (await result.json()) as { id_token?: unknown };
      if (typeof tokens.id_token !== 'string') throw new Error();
      const { payload } = await jwtVerify(
        tokens.id_token,
        settings.googleKeys || googleKeys,
        {
          issuer: ['https://accounts.google.com', 'accounts.google.com'],
          audience: settings.googleId,
          algorithms: ['RS256'],
          requiredClaims: [
            'sub',
            'email',
            'email_verified',
            'nonce',
            'iat',
            'exp',
          ],
          maxTokenAge: '10m',
          clockTolerance: 5,
        },
      );
      if (
        typeof payload.email !== 'string' ||
        payload.email_verified !== true ||
        payload.nonce !== attempt.nonce ||
        typeof payload.sub !== 'string' ||
        !payload.sub ||
        payload.sub.length > 255 ||
        (payload.azp !== undefined && payload.azp !== settings.googleId)
      )
        throw new Error();
      // Google may no longer control a verified third-party mailbox. Such
      // accounts must use the email link to prove current mailbox ownership.
      if (
        !normalize(payload.email).endsWith('@gmail.com') &&
        !(typeof payload.hd === 'string' && payload.hd)
      )
        return googleFailure(request, 'google_email', attempt.returnTo);
      if (!isOwner(payload.email))
        return googleFailure(request, 'owner_only', attempt.returnTo);
      return startSession(
        request,
        payload.email,
        redirect(origin() + authReturnTo(attempt.returnTo)),
      );
    } catch {
      // Never expose authorization codes, tokens, or provider response bodies.
      return googleFailure(request, 'google_failed', attempt.returnTo);
    }
  }
  async function handle(request: Request, path: string) {
    try {
      if (path === 'options' && request.method === 'GET')
        return json({ ...options(), origin: origin() });
      if (path.startsWith('google/')) return await google(request, path);
      if (!['magic-link', 'verify', 'logout', 'chatgpt'].includes(path))
        return json({ error: 'Not found.' }, 404);
      if (request.method !== 'POST')
        return json({ error: 'Use POST for this action.' }, 405);
      csrf(request);
      const input = await body(request);
      if (path === 'logout' || path === 'chatgpt') {
        const logout = path === 'logout';
        if (!logout && !settings.chatgpt)
          throw new PolicyError(
            'ChatGPT sign-in is not offered here. Use another option.',
            404,
          );
        await revoke(request);
        const destination = !logout
          ? '/signin-with-chatgpt?return_to=' +
            encodeURIComponent(authReturnTo(input.returnTo))
          : settings.chatgpt
            ? '/signout-with-chatgpt?return_to=%2Fsign-in'
            : '/sign-in';
        const response = json({ redirect: destination });
        setCookie(response, request, 'session', '', 0);
        setCookie(
          response,
          request,
          'signed_out',
          logout ? '1' : '',
          logout ? SESSION_SECONDS : 0,
        );
        return await clearAttempt(request, response);
      }
      if (path === 'magic-link') {
        const email =
          typeof input.email === 'string' ? normalize(input.email) : '';
        if (email.length > 254 || !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email))
          throw new PolicyError('Enter a valid email address.', 400);
        if (!options().magicLink)
          throw new PolicyError(
            'Email sign-in is unavailable. Use another option.',
            503,
          );
        await limits(request, 'email');
        await rateLimit(
          'email:address:' + (await tokenHash(email)),
          5,
          LINK_SECONDS,
        );
        const success = () =>
          json({
            message:
              'If this is the owner’s email, a sign-in link is on its way. It expires in 1 hour.',
          });
        if (!isOwner(email)) return success();
        const token = randomToken(),
          hash = await tokenHash(token);
        await run(
          'INSERT INTO auth_links(hash,email,returnTo,expiresAt) VALUES(?,?,?,?)',
          hash,
          owner,
          authReturnTo(input.returnTo),
          now() + LINK_SECONDS,
        );
        const link = origin() + '/sign-in/confirm#token=' + token;
        try {
          const sent = await send('https://api.resend.com/emails', {
            method: 'POST',
            redirect: 'manual',
            headers: {
              Authorization: 'Bearer ' + settings.resendKey,
              'Content-Type': 'application/json',
            },
            body: JSON.stringify({
              from: settings.emailFrom,
              to: [owner],
              subject: `Your ${name} sign-in link`,
              text: `Sign in to ${name}:\n${link}\n\nOpen the link, then choose Sign me in. This link expires in 1 hour and can be used once. If you did not request it, ignore this email.`,
            }),
            signal: AbortSignal.timeout(10000),
          });
          if (!sent.ok) throw new Error();
        } catch {
          await run('DELETE FROM auth_links WHERE hash=?', hash);
          throw new PolicyError(
            'Your sign-in email could not be sent. Try again or use another option.',
            503,
          );
        }
        return success();
      }
      if (typeof input.token !== 'string' || !TOKEN.test(input.token))
        throw new PolicyError(
          'This sign-in link is incomplete. Request a new one.',
          400,
        );
      // Atomic consumption protects against replay and simultaneous clicks.
      const link = await one<{ email: string; returnTo: string }>(
        'DELETE FROM auth_links WHERE hash=? AND expiresAt>? RETURNING email,returnTo',
        await tokenHash(input.token),
        now(),
      );
      if (!link)
        throw new PolicyError(
          'This sign-in link expired or was already used. Request a new one.',
          400,
        );
      return await startSession(
        request,
        link.email,
        json({ redirect: authReturnTo(link.returnTo) }),
      );
    } catch (error) {
      return json(
        {
          error:
            error instanceof PolicyError
              ? error.message
              : 'Sign-in could not be completed. Try again later.',
        },
        error instanceof PolicyError ? error.status : 503,
      );
    }
  }
  return { handle, identity, isOwner };
}
