# Model Deck server

The backend the web client, the iOS app and the task orchestrator talk to. It
runs on one Linux machine with systemd (the head) and drives the rest of the
fleet over SSH:

- the owner API, `/bridge/model-deck/*`, behind one bearer key;
- the LAN gateway in front of each machine's llama-swap (and, optionally,
  the head's Ollama), where every request passes the same admission lanes as
  the owner's own chats;
- downloads from Hugging Face, llama-swap profiles, residency, wake and sleep,
  request history and chat, all stored under one state directory.

```
server/
  model_deck_server/   the package (python -m model_deck_server)
  helpers/            scripts the server copies nowhere itself: install them on the other machines
  deploy/             systemd user units, llama-swap and Ollama drop-ins, a Mac LaunchAgent
  tests/              unittest suite
  config.example.json (one machine), config.fleet.example.json, catalog.example.json
```

Python 3.11 or newer. Dependencies are pinned in `requirements.lock`.

## Running

### ComfyUI and loaded inference models

Starting an offline ComfyUI instance or submitting a generation checks the
machine's managed inference runtimes while its admission lane is held.
The Spark pair checks the head's llama-swap and configured Ollama; a standalone
machine checks its own llama-swap. Any loaded model refuses the operation
and asks the owner to unload it explicitly in Model Deck. An unreachable or
malformed residency response also refuses. No model or partner process is
unloaded, stopped or cleaned up implicitly.

An already-online Start is a no-op; Stop and Free keep their existing queue
checks. Failed or cancelled checks release admission and never submit a
prompt. This is a managed-residency guard, not a guarantee that an arbitrary
ComfyUI graph fits in memory or that unmanaged GPU processes are absent.
`test_comfy_memory.py` exercises these paths with fake runtimes only.

### Images in Anthropic Messages

For a manually configured vision profile, first verify that the running
backend accepts an image. Set `capabilities.vision` to `true` so that images
in tool results reach the backend, and set `maxImages` to the supported
per-request limit (1 to 64). Start with 1 if you have tested one image.
A direct Chat Completions request bypasses this translation, so also test
a direct Messages attachment and an image returned by a tool.

Vision alone decides whether images reach a model: `capabilities.vision`, or
the row's own `vision` set to `true` where that says nothing. A `maxImages` of 0
counts as not set, which is 4. On Messages, Responses and Chat Completions a
model without vision gets a note in place of each image that asks it to say it
has not seen it. Messages also keeps only the newest `maxImages` images of a
conversation and leaves a note for each older one; on the other two routes the
runtime applies its own limit.

On a manually configured backend that supports switching reasoning on and
off, verify both settings and set `capabilities.thinking` to `true`. This
lets Messages translate the client's request to disable thinking into the
backend's supported field. Otherwise a short token budget can run out
before the model produces visible text.

### Models and machines on the LAN gateway

`GET /model-deck/models` says of each model which machines it runs on
(`machines`, its own first), what it needs free on each (`memoryGiB`) and its
average speeds from the usage ledger (`averagePrefillTps`, `averageDecodeTps`,
tokens over time, left out until measured). `machines` beside them, and
`GET /model-deck/machines` alone, hold every machine's last reading: `online`,
`powerWatts`, `gpuUtilization`, `temperatureC`, `memoryTotalGiB`,
`memoryAvailableGiB` and `readAt` in Unix seconds. A figure a machine does not
give is left out. Both answers need no key, so they carry no address, user or
process. Asking keeps the readings as fresh as an open dashboard does, never
fresher, and wakes no machine.

### Desktop Ask chat on the LAN gateway

`GET /model-deck/models` includes `features.ephemeralChat` and
`features.loadUnloadChoice`, both true only with resident models enabled.
Private desktop chat is refused in legacy mode because its runtime may
implicitly load a model from a chat request. A desktop must see
`ephemeralChat: true` before
sending a private conversation. `POST /v1/chat/completions` with
`X-Ownlight-Chat: ephemeral` keeps only live instrument metadata, without
capturing prompts or answers and without saved request/detail rows, including
when the request is rejected. Token
usage still counts. The marker grants no admission privileges, is not sent
upstream, and refuses a model that is no longer ready rather than loading it
implicitly. The caller keeps its transcript in memory and drops it on Clear
or window close.

With resident models enabled, `POST /api/models/load/<id>` accepts an empty
body or `{"unloadChoice":{"token":"...","models":["..."]}}`. It forwards
only that choice to the same server admission as the owner UI. A 409
`unload_required` retains the server's `memoryChoice`; clients show those
numbers and names and return the token only after an explicit confirmation.
Its `suggested` holds the fewest loaded models that make enough room on every
machine, and each of its `models` names its `machines` and counts the requests
it is answering (`active`).
The model comes from the URL, never from a body override. Existing token
expiry, resident-snapshot checks and all other load refusals remain in force.

