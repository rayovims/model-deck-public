# Model Deck project guidance

Model Deck is an owner-only tool: one person drives their own machines through
a web client (this repository’s root), a native iPhone app (a separate
repository) and the server in `server/`, with an optional task orchestrator in
`orchestrator/`. Read README.md first, and [AGENT-SETUP.md](AGENT-SETUP.md)
before touching a real installation.

Use installed shadcn/Base UI primitives. Verify real browser behaviour after UI
changes, including phone width, errors and reconnects. Authentication
endpoints require full document navigation.

Keep credentials in ignored local files (`.env`, `server.env`,
`service.env`), never in the repository. Preserve
owner-only access: the web client checks the configured owner on every page
and every `/api/deck/*` request, and the server checks its bearer key on every
`/bridge/model-deck/*` request. See AUTH.md.

Tests and diagnostics never use a real fleet unless its owner asks. Browser
suites use fixtures. When the owner does ask for a live check, use small,
explicitly labelled diagnostic requests through the owner API.

## Interface copy and design

Model Deck is a dense, utilitarian owner tool. Take cues from the machines and runtimes it manages, not from marketing templates.

- Never join label or meta text with "·". Write words: "GGUF for llama.cpp", "12 MiB at 2 MiB/s", "Seed" with a placeholder. A metrics row may separate values with spacing, never with middle dots.
- Name machines from the server’s configuration. The fleet list shows each machine’s full `name`; everywhere else show its short `label` through the helpers in `lib/machines.ts`. Never show a machine id such as "head" or "worker" in visible text.
- Never hard-code a machine id, count or name. `fleet(state)` joins the server’s telemetry to the disks, profiles and copies that store machine ids, and takes the configuration’s fields (label, kind, group, power) as the server sends them; its fallbacks exist only for older servers without a machine registry. Kinds are `dgx-spark`, `linux-pc`, `mac-studio` and `windows-pc`. The one exception to the id rule is the head: the server accepts exactly one machine with id `head` and role `head`, a `dgx-spark` or a `linux-pc` (`server/model_deck_server/fleet.py`), so code may use the id `head`, but visible text still shows its label. Label models with `modelMachine`, and show `modelTitle` wherever the machine sits beside the name. A machine whose telemetry carries `power` gets Put to sleep and Wake up in its Machines section (`POST machines/<id>/sleep|wake`); the sidebar says Asleep or Waking up for it instead of Offline.
- Buttons name the action in sentence case ("Save model defaults", "Delete model copy"), never "Submit", "OK", or "Get started". Errors say what happened and what to do next, with no "Oops" and no exclamation marks. Empty states say what is empty, why it matters, and offer one action.
- Icons are lucide SVGs at one stroke weight. No emoji, no icon in a tinted square on every row or above every card, and no "↗" or "→" glued to link text; use the ArrowUpRight icon beside the link.
- Cards only for items that are independently actionable; otherwise tables, lists, and rows. Never a card inside a card, and never a row of identical stat tiles: one dominant number, the rest in dense rows.
- The visual system is recorded in `DESIGN.md` and shared with the native iOS app; read it before changing anything visual. Colour stays on the slate ramp in `app/styles/tokens.css`, with off-white as the one signal for actions, selection, focus and needles. The logo’s coral never appears on a control. No new hues, gradients, glows, glass, or decorative shadows; surfaces elevate by being lighter. State is carried by the form of a `StateMark`, never by colour alone, and live numbers read off the instruments in `components/instruments.tsx` rather than sitting in badges or tiles. Memory is written as numbers, never a bar or a dot grille. Digits are proportional everywhere: `body` sets `font-feature-settings: 'tnum' 0, 'pnum' 1` because Mona Sans slashes the tabular zero, so never add `tabular-nums`; right-align number columns instead.
- Motion is transform and opacity only, under 400 ms, and absent from actions used many times a day. Keep the functional loaders.
- Run `oxfmt` on each file you change before committing and keep the existing 80-column JSX style; no one-line components.

## Requests, parallelism and live measurements

Personal use is unrestricted within what the machines can hold. The rules live in `server/model_deck_server/` (admission and streaming in `server.py`, runtimes in `runtime.py`, residency in `residency.py`):

