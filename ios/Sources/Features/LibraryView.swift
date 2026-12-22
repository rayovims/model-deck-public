import SwiftUI

struct LibraryView: View {
    @Environment(DeckStore.self) private var store
    @Environment(\.deckPane) private var pane
    @State private var section = LibrarySection.profiles
    @State private var showDownloads = false
    @State private var showStorage = false
    @State private var query = ""
    @State private var engine = "all"
    @State private var grouping = Grouping.machine

    private enum LibrarySection: Hashable {
        case profiles, files
    }

    private enum Grouping: Hashable {
        case machine, stage
    }

    /// One heading's profiles: a machine or group of machines, or a stage.
    private struct ProfileGroup: Identifiable {
        let id: String
        let title: String
        let count: String
        let memory: String?
        let models: [DeckModel]
    }

    private var artifacts: [Artifact] { store.state?.artifacts ?? [] }

    /// Ready to answer. A model that is still loading stays on disk until it is.
    private func isLoaded(_ model: DeckModel) -> Bool {
        store.state?.running.contains(model.id) == true && store.state?.loading?.model != model.id
    }

    var body: some View {
        NavigationStack(path: store.path(\.library, in: pane)) {
            ScrollViewReader { reader in
                ScrollView {
                    VStack(alignment: .leading, spacing: 24) {
                        DeckSegments(selection: $section, options: [(.profiles, "Profiles"), (.files, "Files")], identifier: "library-section")
                            .id("library-top")
                        if section == .profiles { profileSections } else { fileSection }
                    }
                    .padding(.horizontal, 16)
                    .padding(.top, 16)
                    .padding(.bottom, 40)
                    .frame(maxWidth: 760, alignment: .leading)
                    .frame(maxWidth: .infinity)
                }
                .onChange(of: section) { _, _ in reader.scrollTo("library-top", anchor: .top) }
            }
            .refreshable { await store.refresh() }
            .background(DeckTheme.background)
            // The bar stays hidden under the chrome; the title names the back button of a pushed detail.
            .navigationTitle("Library")
            .screenChrome {
                ScreenChrome(title: ScreenTitlePill(title: "Library", detail: DeckFormat.count(store.models.count, "profile", "profiles"),
                                                   identifier: "screen-title-library")) {
                    Button { showStorage = true } label: { Label("Model storage", systemImage: "internaldrive") }
                        .buttonStyle(.deckGlass)
                        .accessibilityIdentifier("storage-management")
                    Button { showDownloads = true } label: { Label("Downloads", systemImage: "arrow.down.circle") }
                        .buttonStyle(.deckGlass)
                        .accessibilityIdentifier("open-downloads")
                }
            }
            .navigationDestination(for: OpenDetails.LibraryItem.self) { LibraryDestination(item: $0) }
            .sheet(isPresented: $showDownloads) { DownloadsView() }
            .sheet(isPresented: $showStorage) { ModelStorageView() }
        }
    }

    private var filtering: Bool { !query.isEmpty || engine != "all" }

    private var filtered: [DeckModel] {
        store.models.filter { model in
            (engine == "all" || model.engine == engine)
                && (query.isEmpty || (model.name + " " + model.id).localizedCaseInsensitiveContains(query))
        }
    }

    /// Loaded, loading or answering: the models the web lists first in each group.
    private func isActive(_ model: DeckModel) -> Bool {
        store.state?.running.contains(model.id) == true || store.state?.loading?.model == model.id
    }

    /// Mirrors the web Library: by default each machine or group of machines heads
    /// its own profiles, active ones first; by stage, the loaded models, then the rest.
    private var groups: [ProfileGroup] {
        let models = filtered
        switch grouping {
        case .stage:
            let loaded = models.filter(isLoaded)
            let resting = models.filter { !isLoaded($0) }
            return [ProfileGroup(id: "loaded", title: "Loaded", count: DeckFormat.count(loaded.count, "model", "models"), memory: nil, models: loaded),
                    ProfileGroup(id: "disk", title: "On disk", count: DeckFormat.count(resting.count, "profile", "profiles"), memory: nil, models: resting)]
                .filter { !$0.models.isEmpty }
        case .machine:
            let fleet = store.fleet
            let sections = fleet.sections
            func key(_ model: DeckModel) -> String {
                let first = fleet.modelMachineIDs(model).first ?? "head"
                return sections.first { section in
                    switch section {
                    case .group(let group, _): return group.members.contains(first)
                    case .machine(let machine): return machine.id == first
                    }
                }?.id ?? "machine-" + first
            }
            func ordered(_ rows: [DeckModel]) -> [DeckModel] {
                rows.filter(isActive) + rows.filter { !isActive($0) }
            }
            var result = sections.map { section -> ProfileGroup in
                let rows = ordered(models.filter { key($0) == section.id })
                switch section {
                case .group(let group, let members):
                    return ProfileGroup(id: section.id, title: group.label, count: DeckFormat.count(rows.count, "profile", "profiles"),
                                        memory: libraryMemoryWords(members), models: rows)
                case .machine(let machine):
                    return ProfileGroup(id: section.id, title: machine.label, count: DeckFormat.count(rows.count, "profile", "profiles"),
                                        memory: libraryMemoryWords([machine]), models: rows)
                }
            }
            var unplaced: [String] = []
            for model in models where key(model).hasPrefix("machine-") && !unplaced.contains(key(model)) { unplaced.append(key(model)) }
            result += unplaced.map { id in
                let rows = ordered(models.filter { key($0) == id })
                return ProfileGroup(id: id, title: fleet.modelMachine(rows[0]), count: DeckFormat.count(rows.count, "profile", "profiles"),
                                    memory: nil, models: rows)
            }
            return result.filter { !$0.models.isEmpty }
        }
    }

    @ViewBuilder private var profileSections: some View {
        if store.models.isEmpty {
            EmptyState(title: "No runtime profiles yet",
                       message: "Find a model in Discover, download its files, then create a profile.", symbol: "square.stack.3d.up")
            discoverButton
        } else {
            profileToolbar
            let shown = groups
            if shown.isEmpty {
                EmptyState(title: "No matching profiles",
                           message: "No profile matches this filter and runtime. Clear the filter to see all of your runtime profiles.",
                           symbol: "magnifyingglass")
                Button("Clear the filter") {
                    query = ""
                    engine = "all"
                }
                .buttonStyle(.deckPill)
                .frame(maxWidth: .infinity)
                .accessibilityIdentifier("clear-library-filter")
            } else {
                if grouping == .stage, !filtering, !store.models.contains(where: isLoaded) {
                    VStack(alignment: .leading, spacing: 8) {
                        ScreenSection("Loaded", detail: "None")
                        Text("Nothing is loaded right now. Load a profile below, or start a chat and its model loads with the first message.")
                            .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                            .fixedSize(horizontal: false, vertical: true)
                            .padding(.horizontal, 4)
                    }
                }
                ForEach(shown) { group in profileGroup(group) }
                residencyNote
            }
        }
    }

    /// Loaded models stand as cards of their own; the rest share one surface.
    private func profileGroup(_ group: ProfileGroup) -> some View {
        let loaded = group.models.filter(isLoaded)
        let resting = group.models.filter { !isLoaded($0) }
        return VStack(alignment: .leading, spacing: 8) {
            VStack(alignment: .leading, spacing: 2) {
                ScreenSection(group.title, detail: group.count)
                if let memory = group.memory {
                    ReadingLine.text(memory, .footnote)
                        .fixedSize(horizontal: false, vertical: true)
                        .padding(.horizontal, 4)
                }
            }
            .accessibilityElement(children: .combine)
            .accessibilityIdentifier("library-group-\(group.id)")
            ForEach(loaded) { model in
                ModelLibraryRow(model: model, loaded: true, divider: false)
            }
            if !resting.isEmpty {
                DeckGroup {
                    ForEach(Array(resting.enumerated()), id: \.element.id) { index, model in
                        ModelLibraryRow(model: model, loaded: false, divider: index < resting.count - 1)
                    }
                }
            }
        }
    }

