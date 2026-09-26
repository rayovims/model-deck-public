# Ownlight

Ownlight runs local language models across a small fleet of machines you own
and gives one person, the owner, a single place to manage them. It downloads
models from Hugging Face onto a chosen machine, turns them into llama.cpp,
vLLM, MLX or NInfer runtime profiles, loads and unloads them within each
machine’s memory, chats with any loaded model, and measures every request as it
runs: prompt progress, generation rate, context use and queueing. The same
models are served to OpenCode and other OpenAI-compatible clients on the LAN.

It was built for a fleet of two DGX Sparks used singly and as a pair, a Mac
Studio M3 Ultra and a Windows PC with two RTX 5090s. A fleet of one DGX Spark
also works.

The web client shows **Ownlight** by default. `OWNLIGHT_NAME` can customize a
private deployment's display name. This repository includes all four components,
with installation instructions in [AGENT-SETUP.md](AGENT-SETUP.md).
See [BRAND.md](BRAND.md) for the shared identity.

![Ownlight Library on a desktop, using fixture data](docs/screenshots/desktop-library.png)

## The pieces

```
 web client (this repo, Cloudflare Worker) ─┐
 iPhone app (ios/) ───────────────┴─ HTTPS ─> head: owner API /bridge/ownlight/* (one bearer key)
 OpenCode and other LAN clients ───────────── HTTP ──> head: OpenAI-compatible LAN gateway (no key)

 head (Linux, systemd): server/
   ├─ llama-swap on loopback ──> llama.cpp, vLLM (Docker), optional Ollama
   ├─ SSH ──> partner DGX Spark (two-node models)
   ├─ SSH + HTTP ──> Mac Studio: its own llama-swap, MLX and llama.cpp
   ├─ SSH + HTTP ──> Windows PC: its own llama-swap, llama.cpp and NInfer in WSL
   └─ optional orchestrator/ on loopback (Tasks: Hermes agents, Docker for coding)
```

- `server/` is the backend. It runs on one Linux machine (the head), serves the
  owner API and the LAN gateway, and drives the other machines over SSH with
  small helper scripts. Every request from every client passes the same
  admission: each machine is a lane, the Spark pair is one lane, and one load
  runs at a time across the fleet. See [server/README.md](server/README.md).
- The web client, in this repository’s root, is a vinext (Next-style) app
  deployed as a Cloudflare Worker. Its server proxy checks the owner’s identity,
  the request origin, method, path and size before calling the owner API; the
  bridge key never reaches the browser. See [HOSTING.md](HOSTING.md) and
  [AUTH.md](AUTH.md).
- The iPhone app in `ios/` is a SwiftUI project that calls the owner API
  directly over HTTPS with the same key.
- `orchestrator/` is an optional service for Tasks: assistant conversations
  and bounded coding tasks run by Hermes agents. See
  [ORCHESTRATION.md](ORCHESTRATION.md).

## Quick start

- [Install on your hardware](AGENT-SETUP.md)
- [Host the web client](HOSTING.md)
- [Build the native app](ios/README.md)
- [Upgrade an existing installation](MIGRATING.md)
- [Release verification](VERIFICATION.md)

[AGENT-SETUP.md](AGENT-SETUP.md) is the install procedure, written so an AI
coding agent can follow it on your hardware with you: what to decide first,
the server on the head, each kind of machine, the catalog, the clients,
remote access, and a verification checklist.

## What it does

### Machines

Machines shows every machine in the server’s configuration as one row of
tiles, each with its free memory, activity and readings, and opens the chosen
machine’s panel beneath: memory, the GPU, temperature, power and network
readings it reports, its disk, the models that run there (the head lists the
pair’s models as well as its own), the downloads heading to it and its
requests. A Windows PC reports GPU and system memory apart and, when its entry
carries the adapter’s MAC address, can be put to sleep and woken: Wake-on-LAN
packets go out from the head, sleep goes through the PC’s helper, and the panel
says whether the change happened. The sidebar lists the same machines with
each one’s loaded models. Everything is derived from the server’s state in
`lib/machines.ts`, so a machine added to the configuration appears without an
app change. Machines, Add a machine produces a checked configuration entry for
a Mac Studio or a Windows PC.

