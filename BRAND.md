# Brand

Ownlight is the product name across the web app, native iOS app, server and
orchestrator. The open-source distribution is `rayovims/ownlight-public`.

## Logo

The mark is an open white O with a separate blue segment. The ring suggests
ownership and the segment suggests light. It is drawn on a 100-unit grid with
34-unit outer and 23-unit inner radii, with a small gap on either side of the
blue segment. No gradients, glow, lettering or baked-in corner mask.

- Black: `#000000`
- White: `#F5F5F5`
- Signal blue: `#78A9FF`

The editable geometry lives in `lib/brand.ts`. The reusable web component is
`components/brand-mark.tsx`. The browser icon and touch icon are in `public/`.
Editable standalone artwork and the native icon are in `public/brand/`.

The 1024-pixel native icon has a fully opaque square background with no baked-in
rounded corners. The operating system applies its mask. Its glyph uses 68% of the
canvas width. The favicon enlarges that glyph to 85% for small browser tabs.

Regenerate web exports with `node --import tsx scripts/generate-brand.mjs` from
this checkout, using the installed Sharp renderer. The iOS project retains its
own `scripts/generate-icon.swift` generator with matching paths and colors.

## Naming boundary

The web client names itself with the `OWNLIGHT_NAME` setting (default Model
Deck) in page titles, the rail, sign-in, errors, messages and sign-in emails.
Client components read it with `useProductName()` from
`components/product-name.tsx`; server code reads `appName()` from
`lib/auth-runtime.ts`. Never write a product name into copy.

New installations use Ownlight names for packages, environment variables,
service units and API paths. Existing server bindings beginning `MODEL_DECK_`
remain readable during upgrades, and the server accepts the legacy bridge
path with the same bearer authentication. `OWNLIGHT_BRIDGE_PATH` can select
that legacy path when a new web client connects to an older server.

Keep installed data directories, encryption keys and native bundle identities
stable during an upgrade. `APP_BUNDLE_SUFFIX` lets an existing iOS installation
retain its identity while its display name, executable and icon become Ownlight.
See the public repository's migration guide before updating an installation.
