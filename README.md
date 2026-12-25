# Model Deck

Model Deck runs local language models across a small fleet of machines you own
and gives one person, the owner, a single place to manage them. It downloads
models from Hugging Face onto a chosen machine, turns them into llama.cpp,
vLLM, MLX or NInfer runtime profiles, loads and unloads them within each
machine’s memory, chats with any loaded model, and measures every request as it
runs: prompt progress, generation rate, context use and queueing. The same
models are served to OpenCode and other OpenAI-compatible clients on the LAN.

![The Machines page with sample data: two DGX Sparks and a Mac Studio, their free memory, load and temperature](docs/screenshots/machines.png)

## Will it run on my hardware?

| You have | Works? |
| --- | --- |
| A DGX Spark, or two | Yes. This is what it was built on. |
| A Linux PC with an NVIDIA card | Yes, but newer and less tested. Models are sized by the card's memory. |
| A Mac or a Windows PC, plus one of the above | Yes. They join as extra machines. |
| Only a Mac, or only a Windows PC | No. The server needs Linux. Use Ollama or LM Studio. |

## Install

Give your coding agent this prompt on the Linux machine:

> Install Model Deck on this machine by following
> https://github.com/rayovims/model-deck-public/blob/main/AGENT-SETUP.md. Start
> with this one machine, and ask me the questions in section 1 first.

Or follow [AGENT-SETUP.md](AGENT-SETUP.md) yourself. Section 4 is the whole server
on one machine; the rest adds machines, apps and remote access.

## Use it with Ownlight

[Ownlight](https://ownlight.ai) is a separate, closed-source desktop app for
running coding agents. In Ownlight, open Local, Connect, Model Deck and enter
`http://<your Linux machine>:9292`. Then set the fleet head in Local, Machines to
load and unload models from the app. Section 9 of the guide has both steps and a
check for each. Model Deck does not need Ownlight: any OpenAI-compatible client,
Claude Code, Codex and OpenCode can use the same address.

The address on port 9292 has no password. Keep it on your own network and never
forward it to the internet.

## The pieces

```
 web client (this folder, Docker) ─┐
 iPhone app (ios/) ────────────────┴─ HTTPS ─> head: owner API /bridge/model-deck/* (one bearer key)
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
  that runs in one container. Its server proxy checks the owner’s identity,
  the request origin, method, path and size before calling the owner API; the
  bridge key never reaches the browser. See [HOSTING.md](HOSTING.md) and
  [AUTH.md](AUTH.md).
- `ios/` is the iPhone app, a SwiftUI project that calls the owner API
  directly over HTTPS with the same key.
- `orchestrator/` is an optional service for Tasks: assistant conversations
  and bounded coding tasks run by Hermes agents. See
  [ORCHESTRATION.md](ORCHESTRATION.md).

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

### Jobs

The server also queues renders and other work that needs a computer, and runs
each on a machine that is free and able to do it: a Blender file, an ffmpeg
command, a script. The files travel to the machine, and what the program wrote
travels back. A render and a model load never meet on one graphics card. The
queue has no page in this app; [Ownlight](https://ownlight.ai) shows and fills
it. See [the queue's rules and routes](server/README.md#jobs).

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
models may be unloaded and names the fewest that would make enough room.
Nothing is selected by default, and Cancel keeps the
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
as they stream. The server asks every runtime for prompt progress on streamed
LAN requests, plus `timings_per_token` from llama.cpp and NInfer and continuous
usage statistics from vLLM, then removes the progress-only events from what
the client receives, so OpenCode traffic is measured without changing its wire
format.

### Prefill progress for every model

Ownlight shows how much of a long prompt a model has read, and how fast. It can
only do that when the model's runtime reports progress while it reads, so check
this each time you add a model or change its runtime:

1. Choose a runtime that supports `return_progress` on
   `/v1/chat/completions`. llama.cpp and NInfer do, as does oMLX from 0.8.4.
   Model Deck can also read dgpp, and SGLang started with `--enable-metrics`,
   beside the reply.
2. Load the model, then run this on the head from the `server` folder, with the
   server's `MODEL_DECK_API_KEY` in the environment:

   ```sh
   .venv/bin/python -m model_deck_server.check_progress --gateway http://192.0.2.10:9292
   ```

   It sends each loaded model one long made-up prompt and prints `ok` when
   readings arrive partway through it. It never loads or unloads a model.
3. On `FAIL`, update the runtime or fix its launcher before you keep the model.
   A runtime that streams progress sends a `prompt_progress` object with
   whole-number `total`, `cache` and `processed` counts and a `time_ms` figure,
   before the first word of the reply. `processed` includes the cached part.

There is nothing to switch on in Model Deck. What it reads beside the reply goes
into the request's trace, where Ownlight finds it: exact counts from dgpp and
SGLang while no other request of that model is reading its prompt, and an
estimate from vLLM's counters while one request is running. The exact counts
also go into the stream, as if the runtime had sent them, for Messages and
Responses clients and for a Chat Completions client that asks. A runtime that
publishes none of these shows elapsed time only.

Requests belong to durable sessions: Start new session begins counting from
zero, and the Requests heading summarises the chosen session. Request payload
previews are encrypted separately, bounded in size, keep at most 500 requests
for 72 hours, and never include HTTP headers; common credential fields are
redacted. Settings, Delete all session data removes every session and preview
and leaves saved chats.

Chats are never logged. A chat request appears in the request log and the
inspector only from the server’s memory, until two minutes after it finishes,
and never counts toward session totals. Chat messages, settings and titles are
encrypted, and deleting a chat overwrites its row in the state file and empties
the write-ahead log, so nothing of it stays on the server’s disk.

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

Comfy Studio stays in its own web app. Its Model Deck adapter routes submissions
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
cp .env.example .env   # MODEL_DECK_LOCAL_OWNER=1 for a loopback preview
npm run dev -- --host localhost --port 4310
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

MIT. See [LICENSE](LICENSE), and [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md)
for the fonts, components and text that come from other projects.
