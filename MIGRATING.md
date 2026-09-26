# Upgrading to Ownlight

Ownlight is the new name for Model Deck and its Talos deployments. This source
release renames the product, packages, service templates, icons, generated
client configuration and installation examples. Data is not renamed in place.

## Existing web deployments

The web client accepts `MODEL_DECK_*` bindings as aliases for `OWNLIGHT_*`.
Explicit Ownlight values take precedence, including an empty value. Set
`OWNLIGHT_NAME=Ownlight` to replace a custom old deployment name.

Keep the existing database and canonical hostname. Existing session and
signed-out cookies remain readable; the next authentication change writes an
Ownlight cookie and expires the matching old cookie.

An installation using only `MODEL_DECK_BRIDGE_URL` continues to call the old
`/bridge/model-deck` endpoint. If you rename the URL binding before upgrading
the server, set `OWNLIGHT_BRIDGE_PATH=/bridge/model-deck`. New installations
use `/bridge/ownlight`. Neither route redirects a credential-bearing request.

## Existing servers

The Python entry point is now `python -m ownlight_server`. New service templates
are in `server/deploy/ownlight-server.service` and `ownlight-recover.*`.
The server accepts the old and new bridge paths with identical bearer checks;
the unkeyed LAN gateway accepts neither. API, data and alert keys accept their
old `MODEL_DECK_*` names while you update the environment file.

Before restarting anything, inspect state and wait for zero active and queued
requests, no load, no running operation and no active download. Tell the owner
before the restart. Follow [AGENT-SETUP.md](AGENT-SETUP.md).

Preserve the configured `stateDir`, model paths, machine IDs, encryption keys,
catalog entries and hand-written launchers. Adjust unit paths to your actual
checkout and environment file; the new example paths are for fresh installs.
Do not run old and new services against the same state or listening ports.
The recovery command is now `python -m ownlight_server.recover`.

## Existing orchestrators

The package is `ownlight_orchestrator`, the service is `ownlight-orchestrator`,
and the environment is `OWNLIGHT_ROOT` / `OWNLIGHT_API_KEY`. The old
`TALOS_ROOT` / `TALOS_API_KEY` variables remain supported. Keep the same root
and its encryption key. Old Hermes revision markers and preview manifests
remain readable. Finish or stop active tasks before replacing the service;
new tool names, workspace branches and containers use Ownlight.

## Existing iOS installations

Open `ios/Ownlight.xcodeproj` and use the `Ownlight` scheme. The display name,
executable, widgets and icon are Ownlight. New builds default to
`<BUNDLE_ID_PREFIX>.ownlight`.

For an update to an existing installed app, preserve its Apple bundle ID:
set `APP_BUNDLE_SUFFIX=modeldeck` in the ignored `Config/Local.xcconfig` if that
was the old suffix, and keep the same team and prefix. This preserves the
Keychain and saved data. The app reads the old saved server-address preference
and writes the new `ownlight.serverURL` key after a successful connection.
Existing server URLs continue to work as entered.

Do not create a new App Store record or change an existing bundle ID merely
to change the public app name. Configure App Store metadata separately in the
owner's App Store Connect account.
