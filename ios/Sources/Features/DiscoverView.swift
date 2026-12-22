import SwiftUI

struct DiscoverView: View {
    @Environment(DeckStore.self) private var store
    @Environment(\.dynamicTypeSize) private var typeSize
    @State private var query = ""
    @State private var format = "gguf"
    @State private var results: [HubModel] = []
    /// The query that produced `results`, so the heading stays true while the field changes.
    @State private var resultsQuery = ""
    @State private var isSearching = false
    @State private var hasSearched = false
    @State private var searchError: String?
    @State private var searchSequence = 0
    @State private var searchTask: Task<Void, Never>?
    @State private var showDownloads = false
    @Environment(\.deckPane) private var pane
    @State private var routed = false
    @FocusState private var searchFocused: Bool

    var body: some View {
        NavigationStack(path: store.path(\.repository, in: pane)) {
            ScrollView {
                VStack(alignment: .leading, spacing: 22) {
                    searchField
                    if !transfers.isEmpty || !stopped.isEmpty { downloadsSection }
                    resultsSection
                }
                .padding(.horizontal, 16)
                .padding(.top, 16)
                .padding(.bottom, 40)
                .frame(maxWidth: 760, alignment: .leading)
                .frame(maxWidth: .infinity)
            }
            .scrollDismissesKeyboard(.interactively)
            .background(DeckTheme.background)
            .screenChrome { chrome }
            .onChange(of: query) { _, text in
                // Clearing the field goes back to the popular models.
                if text.isEmpty && !resultsQuery.isEmpty { runSearch() }
            }
            .navigationDestination(for: String.self) { RepositoryDestination(id: $0) }
            .onChange(of: store.downloadStarted) { _, _ in showDownloads = true }
            .onChange(of: results.first?.id) { _, first in store.open.foundRepository = first }
            .sheet(isPresented: $showDownloads) { DownloadsView() }
            .task(id: store.api.map { ObjectIdentifier($0) }) {
                searchTask?.cancel()
                results = []
                resultsQuery = ""
                hasSearched = false
                searchError = nil
                if store.isConnected { await search() }
                openScreenshotRoute()
            }
            .onChange(of: format) { _, _ in beginSearch() }
        }
    }

    /// Screenshot helpers, as the store's `--chat` and `--menu`: start on a
    /// repository's files or with the Downloads sheet open.
    private func openScreenshotRoute() {
        #if DEBUG
        let arguments = ProcessInfo.processInfo.arguments
        guard !routed, store.isConnected, arguments.contains("--demo") else { return }
        routed = true
        if let index = arguments.firstIndex(of: "--repository"), index + 1 < arguments.count { store.open.repository = [arguments[index + 1]] }
        if arguments.contains("--downloads") { showDownloads = true }
        #endif
    }

    // MARK: Chrome

    /// The menu, the screen over its source, and Downloads, which carries a signal
    /// dot while a transfer is in progress.
    private var chrome: some View {
        ScreenChrome(title: ScreenTitlePill(title: "Discover", detail: "Hugging Face", identifier: "screen-title-discover")) {
            Button { showDownloads = true } label: { Label("Downloads", systemImage: "arrow.down.circle") }
                .buttonStyle(.deckGlass)
                .overlay(alignment: .topTrailing) {
                    if !transfers.isEmpty {
                        Circle().fill(DeckTheme.accent).frame(width: 7, height: 7).padding(6)
                            .allowsHitTesting(false)
                            .accessibilityHidden(true)
                    }
                }
                .accessibilityValue(transfers.isEmpty ? "" : "\(transfers.count) in progress")
                .accessibilityIdentifier("open-downloads")
        }
    }

    // MARK: Search

    /// The web's format choices, each naming the runtime it serves.
    private var formatOptions: [(value: String, label: String)] {
        ["gguf", "safetensors", "mlx", "ninfer"].map { ($0, formatWords($0, fleet: store.fleet)) } + [("all", "All formats")]
    }

    private var chosenFormat: String { formatOptions.first { $0.value == format }?.label ?? format }

