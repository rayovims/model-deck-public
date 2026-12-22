import { appOrigin, authFor } from '@/lib/auth-runtime';

async function handle(
  request: Request,
  context: { params: Promise<{ path: string[] }> },
) {
  const path = (await context.params).path.join('/');
  // Behind a proxy the request arrives over plain HTTP on another host. The
  // configured origin decides the cookie names and the same-origin check.
  const { search } = new URL(request.url);
  const origin = appOrigin(request.headers) || request.url;
  return authFor(request.headers).handle(
    new Request(new URL(`/api/auth/${path}${search}`, origin), request),
    path,
  );
}

export const GET = handle;
export const POST = handle;