    /// The web's filter field, runtime filter and grouping, in one row that wraps.
    private var profileToolbar: some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack(alignment: .center, spacing: 10) {
                Image(systemName: "magnifyingglass").font(.system(size: 15, weight: .medium))
                    .foregroundStyle(DeckTheme.muted).accessibilityHidden(true)
                TextField("Filter your models", text: $query, prompt: Text("Filter your models").foregroundStyle(DeckTheme.muted))
                    .font(.deck(.body)).foregroundStyle(DeckTheme.text)
                    .textInputAutocapitalization(.never).autocorrectionDisabled()
                    .submitLabel(.search)
                    .frame(minHeight: 44)
                    .accessibilityLabel("Filter library")
                    .accessibilityIdentifier("library-filter")
                if !query.isEmpty {
                    Button { query = "" } label: {
                        Image(systemName: "xmark.circle.fill").font(.system(size: 17)).foregroundStyle(DeckTheme.muted)
                            .frame(width: 36, height: 44).contentShape(Rectangle())
                    }
                    .buttonStyle(PressDimStyle())
                    .accessibilityLabel("Clear filter")
                }
            }
            .padding(.horizontal, 16)
            .frame(minHeight: 48)
            .background(DeckTheme.surface, in: Capsule())
            .overlay { Capsule().strokeBorder(DeckTheme.border, lineWidth: 0.5) }
            ViewThatFits(in: .horizontal) {
                HStack(spacing: 16) { runtimeMenu; groupingMenu; Spacer(minLength: 0) }
                VStack(alignment: .leading, spacing: 0) { runtimeMenu; groupingMenu }
            }
            .padding(.horizontal, 4)
        }
    }

    private var runtimeMenu: some View {
        let engines = store.models.reduce(into: [String]()) { list, model in if !list.contains(model.engine) { list.append(model.engine) } }
        return Menu {
            Picker("Runtime filter", selection: $engine) {
                Text("All runtimes").tag("all")
                ForEach(engines, id: \.self) { engine in Text(libraryEngineName(engine)).tag(engine) }
            }
        } label: {
            menuLabel(engine == "all" ? "All runtimes" : libraryEngineName(engine))
        }
        .accessibilityLabel("Runtime filter")
        .accessibilityValue(engine == "all" ? "All runtimes" : libraryEngineName(engine))
        .accessibilityIdentifier("library-runtime")
    }

    private var groupingMenu: some View {
        Menu {
            Picker("Grouping", selection: $grouping) {
                Text("Grouped by machine").tag(Grouping.machine)
                Text("Grouped by stage").tag(Grouping.stage)
            }
        } label: {
            menuLabel(grouping == .machine ? "Grouped by machine" : "Grouped by stage")
        }
        .accessibilityLabel("Grouping")
        .accessibilityValue(grouping == .machine ? "Grouped by machine" : "Grouped by stage")
        .accessibilityIdentifier("library-grouping")
    }

    private func menuLabel(_ text: String) -> some View {
        HStack(alignment: .center, spacing: 5) {
            Text(text).font(.deck(.subheadline, .medium))
            Image(systemName: "chevron.down").font(.system(size: 10, weight: .semibold)).accessibilityHidden(true)
        }
        .foregroundStyle(DeckTheme.accent)
        .frame(minHeight: 44)
        .contentShape(Rectangle())
    }

    private var residencyNote: some View {
        Text(store.state?.residentModels == true
             ? "Models stay loaded after use. When a new model needs memory, you choose which loaded models to unload."
             : "Choose a profile to chat, load it, or adjust its defaults. Models load on demand and unload after 15 idle minutes.")
            .font(.deck(.footnote))
            .foregroundStyle(DeckTheme.muted)
            .fixedSize(horizontal: false, vertical: true)
            .padding(.horizontal, 4)
            .padding(.vertical, 2)
    }

    @ViewBuilder private var fileSection: some View {
        if artifacts.isEmpty {
            EmptyState(title: "No downloaded models", message: "Downloads appear here with their verified revision and storage destination.", symbol: "internaldrive")
            discoverButton
        } else {
            VStack(alignment: .leading, spacing: 8) {
                ScreenSection("Downloaded", detail: DeckFormat.count(artifacts.count, "model", "models"))
                DeckGroup {
                    ForEach(Array(artifacts.enumerated()), id: \.element.id) { index, artifact in
                        Button { store.open.library = [.artifact(artifact.id)] } label: {
                            ArtifactLibraryRow(artifact: artifact, divider: index < artifacts.count - 1)
                        }
                        .buttonStyle(.deckPressedRow)
                        .openedRow(pane == .list && store.shownLibraryItem == .artifact(artifact.id))
                        .accessibilityIdentifier("artifact-card-\(artifact.id)")
                    }
                }
            }
        }
    }

    private var discoverButton: some View {
        Button { store.selectedTab = .discover } label: {
            Label("Find a model", systemImage: "plus")
                .frame(maxWidth: .infinity)
        }
        .buttonStyle(.deckProminent)
    }
}

/// A profile or a set of downloaded files, pushed on a phone and beside the list in a split.
struct LibraryDestination: View {
    @Environment(DeckStore.self) private var store
    let item: OpenDetails.LibraryItem

    var body: some View {
        switch item {
        case .model(let id):
            if let model = store.models.first(where: { $0.id == id }) ?? store.lastKnownModels[id] { ModelDetailView(model: model) }
        case .artifact(let id):
            if let artifact = store.state?.artifacts.first(where: { $0.id == id }) {
                ArtifactDetailView(artifact: artifact)
            } else {
                EmptyState(title: "Files no longer listed",
                           message: "These downloaded files have left your library. Go back to choose another model.", symbol: "internaldrive")
            }
        }
    }
}

/// Mirrors the web Library's group heading: the members' free memory in one line,
/// "17 and 19 GiB free of 122 each", or each machine's state when one has no reading.
func libraryMemoryWords(_ machines: [FleetMachine]) -> String {
    let readings = machines.map { ($0, Fleet.memoryReading($0)) }
    func listed(_ parts: [String]) -> String {
        parts.count > 1 ? parts.dropLast().joined(separator: ", ") + " and " + parts[parts.count - 1] : parts.joined()
    }
    let complete = readings.compactMap { machine, reading in reading.map { (machine, $0) } }
    if !complete.isEmpty, complete.count == readings.count {
        let totals = Set(complete.map { Int($0.1.total.rounded()) })
        let kind = complete.allSatisfy { $0.1.gpu } ? " GiB GPU memory free of " : " GiB free of "
        if totals.count == 1, let total = totals.first {
            return listed(complete.map { String(Int($0.1.free.rounded())) }) + kind + String(total) + (complete.count > 1 ? " each" : "")
        }
        return complete.map { "\(Int($0.1.free.rounded())) of \(Int($0.1.total.rounded())) GiB free on \($0.0.label)" }.joined(separator: ", ")
    }
    return readings.map { machine, reading in
        if let reading { return "\(Int(reading.free.rounded())) GiB free on \(machine.label)" }
        if machine.online { return "\(machine.label) has no memory reading" }
        let state = machine.power?.state
        return machine.label + (state == "asleep" ? " is asleep" : state == "waking" ? " is waking up" : state == "sleeping" ? " is going to sleep" : " is offline")
    }.joined(separator: ", ")
}

/// A section heading over one grouped surface of rows.
struct LibraryShelf<Content: View>: View {
    let title: String
    var detail: String? = nil
    @ViewBuilder var content: Content

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            ScreenSection(title) {
                if let detail {
                    Text(detail).font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                }
            }
            DeckGroup { content }
        }
    }
}

/// A full-width action inside a grouped surface: the action's name in the signal
/// colour, or the error colour for a destructive one, on the selection ground while
/// pressed.
struct LibraryRowButtonStyle: ButtonStyle {
    enum Kind { case action, destructive }
    var kind: Kind = .action
    @Environment(\.isEnabled) private var isEnabled

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(.deck(.callout, .semibold))
            .foregroundStyle(isEnabled ? (kind == .destructive ? DeckTheme.error : DeckTheme.accent) : DeckTheme.muted)
            .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
            .padding(.horizontal, 16)
            .padding(.vertical, 4)
            .contentShape(Rectangle())
            .background(configuration.isPressed ? DeckTheme.selection : Color.clear)
    }
}

