# Product

<!-- impeccable:product-schema 1 -->

## Platform

ios

## Users

One owner running a private fleet of AI machines at home, such as two NVIDIA DGX Sparks that work as a pair, a Mac Studio and a Windows desktop with NVIDIA GPUs. On the iPhone the owner is mostly chatting with a model loaded on that hardware, usually in low light. Secondary jobs: checking or waking machines, loading and unloading models, downloading from Hugging Face, and watching requests from coding agents such as OpenCode.

## Product Purpose

Model Deck for iOS is the native owner client for a Model Deck server. It chats with any loaded model on any machine, manages which models are in memory, downloads models, and shows the fleet's requests and measurements. Success means chatting from the phone feels finished and fluid while making it obvious, at a glance, which machine is answering and how fast.

## Positioning

Every reply is produced on hardware the owner can see. The machine, its live generation rate, its memory and GPU load belong to the conversation itself rather than to a separate admin screen, which no hosted chat app can truthfully show.

## Operating Context

- Server: whatever HTTPS address the owner enters; the app ships none. The owner key lives only in the iOS Keychain.
- Machines come from the server's state and registry: for example a Spark pair (one admission lane), a Mac Studio (MLX), and a Windows PC (llama.cpp through its own llama-swap, with Wake-on-LAN wake and sleep). Labels come from `Fleet`.
- Behaviour mirrors the web client in the [web repository](https://github.com/rayovims/model-deck-public), which also holds the server.
- Chat: queued next message, up to four images, web tools with a bounded budget, Markdown replies, Stop and Retry, per-chat generation settings.
- Tasks: the orchestration service's assistant conversations and coding tasks (Hermes agents on the head machine), reachable from the menu beside Library, Machines, Discover and Activity.
- Photos can come from the library or the native camera. Conversations are deleted from the menu with a swipe or a long press, always with confirmation.
- Model loads appear in a Live Activity on the Lock Screen and Dynamic Island. Progress is estimated by the server, and stale readings ask the owner to reopen the app.
- Activity: requests in flight, prompt progress, measured first-token time and generation rate, durable sessions, payload previews, OpenCode export.

## Capabilities and Constraints

- Native SwiftUI, iOS 17 and later, iPhone and iPad, no third-party packages; the XcodeGen project is checked in.
- The offline demo stays complete and clearly labelled.
- The server is authoritative for admission, loads and leases; the app disables conflicting controls and shows the server's rejections.
- No invented measurements: a missing reading shows as unavailable; load progress from history is labelled estimated.
- Personal requests are unrestricted; a load, unload or control operation holds only its own machine's lane.

## Brand Commitments

- The product is Model Deck. `APP_DISPLAY_NAME` controls its display name. The shared mark is the Magazine: a stack of models with the loaded one at the front, in coral. The native app uses slate black, off-white legends and actions, Space Grotesk and Space Mono, floating system chrome, and a menu sheet. Existing installations can retain their bundle identity and Keychain through `APP_BUNDLE_SUFFIX`; see the public migration guide.
- Machine names come from the server (the demo uses "Spark 1", "Spark 2", "M3 Ultra" and "Dual 5090"). Never "head", "worker" or registry ids in visible text.
- Voice: plain and specific, sentence case, buttons name the action, errors say what happened and what to do next.
- Dark appearance only.

## Evidence on Hand

- Real figures come only from the live server. Demo fixtures are labelled Demo and must not be presented as measurements.
- Do not fabricate benchmarks, speeds or screenshots of real hardware.

## Product Principles

1. The hardware is in the conversation: while a reply runs, its tokens per second, its machine and that machine's load are visible without a tap.
2. State at a glance: what is loaded, awake, busy or asleep never hides behind navigation.
3. Native first: navigation, gestures, sheets and controls behave the way an iPhone user expects.
4. Scan, don't squint: one dominant figure per view, supporting detail demoted but legible.
5. Finesse is a requirement: spacing, type and motion are finished, never clunky.

## Accessibility & Inclusion

Dynamic Type through accessibility sizes, 44-point targets, VoiceOver labels for live figures, and Reduce Motion honoured.