```sh
cd server
python3 -m venv .venv
.venv/bin/pip install -r requirements.lock
MODEL_DECK_CONFIG=/path/to/config.json MODEL_DECK_API_KEY=... MODEL_DECK_DATA_KEY=... \
  .venv/bin/python -m model_deck_server
```

`deploy/model-deck-server.service` runs the same thing as a user unit. It
expects the repository at `~/src/model-deck`, the configuration at
`~/.config/model-deck/config.json` and the secrets in
`~/.config/model-deck/server.env` (mode 0600, see `deploy/server.env.example`);
edit the paths if yours differ. `deploy/model-deck-recover.{service,timer}`
reload the models the fleet was serving after the head loses power.

llama-swap must listen on loopback only, so the gateway is the only way in:
`deploy/llama-swap.service.d/model-deck.conf` moves it to `127.0.0.1:9293` and
adds Model Deck's profile folder. If the gateway also fronts Ollama,
`deploy/ollama.service.d/model-deck.conf` moves Ollama to `127.0.0.1:11435`.

### Other machines

Copy the helpers into `~/model-deck/` on each machine, beside the login folder
on a Mac or the partner Spark, under `home` + `/model-deck/` on Windows:

| Machine       | Files                                                                                           |
| ------------- | ----------------------------------------------------------------------------------------------- |
| Partner Spark | `deck_transfer.py`                                                                              |
| Mac Studio    | `deck_mac.py`, `mac_memory.py`, `mac_gpu.py`, `deck_transfer.py`; llama-swap from `deploy/mac/` |
| Windows PC    | `deck_pc.py`, `deck_transfer.py`; `deck_ninfer_launcher.py` for NInfer                          |

The head reaches each machine with `ssh -oBatchMode=yes user@host`, so the
service user needs key-based access to every `ssh` in the configuration.

Keep the Mac helper in sync with the head. It checks ready models' local
ports even with the dashboard closed. After two consecutive refusals, the
head reserves the idle Mac and checks once more before clearing that
profile's stale llama-swap entry. Timeouts, active requests, and an
unreachable helper leave the entry alone. This check never restarts a
runtime or reloads weights.

The job runner, `deck_jobs.py`, is the exception: the server puts it on each
machine that takes jobs and replaces it after an update.

## Environment

Secrets come from the environment only.

| Variable               |                                                                                                                                                                                                                                                                  |
| ---------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `MODEL_DECK_CONFIG`      | Path of the configuration file (or `--config`).                                                                                                                                                                                                                  |
| `MODEL_DECK_API_KEY`     | Bearer key for `/bridge/model-deck/*`, at least 32 characters. The web client's `MODEL_DECK_BRIDGE_KEY` and the orchestrator's `MODEL_DECK_API_KEY` hold the same value.                                                                                               |
| `MODEL_DECK_DATA_KEY`    | Fernet key that seals chats, request details and the Hugging Face and Brave tokens in the state directory. Generate one with `python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'`. Losing it makes those rows unreadable. |
| `MODEL_DECK_ALERT_TOKEN` | Optional bearer token for `alertUrl`.                                                                                                                                                                                                                            |

The server asks every runtime for `return_progress`. It forwards validated
readings in Messages pings and Responses in-progress events, and prefers them to
what it reads beside the stream: exact counts from dgpp's `/metrics`, exact
counts from SGLang's (its launcher needs `--enable-metrics`), or an estimate from
vLLM's counters. A trace's `promptProgressSource` says which: `stream`,
`runtime` or `counters`. The exact counts go out in the same events once a
second; the estimate stays in the trace. Ordinary Chat Completions clients keep
their existing stream unless they ask for progress themselves, with
`return_progress` for what the stream itself reports or an
`X-Model-Deck-Progress: 1` header for both. Check a new model with
`python -m model_deck_server.check_progress`.

A finished Messages or Responses stream ends with the runtime's own `timings` in
llama.cpp's terms, read from oMLX's usage for the models it serves. A trace's
`promptTps` needs at least 1,024 new prompt tokens, because a shorter prompt's
time is mostly the runtime's fixed cost. A shorter one has `promptTpsAtLeast`
instead, a lower bound that no average and no ledger counts.

## Configuration

One JSON file with `server`, `machines` and `groups`; see
`config.example.json`. Addresses there are documentation addresses.

### `server`