    /// Under the accessibility sizes the format choice drops below the capsule,
    /// so the field keeps its width.
    @ViewBuilder private var searchField: some View {
        if typeSize.isAccessibilitySize {
            VStack(alignment: .leading, spacing: 8) {
                searchCapsule
                // Centred, not on baselines: the menu does not pass its label's baseline up.
                HStack(alignment: .center, spacing: 8) {
                    Text("Format").font(.deck(.subheadline)).foregroundStyle(DeckTheme.muted)
                    formatMenu
                }
                .padding(.horizontal, 4)
            }
        } else {
            searchCapsule
        }
    }

    private var searchCapsule: some View {
        HStack(alignment: .center, spacing: 10) {
            Image(systemName: "magnifyingglass").font(.system(size: 17, weight: .medium))
                .foregroundStyle(DeckTheme.muted).accessibilityHidden(true)
            TextField("Search Hugging Face", text: $query, prompt: Text("Search Hugging Face").foregroundStyle(DeckTheme.muted))
                .font(.deck(.body))
                .foregroundStyle(DeckTheme.text)
                .tint(DeckTheme.accent)
                .textInputAutocapitalization(.never)
                .autocorrectionDisabled()
                .submitLabel(.search)
                .focused($searchFocused)
                .onSubmit { beginSearch() }
                .frame(minHeight: 44)
                .accessibilityLabel("Search Hugging Face")
                .accessibilityIdentifier("hub-search")
            if !query.isEmpty {
                Button { query = "" } label: {
                    Image(systemName: "xmark.circle.fill").font(.system(size: 17))
                        .foregroundStyle(DeckTheme.muted)
                        .frame(width: 36, height: 44)
                        .contentShape(Rectangle())
                }
                .buttonStyle(PressDimStyle())
                .accessibilityLabel("Clear search")
                .accessibilityIdentifier("hub-search-clear")
            }
            if !typeSize.isAccessibilitySize { formatMenu }
        }
        .padding(.leading, 16)
        .padding(.trailing, typeSize.isAccessibilitySize ? 16 : 14)
        .frame(minHeight: 48)
        .background(DeckTheme.surface, in: Capsule())
        .overlay { Capsule().strokeBorder(DeckTheme.border, lineWidth: 0.5) }
    }

    /// Four long labels do not fit a segmented control on a phone, so the format
    /// sits in a menu that shows the short name.
    private var formatMenu: some View {
        Menu {
            Picker("Model format", selection: $format) {
                ForEach(formatOptions, id: \.value) { option in
                    Text(option.label).tag(option.value)
                }
            }
        } label: {
            HStack(alignment: .center, spacing: 5) {
                Text(format == "all" ? "All formats" : formatLabel(format)).font(.deck(.subheadline, .medium))
                Image(systemName: "chevron.down").font(.system(size: 10, weight: .semibold)).accessibilityHidden(true)
            }
            .foregroundStyle(DeckTheme.accent)
            .lineLimit(1)
            .padding(.leading, 4)
            .frame(minHeight: 44)
            .contentShape(Rectangle())
        }
        .accessibilityLabel("Model format")
        .accessibilityValue(chosenFormat)
        .accessibilityIdentifier("hub-format")
    }

    // MARK: Downloads

    private var downloads: [DeckDownload] { store.state?.downloads ?? [] }
    private var transfers: [DeckDownload] {
        downloads.filter { LiveMetrics.activeStatus($0.status) }.sorted { $0.createdAt > $1.createdAt }
    }
    private var stopped: [DeckDownload] { downloads.filter { ["paused", "failed"].contains($0.status) } }

