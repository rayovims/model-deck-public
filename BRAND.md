# Brand

Model Deck is the product name across the web app, native iOS app, server and
orchestrator. The open-source distribution is `rayovims/model-deck-public`.

## Logo

The mark is Magazine: a deck of models fanned out, with the loaded one upright at
the front. It is drawn on a 100-unit grid. No gradients, glow or baked-in corners.

- Coral: `#FF705E`, the loaded model
- Off-white: `#F2F4F5`, the rest of the deck and the interface's one accent
- Ground: `#14171B`

Coral belongs to the mark alone. On a control or a state it would read as an error.

The editable geometry lives in `lib/brand.ts`. The reusable web component is
`components/brand-mark.tsx`. The browser icon and touch icon are in `public/`.
Editable standalone artwork and the native icon are in `public/brand/`.

The 1024-pixel native icon has a fully opaque square background with no baked-in
rounded corners. The operating system applies its mask. Its mark uses 60% of the
canvas, and the favicon 74%.

Regenerate web exports with `npm install --no-save sharp` and
`node --import tsx scripts/generate-brand.mjs`. The iOS project retains its
own `scripts/generate-icon.swift` generator with matching paths and colors.

## Naming boundary

The web client names itself with the `MODEL_DECK_NAME` setting (default Model
Deck) in page titles, the rail, sign-in, errors, messages and sign-in emails.
Client components read it with `useProductName()` from
`components/product-name.tsx`; server code reads `appName()` from
`lib/auth-runtime.ts`. Never write a product name into copy.

Model Deck was published as Ownlight until December 2026. Ownlight is now only the
separate desktop app that connects to it. New installations use Model Deck names;
`server/model_deck_server/names.py` holds the old ones that released apps and
existing installations still use, and `test_names.py` keeps them working.

Keep installed data directories, encryption keys and native bundle identities
stable during an upgrade. `APP_BUNDLE_SUFFIX` lets an existing iOS installation
retain its identity while its display name, executable and icon become Model Deck.
See [MIGRATING.md](MIGRATING.md) before updating an installation.