- A loaded model takes every request side by side. Its profile's `concurrency` (the "Parallel requests" setting, 1 to 16, default 4 for new profiles) only sizes the runtime's batch; the runtime holds requests beyond it, so the server never refuses a chat for being busy. A load, an unload or a control operation still needs its machine to itself, and only that machine (the Spark pair is one lane, each standalone machine another; one load runs at a time across the fleet). Requests for that machine arriving then wait in a first-come queue that traces record as `queued` with `queuedMs`, while the other machines keep serving.
- Chat calls `enter_request(..., wait=False)` so the browser request answers at once when a load or control operation holds the machine; LAN clients such as OpenCode wait in the queue. Chat never gates its composer on `state.locked`: that flag is raised only for recovery, and the lock banner outside Chat offers Resume after recovery (`POST recovery/resume`) behind a confirmation. `state.lanes` carries each lane's `activeRequests`, `queuedRequests` and, while a load or control operation holds it, `held`, `operation` and `model`; the sidebar shows it per machine (`LaneActivity` in `components/deck.tsx`) and Library, Storage and Model settings disable only the held machine's controls (`laneHeld` in `lib/machines.ts`).
- While a reply runs, the composer queues the next message instead of sending it (`components/chat.tsx`, per conversation, browser memory only). The queue sends one message after each completed reply. A stopped or failed reply or a failed queued send holds it: the first held row offers Send, every row offers Remove, and a new message resumes the queue after its reply completes. The fleet lock (`state.locked`) or a send already in flight only pauses it, as it pauses the composer’s own Send. A queued message goes to the model the conversation used when it was queued, with that conversation's saved settings if the selection moved since. Switching to another conversation holds the queues left behind, so they never send unseen. The server has no queue endpoint; nothing changes on the wire.
- llama.cpp profiles launch with `-np N -kvu --metrics`; vLLM with `--max-num-seqs N`. Launchers named in the catalog (hand-written llama-swap entries and pair recipes) are never edited for this; a personal clone of a catalog profile carries the parallel flags.
- The server adds `return_progress` to every streamed LAN request, with `timings_per_token` for llama.cpp and NInfer and `stream_options.continuous_usage_stats` for vLLM, then strips progress-only events from the client's stream unless the client asked for them (`return_progress`, or the `X-Model-Deck-Progress: 1` header on chat completions). Never change what a client receives beyond that.
- After adding a model or changing its runtime or launcher, run `python -m model_deck_server.check_progress` against it while it is loaded, with the owner API key in the environment. Ownlight's prefill percentage depends on it. dgpp and SGLang publish progress beside the reply and `prefill.py` reads it there; an SGLang launcher needs `--enable-metrics`.
- Traces carry `contextUsed`, `contextTotal`, `cacheTokens`, `decodeTpsEstimated`, `admittedAt` and `queuedMs`. `GET requests?since=<serverTime>` returns only rows written after that time; the app's `hooks/use-request-feed.ts` merges pages. The browser fixture returns every row on each poll and marks the model loaded on the first message.
- Chats leave no record on disk beyond the encrypted conversation. Their traces stay in memory (`Trace.recorded` is false for source `model-deck`), the state file runs with `secure_delete`, and deleting a chat removes it and empties the write-ahead log (`DeckStore.delete_chat`). The owner asked for this; never add chat content, titles or chat request rows to the database, logs or backups.
- The Developer page (`components/developer.tsx`, helpers in `lib/live-metrics.ts`) leads with one live generation rate, then dense facts, in-flight rows, a request log and a live request pane. Keep that hierarchy: one dominant number, no stat tiles.

## Tests

Web client: `npm run typecheck`, `npm run lint`, `npm test`, `npm run build`, then with the preview on port 4310 (`npm run dev -- --host localhost --port 4310`) `node tests/insights.mjs`, `node tests/model-selection.mjs`, `node tests/machines.mjs`, `node tests/sessions.mjs`, `node tests/residency.mjs`, `node tests/memory-choice.mjs`, `node tests/recovery.mjs`, `npm run test:browser`, `npm run test:mobile`, `npm run test:tools`. A preview with `MODEL_DECK_LOCAL_OWNER=1` acts as the owner against whatever server `.env` names, so every browser suite routes `**/api/deck/**` to the fixture before it navigates; keep it that way in new suites.

Server: from `server/`, `.venv/bin/python -m unittest discover -s tests`. No test reaches the network or another machine. Every test module imports `tests/support.py`, which fakes the server's reads of the host's memory and processes and refuses any signal to a process the run did not start; give a new test a fake instead of loosening that guard.

Orchestrator: from `orchestrator/`, `.venv/bin/python -m unittest discover -s tests -v`.

## Changing a running installation

Never hard-code an owner’s addresses, logins, paths or model ids in code or tests; they belong in `config.json`, `catalog.json` and the environment. Machine ids are stored in profiles, copies and downloads, so they never change once used.

Before restarting the server, llama-swap or the head, check `GET /bridge/model-deck/state` shows no active or queued requests, no load, no running operation and no running download, and tell the owner. A server restart drops requests in flight; restarting llama-swap stops its models. Machine and catalog edits take effect only after a server restart. Ask before sleeping, waking, loading or unloading anything on someone’s machines, and before deleting model copies or state.

## Working alongside other agents

Several agents may edit a checkout at the same time. Re-read `git status` before editing. Make exact in-place edits; never rewrite a whole file you did not create, run `git checkout` on a shared file, or format the whole repository. Commit your own changes with a one-line imperative subject; leave out changes you did not make. Stop any preview you started on port 4310 when you finish.
