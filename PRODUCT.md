# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

One owner who runs a home fleet of machines for local models, for example two NVIDIA DGX Sparks (used as a pair and singly), a Mac Studio M3 Ultra, and a Windows desktop with two RTX 5090s. The owner uses Model Deck at a desk and away from it on an iPhone. On the phone they do every job the desk does: chat with models, check what is loaded on which machine and wake or sleep the PC, watch live requests while OpenCode agents run, and manage models (download, load, unload, settings, free up space). Sign-in is owner-only; there is no other audience.

## Product Purpose

Model Deck is the control surface for the fleet. It finds and downloads models from Hugging Face onto a chosen machine, turns them into llama.cpp, vLLM, MLX or NInfer runtime profiles, loads and unloads them within each machine's memory, chats with any loaded model (images, web search and fetch, Markdown replies), and measures every request live: prompt progress, generation rate, context use, queueing. Success is that the owner always knows what is loaded where and what each machine is doing, and can act on it from either device without a terminal.

## Positioning

A private cockpit over hardware the owner physically owns, not a hosted AI chat or a generic model runner. It joins the server's admission (one lane per machine, the Spark pair as one lane, one load at a time across the fleet) with honest live telemetry, and says plainly when a number is estimated, unavailable, or still being learned.

## Operating Context

- The web app reaches the server in `server/` through an authenticated same-origin proxy. It polls fleet state every 1 to 2.5 seconds and request traces every 0.5 to 2 seconds, faster while anything is in flight.
- Machines come from the server's configuration. The app never hard-codes machine ids, counts or names. Kinds today: `dgx-spark`, `mac-studio`, `windows-pc`. The fleet list uses each machine's full name; everywhere else its short label, through `lib/machines.ts`.
- Surfaces: Discover, Library (with Free up space), Machines, Studio (when the server has a Duet Studio configured), Developer, Chat, Tasks, Downloads, Workspace settings.
- Studio drives the owner's Duet Studio video renders on the PC's 5090s and the Sparks. A running studio job holds the PC like a load does, and Machines shows the studio's ComfyUI and SeedVR2 activity.
- OpenCode and other LAN clients call the same models at the head's LAN gateway; Developer shows their traffic next to chat traffic.
- Loads take seconds to about ten minutes for the largest two-Spark models. A load, unload or profile change holds only its own machine; requests never lock the deck.
- A sibling native SwiftUI app (a separate repository) covers the same product. This record describes the web app.

## Capabilities and Constraints

- Downloads pin a Hugging Face revision, verify hashes, target one Spark, both, the Mac or the PC, pause, resume and delete partial files. GGUF discovery pairs vision projectors.
- Runtime profiles: Parallel requests 1 to 16 (default 4); context changes reload that machine's runtime; per-model defaults for temperature, top P, output limit, seed and reasoning.
- When a load needs memory, the owner picks which loaded models may unload. The dialog names the fewest that would make enough room. Nothing is preselected, and Cancel keeps both the loaded models and any unsent chat draft.
- Chat: durable encrypted conversations, Markdown with tables and Copy code, up to four images on vision profiles, Web tools (12 calls over 8 turns), sources and citations, a per-conversation queue with Send and Remove on held rows, live prompt progress, generation rate and context share.
- Developer: one dominant live generation rate, then dense facts, in-flight requests, a request log, a live request inspector, durable sessions with totals, and the OpenCode export.
- Free up space reviews the exact copy, recovered space and affected profiles before deleting; protected launchers stay read-only.
- Machines with power control offer Put to sleep and Wake up; Add a machine produces a checked configuration entry.
- No credential reaches the client bundle.
- Stack: vinext (Next-style) on Node in one container, React 19, Tailwind 4, shadcn on Base UI primitives, lucide icons. Playwright suites in `tests/` cover desktop Chrome and phone Chrome and WebKit, including Safari software-keyboard geometry; structural changes update them.

## Brand Commitments

- Name: Model Deck, with the Magazine mark, a fanned deck whose front card is coral, shared by web and iOS. See BRAND.md.
- Voice: plain and specific. Buttons name the action in sentence case. Errors say what happened and what to do next, with no exclamation marks. Meta text is written in words, never joined with "·". Estimated numbers are labelled as estimated; a missing value is shown as "—".
- The look is a Braun-style instrument panel shared with the native iOS app so both read as one product: slate body, white legends, one off-white signal, dark appearance only. Memory is written as numbers, never drawn as dot grilles, because a grille spends too much space on one reading. See DESIGN.md.

## Evidence on Hand

- All real content comes from the live server. `tests/fixtures.mjs` mirrors it for previews that never touch a fleet; `tests/mobile-server.mjs` serves those fixtures on port 4311.
- There are no marketing assets, testimonials or benchmarks, and none are needed.

## Product Principles

1. Truth over reassurance: show what the machines report, label estimates, and never imply progress that is not measured.
2. Machine first: every model, request and download says which machine it lives on, and one busy machine never blocks the others.
3. The phone is a full control surface, not a read-only companion.
4. Anything irreversible shows its exact target before it runs.
5. Live without noise: numbers update in place, and motion marks only what is actually running.

## Accessibility & Inclusion

Phone use is tested at 375 to 440 px wide, 956×440 landscape, and a 72 px compact viewport with the Safari software keyboard open; controls must stay inside the visible viewport and reachable by touch.