    private var downloadsSection: some View {
        let failed = stopped.filter { $0.status == "failed" }.count
        let paused = stopped.count - failed
        return VStack(alignment: .leading, spacing: 8) {
            ScreenSection("Downloads", detail: transfers.isEmpty ? "\(stopped.count) stopped" : "\(transfers.count) in progress")
            DeckGroup {
                ForEach(Array(transfers.enumerated()), id: \.element.id) { index, job in
                    Button { showDownloads = true } label: {
                        VStack(alignment: .leading, spacing: 0) {
                            TransferProgress(job: job)
                                .padding(.horizontal, 16)
                                .padding(.vertical, 12)
                            if index < transfers.count - 1 || !stopped.isEmpty { DeckRule() }
                        }
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.deckPressedRow)
                    .accessibilityHint("Opens Downloads")
                    .accessibilityIdentifier("discover-download-\(job.id)")
                }
                if !stopped.isEmpty {
                    Button { showDownloads = true } label: {
                        DeckRow(DeckFormat.count(stopped.count, "stopped download", "stopped downloads"),
                                detail: [failed > 0 ? "\(failed) failed" : nil, paused > 0 ? "\(paused) paused" : nil]
                                    .compactMap { $0 }.joined(separator: ", ") + ". Partial files are kept for resuming.",
                                mark: failed > 0 ? .unavailable : .idle, divider: false, chevron: false)
                    }
                    .buttonStyle(.deckPressedRow)
                    .accessibilityHint("Opens Downloads")
                    .accessibilityIdentifier("discover-downloads-stopped")
                }
            }
        }
    }

    // MARK: Results

    private var resultsDetail: String {
        if isSearching { return "Searching…" }
        return format == "all" ? "All formats" : formatWords(format, fleet: store.fleet)
    }

    private var resultsSection: some View {
        VStack(alignment: .leading, spacing: 8) {
            if let searchError {
                HubErrorPanel(message: searchError, retryTitle: "Search again", retryIdentifier: "search-hub") { beginSearch() }
            } else if isSearching && results.isEmpty {
                ProgressView("Searching Hugging Face…")
                    .tint(DeckTheme.muted)
                    .foregroundStyle(DeckTheme.muted)
                    .frame(maxWidth: .infinity, minHeight: 160)
            } else if results.isEmpty && hasSearched {
                EmptyState(title: "No matching models", message: "Try a shorter model name or switch the download format.", symbol: "magnifyingglass")
            } else if !store.isConnected {
                EmptyState(title: "Connect to discover models", message: "Connect your \(Brand.name) server to search Hugging Face and inspect available files.", symbol: "network")
            } else if !results.isEmpty {
                ScreenSection(resultsQuery.isEmpty ? "Popular models" : "Search results", detail: resultsDetail)
                DeckGroup {
                    ForEach(Array(results.enumerated()), id: \.element.id) { index, model in
                        Button { store.open.repository = [model.id] } label: {
                            HubResultRow(model: model,
                                         formats: model.formats.map { formatWords($0, fleet: store.fleet) }.joined(separator: " and "),
                                         divider: index < results.count - 1)
                        }
                        .buttonStyle(.deckPressedRow)
                        .openedRow(pane == .list && store.shownRepository == model.id)
                        .accessibilityIdentifier("hub-result-\(model.id)")
                    }
                }
            }
            Text("Search by name or paste a repository URL. Every download is verified against Hugging Face checksums.")
                .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                .fixedSize(horizontal: false, vertical: true)
                .padding(.horizontal, 4)
                .padding(.top, 2)
        }
    }

    private func beginSearch() {
        searchFocused = false
        runSearch()
    }

    private func runSearch() {
        searchTask?.cancel()
        searchTask = Task { await search() }
    }

    private func search() async {
        searchSequence += 1
        let sequence = searchSequence
        defer { if sequence == searchSequence { isSearching = false } }
        guard let api = store.api else { return }
        let searchQuery = query.trimmingCharacters(in: .whitespacesAndNewlines)
        guard searchQuery.count <= 300 else { searchError = "Keep your search to 300 characters or fewer."; return }
        let currentFormat = format
        isSearching = true
        searchError = nil
        do {
            let response: SearchResponse = try await api.request(hubQueryPath("hub/search", values: [("q", searchQuery), ("format", currentFormat)]))
            guard api === store.api, sequence == searchSequence, !Task.isCancelled else { return }
            results = response.models
            resultsQuery = searchQuery
            hasSearched = true
        } catch {
            guard api === store.api, sequence == searchSequence, !Task.isCancelled else { return }
            searchError = error.localizedDescription
            hasSearched = true
        }
    }
}

