# Ownlight server

The backend the web client, the iOS app and the task orchestrator talk to. It
runs on one Linux machine with systemd (the head) and drives the rest of the
fleet over SSH:

- the owner API, `/bridge/ownlight/*`, behind one bearer key;
- the LAN gateway in front of each machine's llama-swap (and, optionally,
  the head's Ollama), where every request passes the same admission lanes as
  the owner's own chats;
- downloads from Hugging Face, llama-swap profiles, residency, wake and sleep,
  request history and chat, all stored under one state directory.

```
server/
  ownlight_server/   the package (python -m ownlight_server)
  helpers/            scripts the server copies nowhere itself: install them on the other machines
  deploy/             systemd user units, llama-swap and Ollama drop-ins, a Mac LaunchAgent
  tests/              unittest suite
  config.example.json, catalog.example.json
```

Python 3.11 or newer. Dependencies are pinned in `requirements.lock`.

## Running

```sh
cd server
python3 -m venv .venv
.venv/bin/pip install -r requirements.lock
OWNLIGHT_CONFIG=/path/to/config.json OWNLIGHT_API_KEY=... OWNLIGHT_DATA_KEY=... \
  .venv/bin/python -m ownlight_server
```

`deploy/ownlight-server.service` runs the same thing as a user unit. It
expects the repository at `~/src/ownlight`, the configuration at
`~/.config/ownlight/config.json` and the secrets in
`~/.config/ownlight/server.env` (mode 0600, see `deploy/server.env.example`);
edit the paths if yours differ. `deploy/ownlight-recover.{service,timer}`
reload the models the fleet was serving after the head loses power.

llama-swap must listen on loopback only, so the gateway is the only way in:
`deploy/llama-swap.service.d/ownlight.conf` moves it to `127.0.0.1:9293` and
adds Ownlight's profile folder. If the gateway also fronts Ollama,
`deploy/ollama.service.d/ownlight.conf` moves Ollama to `127.0.0.1:11435`.

### Other machines

Copy the helpers into `~/ownlight/` on each machine, beside the login folder
on a Mac or the partner Spark, under `home` + `/ownlight/` on Windows:

| Machine       | Files                                                                             |
| ------------- | --------------------------------------------------------------------------------- |
| Partner Spark | `deck_transfer.py`                                                                |
| Mac Studio    | `deck_mac.py`, `mac_memory.py`, `deck_transfer.py`; llama-swap from `deploy/mac/` |
| Windows PC    | `deck_pc.py`, `deck_transfer.py`; `deck_ninfer_launcher.py` for NInfer            |

The head reaches each machine with `ssh -oBatchMode=yes user@host`, so the
service user needs key-based access to every `ssh` in the configuration.

## Environment

Secrets come from the environment only.

| Variable               |                                                                                                                                                                                                                                                                  |
| ---------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `OWNLIGHT_CONFIG`      | Path of the configuration file (or `--config`).                                                                                                                                                                                                                  |
| `OWNLIGHT_API_KEY`     | Bearer key for `/bridge/ownlight/*`, at least 32 characters. The web client's `OWNLIGHT_BRIDGE_KEY` and the orchestrator's `OWNLIGHT_API_KEY` hold the same value.                                                                                               |
| `OWNLIGHT_DATA_KEY`    | Fernet key that seals chats, request details and the Hugging Face and Brave tokens in the state directory. Generate one with `python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'`. Losing it makes those rows unreadable. |
| `OWNLIGHT_ALERT_TOKEN` | Optional bearer token for `alertUrl`.                                                                                                                                                                                                                            |

## Configuration

One JSON file with `server`, `machines` and `groups`; see
`config.example.json`. Addresses there are documentation addresses.

### `server`

