import SwiftUI

/// The one sheet behind the hamburger, and the list pane beside the conversation in a
/// split: the connection line, every other destination with a live reading, and the
/// conversations on Spark 1.
struct MenuSheet: View {
    @Environment(DeckStore.self) private var store
    @Environment(\.deckPane) private var pane
    @Environment(\.deckRail) private var rail
    @Environment(\.dynamicTypeSize) private var typeSize
    @State private var connectionPresented = false
    @State private var deleting: ChatSummary?
    @State private var chatQuery = ""

    private var filteredChats: [ChatSummary] {
        let query = chatQuery.trimmingCharacters(in: .whitespacesAndNewlines)
        return query.isEmpty ? store.chats : store.chats.filter { $0.title.localizedCaseInsensitiveContains(query) }
    }

    /// Today, Yesterday and Earlier, in the order the conversations are listed.
    private var chatDays: [(day: String, chats: [ChatSummary])] {
        var days: [(day: String, chats: [ChatSummary])] = []
        for chat in filteredChats {
            let day = chat.day()
            if days.last?.day == day { days[days.count - 1].chats.append(chat) } else { days.append((day, [chat])) }
        }
        return days
    }

    var body: some View {
        VStack(spacing: 0) {
            header
            List {
                Section {
                    tiles
                        .listRowInsets(EdgeInsets(top: 8, leading: 0, bottom: 0, trailing: 0))
                        .listRowBackground(Color.clear)
                        .listRowSeparator(.hidden)
                }
                Section {
                    if store.chats.isEmpty {
                        Text("Your conversations are saved on \(store.fleet.label("head")) and listed here.")
                            .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                            .fixedSize(horizontal: false, vertical: true)
                            .padding(.vertical, 8)
                            .listRowBackground(DeckTheme.sheetPanel)
                    } else {
                        conversationFilter
                        if filteredChats.isEmpty {
                            Text("No conversation matches this filter.")
                                .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                                .fixedSize(horizontal: false, vertical: true)
                                .padding(.vertical, 8)
                                .listRowBackground(DeckTheme.sheetPanel)
                        }
                    }
                } header: {
                    ScreenSection("Conversations", detail: "on \(store.fleet.label("head"))")
                        .textCase(nil)
                        .padding(.horizontal, -16)
                        .padding(.bottom, 2)
                } footer: {
                    if store.isDemo && filteredChats.isEmpty {
                        demoNote
                    }
                }
                ForEach(Array(chatDays.enumerated()), id: \.element.day) { index, group in
                    Section {
                        ForEach(group.chats) { item in conversationRow(item) }
                    } header: {
                        Text(group.day).font(.deck(.footnote, .medium)).foregroundStyle(DeckTheme.muted)
                            .textCase(nil)
                            .padding(.horizontal, -12)
                            .accessibilityAddTraits(.isHeader)
                    } footer: {
                        if store.isDemo && index == chatDays.count - 1 { demoNote }
                    }
                }
            }
            .listStyle(.insetGrouped)
            .listSectionSpacing(pane == .list ? 14 : 22)
            .scrollContentBackground(.hidden)
            .contentMargins(.leading, 16, for: .scrollContent)
            // An inset list measures its margin from the window's edge, under the Duo's side band.
            .contentMargins(.trailing, 16 + rail, for: .scrollContent)
            .contentMargins(.top, 0, for: .scrollContent)
        }
        .safeAreaInset(edge: .bottom, spacing: 0) { newConversation }
        .background(DeckTheme.sheet)
        .sheet(isPresented: $connectionPresented) { ConnectionView(isSheet: true) }
        .alert("Delete this conversation?", isPresented: Binding(get: { deleting != nil }, set: { if !$0 { deleting = nil } })) {
            Button("Cancel", role: .cancel) { deleting = nil }
            Button("Delete conversation", role: .destructive) {
                if let id = deleting?.id { Task { await store.deleteChat(id) } }
                deleting = nil
            }
        } message: {
            Text("“\(deleting?.title ?? "This conversation")” and its messages will be deleted\(store.isDemo ? " from this demo" : " from your server"). Any running reply will stop and queued messages will be removed.")
        }
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("menu-sheet")
    }

    // MARK: Header

