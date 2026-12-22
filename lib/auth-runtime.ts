import { createAuth } from './auth-service';
import { productName } from './product-name';
import { authDatabase, setting } from './settings';

const LOCAL_HOSTS = ['localhost', '127.0.0.1', '[::1]'];

export function appName() {
  return productName(setting('MODEL_DECK_NAME'));
}

// `npm run dev` with MODEL_DECK_LOCAL_OWNER=1 lets this machine act as the
// owner. vite.config.ts checks the peer and sets the header; a production
// build has nothing that strips a forged one, so it never honours it.
export function localPreview(headers: Headers) {
  const host = (headers.get('host') || '').replace(/:\d+$/, '');
  return (
    process.env.NODE_ENV === 'development' &&
    setting('MODEL_DECK_LOCAL_OWNER') === '1' &&
    headers.get('x-model-deck-loopback') === '1' &&
    LOCAL_HOSTS.includes(host)
  );
}

export function appOrigin(headers: Headers) {
  return localPreview(headers)
    ? `http://${headers.get('host')}`
    : setting('MODEL_DECK_ORIGIN');
}

export function authFor(headers: Headers) {
  return createAuth({
    db: authDatabase(),
    owner: setting('MODEL_DECK_OWNER_EMAIL'),
    origin: appOrigin(headers),
    googleId: setting('AUTH_GOOGLE_ID'),
    googleSecret: setting('AUTH_GOOGLE_SECRET'),
    resendKey: setting('RESEND_API_KEY'),
    emailFrom: setting('NOTIFY_FROM'),
    name: appName(),
  });
}
