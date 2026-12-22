import { headers } from 'next/headers';
import { appOrigin, authFor, localPreview } from '@/lib/auth-runtime';
import { cookieValue } from '@/lib/auth-service';
import { setting } from '@/lib/settings';

// The signed-in email, or null. An expired or revoked session never falls
// through to the local preview's owner.
export async function signedInEmail(): Promise<string | null> {
  const requestHeaders = await headers();
  const origin = appOrigin(requestHeaders);
  if (!origin) return null;
  const request = new Request(origin, { headers: requestHeaders });
  if (cookieValue(request, 'session'))
    return (await authFor(requestHeaders).identity(request))?.email ?? null;
  if (cookieValue(request, 'signed_out')) return null;
  return localPreview(requestHeaders)
    ? setting('MODEL_DECK_OWNER_EMAIL') || null
    : null;
}

export function isOwner(email: string | null) {
  const owner = setting('MODEL_DECK_OWNER_EMAIL').trim().toLowerCase();
  return !!owner && email?.trim().toLowerCase() === owner;
}