    private var header: some View {
        HStack(alignment: .top, spacing: 8) {
            VStack(alignment: .leading, spacing: 3) {
                Button {
                    if store.selectedTab != .chat { store.selectedTab = .chat }
                    store.menuPresented = false
                } label: {
                    Text(Brand.name).font(.deck(.title2, .semibold)).foregroundStyle(DeckTheme.text)
                }
                .buttonStyle(PressDimStyle())
                .accessibilityLabel("\(Brand.name), go to Chat")
                .accessibilityIdentifier("menu-chat")
                HStack(alignment: .firstTextBaseline, spacing: 7) {
                    StateMark(store.isReachable ? .live : .unavailable).centredOnCapitals(of: .footnote)
                    Text(statusLine).font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                        .fixedSize(horizontal: false, vertical: true)
                }
                .accessibilityElement(children: .combine)
                .accessibilityIdentifier(store.isDemo ? "demo-banner" : "connection-banner")
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            if !store.isReachable {
                Button { Task { await store.refresh() } } label: { Label("Retry connection", systemImage: "arrow.clockwise") }
                    .buttonStyle(.deckRaisedCircle)
                    .accessibilityIdentifier("retry-connection")
            }
            Button { connectionPresented = true } label: { Label("Connection settings", systemImage: "gearshape") }
                .buttonStyle(.deckRaisedCircle)
                .accessibilityIdentifier("connection-settings")
            if pane == .single {
                Button { store.menuPresented = false } label: { Label("Close", systemImage: "xmark") }
                    .buttonStyle(.deckRaisedCircle)
                    .accessibilityIdentifier("close-menu")
            }
        }
        .padding(.horizontal, 20).padding(.top, pane == .single ? 18 : 8).padding(.bottom, 4)
    }

    private var statusLine: String {
        guard store.isReachable else { return store.connectionProblem ?? "Connection unavailable. Showing saved state." }
        let ready = store.state?.running.count ?? 0
        return (store.isDemo ? "Demo" : "Connected") + " · " + DeckFormat.count(ready, "model", "models") + " ready"
    }

    // MARK: Destinations

    /// One dense panel of rows, so the conversations, which the owner opens most,
    /// start in the first screenful rather than under a grid of tiles.
    private var tiles: some View {
        VStack(spacing: 0) {
            tasksTile
            DeckRule()
            libraryTile
            DeckRule()
            machinesTile
            DeckRule()
            discoverTile
            DeckRule()
            activityTile
            DeckRule()
            DestinationTile(tab: .images, title: "Create", symbol: "photo", spoken: "ComfyUI", action: { open(.images) }) {
                Text("Images and videos").font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
            }
        }
        .background(DeckTheme.sheetPanel, in: RoundedRectangle(cornerRadius: DeckTheme.groupRadius, style: .continuous))
    }

    private func open(_ tab: DeckTab) {
        if pane == .single { store.open.close(tab) }
        store.selectedTab = tab
        store.menuPresented = false
    }

    private var tasksTile: some View {
        let index = store.taskIndex
        let working = index?.tasks.filter { TaskWords.isActive($0.status) }.count ?? 0
        let waiting = index?.tasks.filter(TaskWords.needsOwner).count ?? 0
        var parts: [Reading.Part]
        if let index {
            if index.tasks.isEmpty {
                parts = [.muted("No tasks yet")]
            } else {
                parts = [.figure("\(working)"), .muted(" working")]
                if waiting > 0 { parts += [.separator, .figure("\(waiting)"), .muted(" need\(waiting == 1 ? "s" : "") you")] }
            }
        } else {
            parts = [.muted(store.taskIndexError == nil ? "Connecting" : "Task service unavailable")]
        }
        let reading = parts
        return DestinationTile(tab: .tasks, title: "Tasks", symbol: "checklist", spoken: Reading.spoken(reading), action: { open(.tasks) }) {
            Reading(parts: reading)
        }
    }

    private var libraryTile: some View {
        let running = store.state?.running.count ?? 0
        let onDisk = max(0, store.models.count - running)
        let reading: [Reading.Part] = [.figure("\(running)"), .muted(" loaded"), .separator, .figure("\(onDisk)"), .muted(" on disk")]
        return DestinationTile(tab: .library, title: "Library", symbol: "square.stack.3d.up", spoken: Reading.spoken(reading), action: { open(.library) }) {
            Reading(parts: reading)
        }
    }

    private var machinesTile: some View {
        let machines = store.fleet.machines
        let online = machines.filter(\.online).count
        let watts = machines.compactMap { $0.telemetry?.powerWatts }
        var parts: [Reading.Part] = [.figure("\(online)"), .muted("/\(machines.count) online"), .separator]
        if watts.isEmpty { parts.append(.muted("—")) } else { parts += [.figure(String(format: "%.0f", watts.reduce(0, +))), .muted(" W")] }
        let reading = parts
        return DestinationTile(tab: .machines, title: "Machines", symbol: "server.rack", spoken: Reading.spoken(reading), action: { open(.machines) }) {
            Reading(parts: reading)
        }
    }

    private var discoverTile: some View {
        let downloads = store.state?.downloads ?? []
        let active = downloads.filter { LiveMetrics.activeStatus($0.status) }
        let first = active.first
        let fraction = first.map { $0.total > 0 ? Double($0.bytes) / Double($0.total) : 0 }
        let reading: [Reading.Part] = fraction.map {
            [.figure("\(active.count)"), .muted(active.count == 1 ? " download" : " downloads"), .separator, .figure(LiveMetrics.percent($0 * 100))]
        } ?? [.muted("Search Hugging Face")]
        return DestinationTile(tab: .discover, title: "Discover", symbol: "magnifyingglass", spoken: Reading.spoken(reading), action: { open(.discover) }) {
            VStack(alignment: .trailing, spacing: 5) {
                Reading(parts: reading)
                if let fraction { DeckMeter(fraction: fraction).frame(width: 96, height: 2) }
            }
        }
    }

    private var activityTile: some View {
        let generation = LiveMetrics.generationRate(store.traces, counters: store.state?.runtime ?? [])
        let live = store.traces.filter { LiveMetrics.activeStatus($0.status) }.count
        var parts: [Reading.Part] = generation.value.map { [.signal(DeckFormat.figure($0))] } ?? [.muted("—")]
        parts += [.muted(" tok/s"), .separator]
        if live == 0 { parts.append(.muted("idle")) } else { parts += [.figure("\(live)"), .muted(live == 1 ? " request" : " requests")] }
        let reading = parts
        return DestinationTile(tab: .activity, title: "Activity", symbol: "waveform.path.ecg", spoken: Reading.spoken(reading), action: { open(.activity) }) {
            Reading(parts: reading)
        }
    }

    /// What Duet Studio is doing now, from the job the server last read: "Rendering
    /// harbour-lights shot 3", or Idle.
    private func studioTile(_ studio: StudioStatus) -> some View {
        let job = studio.jobs?.first
        let parts: [Reading.Part]
        if !studio.online {
            parts = [.muted("Studio not answering")]
        } else if let job {
            let more = (studio.jobs?.count ?? 1) - 1
            parts = [.muted(StudioWords.reading(step: job.step, project: job.project, label: job.label))]
                + (more > 0 ? [.separator, .figure("+\(more)")] : [])
        } else {
            parts = [.muted("Idle")]
        }
        return DestinationTile(tab: .studio, title: "Studio", symbol: "film.stack", spoken: Reading.spoken(parts), action: { open(.studio) }) {
            Reading(parts: parts)
        }
    }

    // MARK: Conversations

    private func conversationRow(_ item: ChatSummary) -> some View {
        let model = store.models.first { $0.id == item.model }
        let name = model.map { store.fleet.modelTitle($0) + ($0.nodes > 1 ? ", " + store.fleet.modelMachine($0) : "") } ?? item.model
        let generating = item.activeRequest != nil
        let open = item.id == store.chat?.id
        return Button {
            Task { await store.openChat(item.id); if store.chat?.id == item.id { store.menuPresented = false } }
        } label: {
            HStack(alignment: .center, spacing: 12) {
                VStack(alignment: .leading, spacing: 3) {
                    Text(item.title).font(.deck(.callout, .semibold)).foregroundStyle(DeckTheme.text)
                        .lineLimit(2).fixedSize(horizontal: false, vertical: true)
                    HStack(alignment: .center, spacing: 6) {
                        if generating { BreathingMark(diameter: 6) }
                        Text(generating ? "Generating · " + name : name)
                            .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted).lineLimit(1)
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                Text(generating ? "now" : DeckFormat.recency(item.updatedAt))
                    .font(.deckMono(.caption)).foregroundStyle(DeckTheme.muted)
            }
            .padding(.vertical, 4)
            .contentShape(Rectangle())
        }
        .buttonStyle(.borderless)
        // Opening waits for any other change the store is making, so the row says so.
        .disabled(store.isBusy)
        .accessibilityLabel([item.title, generating ? "generating" : nil, name].compactMap { $0 }.joined(separator: ", "))
        .accessibilityIdentifier("chat-row-\(item.id)")
        .listRowBackground(open ? DeckTheme.selection : DeckTheme.sheetPanel)
        .listRowSeparatorTint(DeckTheme.border)
        .swipeActions(allowsFullSwipe: false) {
            Button(role: .destructive) { deleting = item } label: { Label("Delete", systemImage: "trash") }
                .tint(DeckTheme.error)
                .disabled(!store.isReachable || store.isBusy)
                .accessibilityIdentifier("delete-chat-\(item.id)")
        }
        .contextMenu {
            Button(role: .destructive) { deleting = item } label: { Label("Delete conversation", systemImage: "trash") }
                .disabled(!store.isReachable || store.isBusy)
        }
    }

    private var demoNote: some View {
        Text("Demo conversations, stored only in this demo")
            .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
            .padding(.horizontal, -16)
    }

    private var conversationFilter: some View {
        HStack(alignment: .center, spacing: 8) {
            Image(systemName: "magnifyingglass").font(.system(size: 15, weight: .medium))
                .foregroundStyle(DeckTheme.muted).accessibilityHidden(true)
            TextField("Filter conversations", text: $chatQuery, prompt: Text("Filter conversations").foregroundStyle(DeckTheme.muted))
                .font(.deck(.body)).foregroundStyle(DeckTheme.text)
                .textInputAutocapitalization(.never).autocorrectionDisabled()
                .frame(minHeight: 44)
                .accessibilityIdentifier("conversation-filter")
        }
        .listRowInsets(EdgeInsets(top: 0, leading: 16, bottom: 0, trailing: 16))
        .listRowBackground(DeckTheme.sheetPanel)
    }

    private var newConversation: some View {
        Button {
            store.newConversation(modelID: store.selectedModelID)
            store.menuPresented = false
        } label: {
            Label("New conversation", systemImage: "plus").frame(maxWidth: .infinity)
        }
        .buttonStyle(.deckProminent)
        .disabled(store.selectedModel == nil || store.isBusy || !store.isReachable)
        .accessibilityIdentifier("new-chat")
        .padding(.horizontal, 16).padding(.top, 12).padding(.bottom, 10)
        .background(alignment: .top) {
            LinearGradient(stops: [.init(color: DeckTheme.sheet.opacity(0), location: 0),
                                   .init(color: DeckTheme.sheet, location: 0.45)],
                           startPoint: .top, endPoint: .bottom)
                .padding(.top, -28)
                .ignoresSafeArea(edges: .bottom)
                .allowsHitTesting(false)
        }
    }
}

/// One destination on the menu: its symbol, its name and a reading from the fleet
/// at the trailing edge; the reading drops under the name at the accessibility sizes.
private struct DestinationTile<Content: View>: View {
    @Environment(\.dynamicTypeSize) private var typeSize
    @Environment(\.deckPane) private var pane
    let tab: DeckTab
    let title: String
    let symbol: String
    /// The reading as VoiceOver says it, since the tile speaks as one button.
    let spoken: String
    let action: () -> Void
    @ViewBuilder var reading: Content

    var body: some View {
        Button(action: action) {
            let layout = typeSize.isAccessibilitySize
                ? AnyLayout(VStackLayout(alignment: .leading, spacing: 4))
                : AnyLayout(HStackLayout(alignment: .center, spacing: 12))
            HStack(alignment: .center, spacing: 12) {
                Image(systemName: symbol).font(.system(size: 16, weight: .regular))
                    .foregroundStyle(DeckTheme.muted).frame(width: 22).accessibilityHidden(true)
                layout {
                    Text(title).font(.deck(.callout, .semibold)).foregroundStyle(DeckTheme.text)
                        .frame(maxWidth: typeSize.isAccessibilitySize ? .infinity : nil, alignment: .leading)
                    if !typeSize.isAccessibilitySize { Spacer(minLength: 0) }
                    reading.multilineTextAlignment(typeSize.isAccessibilitySize ? .leading : .trailing)
                }
            }
            // Beside the conversation the rows close up, so the list of others starts above the foot.
            .padding(.horizontal, 16).padding(.vertical, pane == .list ? 6 : 11)
            .frame(maxWidth: .infinity, minHeight: pane == .list ? 44 : 52, alignment: .leading)
            .contentShape(Rectangle())
        }
        .buttonStyle(PressDimStyle())
        .accessibilityElement(children: .ignore)
        .accessibilityAddTraits(.isButton)
        .accessibilityLabel(title)
        .accessibilityValue(spoken)
        .accessibilityIdentifier("menu-\(tab.rawValue)")
    }
}

/// A tile's reading: figures in the figure face and the legend colour, words in the reading face, muted,
/// a live figure in the signal colour, and a dot between readings.
private struct Reading: View {
    enum Part {
        case figure(String)
        case signal(String)
        case muted(String)
        case separator
    }

    let parts: [Part]

    /// The parts as one spoken line, with a pause where the dot sits.
    static func spoken(_ parts: [Part]) -> String {
        parts.map { part in
            switch part {
            case .figure(let value), .signal(let value), .muted(let value): return value
            case .separator: return ", "
            }
        }.joined()
    }

    var body: some View {
        parts.reduce(Text("")) { text, part in
            switch part {
            case .figure(let value): return text + Text(value).font(.deckMono(.footnote)).foregroundStyle(DeckTheme.text)
            case .signal(let value): return text + Text(value).font(.deckMono(.footnote)).foregroundStyle(DeckTheme.accent)
            case .muted(let value): return text + Text(value)
            case .separator: return text + Text(" · ")
            }
        }
        .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
        .fixedSize(horizontal: false, vertical: true)
    }
}