/// A repository: its id over its popularity and formats, the size when the
/// summary reports one, and a chevron into its files.
private struct HubResultRow: View {
    @Environment(\.dynamicTypeSize) private var typeSize
    let model: HubModel
    /// The repository's formats in words, such as "GGUF for llama.cpp".
    let formats: String
    let divider: Bool

    private var facts: String {
        var parts = ["\(DeckFormat.tokens(model.downloads)) downloads"]
        if !formats.isEmpty { parts.append(formats) }
        if model.gated { parts.append("access required") }
        return parts.joined(separator: " · ")
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            let layout = typeSize.isAccessibilitySize
                ? AnyLayout(VStackLayout(alignment: .leading, spacing: 8))
                : AnyLayout(HStackLayout(alignment: .center, spacing: 12))
            HStack(alignment: .center, spacing: 12) {
                layout {
                    VStack(alignment: .leading, spacing: 3) {
                        Text(model.id).font(.deck(.callout, .semibold)).foregroundStyle(DeckTheme.text)
                            .lineLimit(typeSize.isAccessibilitySize ? nil : 2)
                        Text(facts).font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                            .lineLimit(typeSize.isAccessibilitySize ? nil : 1)
                    }
                    .fixedSize(horizontal: false, vertical: true)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    // The search summary carries no size; the repository screen reads it from the files.
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                Image(systemName: "chevron.right").font(.system(size: 13, weight: .medium))
                    .foregroundStyle(DeckTheme.muted).accessibilityHidden(true)
            }
            .padding(.horizontal, 16).padding(.vertical, 12)
            .frame(minHeight: 44)
            if divider { DeckRule() }
        }
        .contentShape(Rectangle())
        .accessibilityElement(children: .combine)
        .accessibilityLabel("\(model.id), \(facts)")
    }
}

struct RepositoryDestination: View {
    @Environment(DeckStore.self) private var store
    let id: String
    var body: some View {
        HubRepositoryView(repositoryID: id) {
            store.open.repository = []
            store.downloadStarted += 1
        }
    }
}

private struct HubRepositoryView: View {
    @Environment(DeckStore.self) private var store
    let repositoryID: String
    let onDownload: () -> Void
    @State private var repository: HubRepository?
    @State private var isLoading = false
    @State private var error: String?
    @State private var optionID = ""
    @State private var destination = "head"
    @State private var starting = false

    private var selectedOption: DownloadOption? { repository?.options.first { $0.id == optionID } }
    private var fleet: Fleet { store.fleet }
    /// Every machine with a disk can take a copy; a pair with disks on every
    /// member can take one on each.
    private var stores: [FleetMachine] { fleet.machines.filter { $0.disk != nil } }
    private var pair: FleetGroup? {
        fleet.groups.first { group in group.members.allSatisfy { id in stores.contains { $0.id == id } } }
    }
    private struct Target: Identifiable {
        let id: String
        let title: String
        let subtitle: String
        let machines: [FleetMachine]
    }
    private var targets: [Target] {
        stores.flatMap { machine -> [Target] in
            var list = [Target(id: machine.id, title: machine.label, subtitle: subtitle(machine), machines: [machine])]
            if let pair, machine.id == pair.members.last {
                list.append(Target(id: "both", title: DeckFormat.sentenceCase(fleet.destinationLabel(pair.members)),
                                   subtitle: "A copy on each \(pair.id == Fleet.sparkPair.id ? "Spark" : "machine")",
                                   machines: stores.filter { pair.members.contains($0.id) }))
            }
            return list
        }
    }
    private var chosen: Target? { targets.first { $0.id == destination } }
    private var disks: [Disk] { chosen?.machines.compactMap(\.disk) ?? [] }
    private var offline: [FleetMachine] { chosen?.machines.filter { $0.disk?.online == false } ?? [] }
    private var macDefault: String? {
        let macs = stores.filter { $0.kind == .macStudio }
        // An offline Mac stays the MLX default so the owner is told to wake it.
        return (macs.first { $0.online } ?? macs.first)?.id
    }
    /// An NInfer artifact goes to a machine whose guard reports the NInfer runtime.
    private var ninferDefault: String? { stores.first { $0.telemetry?.engines?.contains("ninfer") == true }?.id }
    private var destinationProblem: String? {
        guard let option = selectedOption else { return nil }
        guard chosen != nil, !disks.isEmpty else { return "Storage information for this destination is unavailable. Refresh and try again." }
        if !offline.isEmpty {
            // A machine with power control reads asleep or waking up, as it does in
            // Machines and in the destination row above, never simply offline.
            let names = offline.map(\.label).joined(separator: " and ")
            let plural = offline.count > 1
            let states = offline.map { $0.power?.state }
            if states.allSatisfy({ $0 == "waking" }) {
                return names + (plural ? " are" : " is") + " waking up. The download can start once "
                    + (plural ? "they are" : "it is") + " online."
            }
            if states.allSatisfy({ $0 == "asleep" || $0 == "sleeping" }) {
                return names + (plural ? " are asleep. Wake them" : " is asleep. Wake it")
                    + " in Machines or choose another destination."
            }
            return names + (plural ? " are offline. Wake them" : " is offline. Wake it") + " or choose another destination."
        }
        for disk in disks {
            let available = max(0, disk.free - disk.reserved)
            if available < option.size || available - option.size < 8 * 1_024 * 1_024 * 1_024 {
                return "\(fleet.label(disk.id)) needs more free space for this download and its 8 GiB reserve."
            }
        }
        return nil
    }

