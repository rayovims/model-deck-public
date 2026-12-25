# Upgrading from the Ownlight-named release

Releases before December 2026 called this project Ownlight. Ownlight is now only
the separate desktop app. Nothing on disk has to move: every old setting, path
and address below still works, and the new name wins when only one is set.

| Before | Now |
| --- | --- |
| `OWNLIGHT_*` settings | `MODEL_DECK_*`. If both are set they must match, or the server refuses to start. |
| `/bridge/ownlight/*`, `/ownlight/models`, `/ownlight/machines`, `/ownlight/cli` | `/bridge/model-deck/*`, `/model-deck/models`, `/model-deck/machines`, `/model-deck/cli`. The old addresses stay, because released Ownlight apps use them. |
| `python -m ownlight_server` | `python -m model_deck_server` |
| `python -m ownlight_orchestrator` | `python -m model_deck_orchestrator` |
| `~/.config/ownlight/server.env` | `~/.config/model-deck/server.env`, with the old path kept as a link for the Ownlight app |
| Web client on Cloudflare Workers or OpenAI Sites | A container. See [HOSTING.md](HOSTING.md). |

## Server

1. Back up the `stateDir`, the configuration folder and `server.env`.
2. Check that nothing is running, queued, loading or downloading ("Restarting
   safely" in [AGENT-SETUP.md](AGENT-SETUP.md)), and tell the owner.
3. Add `"folder": "ownlight"` to **every** entry in `machines`. It keeps the
   helper scripts, profiles and models where they are. Without it the server
   looks in new, empty `model-deck` folders.
4. Pull, install `requirements.lock` again, and change the unit's `ExecStart` to
   `python -m model_deck_server`. Keep its paths, state folder and ports.
5. Validate the configuration with the command in section 4.3 of the guide, then
   restart.

Never run the old and new service at once: they share the state and the ports.

## Web client

Copy your settings into `.env` ([.env.example](.env.example)) and start the
container. The sign-in database starts empty, so sign in again. Chats and models
live on the server and are not affected.

## iPhone app

Set `APP_BUNDLE_SUFFIX` in `Config/Local.xcconfig` to the suffix your installed
app already uses, and keep the same team and prefix. That updates the app in place
and keeps its saved key.