### Discover

Discover searches Hugging Face and opens a model’s files and destination in a
pane beside the results. Downloads pin a revision and verify SHA-256 or Git
blob hashes before publication. Split GGUF models include all shards;
safetensors downloads include tokenizer and configuration files; GGUF
discovery offers paired vision projectors. MLX repositories are recognised by
their Hugging Face tag, and a snapshot takes the repository root only.
Transfers target one Spark, both Sparks, the Mac or the PC, pause safely,
resume, and delete partial files. The transfer worker accepts only validated
fixed-root paths and Hugging Face HTTPS origins, and keeps 8 GiB of disk free.
Native `.ninfer` files can be downloaded; only those whose digest the catalog
lists can get a profile.

### Library

Library groups profiles by machine and opens the chosen profile’s facts,
sampling defaults and session figures in a pane beside the list. New
llama.cpp and vLLM profiles run on the head, MLX profiles on the Mac under its
own llama-swap, GGUF profiles also on the Mac or the PC, and NInfer profiles on
the PC. Each profile has a Parallel requests setting (1 to 16, default 4): a
loaded model runs that many requests side by side and the runtime holds the
rest until a sequence frees. llama.cpp profiles launch with `-np N -kvu
--metrics`; vLLM profiles with `--max-num-seqs N`.

With resident models on, models stay loaded after use and several can coexist
when memory permits. When a new load needs memory, a dialog asks which loaded
models may be unloaded. Nothing is selected by default, and Cancel keeps the
loaded models and any unsent chat draft; the server never falls back to
unloading a model you did not choose. Unload targets one model. A server
restart keeps resident models loaded; a profile change reloads its own
machine’s runtime and leaves the other machines alone.

Model settings saves per-model temperature, top P, output limit, optional seed
and verified reasoning controls. New chats inherit them; LAN requests inherit
them only for fields they omit. Output limits, sampling and reasoning apply
without reloading weights. Changing context unloads the model and the next
request loads the updated profile. Simple llama.cpp profiles can get personal
copies with another context, bounded by the qualified window.

Free up space lists managed copies on each machine and existing models in the
head’s older model folders. Deletion reviews the exact copy, the space it
recovers and the affected profiles. Files used by custom launchers listed in
the catalog are protected, unknown or changed launchers make existing storage
read-only, and the server rechecks file identity and references immediately
before deleting. Symlinks, special files and cross-filesystem trees cannot be
deleted this way.

### Chat

Chats and per-chat settings are encrypted on the head. The chat worker streams
from the runtime and saves progress on the head, so a browser reconnect does
not lose the reply. Replies render as Markdown with GitHub tables, task lists
and fenced code with Copy code, including while they stream; raw HTML shows as
text, links open only for public HTTP(S) addresses, and images in a reply
appear as links. While a reply runs, the composer queues the next message and
sends it when the reply completes; a stopped or failed reply holds the queue,
with Send and Remove on the queued message.

Chat shows llama.cpp’s processed and total prompt tokens, cached tokens,
prompt speed and an estimated remaining time, a live elapsed clock, the live
generation rate and the share of the context window in use. Runtimes without
prompt progress show the processing phase without inventing a percentage.
Model-loading percentages are labelled as estimated.

Vision profiles accept up to four PNG, JPEG or WebP images per message,
prepared in the browser to at most 1536 pixels and 1 MB each with metadata
stripped. With a Brave Search API key saved in Workspace settings, Web adds
`web_search` and `web_fetch`; fetching a public URL works without a key. A
reply may run up to 12 web calls over 8 tool turns. Web access rejects private
addresses and pins each connection to a checked public address.