| Key               | Default                               |                                                                                                                                                                      |
| ----------------- | ------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `api`             | `{"host": "127.0.0.1", "port": 9410}` | The owner API listener. Keep it on loopback and put a tunnel or reverse proxy in front.                                                                              |
| `gateway`         | `{"host": "0.0.0.0", "port": 9292}`   | The LAN gateway to llama-swap. No key.                                                                                                                               |
| `ollamaGateway`   | `null`                                | The LAN gateway to the head's Ollama, such as `{"host": "0.0.0.0", "port": 11434}`. Used only when the head has an `ollamaUrl`.                                      |
| `stateDir`        | required                              | Absolute folder for `guard.sqlite` (settings, audit, load times), `ownlight.sqlite` and `fleet-recover.json`.                                                        |
| `publicApiBase`   | required                              | The OpenAI-compatible base URL clients on the LAN use, shown in exports, such as `http://192.0.2.10:9292/v1`.                                                        |
| `alertUrl`        | `null`                                | An ntfy topic URL for operational alerts (quarantine, slow memory release, start and stop).                                                                          |
| `orchestratorUrl` | `null`                                | The task orchestrator's origin, such as `http://127.0.0.1:9460`. `null` answers `orchestration/*` with 503.                                                          |
| `residentModels`  | `true`                                | Keep several models loaded and let the owner choose what to unload. `false` runs one model at a time.                                                                |
| `catalog`         | `"catalog.json"`                      | The catalog file, relative to the configuration file.                                                                                                                |
| `limits`          | see below                             | `loadTimeoutSeconds` 1200, `requestSeconds` 14400 (the longest one request may run), `memorySettleSeconds` 240, `bootUnloadAttempts` 20, `bootUnloadDelaySeconds` 3. |
| `tuningReview`    | `null`                                | `{"claudeBinary": "/path/to/claude", "model": "..."}` to have the Claude command line review computed launch settings. `null` returns the arithmetic alone.          |

### `machines`

Every entry has `id` (lowercase letters, digits and hyphens; profiles and
copies store it, so it never changes), `name`, `label`, `kind` (`dgx-spark`,
`mac-studio`, `windows-pc`) and `role`:

- **`head`**: the one machine with id `head`, where this server runs. Optional:
  `swapUrl` (`http://127.0.0.1:9293`), `ollamaUrl` (`null`), `models`
  (`~/models/ownlight`), `llamaServer` (`~/llama.cpp/build/bin/llama-server`),
  `llamaSwap` (`binary` `~/llama-swap/llama-swap`, `config`
  `~/llama-swap/config.yaml`, `profilesDir` `~/ownlight/profiles`, `unit`
  `llama-swap.service`), `vllmImage` (`null` turns vLLM profiles off; pin it by
  digest), `storageHome` (`~`, where older model folders are inventoried) and
  `memory` in GiB: `totalGiB` 121, `budgetGiB` 112 (the most a head profile may
  claim), `weightsMaxGiB` 105 (the largest single-Spark download),
  `defaultModelGiB` 90 (assumed for a profile without an estimate) and
  `idleMinAvailableGiB` 96 (free memory that means an unload has settled). The
  defaults are a DGX Spark's.
- **`partner`**: at most one second Spark, `ssh` only. It runs the head's pair
  runtimes and has no llama-swap of its own.
- **`standalone`**: a Mac Studio or a Windows PC with its own llama-swap. Needs
  `ssh`, `swapUrl`, `python` and `home`; optional `models`
  (`home/models/ownlight`), `memory` (`budgetGiB`, 240 for a Mac) and, on a
  Windows PC, `power` (`mac`, `broadcast`) for Wake-on-LAN and sleep.

`groups` names the Spark pair: `{"id", "name", "label", "members": ["head", "<partner id>"]}`.

### `studio`

Optional. `{"url": "http://192.0.2.30:8190", "machine": "gpu-pc"}` connects
Duet Studio, the owner’s video pipeline: `url` is its address (no path) and
`machine` the id of the `windows-pc` entry whose GPUs it renders on. Without
it, `state.studio` is `null` and every `studio/*` route answers 503.