/// One profile: a card of its own while it is loaded, a row of the on-disk group
/// otherwise. The name and facts open the detail, the pills beside them act, and
/// the track under a loaded or loading model shows where it is in its life.
struct ModelLibraryRow: View {
    @Environment(DeckStore.self) private var store
    @Environment(\.deckPane) private var pane
    @Environment(\.dynamicTypeSize) private var typeSize
    let model: DeckModel
    let loaded: Bool
    let divider: Bool
    @State private var confirmUnload = false

    private var running: Bool { store.state?.running.contains(model.id) == true }
    private var loadProgress: LoadProgress? { store.state?.loading.flatMap { $0.model == model.id ? $0 : nil } }
    private var available: Bool { model.available != false && !["missing", "unavailable"].contains(model.status) }
    private var stage: ModelTrack.Stage { libraryStage(model, store: store) }

    var body: some View {
        let title = store.fleet.modelTitle(model)
        let shape = RoundedRectangle(cornerRadius: DeckTheme.groupRadius, style: .continuous)
        VStack(alignment: .leading, spacing: 0) {
            // The whole row opens the detail; the title link and the pills keep their own taps.
            VStack(alignment: .leading, spacing: 10) {
                if typeSize.isAccessibilitySize {
                    VStack(alignment: .leading, spacing: 8) {
                        titleLink(title)
                        controls(title)
                    }
                } else {
                    // The actions hold the same place in every row of a section, so a
                    // long name wraps beside them rather than dropping them a line.
                    HStack(alignment: .center, spacing: 12) {
                        titleLink(title)
                        controls(title).layoutPriority(1)
                    }
                }
                // Ready and answering already read from the mark; the track earns its room while a load moves.
                if loadProgress != nil {
                    ModelTrack(stage: stage)
                        .padding(.top, 2)
                        .accessibilityIdentifier("model-track-\(model.id)")
                }
            }
            .padding(.horizontal, 16)
            .padding(.vertical, loaded ? 14 : 12)
            .contentShape(Rectangle())
            .onTapGesture(perform: open)
            if divider { DeckRule() }
        }
        .background(opened ? DeckTheme.selection : loaded ? DeckTheme.surface : Color.clear,
                    in: loaded ? AnyShape(shape) : AnyShape(Rectangle()))
    }

    private var opened: Bool {
        pane == .list && store.selectedTab == .library && store.shownLibraryItem == .model(model.id)
    }

    private func open() {
        store.open.library = [.model(model.id)]
        store.selectedTab = .library
    }

    /// VoiceOver reads the state and the facts with the title.
    private func titleLink(_ title: String) -> some View {
        let style: Font.TextStyle = loaded ? .body : .callout
        return Button(action: open) {
            VStack(alignment: .leading, spacing: 3) {
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    StateMark(mark).centredOnCapitals(of: style)
                    Text(title)
                        .font(.deck(style, .semibold))
                        .foregroundStyle(DeckTheme.text)
                        .fixedSize(horizontal: false, vertical: true)
                }
                Text(facts)
                    .font(.deck(.footnote))
                    .foregroundStyle(DeckTheme.muted)
                    .fixedSize(horizontal: false, vertical: true)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel("\(title), \(stateWord), \(facts)")
        .accessibilityAddTraits(opened ? .isSelected : [])
        .accessibilityIdentifier("model-card-\(model.id)")
    }

    @ViewBuilder private func controls(_ title: String) -> some View {
        if let loadProgress {
            (Text("Loading, about ") + Text("\(libraryPercent(loadProgress.fraction))%").foregroundStyle(DeckTheme.text))
                .font(.deckMono(.caption))
                .foregroundStyle(DeckTheme.muted)
                .fixedSize(horizontal: false, vertical: true)
        } else {
            ViewThatFits(in: .horizontal) {
                HStack(spacing: 6) { actions(title) }
                VStack(alignment: .leading, spacing: 0) { actions(title) }
            }
        }
    }

    /// A loaded model offers Chat in the signal colour and a quiet Unload; a model
    /// on disk offers the Load that readies it, in the signal colour.
    @ViewBuilder private func actions(_ title: String) -> some View {
        if loaded { chatButton(title) }
        loadButton(title)
    }

    private func chatButton(_ title: String) -> some View {
        Button("Chat") { store.newConversation(modelID: model.id) }
            .buttonStyle(.deckPill)
            .accessibilityLabel("Chat with \(title)")
            .accessibilityIdentifier("model-chat-\(model.id)")
            .disabled(!store.isConnected || !store.isReachable || store.isBusy || !available)
    }

    private func loadButton(_ title: String) -> some View {
        Button(running ? "Unload" : "Load") {
            if running { confirmUnload = true } else { Task { await store.modelAction("load", model: model) } }
        }
        .buttonStyle(.deckPill(running ? .quiet : .primary))
        .accessibilityLabel(running ? "Unload \(title)" : "Load \(title)")
        .accessibilityIdentifier("model-\(running ? "unload" : "load")-\(model.id)")
        .disabled(!store.canManage(on: store.fleet.modelMachineIDs(model)) || (!running && !available))
        .unloadConfirmation(model: model, isPresented: $confirmUnload)
    }

    /// For a model on disk that looks too big for the memory free now, how far short
    /// it falls, so the owner knows before Load that something will have to go. A model
    /// that fits says nothing. Estimated from the profile's size; the guard's plan decides.
    /// It rides on the facts line so the list does not shift as memory moves.
    private var shortfall: String? {
        guard case .short(let gap, let machine)? = store.fleet.memoryFit(model) else { return nil }
        return "about \(Int(gap.rounded(.up))) GiB short on \(machine)"
    }

    private var mark: StateMark.Form {
        if loadProgress != nil { return .changing }
        guard available else { return .unavailable }
        guard loaded else { return .idle }
        return stage == .answering ? .answering : .live
    }

    private var stateWord: String {
        if loadProgress != nil { return "loading" }
        guard available else { return "files unavailable" }
        guard loaded else { return "on disk" }
        return stage == .answering ? "answering" : "loaded"
    }

    /// The machine, the runtime and the window: with the requests a loaded model
    /// takes at once, or the memory a model on disk needs.
    private var facts: String {
        let machine = store.fleet.modelMachine(model)
        let engine = libraryEngineName(model.engine)
        guard available else { return "\(machine) · \(engine) · files unavailable" }
        let context = libraryWindow(model.context)
        if loaded {
            let parallel = model.concurrency > 1 ? "\(model.concurrency) parallel" : "1 at a time"
            return "\(machine) · \(engine) · \(context) · \(parallel)"
        }
        let memory = model.memoryGiB.formatted(.number.precision(.fractionLength(0...1)))
        return "\(machine) · \(engine) · \(context) context · \(memory) GiB" + (shortfall.map { ", " + $0 } ?? "")
    }
}

/// Where a model is in its life: on disk, loading with the guard's estimated share,
/// ready, or answering while a request for it is processed or generated.
@MainActor
private func libraryStage(_ model: DeckModel, store: DeckStore) -> ModelTrack.Stage {
    if let loading = store.state?.loading, loading.model == model.id { return .loading(fraction: loading.fraction) }
    guard store.state?.running.contains(model.id) == true else { return .onDisk }
    let answering = store.traces.contains {
        $0.model == model.id && $0.completedAt == nil && ["processing", "generating", "tools"].contains($0.status)
    } || store.state?.runtime.contains { $0.model == model.id && $0.requestsProcessing > 0 } == true
    return answering ? .answering : .ready
}

private func libraryPercent(_ fraction: Double) -> Int {
    Int((min(1, max(0, fraction)) * 100).rounded())
}

/// A load time the way the web prints it: whole seconds under a minute, then minutes and seconds.
func libraryLoadDuration(_ seconds: Double) -> String {
    seconds < 60 ? "\(Int(seconds.rounded())) s" : DeckFormat.duration(seconds * 1000)
}

/// A context window the way the rows print it: a whole compact figure, "131K" or "1M".
private func libraryWindow(_ tokens: Int) -> String {
    tokens.formatted(.number.notation(.compactName).precision(.fractionLength(0)))
}

struct ModelDetailView: View {
    @Environment(DeckStore.self) private var store
    let model: DeckModel
    @State private var showSettings = false
    @State private var confirmRemoval = false
    @State private var confirmUnload = false