    private func subtitle(_ machine: FleetMachine) -> String {
        if !machine.standalone { return "Stores copies for two-machine models" }
        return runtimes(machine).map { "Runs \($0.words) profiles" } ?? "Stores model copies"
    }

    /// The runtimes a machine's profiles use: the Sparks run llama.cpp and vLLM,
    /// any other machine what its guard reports, and a Mac without a report MLX.
    private func runtimes(_ machine: FleetMachine) -> (words: String, engines: [String])? {
        if machine.kind == .dgxSpark { return ("llama.cpp and vLLM", ["llama.cpp", "vllm"]) }
        if let engines = machine.telemetry?.engines, !engines.isEmpty {
            return (engines.map(libraryEngineName).joined(separator: " and "), engines)
        }
        return machine.kind == .macStudio ? ("MLX", ["mlx"]) : nil
    }

    private var destinationNote: String? {
        guard let chosen else { return nil }
        let machines = chosen.machines
        if machines.count > 1 {
            return machines.map(\.label).joined(separator: " and ") + " each keep a copy, which two-machine profiles need."
        }
        guard let machine = machines.first else { return nil }
        if !machine.standalone {
            return machine.label + " stores copies for two-machine models. New single-machine profiles need the files on the machine that runs them."
        }
        guard let runtimes = runtimes(machine) else { return nil }
        let format = selectedOption?.format
        let mismatch = format.map { !runtimes.engines.contains(libraryEngine(for: $0)) } ?? false
        return machine.label + " runs " + runtimes.words + " profiles."
            + (mismatch ? " \(formatLabel(format ?? "")) files stored there are storage only." : "")
    }
    private var requiresHubAccess: Bool { repository?.summary.gated == true && store.state?.hasHubToken != true }

    /// The space a single-machine destination has for a copy, or why it has none.
    private func space(_ target: Target) -> String? {
        guard target.machines.count == 1, let machine = target.machines.first, let disk = machine.disk else { return nil }
        if disk.online { return "\(DeckFormat.bytes(max(0, disk.free - disk.reserved))) free" }
        return machine.power?.isAsleep == true ? "Asleep" : "Offline"
    }