### Developer

Developer is a workbench for live requests from chat and from LAN clients. Its
instrument column leads with the live generation rate across every request in
flight, then prompt speed, first-token time, busy and queued sequences, the
runtime’s KV cache use and each machine’s memory, GPU load, temperature and
power, with the requests in flight and a request log beneath. Beside it the
followed request shows its stage, figures and the effective request and reply
as they stream. For streamed LAN llama.cpp requests the server adds
`return_progress` and `timings_per_token`, and for vLLM continuous usage
statistics, then removes the progress-only events from what the client
receives, so OpenCode traffic is measured without changing its wire format.

Requests belong to durable sessions: Start new session begins counting from
zero, and the Requests heading summarises the chosen session. Request payload
previews are encrypted separately, bounded in size, keep at most 500 requests
for 72 hours, and never include HTTP headers; common credential fields are
redacted. Settings, Delete all session data removes every session and preview
and leaves saved chats.

Connect an app, OpenCode produces a model entry or a whole configuration for
the selected model, with its context and output budgets, sampling defaults and
variants. No credentials are included.

### Create

Create generates images and silent videos with a model picker and a prompt.
Built-in SD / SDXL and LTX 2 pipelines use the models installed on each ComfyUI
instance. Video also accepts an optional starting image. No personal workflow
is imported or edited. Results survive reconnects and play through the owner API.

ComfyUI instances show running and queued work, device memory and PyTorch
reservations. Start, Stop and Unload ComfyUI models use the configured service
controls. Aggregate storage readings distinguish models, inputs, outputs and
Studio output folders, including when an instance is stopped.

Comfy Studio stays in its own web app. Its Ownlight adapter routes submissions
and instance controls through fleet admission, while Deck reads each ComfyUI
queue and memory. The old embedded Duet Studio screen is no longer offered;
existing Studio bookmarks open Create. See [setup and limitations](server/COMFY.md).

### Tasks

Tasks adds assistant conversations and coding tasks run by Hermes agents
through the optional orchestrator. Coding tasks plan with one model, implement
with up to four workers in separate Git worktrees and Docker containers, run
the project’s tests and review the combined result. Nothing is pushed or
merged. See [ORCHESTRATION.md](ORCHESTRATION.md).

## Development

Web client (Node 22.13 or newer):

```sh
npm ci
cp .dev.vars.example .dev.vars   # OWNLIGHT_LOCAL_OWNER=1 for a loopback preview
npm run dev -- --hostname localhost --port 4310
npm test
npm run typecheck
npm run lint
npm run build
```

With the preview on port 4310 and Chrome installed, `npm run test:browser`,
`npm run test:tools` and `npm run test:mobile` run the Playwright suites, and
`node tests/<name>.mjs` runs one (for example `insights`, `machines`,
`sessions`, `residency`, `memory-choice`, `model-selection`, `ninfer`,
`tasks`, `auth`). Every browser suite routes `/api/deck/*` to fixtures in
`tests/fixtures.mjs`, so none touches a real machine. `npm run test:mobile`
needs WebKit (`npx playwright install webkit`). `npm run test:mobile-server`
serves the same fixtures on port 4311 for the native Safari keyboard harness
in `tests/ios/`.

Server:

```sh
cd server
python3 -m venv .venv && .venv/bin/pip install -r requirements.lock
.venv/bin/python -m unittest discover -s tests
```

Orchestrator:

```sh
cd orchestrator
python3 -m venv .venv && .venv/bin/pip install -r requirements.lock
.venv/bin/python -m unittest discover -s tests -v
```

No server test reaches the network or another machine; the orchestrator’s
tests use local fixtures and temporary files.

[AGENTS.md](AGENTS.md) holds the conventions for changing the code, and
[DESIGN.md](DESIGN.md) the visual system shared with the iPhone app.

## Licence

MIT. See [LICENSE](LICENSE).