| Key               | Default                               |                                                                                                                                                                      |
| ----------------- | ------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `api`             | `{"host": "127.0.0.1", "port": 9410}` | The owner API listener. Keep it on loopback and put a tunnel or reverse proxy in front.                                                                              |
| `gateway`         | `{"host": "0.0.0.0", "port": 9292}`   | The LAN gateway to llama-swap. No key.                                                                                                                               |
| `ollamaGateway`   | `null`                                | The LAN gateway to the head's Ollama, such as `{"host": "0.0.0.0", "port": 11434}`. Used only when the head has an `ollamaUrl`.                                      |
| `stateDir`        | required                              | Absolute folder for `guard.sqlite` (settings, audit, load times), `model-deck.sqlite` and `fleet-recover.json`.                                                        |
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
`linux-pc`, `mac-studio`, `windows-pc`) and `role`:

- **`head`**: the one machine with id `head`, where this server runs. Optional:
  `swapUrl` (`http://127.0.0.1:9293`), `ollamaUrl` (`null`), `models`
  (`~/models/model-deck`), `llamaServer` (`~/llama.cpp/build/bin/llama-server`),
  `llamaSwap` (`binary` `~/llama-swap/llama-swap`, `config`
  `~/llama-swap/config.yaml`, `profilesDir` `~/model-deck/profiles`, `unit`
  `llama-swap.service`), `vllmImage` (`null` turns vLLM profiles off; pin it by
  digest), `storageHome` (`~`, where older model folders are inventoried) and
  `memory` in GiB: `totalGiB` 121, `budgetGiB` 112 (the most a head profile may
  claim), `weightsMaxGiB` 105 (the largest single-Spark download),
  `defaultModelGiB` 90 (assumed for a profile without an estimate) and
  `idleMinAvailableGiB` 96 (free memory that means an unload has settled). Those
  are a DGX Spark's; a smaller head defaults to the same shares of its own
  memory. A `linux-pc` head counts the graphics memory `nvidia-smi` reports.
- **`partner`**: another DGX Spark, `ssh` only. It has no llama-swap of its own
  and shares the head's lane. The partner in the pair runs the head's two-Spark
  runtimes; further partners report readings, store copies and run only what a
  launcher in the catalog starts on them. A model's `nodes` counts the Sparks
  it runs across: the head, its partner in the pair, then the further partners
  in the order listed here. Its `memoryGiB` is what it needs free on each, and
  a model that names more Sparks than there are is refused.
- **`standalone`**: a Mac Studio or a Windows PC with its own llama-swap. Needs
  `ssh`, `swapUrl`, `python` and `home`; optional `models`
  (`home/models/model-deck`), `memory` (`budgetGiB`, 240 for a Mac) and, on a
  Windows PC, `power` (`mac`, `broadcast`) for Wake-on-LAN and sleep.
  A Mac can set `mlxServe` to `{"binary": "/opt/mlx-serve/v26.9.6/mlx-serve", "mtp": true}`
  to make native mlx-serve available alongside `mlx_vlm.server`.
  Install the pinned binary with its bundled libraries on that Mac first.
  `mtp` defaults to false; enable it for a checkpoint with a compatible draft
  head. Python still runs the machine helpers. Profiles keep their model IDs,
  context limits, parallel request settings and Model Deck residency controls.
  Existing profiles keep their runtime. A snapshot with `ngram_table.bin`
  selects mlx-serve automatically; other compatible MLX snapshots can select
  `"mlxRuntime": "mlx-serve"` through `POST models/configure`. The choice stays
  with the profile when its settings change. After changing the machine
  configuration, drain and restart the server. Creating, updating or removing
  a profile restarts that machine's llama-swap, which unloads every model it
  runs. With resident models on, the server answers 409 until the request lists
  their ids in `unloads`. The error's own `unloads` has them, each with `id` and
  `name`: show the names, and send the ids once the owner has agreed.

`groups` names the Spark pair: `{"id", "name", "label", "members": ["head", "<partner id>"]}`.
There is one pair. Partners beyond it are left out of `groups`.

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
lists without a catalog entry or a Model Deck profile are not offered.

`models` maps each llama-swap model id to:

| Key                        |                                                                                                                                                                                                                                            |
| -------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `profile`                  | What clients see: `context`, `nodes` (Sparks), `concurrency`, `format`, `ttl`, `memoryGiB`, `typicalLoadSeconds`, `diagnostic`, and `sourceModel` for a pinned variant of another entry, which inherits its engine and reasoning controls. |
| `engine`                   | `llama.cpp` (default), `vllm`, `sglang` or `ds4`.                                                                                                                                                                                          |
| `effortLevels`, `thinking` | Reasoning controls its template takes.                                                                                                                                                                                                     |
| `thinkingKey`              | `enable_thinking` (default) or `thinking`: the template argument for the thinking switch.                                                                                                                                                  |
| `reasoning`                | `template` (default) or `top-level` when the runtime reads effort and thinking as request fields.                                                                                                                                          |
| `tools`, `vision`          | Whether chat offers tools and image attachments.                                                                                                                                                                                           |
| `contextEditable`          | The launcher is a plain `llama-server` command whose `-c` Model Deck may copy into a personal profile with another context.                                                                                                                  |
| `memoryReserveGiB`         | Free memory this model must leave on its machine, instead of the 4 GiB default.                                                                                                                                                            |
| `storage`                  | For a custom launcher: `paths` (relative to the head's `storageHome`) that storage cleanup must never offer, and the `launcherSha256` they are protected under. A model whose `paths` are all gone is listed as unavailable.                                                                            |

`recipes` maps a recipe id to a pair launcher pinned to one checkpoint:
`artifact` (`id`, `repo`, `revision`, `format` of the downloaded copy),
`launcher` (absolute path on the head), `launcherSha256`, `maxParallel`,
`maxImages`, `memoryFraction`, `acceptedFractions` and `memoryGiB`.

`ninferArtifacts` maps an NInfer file's SHA-256 to `file`, `name`, `draft`
(`none` for MTP only) and `effortLevels`. NInfer's Qwen templates take only
`low`, `medium` and `xhigh` (Qwen3.8-27B lists all three, Qwen3.6 none); the
server refuses to start with any other level, because the template would
refuse every request that names it.

## Routes

Everything under `/bridge/model-deck/` on the API listener, with
`Authorization: Bearer $MODEL_DECK_API_KEY`. The web client's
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

`GET usage` reports the usage ledger: tokens read, cached and written per day,
model and app, chats included as hourly sums with nothing that names a chat;
the GPU energy of every machine that reports its power; and what the same
tokens would cost on OpenRouter. `PUT usage/settings` takes `since`
(YYYY-MM-DD), `timeZone`, `electricityCentsPerKwh` and `cloudModels` (local
model id to OpenRouter id, null to remove). Only a model given an OpenRouter id
makes the server call `openrouter.ai`, once a day, for that model's public price
list.

### Jobs

`jobs/*` on the owner API is a queue for renders and other commands. The LAN
gateway does not serve it, because a job runs any command its sender names, as
the login user of the machine it runs on.

| Route                                     |                                                                                                                         |
| ----------------------------------------- | ----------------------------------------------------------------------------------------------------------------------- |
| `GET jobs`                                | The queue in order, the newest finished jobs, and every machine with its slots and why it takes none                     |
| `POST jobs`                               | `name`, `kind` (`command` or `blender`), `command` or `blender`, `needs`, `files` (`path`, `size`), `from`              |
| `PUT jobs/<id>/files/<path>`              | One file, streamed to the disk. The answer has its size and SHA-256                                                     |
| `POST jobs/<id>/send`                     | Queues a job once all its files are there. A job without files is queued at once                                        |
| `GET jobs/<id>`                           | The job, the end of its output and its results                                                                          |
| `GET jobs/<id>/results/<path>`            | One result, with `Range`                                                                                                |
| `POST jobs/<id>/received`                 | Says that the results arrived, so the copy here may go sooner                                                           |
| `POST jobs/<id>/next`, `stop`, `again`    | To the front of the queue, stop, and queue a finished job once more                                                     |
| `DELETE jobs/<id>`                        | Removes a finished job and its files                                                                                    |
| `PUT jobs/settings`, `order`, `machines/<id>` | `paused`; `machines`, the order in which graphics cards are tried; `enabled` and `unload` for one machine            |

A machine runs one job on its graphics card and one on its processor at a time.
Jobs for the card go to the first machine in the owner's order that can start
now, the rest to the machine with the most idle processor. Machines that stand
alone take jobs until they are switched off; Sparks only when switched on.

A job for the card starts beside a loaded model when the card has room for
both. Otherwise the model is unloaded for it, if the machine allows that. The
job's files are copied first, then the model has to have answered nothing for
two minutes. It is loaded again after the last job. While a job has the card,
models that are loaded go on answering and nothing new is loaded there. A
program whose job was given up keeps its place until the machine confirms that
it ended.

A Windows PC with power control is woken only for a job no awake machine can
start, and put back to sleep five minutes after its last job. One that went
without being asked to is left alone for five minutes, since it may be
restarting. Awake for another reason, it takes only jobs that name it.

Jobs run detached on their machine, so they outlast a restart of this server. A
Blender job whose machine has not answered for three minutes goes on elsewhere
from its missing frames, once it has ended after half an hour. A command waits
for its machine for a day, because it would begin anew elsewhere.

Files stay in `jobs/` in the state folder for three days once `received` said
they arrived, and for fourteen otherwise. The newest 200 finished jobs stay
listed, and older ones as long as their results were not collected.

## Tests

```sh
cd server
python3 -m venv .venv && .venv/bin/pip install -r requirements.lock
.venv/bin/python -m unittest discover -s tests
```

Run them from `server/`. No test reaches the network or another machine.