    private func mark(_ target: Target) -> StateMark.Form {
        if target.machines.allSatisfy({ $0.disk?.online ?? $0.online }) { return .live }
        return target.machines.contains { $0.power?.isChanging == true } ? .changing : .idle
    }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 22) {
                VStack(alignment: .leading, spacing: 4) {
                    let name = repositoryID.split(separator: "/").dropFirst().map(String.init).joined(separator: "/")
                    Text(name.isEmpty ? repositoryID : name)
                        .font(.deck(.title2, .semibold))
                        .foregroundStyle(DeckTheme.text)
                    Text(repositoryID.split(separator: "/").first.map(String.init) ?? repositoryID)
                        .font(.deck(.subheadline))
                        .foregroundStyle(DeckTheme.muted)
                }
                .fixedSize(horizontal: false, vertical: true)
                .padding(.horizontal, 4)
                .accessibilityElement(children: .combine)
                .accessibilityAddTraits(.isHeader)

                if isLoading && repository == nil {
                    ProgressView("Inspecting files and checksums…")
                        .tint(DeckTheme.muted)
                        .foregroundStyle(DeckTheme.muted)
                        .frame(maxWidth: .infinity, minHeight: 180)
                }
                if let error {
                    HubErrorPanel(message: error, retryTitle: "Inspect files again", retryIdentifier: "inspect-repository") { Task { await inspect() } }
                }
                if let repository {
                    factsSection(repository)
                    if repository.options.isEmpty {
                        EmptyState(title: "No supported model files", message: "Choose GGUF weights, an official NInfer artifact, an MLX snapshot, or safetensors with config.json.", symbol: "doc.text.magnifyingglass")
                    } else {
                        optionsSection(repository.options)
                        destinationSection
                        downloadSection
                    }
                }
            }
            .padding(.horizontal, 16)
            .padding(.top, 12)
            .padding(.bottom, 40)
            .frame(maxWidth: 720, alignment: .leading)
            .frame(maxWidth: .infinity)
        }
        .background(DeckTheme.background)
        .navigationTitle("Model files")
        .navigationBarTitleDisplayMode(.inline)
        .deckNavigationBar()
        .task(id: repositoryID) { await inspect() }
        .refreshable { await inspect(); await store.refresh() }
    }

    private func factsSection(_ repository: HubRepository) -> some View {
        let summary = repository.summary
        let license = summary.license.flatMap { $0.isEmpty ? nil : $0 }
        let link = hubRepositoryURL(repository.repo)
        let access = summary.private ? "Private" : summary.gated ? (store.state?.hasHubToken == true ? "Gated, uses your saved token" : "Gated, no token saved") : "Public"
        return VStack(alignment: .leading, spacing: 8) {
            ScreenSection("Repository", detail: "\(DeckFormat.tokens(summary.downloads)) downloads")
            DeckGroup {
                DeckFactRow("Revision", value: String(repository.revision.prefix(8)), identifier: true)
                DeckFactRow("License", value: license ?? "—")
                DeckFactRow("Access", value: access)
                DeckFactRow("Already on", value: store.state.flatMap { repositoryCopyPlace($0, repo: repository.repo, fleet: fleet) } ?? "Nowhere yet",
                            divider: link != nil)
                if let link {
                    Link(destination: link) {
                        HStack(alignment: .firstTextBaseline, spacing: 12) {
                            Text("View on Hugging Face").font(.deck(.callout, .semibold))
                            Spacer(minLength: 0)
                            Image(systemName: "arrow.up.right").font(.system(size: 13, weight: .semibold)).accessibilityHidden(true)
                        }
                        .foregroundStyle(DeckTheme.accent)
                        .padding(.horizontal, 16)
                        .frame(maxWidth: .infinity, minHeight: 48, alignment: .leading)
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.deckPressedRow)
                }
            }
        }
    }

    private func optionsSection(_ options: [DownloadOption]) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            ScreenSection("Choose model files", detail: DeckFormat.count(options.count, "option", "options"))
            if options.contains(where: { $0.id.contains("::vision:") }) {
                Text("A choice with a vision projector lets the model read images in chat. Without one it reads text only.")
                    .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                    .fixedSize(horizontal: false, vertical: true)
                    .padding(.horizontal, 4)
            }
            DeckGroup {
                ForEach(Array(options.enumerated()), id: \.element.id) { index, option in
                    let selected = optionID == option.id
                    Button { optionID = option.id } label: {
                        DeckRow(option.label,
                                detail: "\(DeckFormat.count(option.fileCount, "file", "files")) · \(formatWords(option.format, fleet: fleet))",
                                divider: index < options.count - 1, chevron: false, trailing: {
                            HStack(alignment: .center, spacing: 12) {
                                Text(DeckFormat.bytes(option.size)).font(.deckMono(.caption)).foregroundStyle(DeckTheme.muted)
                                RadioMark(selected: selected)
                            }
                        })
                        .background(selected ? DeckTheme.selection : Color.clear)
                    }
                    .buttonStyle(.deckPressedRow)
                    .disabled(starting)
                    .accessibilityLabel("\(option.label), \(DeckFormat.bytes(option.size)), \(option.fileCount) files")
                    .accessibilityAddTraits(selected ? .isSelected : [])
                    .accessibilityIdentifier("download-option-\(option.id)")
                }
            }
        }
    }

    private var destinationSection: some View {
        VStack(alignment: .leading, spacing: 8) {
            ScreenSection("Destination", detail: "\(DeckFormat.bytes(selectedOption?.size)) needed")
            DeckGroup {
                ForEach(Array(targets.enumerated()), id: \.element.id) { index, target in
                    let selected = destination == target.id
                    Button { destination = target.id } label: {
                        DeckRow(target.title, detail: target.subtitle, mark: mark(target),
                                divider: index < targets.count - 1, chevron: false, trailing: {
                            HStack(alignment: .center, spacing: 12) {
                                if let space = space(target) {
                                    Text(space).font(.deckMono(.caption)).foregroundStyle(DeckTheme.muted)
                                        .fixedSize(horizontal: false, vertical: true)
                                }
                                RadioMark(selected: selected)
                            }
                        })
                        .background(selected ? DeckTheme.selection : Color.clear)
                    }
                    .buttonStyle(.deckPressedRow)
                    .disabled(starting)
                    .accessibilityLabel([target.title, target.subtitle, space(target)].compactMap { $0 }.joined(separator: ", "))
                    .accessibilityAddTraits(selected ? .isSelected : [])
                    .accessibilityIdentifier("download-destination-\(target.id)")
                }
            }
            if let destinationNote {
                Text(destinationNote).font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                    .fixedSize(horizontal: false, vertical: true)
                    .padding(.horizontal, 4)
            }
        }
        .onChange(of: selectedOption?.format, initial: true) { _, format in
            guard format != nil else { return }
            destination = format == "ninfer" ? (ninferDefault ?? "head") : format == "mlx" ? (macDefault ?? "head") : "head"
        }
    }

    private var downloadSection: some View {
        let reading = "\(DeckFormat.bytes(selectedOption?.size)) to \(chosen?.title ?? "—")"
        let promise = store.state?.locked == true ? "queued until the machines are available" : "verified against Hugging Face checksums"
        return VStack(alignment: .leading, spacing: 8) {
            if let destinationProblem {
                Label(destinationProblem, systemImage: "exclamationmark.circle")
                    .font(.deck(.footnote))
                    .foregroundStyle(DeckTheme.error)
                    .fixedSize(horizontal: false, vertical: true)
                    .padding(.horizontal, 4)
            }
            if requiresHubAccess {
                Label("This repository requires access. Add an authorized Hugging Face token in your server settings before downloading.", systemImage: "lock")
                    .font(.deck(.footnote))
                    .foregroundStyle(DeckTheme.muted)
                    .fixedSize(horizontal: false, vertical: true)
                    .padding(.horizontal, 4)
            }
            Button { Task { await download() } } label: {
                Text(starting ? "Adding…" : "Download").frame(maxWidth: .infinity)
            }
            .buttonStyle(.deckProminent)
            .disabled(starting || selectedOption == nil || destinationProblem != nil || requiresHubAccess || !store.isConnected || !store.isReachable || store.state?.online != true || store.isBusy)
            .accessibilityLabel(starting ? "Adding download" : "Download \(DeckFormat.bytes(selectedOption?.size)) to \(chosen?.title ?? "no destination")")
            .accessibilityIdentifier("download-model")
            Text("\(reading), \(promise). Loading a model is a separate step in Library.")
                .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                .fixedSize(horizontal: false, vertical: true)
                .padding(.horizontal, 4)
        }
    }

    private func inspect() async {
        guard let api = store.api, !isLoading else { return }
        isLoading = true
        error = nil
        defer { isLoading = false }
        do {
            let response: HubRepository = try await api.request(hubQueryPath("hub/repository", values: [("repo", repositoryID)]))
            guard api === store.api, !Task.isCancelled else { return }
            repository = response
            if !response.options.contains(where: { $0.id == optionID }) { optionID = response.options.first?.id ?? "" }
        } catch {
            if api === store.api, !Task.isCancelled { self.error = error.localizedDescription }
        }
    }

    private func download() async {
        guard let api = store.api, let repository, let option = selectedOption, destinationProblem == nil, !requiresHubAccess else { return }
        starting = true
        error = nil
        var succeeded = false
        await store.perform {
            try await api.send("downloads", body: .object([
                "repo": .string(repository.repo), "revision": .string(repository.revision),
                "option": .string(option.id), "destination": .string(destination)
            ]))
            succeeded = true
        }
        guard api === store.api else { return }
        starting = false
        if succeeded {
            store.notice = "Download added. Its progress is saved on your machines."
            onDownload()
        } else {
            error = store.errorMessage ?? "The download could not be added."
        }
    }
}

