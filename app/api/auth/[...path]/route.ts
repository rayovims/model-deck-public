import { authFor } from '@/lib/auth-runtime';

async function handle(
  request: Request,
  context: { params: Promise<{ path: string[] }> },
) {
  const path = (await context.params).path.join('/');
  return authFor(request).handle(request, path);
}

export const GET = handle;
export const POST = handle;