    private var current: DeckModel { store.models.first { $0.id == model.id } ?? model }
    private var isListed: Bool { store.models.contains { $0.id == model.id } }
    private var running: Bool { store.state?.running.contains(model.id) == true }
    private var available: Bool { isListed && current.available != false && !["missing", "unavailable"].contains(current.status) }
    private var machineIDs: [String] { store.fleet.modelMachineIDs(current) }
    private var loadProgress: LoadProgress? { store.state?.loading.flatMap { $0.model == current.id ? $0 : nil } }

    var body: some View {
        let status = libraryModelStatus(current, state: store.state)
        ScrollView {
            VStack(alignment: .leading, spacing: 24) {
                VStack(alignment: .leading, spacing: 4) {
                    Text(store.fleet.modelTitle(current))
                        .font(.deck(.title2, .semibold))
                        .foregroundStyle(DeckTheme.text)
                        .fixedSize(horizontal: false, vertical: true)
                    Text(store.fleet.modelMachine(current))
                        .font(.deck(.subheadline))
                        .foregroundStyle(DeckTheme.muted)
                        .fixedSize(horizontal: false, vertical: true)
                    Text(current.id)
                        .font(.deckMono(.caption))
                        .foregroundStyle(DeckTheme.muted)
                        .textSelection(.enabled)
                        .fixedSize(horizontal: false, vertical: true)
                }
                .padding(.horizontal, 4)

                InstrumentPanel {
                    StatusBadge(status.text, mark: status.mark, color: status.color)
                    if isListed, available || running || loadProgress != nil {
                        ModelTrack(stage: libraryStage(current, store: store))
                    }
                    if let loadProgress {
                        let elapsed = Int(max(0, min(loadProgress.elapsedSeconds, Double(Int32.max))))
                        (Text("Estimated ") + Text("\(libraryPercent(loadProgress.fraction))%").foregroundStyle(DeckTheme.text)
                            + Text(" · ") + Text("\(elapsed)").foregroundStyle(DeckTheme.text) + Text(" s elapsed"))
                            .font(.deckMono(.caption))
                            .foregroundStyle(DeckTheme.muted)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    InstrumentRule()
                    ViewThatFits(in: .horizontal) {
                        HStack(spacing: 8) { actions }
                        VStack(alignment: .leading, spacing: 0) { actions }
                    }
                    if store.state?.residentModels == true, !running, available, isListed {
                        Text("If \(store.fleet.modelMachine(current)) does not have room, \(Brand.name) asks which loaded models to unload before this one loads.")
                            .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted).fixedSize(horizontal: false, vertical: true)
                    }
                    if !isListed {
                        Label("This runtime profile is no longer available. Return to Library to choose another model.", systemImage: "exclamationmark.circle")
                            .font(.deck(.footnote))
                            .foregroundStyle(DeckTheme.muted)
                            .fixedSize(horizontal: false, vertical: true)
                    } else if !available {
                        Label("The model files for this profile are unavailable. Refresh after the server’s model storage is restored.", systemImage: "externaldrive.badge.exclamationmark")
                            .font(.deck(.footnote))
                            .foregroundStyle(DeckTheme.muted)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    if !store.canManage(on: machineIDs) {
                        ModelManagementNotice(machines: machineIDs,
                                              heldMessage: "A model operation is running on \(store.fleet.modelMachine(current)). Wait for it to finish.")
                    }
                }

                LibraryShelf(title: "Profile") {
                    let facts = profileFacts
                    ForEach(facts.indices, id: \.self) { index in
                        DeckFactRow(facts[index].title, value: facts[index].value,
                                       divider: index < facts.count - 1 || current.diagnostic == true)
                    }
                    if current.diagnostic == true {
                        Label("Diagnostic profile", systemImage: "wrench.and.screwdriver")
                            .font(.deck(.subheadline))
                            .foregroundStyle(DeckTheme.muted)
                            .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
                            .padding(.horizontal, 16)
                    }
                }

                LibraryShelf(title: "This session") {
                    let facts = sessionFacts
                    ForEach(facts.indices, id: \.self) { index in
                        DeckFactRow(facts[index].title, value: facts[index].value, divider: index < facts.count - 1)
                    }
                }

                if let capabilities = current.capabilities {
                    LibraryShelf(title: "Capabilities") {
                        let facts = capabilityFacts(capabilities)
                        ForEach(facts.indices, id: \.self) { index in
                            DeckFactRow(facts[index].title, value: facts[index].value, divider: index < facts.count - 1)
                        }
                    }
                }

                DeckGroup {
                    Button { showSettings = true } label: {
                        Label("Model settings", systemImage: "slider.horizontal.3")
                    }
                    .buttonStyle(LibraryRowButtonStyle())
                    .disabled(!isListed)
                    .accessibilityIdentifier("model-settings")
                    if current.managed {
                        DeckRule()
                        Button(role: .destructive) { confirmRemoval = true } label: {
                            Label("Remove runtime profile", systemImage: "trash")
                        }
                        .buttonStyle(LibraryRowButtonStyle(kind: .destructive))
                        .disabled(!store.canManage(on: machineIDs) || !isListed)
                        .accessibilityIdentifier("remove-profile")
                    }
                }
            }
            .padding(.horizontal, 16)
            .padding(.vertical, 16)
            .frame(maxWidth: 700, alignment: .leading)
            .frame(maxWidth: .infinity)
        }
        .keepsPlace(model.id)
        .background(DeckTheme.background)
        .navigationTitle("Model details")
        .navigationBarTitleDisplayMode(.inline)
        .deckNavigationBar()
        .sheet(isPresented: $showSettings) { ModelSettingsView(model: current) }
        .alert("Remove runtime profile?", isPresented: $confirmRemoval) {
            Button("Remove profile", role: .destructive) {
                Task {
                    guard let api = store.api, store.canManage(on: machineIDs), isListed else { return }
                    var succeeded = false
                    await store.perform {
                        try await api.send("models/remove-profile", body: .object(["model": .string(current.id)]))
                        succeeded = true
                    }
                    guard api === store.api else { return }
                    if succeeded { store.open.library = [] }
                }
            }
            Button("Cancel", role: .cancel) {}
        } message: {
            Text("Remove the runtime profile “\(current.name)”. Its downloaded model files stay in your library.")
        }
    }

    /// Chat carries the signal colour here too, as it does in the Library rows; the
    /// detail keeps the load a row cannot offer once the model is on disk.
    @ViewBuilder private var actions: some View {
        chatButton
        loadButton
    }

    private var chatButton: some View {
        Button("Chat with model") { store.newConversation(modelID: current.id) }
            .buttonStyle(.deckPill)
            .disabled(!store.isConnected || !store.isReachable || store.isBusy || !available)
            .accessibilityIdentifier("chat-with-model")
    }

    private var loadButton: some View {
        Button(running ? "Unload model" : "Load model") {
            if running { confirmUnload = true } else { Task { await store.modelAction("load", model: current) } }
        }
        .buttonStyle(.deckPill(.quiet))
        .disabled(!store.canManage(on: machineIDs) || !isListed || (!running && !available))
        .accessibilityIdentifier("load-model")
        .unloadConfirmation(model: current, isPresented: $confirmUnload)
    }

    private var profileFacts: [(title: String, value: String)] {
        var facts: [(title: String, value: String)] = [
            ("Runtime", libraryEngineName(current.engine)),
            ("Format", current.format),
            ("Context window", "\(DeckFormat.tokens(current.context)) tokens"),
            ("Machine", store.fleet.modelMachine(current)),
            ("Parallel requests", current.concurrency == 1 ? "1 request at a time" : "\(current.concurrency) at once"),
            ("Memory estimate", "\(current.memoryGiB.formatted(.number.precision(.fractionLength(0...1)))) GiB"),
            ("Typical load time", typicalLoad.map(libraryLoadDuration) ?? "—"),
            ("Idle unload", current.ttl > 0
                ? "After \(max(1, current.ttl / 60)) minutes"
                : (store.state?.residentModels == true ? "Stays loaded until you unload it" : "Managed by server"))
        ]
        if let limit = current.capabilities?.maxImages {
            facts.append(("Images in one prompt", String(limit)))
        }
        if current.runtimeSettings?.loadFormat == "runai_streamer" {
            facts.append(("Loader", "Run:ai streaming loader"))
        }
        return facts
    }

    /// The guard's typical load time for this profile, or the running load's estimate.
    private var typicalLoad: Double? {
        let reported = current.typicalLoadSeconds ?? loadProgress?.typicalSeconds
        return reported.flatMap { $0.isFinite && $0 > 0 ? $0 : nil }
    }

    /// This session's requests for the model, as the web's profile pane counts them.
    private var sessionFacts: [(title: String, value: String)] {
        let mine = store.traces.filter { $0.model == current.id }
        let finished = mine.filter { $0.status == "completed" }
        func average(_ values: [Double]) -> Double? {
            let known = values.filter(\.isFinite)
            return known.isEmpty ? nil : known.reduce(0, +) / Double(known.count)
        }
        return [("Requests", mine.count.formatted()),
                ("Average generation", DeckFormat.rate(average(finished.compactMap(\.decodeTps)))),
                ("Average first token", DeckFormat.duration(average(finished.compactMap(\.ttftMs))))]
    }

    private func capabilityFacts(_ capabilities: ModelCapabilities) -> [(title: String, value: String)] {
        var facts: [(title: String, value: String)] = [
            ("Reads images", capabilities.vision ? "Supported" : "Not verified"),
            ("Web tools", capabilities.tools ? "Supported" : "Not verified"),
            ("Thinking control", capabilities.thinking ? "Adjustable" : "Model default")
        ]
        if !capabilities.effortLevels.isEmpty {
            facts.append(("Reasoning effort", capabilities.effortLevels.map { $0 == "xhigh" ? "Extra high" : $0.capitalized }.joined(separator: ", ")))
        }
        return facts
    }
}

private struct ArtifactLibraryRow: View {
    @Environment(DeckStore.self) private var store
    let artifact: Artifact
    let divider: Bool