/// The mark on a row the owner chooses one of: an open ring, filled in the signal
/// colour once chosen. The row's selected trait says the state to VoiceOver.
private struct RadioMark: View {
    let selected: Bool
    var body: some View {
        Image(systemName: selected ? "circle.inset.filled" : "circle")
            .font(.system(size: 20, weight: .regular))
            .foregroundStyle(selected ? DeckTheme.accent : DeckTheme.muted)
            .accessibilityHidden(true)
    }
}

private struct HubErrorPanel: View {
    let message: String
    let retryTitle: String
    let retryIdentifier: String
    let retry: () -> Void
    var body: some View {
        DeckCard {
            Label(message, systemImage: "exclamationmark.circle")
                .font(.deck(.subheadline))
                .foregroundStyle(DeckTheme.error)
                .fixedSize(horizontal: false, vertical: true)
            Button(retryTitle, action: retry)
                .buttonStyle(.deckPill)
                .accessibilityIdentifier(retryIdentifier)
        }
    }
}

/// A format in words, naming the runtime or the machine it serves.
private func formatWords(_ format: String, fleet: Fleet) -> String {
    switch format {
    case "gguf": return "GGUF for llama.cpp"
    case "safetensors": return "Safetensors for vLLM"
    case "ninfer": return "NInfer for RTX 5090"
    case "mlx":
        let macs = fleet.machines.filter { $0.kind == .macStudio }
        return "MLX for " + (macs.count == 1 ? "the " + macs[0].label : MachineKind.macStudio.label)
    default: return formatLabel(format)
    }
}

