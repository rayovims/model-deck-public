import { ownlightEnvironment } from '@/lib/environment';
import { env } from 'cloudflare:workers';
import { createAuth } from './auth-service';
import { productName } from './product-name';

const values = ownlightEnvironment(env as unknown as Record<string, unknown>);
const setting = (key: string) =>
  typeof values[key] === 'string' ? (values[key] as string) : '';

export function appName() {
  return productName(values.OWNLIGHT_NAME);
}

// Only OpenAI Sites sets the identity headers ChatGPT sign-in relies on.
export function sitesIdentity() {
  return setting('OWNLIGHT_TRUST_SITES_IDENTITY') === '1';
}

// A local preview acting as the owner mutates from its own origin, whatever
// OWNLIGHT_ORIGIN holds.
export function appOrigin(request: Request) {
  const url = new URL(request.url);
  const local =
    setting('OWNLIGHT_LOCAL_OWNER') === '1' &&
    request.headers.get('x-ownlight-loopback') === '1' &&
    ['localhost', '127.0.0.1', '[::1]'].includes(url.hostname);
  return local ? url.origin : setting('OWNLIGHT_ORIGIN');
}

export function authFor(request: Request) {
  return createAuth({
    db: values.DB as D1Database | undefined,
    owner: setting('OWNLIGHT_OWNER_EMAIL'),
    origin: appOrigin(request),
    googleId: setting('AUTH_GOOGLE_ID'),
    googleSecret: setting('AUTH_GOOGLE_SECRET'),
    resendKey: setting('RESEND_API_KEY'),
    emailFrom: setting('NOTIFY_FROM'),
    name: appName(),
    chatgpt: sitesIdentity(),
  });
}
