# Hosting Ownlight

The web client is a Cloudflare Worker built by vinext and Vite. A Cloudflare D1
database stores sign-in sessions and rate limits. Models, chats and machine
state stay on your Ownlight server. Every page and `/api/deck/*` request checks
your configured owner identity; never expose the server's bearer key to a browser.

## Local development

```sh
npm ci
cp .dev.vars.example .dev.vars
npm run dev -- --hostname localhost --port 4310
```

Set `OWNLIGHT_OWNER_EMAIL`, `OWNLIGHT_LOCAL_OWNER=1`, `OWNLIGHT_BRIDGE_URL` and
`OWNLIGHT_BRIDGE_KEY` in `.dev.vars`. Local owner access works only from the
computer's loopback address. The bridge URL is an origin; the client appends
`/bridge/ownlight`. For an older server set `OWNLIGHT_BRIDGE_PATH=/bridge/model-deck`.
Browser test suites intercept API calls with fixtures before navigation.

## Deploy to your Cloudflare account

1. Authenticate using `npx wrangler login`.
2. Create a D1 database with `npx wrangler d1 create ownlight-auth`.
3. Put the returned database ID in `hosting.config.json`. The checked-in ID is
   an inert placeholder; the file contains no credentials or owner information.
4. Run `npm run build` to generate `dist/server/wrangler.json`.
5. Apply the authentication schema:

   ```sh
   npx wrangler d1 execute ownlight-auth --remote --file drizzle/0000_classy_fixer.sql --config dist/server/wrangler.json
   ```

6. Deploy with `npm run deploy` and note your Worker's HTTPS origin.
7. Set runtime values with `npx wrangler secret put KEY --config dist/server/wrangler.json`.
   Enter each value interactively. Required keys are `OWNLIGHT_OWNER_EMAIL`,
   `OWNLIGHT_ORIGIN`, `OWNLIGHT_BRIDGE_URL`, and `OWNLIGHT_BRIDGE_KEY`.
8. Configure at least one sign-in method: Google (`AUTH_GOOGLE_ID` and
   `AUTH_GOOGLE_SECRET`) or email links (`RESEND_API_KEY` and `NOTIFY_FROM`).
   See [AUTH.md](AUTH.md) for callback routes and owner checks.

Do not set `OWNLIGHT_LOCAL_OWNER` or `OWNLIGHT_TRUST_SITES_IDENTITY` in this
Cloudflare deployment. Sites identity headers are trustworthy only when the
OpenAI Sites host strips and supplies them itself. No Sites account or plugin
is required for this public distribution.

`OWNLIGHT_ORIGIN` must exactly match the HTTPS address you open. If you add a
custom domain in Cloudflare, update that setting and the Google callback URL.
Verify anonymous `/api/deck/state` calls return 401 before using the app.
