import { ownlightEnvironment } from '@/lib/environment';
import { headers } from 'next/headers';
import { redirect } from 'next/navigation';
import { env } from 'cloudflare:workers';
import { authFor } from '@/lib/auth-runtime';
import { cookieValue } from '@/lib/auth-service';
import { platformUser, type ChatGPTUser } from '@/lib/platform-identity';

export type { ChatGPTUser };

const SIGN_IN_PATH = '/signin-with-chatgpt';
const SIGN_OUT_PATH = '/signout-with-chatgpt';
const CALLBACK_PATH = '/callback';

const LOCAL_HOSTS = new Set(['localhost', '127.0.0.1', '[::1]']);

// A local preview has no Sites sign-in. With OWNLIGHT_LOCAL_OWNER=1 in the
// ignored .dev.vars, loopback requests (the peer is checked in vite.config.ts)
// act as the owner against the live guard. Sites never sets it.
function localOwner(requestHeaders: Headers): ChatGPTUser | null {
  const settings = ownlightEnvironment(
    env as unknown as Record<string, unknown>,
  );
  const owner = settings.OWNLIGHT_OWNER_EMAIL;
  const host = (requestHeaders.get('host') || '').replace(/:\d+$/, '');
  if (settings.OWNLIGHT_LOCAL_OWNER !== '1' || typeof owner !== 'string')
    return null;
  if (!owner || !LOCAL_HOSTS.has(host)) return null;
  if (requestHeaders.get('x-ownlight-loopback') !== '1') return null;
  return {
    userId: 'local-owner',
    displayName: owner,
    email: owner,
    fullName: null,
  };
}

export async function getChatGPTUser(): Promise<ChatGPTUser | null> {
  const requestHeaders = await headers();
  const values = ownlightEnvironment(env as unknown as Record<string, unknown>);
  const host = (requestHeaders.get('host') || '').replace(/:\d+$/, '');
  const local =
    LOCAL_HOSTS.has(host) && requestHeaders.get('x-ownlight-loopback') === '1';
  const origin = local
    ? `http://${requestHeaders.get('host')}`
    : typeof values.OWNLIGHT_ORIGIN === 'string'
      ? values.OWNLIGHT_ORIGIN
      : 'https://unconfigured.invalid';
  const request = new Request(origin, { headers: requestHeaders });
  // An expired or revoked app session must never fall through to an older
  // ChatGPT identity or the development-only owner identity.
  if (cookieValue(request, 'session')) {
    const identity = await authFor(request).identity(request);
    return identity
      ? {
          userId: 'owner',
          email: identity.email,
          displayName: identity.email,
          fullName: null,
        }
      : null;
  }
  if (cookieValue(request, 'signed_out')) return null;
  return (
    platformUser(
      requestHeaders,
      values.OWNLIGHT_TRUST_SITES_IDENTITY === '1',
    ) ?? localOwner(requestHeaders)
  );
}

export function isOwner(user: ChatGPTUser | null) {
  const owner = ownlightEnvironment(
    env as unknown as Record<string, unknown>,
  ).OWNLIGHT_OWNER_EMAIL;
  return (
    typeof owner === 'string' &&
    !!owner.trim() &&
    user?.email.trim().toLowerCase() === owner.trim().toLowerCase()
  );
}

export async function requireChatGPTUser(
  returnTo: string,
): Promise<ChatGPTUser> {
  const user = await getChatGPTUser();
  if (user) return user;

  redirect(chatGPTSignInPath(returnTo));
}

export function chatGPTSignInPath(returnTo: string): string {
  const safeReturnTo = safeRelativeReturnPath(returnTo);
  return `${SIGN_IN_PATH}?return_to=${encodeURIComponent(safeReturnTo)}`;
}

export function chatGPTSignOutPath(returnTo = '/'): string {
  const safeReturnTo = safeRelativeReturnPath(returnTo);
  return `${SIGN_OUT_PATH}?return_to=${encodeURIComponent(safeReturnTo)}`;
}

function safeRelativeReturnPath(value: string): string {
  if (!value.startsWith('/') || value.startsWith('//')) return '/';

  let url: URL;
  try {
    url = new URL(value, 'https://app.local');
  } catch {
    return '/';
  }
  if (url.origin !== 'https://app.local') return '/';
  if (isReservedAuthPath(url.pathname)) return '/';

  return `${url.pathname}${url.search}${url.hash}`;
}

function isReservedAuthPath(pathname: string): boolean {
  return (
    pathname === SIGN_IN_PATH ||
    pathname === SIGN_OUT_PATH ||
    pathname === CALLBACK_PATH
  );
}
