# Ownlight release verification

September 26, 2026. All browser requests used intercepted fixtures; native
checks used the offline demo. No models or real machines were changed.

## Web and services

- `npm ci`, type checking, lint, 79 unit tests and the production build passed
  in this public checkout with its independent Cloudflare configuration.
- The main browser suite passed all 20 workflows with a clean browser console.
- Desktop checks passed for seven screens at 1440, 1920 and 2560 pixels.
  Screens were also reviewed visually; no horizontal viewport overflow was
  found. [Library screenshot](docs/screenshots/desktop-library.png).
- The web source also passed the insights, model selection, machines,
  sessions, residency, memory choice, recovery, mobile, storage/chat tools,
  images, tasks, assistant, NInfer and authentication browser suites.
- The legacy Studio link opens Create without contacting Studio services.
- The server suite passed 295 tests; after the final compatibility check was
  added, all 14 parallel/request-feed tests passed, including both bridge
  paths' owner-key checks and their rejection by the unkeyed LAN listener.
- The orchestrator suite passed all 43 tests.

## Native app

The public iOS source built with generic signing configuration and passed
166 unit tests on iPhone 17 Pro with iOS 26.4. The final logo, connection
screen and menu were reviewed in the simulator. The app icon uses the same
geometry as the web mark and has an opaque black background.

The renamed native target also passed all 58 interaction tests on iPhone 17
Pro with iOS 27.0, including keyboard, rotation, accessibility text, Photos,
reconnects, model controls and deletion confirmations.

[Current native screenshots](ios/docs/screenshots/README.md).

## Boundaries

This verifies fixture behaviour, simulator behaviour and builds. It does not
claim a physical-device run, live-fleet operation or App Store submission.
The existing server installation was left running; the web client's legacy
binding and route support keeps it compatible during the rename. Follow
[MIGRATING.md](MIGRATING.md) when upgrading an installed server.