    var body: some View {
        DeckRow(artifact.name,
                detail: "\(artifact.repo) · \(formatLabel(artifact.format)) · \(store.fleet.destinationLabel(artifact.destinations))",
                divider: divider,
                trailing: {
                    Text(DeckFormat.bytes(artifact.total))
                        .font(.deckMono(.caption))
                        .foregroundStyle(DeckTheme.muted)
                        .fixedSize(horizontal: true, vertical: false)
                })
    }
}

private struct ArtifactDetailView: View {
    @Environment(DeckStore.self) private var store
    let artifact: Artifact
    @State private var showConfiguration = false
    @State private var showCopies = false
    @State private var confirmDeletion = false

    private var profiles: [DeckModel] { store.models.filter { $0.artifactId == artifact.id } }
    /// The machine the guard would build a profile on, if the files are there.
    private var profileHost: String? { store.fleet.profileMachine(artifact) }
    /// A GGUF profile can also run on a Windows PC that holds the files.
    private var profileHint: String {
        if artifact.format == "mlx" {
            return "A new MLX profile needs these files on a Mac Studio. Find this repository in Discover to add that destination."
        }
        if artifact.format == "ninfer" {
            return "A new NInfer profile needs these files on a PC with NInfer installed. Find this repository in Discover to add that destination."
        }
        let others = artifact.format == "gguf" ? store.fleet.machines.filter { $0.kind == .macStudio || $0.kind.isPC }.map(\.label) : []
        let places = [store.fleet.label("head")] + others
        let listed = places.count > 1 ? places.dropLast().joined(separator: ", ") + " or " + places[places.count - 1] : places[0]
        return "A new profile needs these files on \(listed). Find this repository in Discover to add that destination."
    }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 24) {
                VStack(alignment: .leading, spacing: 4) {
                    Text(artifact.name).font(.deck(.title2, .semibold)).foregroundStyle(DeckTheme.text)
                    Text(artifact.repo).font(.deck(.subheadline)).foregroundStyle(DeckTheme.muted)
                }
                .fixedSize(horizontal: false, vertical: true)
                .padding(.horizontal, 4)

                DeckGroup {
                    DeckFactRow("Format", value: formatLabel(artifact.format))
                    DeckFactRow("Size per destination", value: DeckFormat.bytes(artifact.total))
                    DeckFactRow("Stored on", value: DeckFormat.sentenceCase(store.fleet.destinationLabel(artifact.destinations)))
                    DeckFactRow("Pinned revision", value: String(artifact.revision.prefix(12)), identifier: true)
                    StatusBadge("Checksum verified", mark: .live, color: DeckTheme.ready)
                        .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
                        .padding(.horizontal, 16)
                }

                VStack(alignment: .leading, spacing: 10) {
                    Button { showConfiguration = true } label: {
                        Label("Create runtime profile", systemImage: "plus")
                            .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.deckProminent)
                    .disabled(profileHost.map { !store.canManage(on: [$0]) } ?? true)
                    .accessibilityIdentifier("configure-artifact")

                    if profileHost == nil {
                        Text(profileHint)
                            .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                            .fixedSize(horizontal: false, vertical: true)
                            .padding(.horizontal, 4)
                    }
                    if let host = profileHost, !store.canManage(on: [host]) {
                        ModelManagementNotice(machines: [host],
                                              heldMessage: "A model operation is running on \(store.fleet.label(host)). Wait for it to finish.")
                            .padding(.horizontal, 4)
                    } else if profileHost == nil, !store.canManage {
                        ModelManagementNotice(machines: [], heldMessage: "")
                            .padding(.horizontal, 4)
                    }
                }

                if !profiles.isEmpty {
                    VStack(alignment: .leading, spacing: 8) {
                        LibraryShelf(title: "Profiles using these files") {
                            ForEach(Array(profiles.enumerated()), id: \.element.id) { index, profile in
                                DeckRow(profile.name, divider: index < profiles.count - 1, chevron: false)
                            }
                        }
                        Text("Remove these runtime profiles before deleting their model files.")
                            .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                            .fixedSize(horizontal: false, vertical: true)
                            .padding(.horizontal, 4)
                    }
                }

                DeckGroup {
                    DisclosureGroup {
                        VStack(alignment: .leading, spacing: 0) {
                            ForEach(Array(artifact.files.enumerated()), id: \.offset) { _, file in
                                VStack(alignment: .leading, spacing: 3) {
                                    Text(file.name).font(.deckMono(.footnote)).foregroundStyle(DeckTheme.text)
                                        .fixedSize(horizontal: false, vertical: true)
                                    Text(DeckFormat.bytes(file.size)).font(.deckMono(.caption))
                                        .foregroundStyle(DeckTheme.muted)
                                }
                                .padding(.vertical, 8)
                            }
                        }
                        .frame(maxWidth: .infinity, alignment: .leading)
                    } label: {
                        Text("Files (\(artifact.files.count))").font(.deck(.callout, .semibold)).foregroundStyle(DeckTheme.text)
                    }
                    .frame(minHeight: 44)
                    .padding(.horizontal, 16)
                    .padding(.vertical, 4)
                }

                DeckGroup {
                    Button { showCopies = true } label: {
                        Label("Manage copies", systemImage: "internaldrive")
                    }
                    .buttonStyle(LibraryRowButtonStyle())
                    .disabled(store.state?.locked == true)
                    .accessibilityIdentifier("manage-copies")
                    DeckRule()
                    Button(role: .destructive) { confirmDeletion = true } label: {
                        Label("Delete downloaded files", systemImage: "trash")
                    }
                    .buttonStyle(LibraryRowButtonStyle(kind: .destructive))
                    .disabled(!store.canManage || !profiles.isEmpty)
                    .accessibilityIdentifier("delete-artifact")
                }
            }
            .padding(.horizontal, 16)
            .padding(.vertical, 16)
            .frame(maxWidth: 700, alignment: .leading)
            .frame(maxWidth: .infinity)
        }
        .keepsPlace(artifact.id)
        .background(DeckTheme.background)
        .navigationTitle("Downloaded model")
        .navigationBarTitleDisplayMode(.inline)
        .deckNavigationBar()
        .sheet(isPresented: $showConfiguration) { ConfigureArtifactView(artifact: artifact) }
        .sheet(isPresented: $showCopies) { ModelStorageView(artifactID: artifact.id) }
        .alert("Delete model files?", isPresented: $confirmDeletion) {
            Button("Delete files", role: .destructive) {
                Task {
                    guard let api = store.api, store.canManage, profiles.isEmpty,
                          store.state?.artifacts.contains(where: { $0.id == artifact.id }) == true else { return }
                    var succeeded = false
                    await store.perform {
                        try await api.send("artifacts/\(artifact.id)", method: "DELETE")
                        succeeded = true
                    }
                    guard api === store.api else { return }
                    if succeeded { store.open.library = [] }
                }
            }
            Button("Cancel", role: .cancel) {}
        } message: {
            Text("Delete “\(artifact.name)” and \(DeckFormat.bytes(artifact.total)) of model files from each destination: \(store.fleet.destinationLabel(artifact.destinations)). You can download them again from Discover.")
        }
    }
}

