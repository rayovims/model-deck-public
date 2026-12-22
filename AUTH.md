# Authentication

Model Deck offers Google and passwordless email at `/sign-in`. Every method must match the normalized `MODEL_DECK_OWNER_EMAIL`;
there is no signup or secondary-user access. Both the server-rendered workspace and every
`/api/deck/*` request check the owner before reading or changing fleet data.
The server on the head is not involved in sign-in.

## Configuration

Keep these in the ignored `.env` only (`.env.example` lists every setting):

- `MODEL_DECK_OWNER_EMAIL` is the one account allowed in; `MODEL_DECK_ORIGIN`
  is the exact HTTPS origin mutations must come from.
- `MODEL_DECK_NAME` names the interface in the sign-in page and the sign-in
  email (default Model Deck).
- `AUTH_GOOGLE_ID` and `AUTH_GOOGLE_SECRET` identify the Google web client.
- `RESEND_API_KEY` and `NOTIFY_FROM` deliver sign-in emails.
- `DATABASE_PATH` is the SQLite file for authentication metadata.

The Google client must allow the exact redirect URI
`<MODEL_DECK_ORIGIN>/api/auth/google/callback`. Google sign-in
uses only `openid email`, a ten-minute browser-bound state, a nonce and S256
PKCE. The ID token's signature, issuer, audience, presenter, time bounds,
verified email and nonce are validated before the owner session is created.
Google accounts with non-Gmail, non-Workspace mailboxes use email verification.
Access and refresh tokens are not stored.

Email links expire in one hour. Only the owner address receives mail, with
the same success response for other addresses. Tokens have 256 bits of
randomness and only their SHA-256 hashes are stored. The token arrives in a
URL fragment, is removed from browser history on opening, and is consumed
atomically only after the explicit **Sign me in** POST. Email scanners do not
consume it. Failed sends invalidate the token. Atomic limits allow five
emails per address, 20 per IP and 100 overall per hour.

Sessions last 30 days, are revocable, and store only a random token's hash.
Production cookies are host-only, `Secure`, `HttpOnly`, `SameSite=Lax` and
prefixed `__Host-`. Expired, invalid or revoked sessions never fall back to
the local development identity, which production builds do not have. Sign out
revokes the session, invalidates pending Google attempts and returns to
`/sign-in`. Sign-in and sign-out finish with full document
navigation so private browser state is discarded.

## Publication boundary

The sign-in entry page is public so Google and email-link sign-in can reach
it; the server enforces owner-only workspace and API access itself. Do not add
other authorized users: the app has a single owner by design.

The database holds only links, sessions, OAuth attempts and rate-limit buckets
(`lib/auth-database.ts`), and no user, prompt or machine data.

## Verification

`npm test` covers real SQLite single-use consumption, revocation, expiry,
CSRF, throttling, failure cleanup, and signed Google JWT validation. Run
`node tests/auth.mjs` against the port-4310 preview for desktop, phone and
narrow-phone sign-in, failure recovery and top-level navigation. Every auth
browser test intercepts both auth and fleet APIs before navigation: it sends
no email or provider login and cannot operate a real machine.

After provider configuration and activation, verify anonymous and forged
identity requests cannot access `/api/deck/state`, and that Google accepts
the callback URI. Actual Google consent and email receipt/redemption require
the owner's interactive sign-in.
