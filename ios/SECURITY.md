# Security

## Reporting a vulnerability

Report it privately through GitHub: on this repository’s Security tab, choose
Report a vulnerability. Please do not open a public issue. Include what you
found, how to reproduce it, and which part of the app it affects. You will get
a reply in the advisory thread. Problems in the Model Deck server or web client
belong in the [web repository](https://github.com/rayovims/model-deck-public).

## The access model

Model Deck has one user, the owner, by design. The app calls the server’s owner
API (`/bridge/model-deck/*`) directly with one bearer key, `MODEL_DECK_API_KEY`.
Whoever holds the key has full owner control of the server.

- The key is kept only in the device Keychain, readable while the device is
  unlocked, never synchronised, backed up or migrated. It is never logged,
  bundled or put in a Live Activity.
- The client accepts only HTTPS addresses without credentials, query or
  fragment, refuses redirects, cookies and disk caching, and sends only the
  methods and paths on its allowlist, rejecting absolute paths and traversal.
- Mutations are never retried automatically.
- The demo and the tests run against an in-process fixture backend and never
  contact a server.

In scope: anything that lets the key leave the Keychain or reach a host other
than the configured server, sends a request outside the allowlist, follows a
redirect, opens a non-public link from a model’s reply, or exposes
conversations, photos or keys through logs, caches, the pasteboard beyond an
explicit Copy, or the app switcher.

Out of scope: someone who already holds the owner key or an unlocked device,
and vulnerabilities in the server itself (report those in the web repository).