struct ModelManagementNotice: View {
    @Environment(DeckStore.self) private var store
    /// The machines whose lane gates this control; empty skips the lane check.
    let machines: [String]
    /// Shown while those machines' lane is held by a load or control operation.
    let heldMessage: String

    var body: some View {
        Label {
            Text(message)
                .font(.deck(.footnote))
                .fixedSize(horizontal: false, vertical: true)
        } icon: {
            Image(systemName: "lock.shield")
        }
        .foregroundStyle(DeckTheme.muted)
    }

    private var message: String {
        guard store.isReachable, let state = store.state, state.online else { return "Connect to an available server to manage models." }
        if state.locked { return state.lockReason.isEmpty ? "Model changes are paused until recovery finishes." : state.lockReason }
        if !machines.isEmpty && state.laneHeld(machines) { return heldMessage }
        return "A model operation is in progress. Changes will be available when it finishes."
    }
}

/// One labelled reading in a form row: the muted title and the value in the figure face.
struct LibraryFact: View {
    let title: String
    let value: String
    init(_ title: String, value: String) { self.title = title; self.value = value }
    var body: some View {
        ViewThatFits(in: .horizontal) {
            HStack(alignment: .firstTextBaseline, spacing: 16) {
                titleText.fixedSize(horizontal: true, vertical: true)
                Spacer(minLength: 8)
                valueText
                    .multilineTextAlignment(.trailing)
                    .fixedSize(horizontal: true, vertical: true)
            }
            VStack(alignment: .leading, spacing: 3) {
                titleText
                valueText
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .fixedSize(horizontal: false, vertical: true)
        .accessibilityElement(children: .combine)
    }

    private var titleText: some View {
        Text(title).font(.deck(.subheadline)).foregroundStyle(DeckTheme.muted)
    }

    private var valueText: some View {
        Text(value).font(.deckMono(.footnote)).foregroundStyle(DeckTheme.text)
    }
}

func libraryEngineName(_ engine: String) -> String {
    ["vllm": "vLLM", "mlx": "MLX", "sglang": "SGLang", "ds4": "DS4", "ninfer": "NInfer"][engine] ?? engine
}

/// The runtime a downloaded format runs on.
func libraryEngine(for format: String) -> String {
    format == "ninfer" ? "ninfer" : format == "gguf" ? "llama.cpp" : format == "mlx" ? "mlx" : "vllm"
}

extension View {
    /// Asks before an unload, naming the machines it frees and how long the model
    /// takes to load again, as the web's Library does.
    func unloadConfirmation(model: DeckModel, isPresented: Binding<Bool>) -> some View {
        modifier(UnloadConfirmation(model: model, isPresented: isPresented))
    }
}

struct UnloadConfirmation: ViewModifier {
    @Environment(DeckStore.self) private var store
    let model: DeckModel
    @Binding var isPresented: Bool

    func body(content: Content) -> some View {
        content.alert("Unload \(store.fleet.modelTitle(model))?", isPresented: $isPresented) {
            Button("Unload model", role: .destructive) { Task { await store.modelAction("unload", model: model) } }
            Button("Keep it loaded", role: .cancel) {}
        } message: {
            Text(Self.message(model, state: store.state, fleet: store.fleet))
        }
    }

    static func message(_ model: DeckModel, state: DeckState?, fleet: Fleet) -> String {
        let labels = fleet.modelMachineIDs(model).map(fleet.label)
        let machines = labels.count > 1 ? labels.dropLast().joined(separator: ", ") + " and " + labels[labels.count - 1] : labels.joined()
        let reported = model.typicalLoadSeconds ?? (state?.loading?.model == model.id ? state?.loading?.typicalSeconds : nil)
        guard let typical = reported, typical.isFinite, typical > 0 else { return "It frees its memory on \(machines)." }
        return "It frees its memory on \(machines). Loading it again takes about \(libraryLoadDuration(typical))."
    }
}

/// The status caption, the mark that carries it by form, and its colour: a semantic
/// colour only for a real ready or warning state.
private func libraryModelStatus(_ model: DeckModel, state: DeckState?) -> (text: String, mark: StateMark.Form, color: Color) {
    guard let state, state.online else { return ("Unavailable", .unavailable, DeckTheme.muted) }
    guard state.models.contains(where: { $0.id == model.id }) else { return ("Profile unavailable", .unavailable, DeckTheme.muted) }
    if state.loading?.model == model.id { return ("Loading", .changing, DeckTheme.text2) }
    if model.available == false || ["missing", "unavailable"].contains(model.status) { return ("Files unavailable", .unavailable, DeckTheme.warn) }
    return state.running.contains(model.id) ? ("Ready", .live, DeckTheme.ready) : ("On disk", .idle, DeckTheme.muted)
}

struct ModelStorageView: View {
    @Environment(DeckStore.self) private var store
    @Environment(\.dismiss) private var dismiss
    @State private var inventory: StorageResponse?
    @State private var loading = false
    /// Counts reads, so only the latest one applies and none is skipped.
    @State private var reads = 0
    @State private var error: String?
    @State private var needsServerUpdate = false
    @State private var query = ""
    /// Set when opened from a downloaded model, to list only that model's copies.
    private let artifactID: String?

    init(artifactID: String? = nil) { self.artifactID = artifactID }

    private var items: [StorageItem] {
        (inventory?.items ?? []).filter {
            (artifactID == nil || $0.artifactId == artifactID) &&
                (query.isEmpty || (storageCopyName($0.name, artifactID: $0.artifactId, state: store.state) + " " + store.fleet.label($0.destination))
                    .localizedCaseInsensitiveContains(query))
        }
    }
    private var operationChanges: String {
        (store.state?.operations ?? []).filter { $0.kind == "delete-storage" }.map { $0.id + ":" + $0.status }.joined(separator: ",")
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 24) {
                    VStack(alignment: .leading, spacing: 8) {
                        if store.isDemo { LibraryDemoLabel() }
                        Text(artifactID == nil
                             ? "Delete model copies to reclaim space. Choose a machine, then review a model to see its files and the space you can recover. Files used by existing runtime profiles are protected and say why."
                             : "Each machine’s copy of this model. Review a copy to see its files and the space you can recover; copies on other machines stay available.")
                            .font(.deck(.subheadline)).foregroundStyle(DeckTheme.muted)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    .padding(.horizontal, 4)
                    if loading && inventory == nil {
                        ProgressView("Inspecting model storage…")
                            .tint(DeckTheme.muted)
                            .foregroundStyle(DeckTheme.muted)
                            .frame(maxWidth: .infinity, minHeight: 150)
                    } else if needsServerUpdate {
                        EmptyState(title: "Server update needed", message: "This server does not offer model storage inventory yet. Downloaded files can still be managed in Library.", symbol: "arrow.up.circle")
                        Button("Check again") { Task { await reload() } }
                            .buttonStyle(.deckPill)
                            .frame(maxWidth: .infinity)
                    } else {
                        if let error {
                            DeckCard {
                                Label(error, systemImage: "exclamationmark.circle")
                                    .font(.deck(.subheadline)).foregroundStyle(DeckTheme.error)
                                    .fixedSize(horizontal: false, vertical: true)
                                Button("Try again") { Task { await reload() } }
                                    .buttonStyle(.deckPill)
                            }
                        }
                        if let inventory {
                            LibraryShelf(title: "Machines") {
                                ForEach(Array(inventory.disks.enumerated()), id: \.element.id) { index, disk in
                                    StorageDiskRow(disk: disk, divider: index < inventory.disks.count - 1)
                                }
                            }
                        }
                        if items.isEmpty && inventory != nil {
                            EmptyState(title: query.isEmpty ? "No model copies found" : "No matching model copies", message: "Refresh after adding or removing files on your machines.", symbol: "internaldrive")
                        } else if !items.isEmpty {
                            LibraryShelf(title: "Model copies", detail: DeckFormat.count(items.count, "copy", "copies")) {
                                ForEach(Array(items.enumerated()), id: \.element.id) { index, item in
                                    NavigationLink {
                                        StorageItemDetailView(item: item) { Task { await reload() } }
                                    } label: {
                                        StorageItemRow(item: item, divider: index < items.count - 1)
                                    }
                                    .buttonStyle(.deckPressedRow)
                                    .accessibilityElement(children: .combine)
                                    .accessibilityIdentifier("storage-item-\(item.id)")
                                }
                            }
                        }
                    }
                }
                .padding(.horizontal, 16)
                .padding(.vertical, 16)
                .frame(maxWidth: 720, alignment: .leading)
                .frame(maxWidth: .infinity)
            }
            .background(DeckTheme.background)
            .navigationTitle("Model storage")
            .navigationBarTitleDisplayMode(.inline)
            .deckNavigationBar()
            .searchable(text: $query, prompt: "Filter model copies")
            .refreshable { await reload() }
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button("Done") { dismiss() }.accessibilityIdentifier("close-model-storage")
                }
            }
            .task(id: operationChanges) { await reload() }
        }
        .foregroundStyle(DeckTheme.text)
        .tint(DeckTheme.accent)
        .presentationBackground(DeckTheme.background)
    }

    private func reload() async {
        guard let api = store.api else { return }
        reads += 1
        let read = reads
        loading = true
        error = nil
        needsServerUpdate = false
        defer { if read == reads { loading = false } }
        do {
            let response: StorageResponse = try await api.request("storage")
            guard api === store.api, read == reads, !Task.isCancelled else { return }
            inventory = response
        } catch let failure as DeckAPIError where failure.statusCode == 404 {
            guard api === store.api, read == reads, !Task.isCancelled else { return }
            inventory = nil
            needsServerUpdate = true
        } catch {
            if api === store.api, read == reads, !Task.isCancelled { self.error = error.localizedDescription }
        }
    }
}

