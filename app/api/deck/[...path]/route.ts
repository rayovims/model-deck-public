import { imageMediaPath } from '@/lib/image-generation';
import { memoryChoice } from '@/lib/memory-choice';
import { voiceMediaPath } from '@/lib/voice';
import { signedInEmail } from '@/app/owner';
import { appName, appOrigin } from '@/lib/auth-runtime';
import {
  authorize,
  boundedBody,
  permittedPath,
  PolicyError,
  studioMediaPath,
  upstreamError,
} from '@/lib/proxy-policy';
import { setting } from '@/lib/settings';

function json(value: unknown, status = 200) {
  return Response.json(value, {
    status,
    headers: {
      'Cache-Control': 'no-store',
      'X-Content-Type-Options': 'nosniff',
      'Referrer-Policy': 'no-referrer',
    },
  });
}
const MEDIA_HEADERS = [
  'content-type',
  'content-length',
  'content-range',
  'accept-ranges',
  'etag',
  'last-modified',
  'cache-control',
];
// The body streams for as long as the player reads it; only the wait for the
// response headers is bounded.
async function media(
  url: URL,
  headers: Record<string, string>,
  closed: AbortSignal,
  source: 'studio' | 'image' | 'voice',
) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 35000);
  let response;
  try {
    response = await fetch(url, {
      headers,
      signal: AbortSignal.any([controller.signal, closed]),
      redirect: 'manual',
    });
  } finally {
    clearTimeout(timer);
  }
  const type = response.headers.get('content-type') || '';
  if (
    ![200, 206, 416].includes(response.status) ||
    (response.status !== 416 && !/^(image\/(?!svg)|video\/|audio\/)/.test(type))
  ) {
    if (source === 'voice') {
      // Voice explains its own refusals, such as a line without a take.
      const message = await response
        .json()
        .then((v) => (v as { error?: { message?: unknown } })?.error?.message)
        .catch(() => undefined);
      throw new PolicyError(
        typeof message === 'string' && message
          ? message
          : 'Voice could not send that audio. Refresh Voice and try again.',
        [404, 409].includes(response.status) ? response.status : 503,
      );
    }
    await response.body?.cancel();
    throw new PolicyError(
      source === 'image'
        ? 'ComfyUI could not send that media. Check the instance and its output files, then refresh Create.'
        : response.status === 404
          ? 'That studio file is not there any more. Reload the project.'
          : 'Duet Studio could not send that file. Retry shortly.',
      response.status === 404 ? 404 : 503,
    );
  }
  const passed = new Headers({
    'X-Content-Type-Options': 'nosniff',
    'Referrer-Policy': 'no-referrer',
  });
  for (const name of MEDIA_HEADERS) {
    const value = response.headers.get(name);
    if (value) passed.set(name, value);
  }
  return new Response(response.body, {
    status: response.status,
    headers: passed,
  });
}
async function handle(
  request: Request,
  context: { params: Promise<{ path: string[] }> },
) {
  try {
    const path = (await context.params).path.join('/');
    authorize(
      await signedInEmail(),
      setting('MODEL_DECK_OWNER_EMAIL'),
      request,
      appOrigin(request.headers),
      appName(),
    );
    if (!permittedPath(request.method, path))
      throw new PolicyError('Operation not found.', 404);
    const base = setting('MODEL_DECK_BRIDGE_URL'),
      key = setting('MODEL_DECK_BRIDGE_KEY');
    if (!base || !key)
      throw new PolicyError(
        `Your machines are not connected to ${appName()} yet.`,
        503,
      );
    const query = new URL(request.url).searchParams;
    const url = new URL(base.replace(/\/$/, '') + '/bridge/model-deck/' + path);
    for (const name of [
      'q',
      'format',
      'repo',
      'since',
      'session',
      'before',
      'job',
      'project',
      'offset',
      'w',
    ]) {
      const value = query.get(name);
      if (value !== null) url.searchParams.set(name, value);
    }
    const headers: Record<string, string> = {
      Authorization: 'Bearer ' + key,
      'User-Agent': 'ModelDeck/1.0',
      ...(setting('CF_ACCESS_CLIENT_ID') && setting('CF_ACCESS_CLIENT_SECRET')
        ? {
            'CF-Access-Client-Id': setting('CF_ACCESS_CLIENT_ID'),
            'CF-Access-Client-Secret': setting('CF_ACCESS_CLIENT_SECRET'),
          }
        : {}),
    };
    if (
      studioMediaPath(request.method, path) ||
      imageMediaPath(request.method, path) ||
      voiceMediaPath(request.method, path)
    ) {
      const range = request.headers.get('range');
      return await media(
        url,
        range && /^bytes=\d*-\d*$/.test(range)
          ? { ...headers, Range: range }
          : headers,
        request.signal,
        imageMediaPath(request.method, path)
          ? 'image'
          : voiceMediaPath(request.method, path)
            ? 'voice'
            : 'studio',
      );
    }
    const body = ['POST', 'PUT'].includes(request.method)
      ? await boundedBody(request)
      : undefined;
    const response = await fetch(url, {
      method: request.method,
      headers: { ...headers, 'Content-Type': 'application/json' },
      body,
      // A closed browser request stops the upstream call too.
      signal: AbortSignal.any([request.signal, AbortSignal.timeout(35000)]),
      redirect: 'manual',
    });
    if (response.status >= 300 && response.status < 400)
      throw new PolicyError(
        'The machine connection requires attention. Retry shortly.',
        503,
      );
    let value;
    try {
      value = await response.json();
    } catch {
      throw new PolicyError(
        'Your machines are temporarily unreachable. Retry shortly.',
        503,
      );
    }
    if (!response.ok) {
      const failure = upstreamError(
        response.status,
        (value as { error?: { message?: string } } | null)?.error?.message,
        appName(),
      );
      return json(
        {
          error: {
            ...(response.status === 409 &&
            (value as { error?: { code?: string } } | null)?.error?.code ===
              'unload_required' &&
            memoryChoice(
              (value as { error?: { memoryChoice?: unknown } } | null)?.error
                ?.memoryChoice,
            )
              ? {
                  code: 'unload_required',
                  memoryChoice: memoryChoice(
                    (value as { error?: { memoryChoice?: unknown } } | null)
                      ?.error?.memoryChoice,
                  ),
                }
              : {}),
            ...((value as { error?: { outside?: unknown } } | null)?.error
              ?.outside === true
              ? { outside: true }
              : {}),
            message: failure.message,
          },
        },
        failure.status,
      );
    }
    return json(value);
  } catch (error) {
    if (error instanceof PolicyError)
      return json({ error: { message: error.message } }, error.status);
    return json(
      { error: { message: 'The machine connection ended. Retry shortly.' } },
      503,
    );
  }
}
export const GET = handle;
export const POST = handle;
export const PUT = handle;
export const DELETE = handle;