/// Mirrors the web's copyReading: where a copy of this repository is heading, or
/// the machines that already hold one; nil when there is none.
func repositoryCopyPlace(_ state: DeckState, repo: String, fleet: Fleet) -> String? {
    let words = ["queued": "Queued for", "downloading": "Downloading to", "verifying": "Verifying on",
                 "pausing": "Pausing on its way to", "paused": "Paused on its way to", "cancelling": "Cancelling on its way to"]
    func place(_ ids: [String]) -> String {
        fleet.groups.first { $0.members.count == ids.count && $0.members.allSatisfy(ids.contains) }?.label
            ?? ids.map(fleet.label).joined(separator: " and ")
    }
    if let job = state.downloads.first(where: { $0.repo == repo && words[$0.status] != nil }), let verb = words[job.status] {
        return verb + " " + place(job.destinations)
    }
    var holders: [String] = []
    for artifact in state.artifacts where artifact.repo == repo {
        for id in artifact.destinations where !holders.contains(id) { holders.append(id) }
    }
    return holders.isEmpty ? nil : place(holders)
}

private func hubQueryPath(_ path: String, values: [(String, String)]) -> String {
    var components = URLComponents()
    components.queryItems = values.map { URLQueryItem(name: $0.0, value: $0.1) }
    return path + "?" + (components.percentEncodedQuery ?? "")
}

private func hubRepositoryURL(_ repository: String) -> URL? {
    var components = URLComponents()
    components.scheme = "https"
    components.host = "huggingface.co"
    components.path = "/" + repository
    return components.url
}