/// A machine's model disk: the space left beside its name, and how full it is.
private struct StorageDiskRow: View {
    @Environment(DeckStore.self) private var store
    let disk: Disk
    let divider: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            VStack(alignment: .leading, spacing: 8) {
                InstrumentLabelRow(title: store.fleet.label(disk.id),
                                   value: disk.online ? "\(DeckFormat.bytes(max(0, disk.free - disk.reserved))) available of \(DeckFormat.bytes(disk.total))" : "Offline")
                if disk.online, disk.total > 0 {
                    DeckMeter(fraction: Double(disk.total - disk.free) / Double(disk.total))
                        .accessibilityHidden(true)
                }
            }
            .padding(.horizontal, 16)
            .padding(.vertical, 12)
            .accessibilityElement(children: .combine)
            if divider { DeckRule() }
        }
    }
}

private struct StorageItemRow: View {
    @Environment(DeckStore.self) private var store
    let item: StorageItem
    let divider: Bool

    var body: some View {
        let reason = item.protected ? (item.reason.isEmpty ? "Protected" : item.reason) : nil
        DeckRow(storageCopyName(item.name, artifactID: item.artifactId, state: store.state),
                detail: [store.fleet.label(item.destination), reason].compactMap { $0 }.joined(separator: "\n"),
                divider: divider,
                trailing: {
                    HStack(spacing: 8) {
                        if item.protected {
                            Image(systemName: "lock")
                                .font(.system(size: 13, weight: .medium))
                                .foregroundStyle(DeckTheme.muted)
                                .accessibilityLabel("Protected")
                        }
                        Text(DeckFormat.bytes(item.bytes))
                            .font(.deckMono(.caption))
                            .foregroundStyle(DeckTheme.muted)
                    }
                    .fixedSize(horizontal: true, vertical: false)
                })
    }
}

private struct StorageItemDetailView: View {
    @Environment(DeckStore.self) private var store
    @Environment(\.dismiss) private var dismiss
    let item: StorageItem
    let onDeletion: () -> Void
    @State private var preview: StorageDeletePreview?
    @State private var loadingPreview = false
    @State private var showPreview = false
    @State private var error: String?

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 24) {
                VStack(alignment: .leading, spacing: 8) {
                    if store.isDemo { LibraryDemoLabel() }
                    Text(storageCopyName(item.name, artifactID: item.artifactId, state: store.state))
                        .font(.deck(.title2, .semibold)).foregroundStyle(DeckTheme.text)
                        .fixedSize(horizontal: false, vertical: true)
                }
                .padding(.horizontal, 4)
                DeckGroup {
                    DeckFactRow("Machine", value: store.fleet.label(item.destination))
                    DeckFactRow("Files", value: DeckFormat.bytes(item.bytes))
                    DeckFactRow("Estimated space recovered", value: DeckFormat.bytes(item.reclaimBytes))
                    DeckFactRow("Source", value: item.origin == "ownlight" ? "\(Brand.name) download" : "Existing model files", divider: false)
                }
                if item.protected {
                    DeckCard {
                        Label("Protected model files", systemImage: "lock.shield")
                            .font(.deck(.callout, .semibold)).foregroundStyle(DeckTheme.text)
                        Text(item.reason.isEmpty ? "These files cannot be deleted through \(Brand.name)." : item.reason)
                            .font(.deck(.subheadline)).foregroundStyle(DeckTheme.muted)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
                if !item.profiles.isEmpty {
                    VStack(alignment: .leading, spacing: 8) {
                        LibraryShelf(title: item.protected ? "Profiles using these files" : "Profiles included in deletion") {
                            ForEach(Array(item.profiles.enumerated()), id: \.element) { index, id in
                                DeckRow(storageProfileName(id, models: store.models), divider: index < item.profiles.count - 1, chevron: false)
                            }
                        }
                        if !item.protected {
                            Text("Deleting this copy also removes these runtime profiles. Review all affected items before confirming.")
                                .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                                .fixedSize(horizontal: false, vertical: true)
                                .padding(.horizontal, 4)
                        }
                    }
                }
                VStack(alignment: .leading, spacing: 10) {
                    if let error {
                        Label(error, systemImage: "exclamationmark.circle")
                            .font(.deck(.subheadline)).foregroundStyle(DeckTheme.error)
                            .fixedSize(horizontal: false, vertical: true)
                            .padding(.horizontal, 4)
                    }
                    DeckGroup {
                        Button { Task { await fetchPreview() } } label: {
                            HStack(spacing: 10) {
                                if loadingPreview { ProgressView().tint(DeckTheme.muted) }
                                Label(loadingPreview ? "Preparing review…" : "Review deletion", systemImage: "trash")
                                    .fixedSize(horizontal: false, vertical: true)
                            }
                        }
                        .buttonStyle(LibraryRowButtonStyle(kind: .destructive))
                        .disabled(item.protected || !store.canManage(on: [item.destination]) || loadingPreview)
                        .accessibilityIdentifier("review-storage-delete")
                    }
                    if !store.canManage(on: [item.destination]) {
                        ModelManagementNotice(machines: [item.destination], heldMessage: storageHeldMessage(item.destination, fleet: store.fleet))
                            .padding(.horizontal, 4)
                    }
                    Text("The server checks the current files and affected profiles before preparing a time-limited review.")
                        .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                        .fixedSize(horizontal: false, vertical: true)
                        .padding(.horizontal, 4)
                }
            }
            .padding(.horizontal, 16)
            .padding(.vertical, 16)
            .frame(maxWidth: 700, alignment: .leading)
            .frame(maxWidth: .infinity)
        }
        .background(DeckTheme.background)
        .navigationTitle("Stored model")
        .navigationBarTitleDisplayMode(.inline)
        .deckNavigationBar()
        .sheet(isPresented: $showPreview) {
            if let preview {
                StorageDeleteReviewView(preview: preview) {
                    showPreview = false
                    onDeletion()
                    dismiss()
                }
            }
        }
    }

    private func fetchPreview() async {
        guard let api = store.api, store.canManage(on: [item.destination]), !item.protected else { return }
        loadingPreview = true
        error = nil
        defer { loadingPreview = false }
        do {
            let result: StorageDeletePreview = try await api.request("storage/preview-delete", method: "POST", body: .object(["id": .string(item.id)]))
            guard api === store.api, !Task.isCancelled else { return }
            preview = result
            showPreview = true
        } catch {
            if api === store.api, !Task.isCancelled { self.error = error.localizedDescription }
        }
    }
}