With it, the server reads the studio’s `/api/job` every 3 seconds and
`/api/machines` every 8 while clients poll `state`, each with a 2-second
timeout, and serves the last reading when the studio does not answer
(`state.studio.online` false, `state.studio.problem` says why). A running job
that uses the 5090s holds the studio machine’s lane (`held`, `operation`
`render` or `upscale`, `label`, `project`) for as long as the reading is under
30 seconds old, and `models/load` and `models/configure` for that machine are
refused meanwhile. Each machine the studio reports on gets `activity`, a list
of sentences: rows whose `where` starts with `PC` belong to `machine`, rows on
a DGX Spark to the head and then the partner.

## Catalog

The qualified models llama-swap's own configuration serves, with what Model
Deck needs to know about them; see `catalog.example.json`. Models llama-swap
lists without a catalog entry or a Ownlight profile are not offered.

`models` maps each llama-swap model id to:

| Key                        |                                                                                                                                                                                                                                            |
| -------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `profile`                  | What clients see: `context`, `nodes` (1 or 2), `concurrency`, `format`, `ttl`, `memoryGiB`, `typicalLoadSeconds`, `diagnostic`, and `sourceModel` for a pinned variant of another entry, which inherits its engine and reasoning controls. |
| `engine`                   | `llama.cpp` (default), `vllm`, `sglang` or `ds4`.                                                                                                                                                                                          |
| `effortLevels`, `thinking` | Reasoning controls its template takes.                                                                                                                                                                                                     |
| `thinkingKey`              | `enable_thinking` (default) or `thinking`: the template argument for the thinking switch.                                                                                                                                                  |
| `reasoning`                | `template` (default) or `top-level` when the runtime reads effort and thinking as request fields.                                                                                                                                          |
| `tools`, `vision`          | Whether chat offers tools and image attachments.                                                                                                                                                                                           |
| `contextEditable`          | The launcher is a plain `llama-server` command whose `-c` Ownlight may copy into a personal profile with another context.                                                                                                                  |
| `memoryReserveGiB`         | Free memory this model must leave on its machine, instead of the 4 GiB default.                                                                                                                                                            |
| `storage`                  | For a custom launcher: `paths` (relative to the head's `storageHome`) that storage cleanup must never offer, and the `launcherSha256` they are protected under.                                                                            |

`recipes` maps a recipe id to a pair launcher pinned to one checkpoint:
`artifact` (`id`, `repo`, `revision`, `format` of the downloaded copy),
`launcher` (absolute path on the head), `launcherSha256`, `maxParallel`,
`maxImages`, `memoryFraction`, `acceptedFractions` and `memoryGiB`.

`ninferArtifacts` maps an NInfer file's SHA-256 to `file`, `name`, `draft`
(`none` for MTP only) and `effortLevels`.

## Routes

Everything under `/bridge/ownlight/` on the API listener, with
`Authorization: Bearer $OWNLIGHT_API_KEY`. The web client's
`lib/proxy-policy.ts` lists the ones it forwards. `studio/*` forwards Duet
Studio’s projects (`GET studio/projects`, `GET studio/projects/<name>`,
`POST studio/projects/<name>/run`), its job (`GET studio/job`,
`POST studio/job/stop`), `GET studio/machines` and
`POST studio/deepseek/start|stop`, and streams `studio/file/<name>/<path>`
(with `Range`), `studio/thumb/<name>/<path>?w=` and `studio/poster/<name>`.
Studio links in its JSON are rewritten to those paths. `POST recovery/resume` clears
a quarantine: after a cleanup fails, model changes and inference stay locked
(`state.locked`) until every machine has been unloaded and the head's memory
has settled.

## Tests

```sh
cd server
python3 -m venv .venv && .venv/bin/pip install -r requirements.lock
.venv/bin/python -m unittest discover -s tests
```

Run them from `server/`. No test reaches the network or another machine.
