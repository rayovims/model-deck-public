# Shared implementation contract

The original build contract, kept as a record; the code is authoritative where they differ. Native app `Ownlight`; iOS 17+; Swift 5 mode; bundle `$(BUNDLE_ID_PREFIX).ownlight` and signing team from the ignored `Config/Local.xcconfig`. No backend edits.

## Ownership

- Root: App entry, DeckStore, Theme/shared components, Connection/Chat/Activity screens, final integration/testing/docs.
- Core agent: `Sources/Core/Models.swift`, `APIClient.swift`, `DemoBackend.swift`, `KeychainStore.swift`, and `Tests/CoreTests.swift` only.
- Library agent: `Sources/Features/LibraryView.swift`, `DiscoverView.swift`, `ModelSettingsView.swift`, `DownloadsView.swift` only.
- Project/QA agent: `project.yml`, generated Xcode project, app Info/privacy/assets, `.gitignore`, `UITests/OwnlightUITests.swift`, helper scripts, and QA recommendations. Do not run simulator tests while root operates it; coordinate.

## Core API (exact names)

`JSONValue: Codable, Equatable, Sendable` enum: `.object([String: JSONValue])`, `.array([JSONValue])`, `.string(String)`, `.number(Double)`, `.bool(Bool)`, `.null`. Dictionary/string/number literal support useful.

`DeckAPI` final class (Sendable as needed) initialized `init(baseURL: URL, token: String, session: URLSession = .shared)` and `init(demo: DemoBackend)`. Async generic `func request<T: Decodable>(_ path: String, method: String = "GET", body: JSONValue? = nil) async throws -> T`; `func send(_ path: String, method: String = "POST", body: JSONValue? = nil) async throws`. Base URL is the HTTPS address the owner enters (no default is shipped); append exact relative allowed API path; allow query on hub reads. Block redirect, foreign/absolute paths, CRLF, traversal, credentials in URL. No logging keys/prompts. URLSession ephemeral preferred. Friendly errors expose HTTP status and useful message. Only GET retries at root discretion; NEVER auto-retry mutations.

`KeychainStore` static `save(_ token: String) throws`, `load() throws -> String?`, `delete() throws` using whenUnlockedThisDeviceOnly. No app-bundled token. `DemoBackend` actor with `init(scenario: String = "standard")`, fixture request transport compatible with DeckAPI; fully offline mutable workflows. Scenarios standard, locked, offline, long-text; unknown operations fail. Demo models use obvious fixture IDs and never real live operations.

DTO names (Codable, Identifiable where id exists, mutable properties, Equatable helpful), matching the web repository's `lib/deck-types.ts`: `DeckState`, `DeckModel` (= TS Model), `GenerationSettings` (also optional system/web), `ModelCapabilities`, `RuntimeSettings`, `Machine`, `Disk`, `ModelFile`, `Artifact`, `DeckDownload` (= Download), `DownloadTarget`, `DeckOperation`, `LoadProgress`, `HubModel`, `DownloadOption`, `HubRepository` (= Repository), `RequestTrace`, `PromptProgress`, `ChatSummary`, `ChatMessage`, `DeckChat` (= Chat). Engine/format/status strings stay strings for forward compatibility. Nullable fields optional, defaults for missing newly-added capability fields (`vision`, `tools`). Add `ChatsResponse { chats: [ChatSummary] }`, `RequestsResponse { requests: [RequestTrace]; retentionHours: Int? }`, `SearchResponse { models: [HubModel] }`. All numeric times Unix seconds as Double. Counts/context/bytes preferably Int, percentages/speed/memory Double (coordinate any differences). Profile `artifactId` optional. Inspect guard route shapes, not invented API. Allow future unknown response fields.

## Root Store/UI contract

`@Observable @MainActor final class DeckStore`, consumed with `@Environment(DeckStore.self)`. Properties: `state: DeckState?`, `chats: [ChatSummary]`, `chat: DeckChat?`, `traces: [RequestTrace]`, `selectedModelID: String`, `selectedTab: DeckTab` (cases chat, library, discover, activity), `isBusy: Bool`, `isRefreshing: Bool`, `isDemo: Bool`, `isConnected: Bool`, `errorMessage: String?`, `notice: String?`, `api: DeckAPI?`. Computed `models: [DeckModel]`, `canManage: Bool` (online + !locked + zero active requests + !busy + no loading), `canSend: Bool`, `selectedModel: DeckModel?`.

Methods: `refresh() async`; `perform(_ action: () async throws -> Void) async` (sets busy, catches error, refreshes); `modelAction(_ action: String, model: DeckModel) async` posts `models/{action}` with `{model:id}`; `startChat(modelID: String) async` selects or creates new chat then selects chat tab; `openChat(_ id: String) async`; `clearError()`. UI can guard `let api = store.api` then use `store.perform { try await api.send(...) }` for downloads/settings/etc. State polling root-only while foreground. Never treat UI guard as authoritative, always render conflict errors.

Shared components supplied by root: `DeckTheme.accent: Color` (orange), `DeckTheme.background: Color`, `DeckTheme.surface: Color`; `DeckCard<Content: View> { ... }`; `StatusBadge(_ text: String, color: Color = DeckTheme.accent)`; `EmptyState(title: String, message: String, symbol: String)`; `MetricView(title: String, value: String)`; `DeckFormat.bytes(Int?)`, `.tokens(Int?)`, `.duration(Double?)` (milliseconds), `.rate(Double?)`, `.status(String)`. Keep named status text concise.

Screens embed their own NavigationStack. Toolbar button `Connection` with gear supplied by root globally via root sheet; screens may omit it. Root persistent connection/demo/offline banner above tabs. Library card body NavigationLink to detail; identifiers `model-card-<id>`, detail load `load-model`, chat `chat-with-model`, model settings `model-settings`; Discover search `hub-search`, submit `search-hub`, repository rows `hub-result-<id>`, download button `download-model`; Downloads row pause/resume/cancel; every destructive action asks confirmation showing exact target. Agent UI can define additional components internally.

## Tests

Root launch args `--demo`, `--ui-testing`, `--scenario <standard|locked|offline|long-text>`, `--tab <chat|library|discover|activity>`, `--large-text` debug-only forced accessibility3. Default launch connection onboarding; `Explore demo` launches explicit offline demo. UI tests use only `--demo --ui-testing`, no production endpoints. Test flows native tab navigation, actual keyboard Send/Stop/Retry, chat persistence/reopen, model detail/settings, discover repository/download, pause/resume/cancel, confirmation cancellation/deletion on demo artifacts, locked/error states, all-screen text/control bounds, landscape and accessibility Dynamic Type. Use screenshot attachments. Root will run multiple dedicated simulators.