private struct StorageDeleteReviewView: View {
    @Environment(DeckStore.self) private var store
    @Environment(\.dismiss) private var dismiss
    let preview: StorageDeletePreview
    let onDeletion: () -> Void
    @State private var confirming = false
    @State private var deleting = false
    @State private var error: String?

    private var copyName: String { storageCopyName(preview.name, artifactID: preview.artifactId, state: store.state) }

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 24) {
                    VStack(alignment: .leading, spacing: 6) {
                        if store.isDemo { LibraryDemoLabel() }
                        Text(copyName).font(.deck(.title2, .semibold)).foregroundStyle(DeckTheme.text)
                            .fixedSize(horizontal: false, vertical: true)
                        Text("Review the exact model copy and profiles that will be removed.")
                            .font(.deck(.subheadline)).foregroundStyle(DeckTheme.muted)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    .padding(.horizontal, 4)
                    DeckGroup {
                        DeckFactRow("Machine", value: store.fleet.label(preview.destination))
                        DeckFactRow("Files to delete", value: DeckFormat.bytes(preview.bytes))
                        DeckFactRow("Estimated space recovered", value: DeckFormat.bytes(preview.reclaimBytes),
                                       divider: preview.profiles.isEmpty)
                        if preview.profiles.isEmpty {
                            DeckFactRow("Runtime profiles removed", value: "None", divider: false)
                        }
                    }
                    if !preview.profiles.isEmpty {
                        LibraryShelf(title: "Runtime profiles to remove") {
                            ForEach(Array(preview.profiles.enumerated()), id: \.element) { index, id in
                                DeckRow(storageProfileName(id, models: store.models), divider: index < preview.profiles.count - 1, chevron: false)
                            }
                        }
                    }
                    VStack(alignment: .leading, spacing: 12) {
                        Text("Copies on other machines stay available. Loaded models will be unloaded before deletion.")
                            .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                            .fixedSize(horizontal: false, vertical: true)
                            .padding(.horizontal, 4)
                        if let error {
                            Label(error, systemImage: "exclamationmark.circle")
                                .font(.deck(.subheadline)).foregroundStyle(DeckTheme.error)
                                .fixedSize(horizontal: false, vertical: true)
                                .padding(.horizontal, 4)
                        }
                        TimelineView(.periodic(from: .now, by: 1)) { timeline in
                            let remaining = max(0, preview.expiresAt - timeline.date.timeIntervalSince1970)
                            VStack(alignment: .leading, spacing: 12) {
                                Label(remaining > 0 ? "Review expires in \(Int(remaining) / 60)m \(Int(remaining) % 60)s" : "This review expired. Close it and review the model again.", systemImage: "clock")
                                    .font(remaining > 0 ? .deckMono(.caption) : .deck(.footnote)).foregroundStyle(DeckTheme.muted)
                                    .fixedSize(horizontal: false, vertical: true)
                                    .padding(.horizontal, 4)
                                Button(role: .destructive) { confirming = true } label: {
                                    HStack(spacing: 10) {
                                        if deleting { ProgressView().tint(DeckTheme.onAccent) }
                                        Text(deleting ? "Requesting deletion…" : "Delete model copy")
                                            .fixedSize(horizontal: false, vertical: true)
                                    }
                                    .frame(maxWidth: .infinity)
                                }
                                .buttonStyle(.deckProminent(DeckTheme.error))
                                .disabled(remaining <= 0 || !store.canManage(on: [preview.destination]) || deleting || preview.protected)
                                .accessibilityIdentifier("confirm-storage-delete")
                            }
                        }
                        if !store.canManage(on: [preview.destination]) {
                            ModelManagementNotice(machines: [preview.destination], heldMessage: storageHeldMessage(preview.destination, fleet: store.fleet))
                                .padding(.horizontal, 4)
                        }
                        Text("Deletion cannot be undone. The server rechecks file ownership and the review before removing anything.")
                            .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                            .fixedSize(horizontal: false, vertical: true)
                            .padding(.horizontal, 4)
                    }
                }
                .padding(.horizontal, 16)
                .padding(.vertical, 16)
                .frame(maxWidth: 700, alignment: .leading)
                .frame(maxWidth: .infinity)
            }
            .background(DeckTheme.background)
            .navigationTitle("Review deletion")
            .navigationBarTitleDisplayMode(.inline)
            .deckNavigationBar()
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button("Cancel") { dismiss() }
                        .disabled(deleting)
                        .accessibilityIdentifier("cancel-storage-review")
                }
            }
            .interactiveDismissDisabled(deleting)
            .alert("Delete model copy?", isPresented: $confirming) {
                Button("Delete model copy", role: .destructive) { Task { await deleteReviewedCopy() } }
                Button("Keep model", role: .cancel) {}
            } message: {
                Text(confirmationMessage)
            }
        }
        .foregroundStyle(DeckTheme.text)
        .tint(DeckTheme.accent)
        .presentationBackground(DeckTheme.background)
    }

    private var confirmationMessage: String {
        var message = "Delete “\(copyName)” (\(DeckFormat.bytes(preview.bytes))) from \(store.fleet.label(preview.destination))."
        if !preview.profiles.isEmpty {
            message += " Also remove these runtime profiles: " + preview.profiles.map { storageProfileName($0, models: store.models) }.joined(separator: ", ") + "."
        }
        return message
    }

    private func deleteReviewedCopy() async {
        guard let api = store.api, store.canManage(on: [preview.destination]), !preview.protected else { return }
        guard preview.expiresAt > Date().timeIntervalSince1970 else { error = "This review expired. Close it and review the model again."; return }
        let name = copyName
        deleting = true
        error = nil
        var succeeded = false
        await store.perform {
            try await api.send("storage/delete", body: .object(["token": .string(preview.token)]))
            succeeded = true
        }
        guard api === store.api else { return }
        deleting = false
        if succeeded {
            store.notice = "Deletion requested for \(name). Follow its progress in Activity."
            onDeletion()
        } else {
            error = store.errorMessage ?? "The model copy could not be deleted. Review it again before retrying."
        }
    }
}

struct LibraryDemoLabel: View {
    var body: some View {
        Label {
            Text("Demo data, no live machine changes").foregroundStyle(DeckTheme.text2)
        } icon: {
            Image(systemName: "testtube.2").foregroundStyle(DeckTheme.muted)
        }
        .font(.deck(.caption, .medium))
        .fixedSize(horizontal: false, vertical: true)
    }
}

/// A copy this server downloaded is named by its repository too, since a file name alone can be ambiguous.
private func storageCopyName(_ name: String, artifactID: String?, state: DeckState?) -> String {
    guard let artifact = state?.artifacts.first(where: { $0.id == artifactID }) else { return name }
    return artifact.repo + ": " + name
}

/// Deletion waits only while this machine loads or unloads a model; requests
/// here or elsewhere never block it.
private func storageHeldMessage(_ destination: String, fleet: Fleet) -> String {
    "Deletion is temporarily disabled. A model operation is running on \(fleet.label(destination)). Wait for it to finish. You can still browse model storage."
}

private func storageProfileName(_ id: String, models: [DeckModel]) -> String {
    models.first(where: { $0.id == id }).map { $0.name + " (" + id + ")" } ?? id
}
