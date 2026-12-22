# Model Deck for iOS

A native SwiftUI client for a [Model Deck](https://github.com/rayovims/model-deck-public) server: chat with any model loaded on the machines you own, load and unload models, download from Hugging Face, wake or sleep machines, and watch every request's generation rate, memory and GPU load from your iPhone or iPad.

The app is called Model Deck unless you give it another name; see `APP_DISPLAY_NAME` below.

![Machines on an open iPhone Duo, using demo data](docs/screenshots/open-machines.png)

## What you need

- A Model Deck server reachable over HTTPS, with its owner key. The server lives in the web repository's [`server/`](https://github.com/rayovims/model-deck-public/tree/main/server) folder; [AGENT-SETUP.md](https://github.com/rayovims/model-deck-public/blob/main/AGENT-SETUP.md) there covers installing it on your machines and exposing `/bridge/model-deck` behind TLS. Without a server you can still try every screen in the demo.
- Xcode 26.4 or later. The app targets iOS 17 and later, on iPhone and iPad, in portrait and landscape.
- An Apple Developer team to install on a device. The simulator needs none.
- [XcodeGen](https://github.com/yonaskolb/XcodeGen), only if you add files or change build settings. There are no third-party packages.

## Build with your own team

Signing comes from `Config/Base.xcconfig`, which ships a neutral `com.example` bundle prefix and no team, and then includes `Config/Local.xcconfig` if it exists. That file is ignored by Git.

```sh
cp Config/Local.xcconfig.example Config/Local.xcconfig
```

Set `DEVELOPMENT_TEAM` to your team ID and `BUNDLE_ID_PREFIX` to a reverse-DNS prefix you control. The app becomes `<prefix>.model-deck`, the Live Activity extension `<prefix>.model-deck.widgets`, and the test bundles `.tests` and `.uitests`. Open **ModelDeck.xcodeproj**, choose the **ModelDeck** scheme and your iPhone, and run. Xcode's automatic signing creates the provisioning profile; enable Developer Mode on the phone if it asks.

To show another name on the Home Screen, the Live Activity and every screen, set `APP_DISPLAY_NAME` in the same file. The author's own build, for example, adds:

```
APP_DISPLAY_NAME = Model Deck
```

`project.yml` is the source for the checked-in Xcode project. After adding files or changing build settings, run `xcodegen generate` and commit the regenerated project.

## Connect

The app ships no server address. On first launch, enter your server's address with its `/bridge/model-deck` path, for example `https://deck.example.com/bridge/model-deck`, and the owner key (`MODEL_DECK_API_KEY` on the server), then tap **Connect securely**. The address must use HTTPS and carry no user name, password, query or fragment.

The key is stored only in this device's Keychain under a service named after the bundle id, available while the device is unlocked and excluded from backups and device migration. No key is shipped in the app or this repository; move it to the phone with a secure method you already use. **Disconnect this iPhone** removes the saved key; it does not stop the server or delete chats.

If the app opens while offline, **Retry saved connection** reconnects to the saved server with the key already in the Keychain.

The app sends only the bearer key. It sends no Cloudflare Access headers, so a path behind an Access service-token policy refuses it; a tailnet-only address such as Tailscale Serve works while the phone is on the same tailnet.

## Demo

**Explore demo** on the connection screen opens a complete offline workspace backed by an in-process fixture server: two DGX Sparks, a Mac Studio and a Windows PC, with models, downloads, conversations, tasks and live requests. It needs no key, is labelled Demo on every management sheet, and resets on a fresh launch. Nothing leaves the device.

## What's included

On an open iPhone Duo and an iPad, each list stands beside what it opened; folding the phone keeps the selection, the scroll place and any draft.

- **Chat:** the home screen, under floating chrome: the menu, the model over its machine (which opens the picker), the conversation's settings, and a telemetry strip printing the generation rate with its recent trace, watts, temperature and GPU load from the machines the answering model runs on, with "—" for anything they do not report; the strip opens machine details, and a machine that is asleep is named in the thread with Wake up. The menu sheet holds the conversations under Today, Yesterday and Earlier with a title filter (delete with a swipe or a long press, with confirmation) and the other screens with a live reading each. Below that: models grouped by the machine that runs them, durable conversation history, generation and thinking settings, partial responses, Stop and Retry, a queued next message, up to four camera or library photos per message (fewer across a conversation when a vLLM profile sets its image limit), and web tools for capable models. Any number of conversations can talk to a loaded model at once. A reply may run up to 12 web calls over 8 tool turns; when that budget runs out the model is told through the last tool result and writes its answer from what it has. Replies render as Markdown with GitHub tables, task lists and fenced code with Copy code; links open only for public HTTP(S) addresses and images appear as links. Copy conversation puts the whole transcript on the clipboard. Each reply ends with its measured rate, tokens and first-token time. Selected photos are resized to at most 1536 pixels, re-encoded without camera or location metadata, and limited to 1 MiB each. Camera permission is requested only when taking a picture; captures are not saved to Photos, and no library-wide Photos access is requested.
- **Library:** profiles grouped by the machine that runs them, or by stage, with a name filter and a runtime filter, each with its machine and parallel setting, and Chat and Load or Unload beside every row. Unload asks first and names the machines it frees and how long the model takes to load again. A profile shows its typical load time and this session's requests, average generation and first token, per-model defaults, supported context editing, runtime profile creation, downloaded files and guarded storage management. Storage deletion shows the exact model copy, destination, space to reclaim and affected profiles before asking for confirmation; protected files cannot be deleted, preview tokens expire after five minutes, and the server revalidates every operation. Load, Unload, Model settings and storage deletion wait only while their own machine loads, unloads or runs a control operation. A GGUF held only by a Mac Studio, a Windows PC or a Linux PC gets its llama.cpp profile there; an NInfer artifact on a Windows PC gets an NInfer profile with its speculative decoder, KV cache, prefill and runtime switches, editable later in Model settings.
- **Loading Live Activity:** estimated model-load progress on the Lock Screen and Dynamic Island, with the model and machine. Updates continue for the finite background time iOS allows; after 15 seconds without an update the activity asks you to reopen the app. No credentials, server addresses or conversation content enter the activity payload.
- **Machines:** every machine the server reports, grouped the way models use them: a paired group with the models that need both machines, then each machine with its memory grille and figure, GPU load, power, temperature and free disk, the models that run only there and the downloads heading to it. Each group shows its requests in flight, today's requests and their average generation. A Windows or Linux PC with NVIDIA GPUs leads with its GPU memory. When a machine's registry entry carries Wake-on-LAN, it offers Put to sleep and Wake up; Put to sleep asks first when the machine holds loaded models or requests. A server with a machine registry also gets Add a machine, which produces a checked registry entry for a Mac Studio or a Windows PC to add to `machines` in `~/.config/model-deck/config.json` on the head; restart the Model Deck server afterwards, when no request is running.
- **Discover:** Hugging Face search, GGUF, Safetensors, MLX and NInfer choices, pinned revisions, the machines that already hold or are receiving a copy, a note when a choice carries a vision projector, and file sizes and destinations read from the machines that store models. Download progress, pause, resume, retry, cancel and partial-file cleanup stay on the server.
- **Tasks:** the server's optional orchestrator: assistant conversations and coding tasks with their projects, steps and results. A server without it leaves the screen saying so.
- **Activity:** the live generation rate across everything in flight, then requests and prompt progress, measured first-token and generation rates, errors, the machine each request ran on, durable sessions, payload previews, and an OpenCode export, either one model's entry or the whole configuration.
- **Create:** simple image and silent video generation with an installed model picker, prompt, size and seed. SD / SDXL produces images; LTX 2 produces videos with an optional starting image and duration. Durable history previews through the owner API, including video byte ranges. ComfyUI start/stop and unload controls sit beside queue counts, memory reservations and aggregate model/input/output storage. Comfy Studio remains in its own app and routes its managed work through Model Deck; no personal workflows are imported. The old Studio menu entry is removed. Setup and limits live in the server repository’s `server/COMFY.md`.

The server is authoritative for admission, loads and execution. When it locks model changes after a failed cleanup, Activity says why and offers Resume recovery, which asks first: the server unloads every model and checks memory before it reopens. The app disables the controls of a machine that is busy with a load or control operation and shows the server's rejections. Loading progress based on historical timings is labelled estimated, and missing readings show as unavailable. iOS may suspend the app in the background; server-side downloads and generation continue, and polling catches up when you return.

A read token for gated Hugging Face models and a Brave Search API key for web tools can be saved to your server from Connection. Older servers without storage management show an update-needed message.

## Security of the API client

The client talks only to the address you entered, over HTTPS, with the owner key as a bearer token. It refuses redirects, cookies, disk caching, absolute or foreign paths, path traversal and any operation outside its allowlist. It never retries a mutation automatically; after an interrupted operation, refresh the authoritative state before trying again. To report a vulnerability, see [SECURITY.md](SECURITY.md).

## Tests

```sh
./scripts/build.sh
./scripts/test.sh --unit-only
./scripts/test.sh --ui-only
```

Without `DESTINATION`, `scripts/test.sh` creates or reuses a simulator named **Model Deck Tests** on the newest installed iOS runtime and seeds the app icon into its Photos library so the photo picker test is repeatable. To pick a device, pass `DESTINATION='platform=iOS Simulator,id=<udid>'`. The full UI suite takes about 25 minutes.

Tests use an in-process offline backend and never contact a server. The test host never loads a saved key. UI tests launch `--demo --ui-testing`, drive the real native controls and keyboard, and attach screenshots. Debug builds also accept `--scenario long-text|locked|offline|parallel|asleep|loading`, `--large-text`, `--small-text` and `--gallery` (every instrument in every state) for repeatable layout checks; Release builds ignore demo launch arguments.

## Project layout

- `Sources/App`: app lifecycle, root navigation, icon, fonts and privacy manifest.
- `Sources/Core`: wire types, the scoped HTTPS client, Keychain, state and the offline demo backend.
- `Sources/Features`: screens and management sheets.
- `Sources/Support`: theme and type, the instruments, adaptive components, formatting, photo preparation, the fleet helper and the Markdown renderer.
- `Widgets`: the model-loading Live Activity extension.
- `Tests`, `UITests`: data, security and state tests, and native interaction and layout tests.
- `Config`: shared build settings and the template for your `Local.xcconfig`.

[DESIGN.md](DESIGN.md) describes the visual system, [PRODUCT.md](PRODUCT.md) the product, and [AGENTS.md](AGENTS.md) the rules for changing screens. See [CONTRIBUTING.md](CONTRIBUTING.md) before opening a pull request.

## Licence

MIT; see [LICENSE](LICENSE). Space Grotesk and Space Mono ship in `Sources/App/Fonts` under the SIL Open Font License.
