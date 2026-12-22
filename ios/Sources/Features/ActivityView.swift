import SwiftUI

struct ActivityView: View {
    @Environment(DeckStore.self) private var store
    @Environment(\.dynamicTypeSize) private var typeSize
    @Environment(\.deckPane) private var pane
    @State private var requestFilter = "All"
    @State private var query = ""
    @State private var connectionPresented = false
    @State private var clearPresented = false
    @State private var recoveryPresented = false
    @State private var sessions: [RequestSession] = []
    @State private var chosenSession = ""
    @State private var sessionError: String?
    @State private var startingSession = false
    @State private var followed: String?
    @State private var history = RequestFeed()
    @State private var logExpanded = false
    /// The log shows its newest lines until the owner asks for all of them.
    private static let shortLog = 14

    var body: some View {
        NavigationStack(path: store.path(\.request, in: pane)) {
            ScrollView {
                VStack(alignment: .leading, spacing: 22) {
                    rateHero
                    if !live.isEmpty { inFlight }
                    followedRequest
                    if let sessionError { errorLabel(sessionError) }
                    if let message = history.errorMessage { errorLabel(message) }
                    requestList
                    requestLog
                    if let session { SessionSummaryView(session: session) }
                    sessionActions
                }
                // The chrome fades 28 points into the content; the figure starts under clear canvas.
                .padding(.horizontal, 16).padding(.top, 24).padding(.bottom, 32)
                .frame(maxWidth: 720).frame(maxWidth: .infinity)
            }
            .refreshable { await store.refresh(); await reloadSessions() }
            .background(DeckTheme.background)
            // The chrome hides the bar; the title still names this screen on the back
            // control of a pushed request.
            .navigationTitle("Activity")
            .screenChrome { chrome }
            .navigationDestination(for: String.self) { _ in
                if let trace = store.shownRequest { RequestDetailView(trace: trace) }
            }
            .sheet(isPresented: $connectionPresented) { APIConnectionView() }
            .alert("Resume recovery?", isPresented: $recoveryPresented) {
                Button("Cancel", role: .cancel) {}
                Button("Resume recovery") { Task { await store.resumeRecovery() } }
            } message: {
                Text("The server unloads every model on every machine and checks their memory, then reopens model changes and chat. It refuses while requests or model operations are still running.")
            }
            .alert("Delete all session data?", isPresented: $clearPresented) {
                Button("Cancel", role: .cancel) {}
                Button("Delete all session data", role: .destructive) {
                    Task {
                        await store.deleteSessionData()
                        history.reset()
                        chosenSession = ""
                        await reloadSessions()
                    }
                }
            } message: {
                Text("This permanently deletes every session, request record and payload preview, then starts an empty session. Requests already in flight will not be recorded again. Saved chats remain.")
            }
            .task(id: store.isConnected) { await follow() }
            .onChange(of: chosenSession) { _, value in history.session = value.isEmpty ? nil : value }
        }
    }

    private var live: [RequestTrace] { store.traces.filter { LiveMetrics.activeStatus($0.status) } }
    /// The followed request, or the newest one actually running: a queued request has
    /// no progress to show yet.
    private var focused: RequestTrace? {
        live.first { $0.id == followed } ?? live.first { $0.status != "queued" } ?? live.first
    }
    private var latest: RequestTrace? { store.traces.first { $0.status == "completed" } }
    private var reference: RequestTrace? { focused ?? latest }
    private var counters: [RuntimeCounters] { store.state?.runtime ?? [] }
    /// Only the followed request's own model. Another model's counters are not this
    /// request's, so an unmatched model leaves the runtime rows at "—"; with no
    /// request to read at all, the first loaded model's counters stand for the fleet.
    private var counter: RuntimeCounters? {
        guard let reference else { return counters.first }
        return counters.first { $0.model == reference.model }
    }
    private var generation: LiveMetrics.GenerationRate { LiveMetrics.generationRate(store.traces, counters: counters) }
    private var session: RequestSession? { sessions.first { $0.id == chosenSession } }
    private func modelOf(_ id: String) -> DeckModel? { store.models.first { $0.id == id } }
    private func name(_ model: String) -> String { modelOf(model)?.name ?? model }
    private func title(_ model: String) -> String { modelOf(model).map(store.fleet.modelTitle) ?? model }
    private func machine(_ trace: RequestTrace) -> String? { modelOf(trace.model).map(store.fleet.modelMachine) }
    /// Where a request came from and the machine answering it: "Model Deck chat · Spark 1".
    private func origin(_ trace: RequestTrace) -> String {
        [LiveMetrics.sourceLabel(trace.source), machine(trace)].compactMap { $0 }.joined(separator: " · ")
    }

    // MARK: Chrome

    private var chrome: some View {
        let streaming = !live.isEmpty
        return ScreenChrome(title: ScreenTitlePill(title: "Activity",
                                                   detail: streaming ? "live" : latest?.decodeTps.map(DeckFormat.rate),
                                                   live: streaming, identifier: "screen-title-activity")) {
            Button { connectionPresented = true } label: { Label("Connect an app", systemImage: "curlybraces") }
                .buttonStyle(.deckGlass)
                .accessibilityIdentifier("api-connection")
        }
    }

    // MARK: Hero

    private struct HeroReading {
        let value: Double?
        let estimated: Bool
        let mode: TuningScale.Mode
        let caption: String
    }

    /// Whose rate this is: the one model these requests run on and its machine, or
    /// how many models share the reading.
    private func place(of traces: [RequestTrace]) -> String? {
        let models = Set(traces.map(\.model))
        guard models.count == 1, let id = models.first else {
            return models.isEmpty ? nil : "\(models.count) models"
        }
        guard let model = modelOf(id) else { return id }
        return "\(store.fleet.modelTitle(model)) on \(store.fleet.modelMachine(model))"
    }

    /// The live rate while anything generates; between requests the needle rests on
    /// the last completed request's measured rate.
    private var hero: HeroReading {
        if generation.requests > 0 {
            let across = "across " + DeckFormat.count(generation.requests, "request", "requests")
            let caption = [across, generation.value == nil ? "no rate reported yet" : nil,
                           place(of: live.filter { $0.status == "generating" })]
            return HeroReading(value: generation.value, estimated: generation.estimated,
                               mode: generation.value == nil ? .off : .live,
                               caption: caption.compactMap { $0 }.joined(separator: " · "))
        }
        if !live.isEmpty {
            let caption = ["none generating yet", place(of: focused.map { [$0] } ?? [])]
            return HeroReading(value: nil, estimated: false, mode: .off,
                               caption: caption.compactMap { $0 }.joined(separator: " · "))
        }
        guard let latest else {
            return HeroReading(value: nil, estimated: false, mode: .off,
                               caption: "no completed requests in this session")
        }
        return HeroReading(value: latest.decodeTps, estimated: latest.decodeTpsEstimated == true,
                           mode: latest.decodeTps == nil ? .off : .rest,
                           caption: ["last request", place(of: [latest])].compactMap { $0 }.joined(separator: " · "))
    }

    private var rateHero: some View {
        let reading = hero
        // Under the accessibility sizes the figure stands alone: its unit and "estimated"
        // lead the caption instead of wrapping beside it.
        let compact = typeSize.isAccessibilitySize
        let caption = compact
            ? ["tok/s" + (reading.estimated ? ", estimated" : ""), reading.caption].joined(separator: " · ")
            : reading.caption
        return VStack(alignment: .leading, spacing: 14) {
            VStack(alignment: .leading, spacing: 0) {
                RateFigure(value: reading.value, estimated: reading.estimated && !compact,
                           unit: compact ? nil : "tok/s", size: .hero)
                    .foregroundStyle(reading.mode == .live ? DeckTheme.text : DeckTheme.muted)
                // The figure keeps its descent under the baseline; the caption sits closer than that.
                Text(caption)
                    .font(.deck(.subheadline)).foregroundStyle(DeckTheme.muted)
                    .fixedSize(horizontal: false, vertical: true)
                    .padding(.top, -6)
                TuningScale(value: reading.value, state: reading.mode, size: .hero)
                    .padding(.top, 14)
            }
            .accessibilityElement(children: .ignore)
            .accessibilityLabel(reading.mode == .live ? "Live generation rate" : "Generation rate")
            .accessibilityValue(spoken(reading))
            .accessibilityAddTraits([.isStaticText, .updatesFrequently])
            readings
            if let state = store.state, state.locked || state.maintenance {
                VStack(alignment: .leading, spacing: 10) {
                    Label(state.locked ? (state.lockReason.isEmpty ? "Model controls are paused until recovery finishes." : state.lockReason)
                                       : "The server is in maintenance. Downloads and model changes wait until it resumes.",
                          systemImage: "lock.shield")
                        .font(.deck(.footnote)).foregroundStyle(DeckTheme.warn).fixedSize(horizontal: false, vertical: true)
                    Button("Resume recovery") { recoveryPresented = true }
                        .buttonStyle(.deckPill)
                        .disabled(store.isBusy || !store.isReachable)
                        .accessibilityIdentifier("resume-recovery")
                }
            }
        }
        .padding(.horizontal, 4)
    }

    private func spoken(_ reading: HeroReading) -> String {
        let caption = reading.caption.replacingOccurrences(of: " · ", with: ", ")
        guard let value = reading.value, reading.mode != .off else { return "No reading, " + caption }
        return String(format: "%.1f tokens per second, ", value) + caption + (reading.estimated ? ", estimated" : "")
    }

    /// What the machines answering the followed or last request report, or the first
    /// loaded model's machines: their power added up, the warmest temperature and the
    /// busiest GPU.
    private var telemetry: [Machine] {
        let loaded = (store.state?.running ?? []).compactMap(modelOf)
        let subject = reference.flatMap { modelOf($0.model) } ?? loaded.first
        let machines = subject.map { store.fleet.modelMachineIDs($0).compactMap(store.fleet.machine) } ?? []
        return machines.filter(\.online).compactMap(\.telemetry)
    }

    private var readings: some View {
        let telemetry = telemetry
        let watts = telemetry.compactMap(\.powerWatts)
        let power = watts.isEmpty ? nil : watts.reduce(0, +)
        let temperature = telemetry.compactMap(\.temperature).max()
        let gpu = telemetry.compactMap(\.gpuUtilization).max()
        func whole(_ value: Double?) -> String? { value.map { String(format: "%.0f", $0) } }
        let machineLine = ReadingsLine(parts: ReadingsLine.joined([
            ReadingsLine.reading(whole(power), unit: " W"),
            ReadingsLine.reading(whole(temperature), unit: " °C"),
            [.muted("GPU "), .figure(gpu.map { String(format: "%.0f%%", $0) } ?? "—")],
        ]))
        .accessibilityLabel([power.map { String(format: "%.0f watts", $0) } ?? "power not reported",
                             temperature.map { String(format: "%.0f degrees", $0) } ?? "temperature not reported",
                             gpu.map { String(format: "GPU %.0f percent", $0) } ?? "GPU load not reported"].joined(separator: ", "))
        let running = store.state?.running.count ?? 0
        let machines = store.fleet.machines
        let online = machines.filter(\.online).count
        let fleetLine = ReadingsLine(parts: [.muted(DeckFormat.count(running, "model", "models")), .separator,
                                             .muted("\(online) of \(machines.count) online")])
            .accessibilityLabel("\(DeckFormat.count(running, "model", "models")) loaded, \(online) of \(machines.count) machines online")
        return ViewThatFits(in: .horizontal) {
            HStack(alignment: .firstTextBaseline, spacing: 12) {
                machineLine
                Spacer(minLength: 0)
                fleetLine
            }
            VStack(alignment: .leading, spacing: 4) {
                machineLine
                fleetLine
            }
        }
        .accessibilityAddTraits(.updatesFrequently)
    }

    // MARK: In flight

    private var inFlight: some View {
        let running = live.filter { $0.status != "queued" }.count
        let queued = live.count - running
        // One model for every request goes in the heading, so each row is named by
        // what tells it apart: its conversation, or its source and id.
        let oneModel = Set(live.map(\.model)).count == 1 ? live.first.map { title($0.model) } : nil
        let count = [oneModel, running > 0 ? "\(running) running" : nil, queued > 0 ? "\(queued) queued" : nil]
            .compactMap { $0 }.joined(separator: " · ")
        let rows = live.sorted { Self.flightOrder($0.status) < Self.flightOrder($1.status) }
        return VStack(alignment: .leading, spacing: 8) {
            ScreenSection("In flight", detail: count)
            DeckGroup {
                ForEach(Array(rows.enumerated()), id: \.element.id) { index, trace in
                    let chosen = live.count > 1 && trace.id == focused?.id
                    Button { followed = trace.id } label: {
                        InFlightRow(trace: trace, title: oneModel == nil ? title(trace.model) : requestName(trace),
                                    detail: inFlightDetail(trace, named: oneModel != nil),
                                    promptShare: promptShare(trace), divider: index < rows.count - 1)
                            .background(chosen ? DeckTheme.selection : Color.clear)
                    }
                    .buttonStyle(.deckPressedRow)
                    .accessibilityHint("Follows this request below")
                    .accessibilityAddTraits(chosen ? .isSelected : [])
                    .accessibilityIdentifier("in-flight-\(trace.id)")
                }
            }
        }
    }

    private func promptFraction(_ trace: RequestTrace?) -> Double {
        guard let progress = trace?.promptProgress, progress.total > 0 else { return 0 }
        return min(1, Double(progress.processed) / Double(progress.total))
    }

    private func promptShare(_ trace: RequestTrace) -> String? {
        guard trace.status == "processing", trace.promptProgress != nil else { return nil }
        return LiveMetrics.percent(promptFraction(trace) * 100)
    }

    /// Generating first, then the prompts being read, then the requests still waiting.
    private static func flightOrder(_ status: String) -> Int {
        ["generating": 0, "tools": 1, "processing": 2, "loading": 3, "queued": 4][status] ?? 3
    }

    /// A request by its conversation's title when it came from Chat, else its source
    /// and the end of its id.
    private func requestName(_ trace: RequestTrace) -> String {
        if let chat = trace.chatId.flatMap({ id in store.chats.first { $0.id == id } }) { return chat.title }
        return "\(LiveMetrics.sourceLabel(trace.source)) \(trace.id.suffix(4))"
    }

    /// "Generating · Model Deck chat · Spark 1 · first token 0.58 s": the phase, where the
    /// request came from, the machine answering it, then what the phase has measured.
    /// A row already named by its source leaves the source to the title.
    private func inFlightDetail(_ trace: RequestTrace, named: Bool = false) -> String {
        var parts = [DeckFormat.status(trace.status)]
        if !named { parts.append(origin(trace)) }
        switch trace.status {
        case "processing":
            if let progress = trace.promptProgress, progress.total > 0 {
                parts.append("prompt \(DeckFormat.tokens(progress.processed)) of \(DeckFormat.tokens(progress.total)) tokens")
            }
        case "generating":
            if let ttft = trace.ttftMs { parts.append("first token \(DeckFormat.duration(ttft))") }
        case "queued":
            parts.append("waiting for a free sequence")
        default:
            break
        }
        return parts.joined(separator: " · ")
    }

    // MARK: Followed request

    private var followedRequest: some View {
        let trace = focused
        return VStack(alignment: .leading, spacing: 8) {
            ScreenSection(trace.map { title($0.model) } ?? "No request in flight") {
                if let trace {
                    Text(origin(trace)).font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            DeckGroup {
                if let trace {
                    VStack(alignment: .leading, spacing: 14) {
                        VStack(alignment: .leading, spacing: 3) {
                            Text(trace.api ?? "Model API").font(.deck(.callout, .semibold)).foregroundStyle(DeckTheme.text)
                                .fixedSize(horizontal: false, vertical: true)
                            Text("\(trace.method ?? "POST") \(trace.endpoint ?? "/v1/chat/completions")")
                                .font(.deckMono(.caption)).foregroundStyle(DeckTheme.muted)
                                .fixedSize(horizontal: false, vertical: true)
                            Text(trace.engine ?? "Runtime unrecorded").font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                        RequestProgressView(trace: trace)
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(16)
                } else {
                    Text(latest == nil ? "Send a message in Chat or a request from a connected app to follow it here."
                                       : "Readings from the last completed request.")
                        .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                        .fixedSize(horizontal: false, vertical: true)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(16)
                }
                DeckRule()
                liveFacts(divider: trace != nil)
                if let trace {
                    Button { store.openRequest(trace) } label: {
                        ActionRow(title: "Show body and reply", chevron: true)
                    }
                    .buttonStyle(.deckPressedRow)
                    .accessibilityIdentifier("inspect-live-request")
                }
            }
        }
    }

    /// A PC's GPUs hold its models first, so its reading adds their free memory
    /// rather than the combined figure the guard admits models against.
    private func machineReading(_ id: String) -> String {
        let fleet = store.fleet
        guard let machine = fleet.machine(id), let memory = Fleet.memoryReading(machine), memory.gpu else {
            return fleet.machineSummary(id)
        }
        let gpuMemory = String(format: "%.0f of %.0f GiB GPU memory free", memory.free, memory.total)
        let reportsLoad = machine.telemetry.map { [$0.gpuUtilization, $0.temperature, $0.powerWatts].contains { $0 != nil } } ?? false
        return reportsLoad ? fleet.machineSummary(id) + ", " + gpuMemory : gpuMemory
    }

    @ViewBuilder private func liveFacts(divider lastDivider: Bool) -> some View {
        let use = LiveMetrics.contextUse(reference)
        let loaded = (store.state?.running ?? []).compactMap { id in store.models.first { $0.id == id } }
        let capacity = loaded.reduce(0) { $0 + max(1, $1.concurrency) }
        let running = live.filter { $0.status != "queued" }.count
        let queued = live.count - running
        // A request for a model that has left the catalog has no known machine.
        let fleet = store.fleet
        let subject = reference.flatMap { modelOf($0.model) } ?? loaded.first
        let machineIDs = subject.map(fleet.modelMachineIDs) ?? (reference == nil ? ["head"] : [])
        DeckFactRow("Prompt processing", value: DeckFormat.rate(reference?.promptTps ?? counter?.promptTps)
                        + (reference?.status == "processing" && reference?.promptProgress != nil
                           ? ", \(LiveMetrics.percent(promptFraction(reference) * 100)) done" : ""))
        DeckFactRow("First token", value: DeckFormat.duration(reference?.ttftMs))
        DeckFactRow("Context used", value: use.map { "\(LiveMetrics.percent($0.percent)) of \(DeckFormat.tokens($0.total))" } ?? "—")
        // The runtime's own counters join the sequences they describe rather than repeating them.
        DeckFactRow("Sequences", value: (loaded.isEmpty
                                             ? (running > 0 ? "\(running) busy" : "No model loaded")
                                             : "\(running) of \(capacity) busy")
                        + (queued > 0 ? ", \(queued) queued" : "")
                        + (counter?.kvCacheUsage.map { ", KV cache \(LiveMetrics.percent($0 * 100))" } ?? "")
                        + ((counter?.requestsDeferred ?? 0) > 0 ? ", \(counter?.requestsDeferred ?? 0) deferred" : ""),
                    divider: machineIDs.count > 1 || lastDivider)
        // A single machine's load is already the line under the rate; a pair's members differ.
        if machineIDs.count > 1 {
            ForEach(Array(machineIDs.enumerated()), id: \.element) { index, id in
                DeckFactRow(fleet.label(id), value: machineReading(id),
                                divider: index < machineIDs.count - 1 || lastDivider)
            }
        }
    }

    // MARK: Requests

    private var historyTraces: [RequestTrace] {
        chosenSession.isEmpty ? store.traces : history.traces.filter { $0.sessionId == chosenSession }
    }

    private var filteredRequests: [RequestTrace] {
        historyTraces.filter { trace in
            let matchesFilter: Bool
            switch requestFilter {
            case "Active": matchesFilter = LiveMetrics.activeStatus(trace.status)
            case "Failed": matchesFilter = ["failed", "rejected"].contains(trace.status)
            default: matchesFilter = true
            }
            let haystack = [trace.model, name(trace.model), trace.source, origin(trace), trace.id, trace.endpoint ?? "", trace.engine ?? "", trace.api ?? ""].joined(separator: " ")
            return matchesFilter && (query.isEmpty || haystack.localizedCaseInsensitiveContains(query))
        }
    }

    private var requestList: some View {
        let shown = filteredRequests
        let older = !chosenSession.isEmpty && history.nextBefore != nil
        return VStack(alignment: .leading, spacing: 8) {
            requestsHeading
            searchField
            if shown.isEmpty {
                EmptyState(title: query.isEmpty && requestFilter == "All" ? "Listening for requests" : "No matching requests",
                           message: "Send a message in Chat or connect an app to the API. Model loading and prompt processing appear here.",
                           symbol: "waveform.path")
                if older { DeckGroup { loadOlder } }
            } else {
                LazyVStack(alignment: .leading, spacing: 0) {
                    ForEach(Array(shown.enumerated()), id: \.element.id) { index, trace in
                        Button { store.openRequest(trace) } label: {
                            RequestRow(trace: trace, source: LiveMetrics.sourceLabel(trace.source),
                                       detail: requestDetail(trace), divider: index < shown.count - 1 || older)
                        }
                        .buttonStyle(.deckPressedRow)
                        .openedRow(pane == .list && store.shownRequest?.id == trace.id)
                        .accessibilityIdentifier("request-row-\(trace.id)")
                    }
                    // Older pages stay reachable when a filter matches nothing on this one.
                    if older { loadOlder }
                }
                .modifier(DeckGroupSurface())
            }
        }
    }

    /// The heading carries the session whose requests are listed and its count; the
    /// session is chosen from that detail. Its 44-point target is taller than the
    /// line it prints on, so the row keeps the other headings' rhythm.
    private var requestsHeading: some View {
        let count = session?.requestCount ?? historyTraces.count
        let detail = [session?.name, DeckFormat.count(count, "request", "requests")].compactMap { $0 }.joined(separator: " · ")
        let heading = Text("Requests").font(.deck(.subheadline, .semibold)).foregroundStyle(DeckTheme.text)
            .fixedSize(horizontal: false, vertical: true)
            .accessibilityAddTraits(.isHeader)
        return ViewThatFits(in: .horizontal) {
            HStack(alignment: .center, spacing: 12) {
                heading
                Spacer(minLength: 0)
                sessionDetail(detail)
            }
            VStack(alignment: .leading, spacing: 3) {
                heading
                sessionDetail(detail)
            }
        }
        .padding(.horizontal, 4)
        .padding(.vertical, sessions.isEmpty ? 0 : -10)
    }

    @ViewBuilder private func sessionDetail(_ detail: String) -> some View {
        if sessions.isEmpty {
            Text(detail).font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                .fixedSize(horizontal: false, vertical: true)
        } else {
            SessionPicker(sessions: sessions, selected: chosenSession, detail: detail, onSelect: { chosenSession = $0 })
        }
    }

    private var searchField: some View {
        let field = HStack(spacing: 10) {
            Image(systemName: "magnifyingglass").font(.system(size: 17, weight: .medium))
                .foregroundStyle(DeckTheme.muted).accessibilityHidden(true)
            TextField("Filter requests", text: $query,
                      prompt: Text("Filter by model, machine or ID").foregroundStyle(DeckTheme.muted))
                .font(.deck(.body)).foregroundStyle(DeckTheme.text)
                .autocorrectionDisabled().textInputAutocapitalization(.never)
                .frame(maxWidth: .infinity, minHeight: 44)
                .accessibilityLabel("Filter requests")
                .accessibilityIdentifier("request-search")
            if !query.isEmpty {
                Button { query = "" } label: {
                    Image(systemName: "xmark.circle.fill").foregroundStyle(DeckTheme.muted).frame(width: 44, height: 44)
                }
                .accessibilityLabel("Clear filter")
            }
        }
        return Group {
            if typeSize.isAccessibilitySize {
                VStack(alignment: .leading, spacing: 4) {
                    capsule { field }
                    requestMenu.padding(.horizontal, 4)
                }
            } else {
                capsule {
                    HStack(spacing: 10) {
                        field
                        requestMenu
                    }
                }
            }
        }
    }

    private func capsule<Content: View>(@ViewBuilder _ content: () -> Content) -> some View {
        content()
            .padding(.leading, 16).padding(.trailing, 14)
            .frame(minHeight: 48)
            .background(DeckTheme.surface, in: Capsule())
            .overlay(Capsule().strokeBorder(DeckTheme.border, lineWidth: 0.5))
    }

    private var requestMenu: some View {
        Menu {
            Picker("Show requests", selection: $requestFilter) {
                ForEach(["All", "Active", "Failed"], id: \.self) { Text($0).tag($0) }
            }
        } label: {
            HStack(alignment: .firstTextBaseline, spacing: 5) {
                Text(requestFilter).font(.deck(.subheadline, .medium))
                Image(systemName: "chevron.down").font(.system(size: 10, weight: .bold)).accessibilityHidden(true)
            }
            .foregroundStyle(DeckTheme.accent)
            .frame(minHeight: 44)
            .contentShape(Rectangle())
        }
        .tint(DeckTheme.accent)
        .accessibilityLabel("Show requests, \(requestFilter)")
    }

    private var loadOlder: some View {
        Button {
            if let api = store.api { Task { await history.loadMore(api) } }
        } label: {
            ActionRow(title: history.loadingMore ? "Loading…" : "Load older requests")
        }
        .buttonStyle(.deckPressedRow)
        .disabled(history.loadingMore)
        .accessibilityIdentifier("load-older-requests")
    }

    /// "Qwen 3.5 32B · Spark 1 · 218 tok · ttft 0.62 s": the model and its machine,
    /// then what the request measured, or how it ended.
    private func requestDetail(_ trace: RequestTrace) -> String {
        var parts = [title(trace.model)]
        if let machine = machine(trace) { parts.append(machine) }
        switch trace.status {
        case "completed":
            if let output = trace.totalCompletionTokens ?? LiveMetrics.outputTokens(trace) {
                parts.append("\(DeckFormat.tokens(output)) tok")
            }
            if let ttft = trace.ttftMs { parts.append("ttft \(DeckFormat.duration(ttft))") }
        case "failed", "rejected":
            let code = trace.httpStatus.flatMap { $0 >= 400 ? ", \($0)" : nil } ?? ""
            parts.append(DeckFormat.status(trace.status).lowercased() + code)
        default:
            parts.append(DeckFormat.status(trace.status).lowercased())
            if trace.status == "generating", let output = LiveMetrics.outputTokens(trace) {
                parts.append("\(DeckFormat.tokens(output)) tok")
            }
        }
        return parts.joined(separator: " · ")
    }

    // MARK: Request log

    private var requestLog: some View {
        let lines = LiveMetrics.requestLog(historyTraces, name: name)
        let shown = logExpanded ? lines : Array(lines.suffix(Self.shortLog))
        let collapsible = lines.count > Self.shortLog
        return VStack(alignment: .leading, spacing: 8) {
            ScreenSection("Request log",
                          detail: historyTraces.isEmpty ? "Nothing logged yet"
                              : DeckFormat.count(historyTraces.count, "request", "requests") + " in this session")
            if lines.isEmpty {
                Text("Requests from Chat and connected apps appear here as they arrive.")
                    .font(.deck(.footnote)).foregroundStyle(DeckTheme.faint)
                    .fixedSize(horizontal: false, vertical: true)
                    .padding(.horizontal, 4)
            } else {
                DeckGroup {
                    ForEach(Array(shown.enumerated()), id: \.element.id) { index, line in
                        RequestLogRow(clock: logClock(line.at), line: line, divider: index < shown.count - 1 || collapsible)
                    }
                    if collapsible {
                        Button { logExpanded.toggle() } label: {
                            ActionRow(title: logExpanded ? "Show the last \(Self.shortLog) lines" : "Show all \(lines.count) lines")
                        }
                        .buttonStyle(.deckPressedRow)
                        .accessibilityIdentifier("request-log-toggle")
                    }
                }
                .accessibilityElement(children: .contain)
                .accessibilityIdentifier("request-log")
            }
        }
    }

    private func logClock(_ at: Double) -> String {
        let parts = Calendar.current.dateComponents([.hour, .minute, .second], from: Date(timeIntervalSince1970: at))
        return String(format: "%02d:%02d:%02d", parts.hour ?? 0, parts.minute ?? 0, parts.second ?? 0)
    }

    // MARK: Session actions

    private var sessionActions: some View {
        VStack(alignment: .leading, spacing: 8) {
            DeckGroup {
                if !sessions.isEmpty {
                    Button { Task { await startSession() } } label: {
                        ActionRow(title: startingSession ? "Starting…" : "Start new session")
                    }
                    .buttonStyle(.deckPressedRow)
                    .disabled(startingSession || sessionError != nil)
                    .accessibilityIdentifier("start-session")
                    DeckRule()
                }
                Button(role: .destructive) { clearPresented = true } label: {
                    ActionRow(title: "Delete all session data", color: DeckTheme.error)
                }
                .buttonStyle(.deckPressedRow)
                .disabled(store.isBusy || !store.isReachable)
                .accessibilityIdentifier("delete-session-data")
            }
            Text("Session counts and timings stay on \(store.fleet.label("head")) until you delete all session data. Encrypted payload previews keep up to 500 personal requests for 72 hours. Customer traffic carries timing and token counts only, and headers are never captured.")
                .font(.deck(.footnote)).foregroundStyle(DeckTheme.faint).fixedSize(horizontal: false, vertical: true)
                .padding(.horizontal, 4)
        }
    }

    private func errorLabel(_ message: String) -> some View {
        Label(message, systemImage: "exclamationmark.circle")
            .font(.deck(.footnote)).foregroundStyle(DeckTheme.error).fixedSize(horizontal: false, vertical: true)
            .padding(.horizontal, 4)
    }

    /// Sessions and the chosen session's history poll alongside the store's own feed.
    private func follow() async {
        guard store.isConnected else { return }
        while !Task.isCancelled {
            await reloadSessions()
            if let api = store.api, !chosenSession.isEmpty { await history.poll(api) }
            do { try await Task.sleep(for: .seconds(store.requestsInFlight ? 1 : 4)) } catch { return }
        }
    }

    private func reloadSessions() async {
        guard let api = store.api else { return }
        do {
            let response: SessionsResponse = try await api.request("sessions")
            guard api === store.api, !Task.isCancelled else { return }
            sessions = response.sessions
            sessionError = nil
            if !sessions.contains(where: { $0.id == chosenSession }) {
                chosenSession = sessions.first(where: { $0.endedAt == nil })?.id ?? sessions.first?.id ?? ""
            }
        } catch is CancellationError {
        } catch let failure as DeckAPIError where failure.statusCode == 404 {
            guard api === store.api else { return }
            // A server from before durable sessions still serves the request monitor.
            sessions = []
            sessionError = nil
        } catch {
            guard api === store.api, !Task.isCancelled else { return }
            sessionError = error.localizedDescription
        }
    }

    private func startSession() async {
        startingSession = true
        defer { startingSession = false }
        if let created = await store.startRequestSession() {
            chosenSession = created
            history.session = created
        }
        await reloadSessions()
    }
}

/// How a request's status reads: its mark's form and the colour of its words.
private enum RequestStatusLook {
    static func form(_ status: String) -> StateMark.Form {
        switch status {
        case "generating", "running": return .answering
        case "processing", "loading", "tools", "downloading", "verifying", "pausing", "cancelling": return .changing
        case "failed", "rejected": return .unavailable
        default: return .idle
        }
    }

    static func ink(_ status: String) -> Color {
        switch form(status) {
        case .live, .answering: return DeckTheme.text
        case .changing: return DeckTheme.text2
        case .unavailable: return DeckTheme.error
        case .idle: return DeckTheme.muted
        }
    }

    static func badge(_ status: String) -> StatusBadge {
        StatusBadge(DeckFormat.status(status), mark: form(status), color: ink(status))
    }
}

/// A row that does one thing: its label in the action colour, a chevron when it
/// opens another screen, muted while it cannot act.
private struct ActionRow: View {
    let title: String
    var color: Color = DeckTheme.accent
    var chevron = false
    @Environment(\.isEnabled) private var isEnabled

    var body: some View {
        HStack(spacing: 12) {
            Text(title).font(.deck(.callout, .semibold)).foregroundStyle(isEnabled ? color : DeckTheme.muted)
                .fixedSize(horizontal: false, vertical: true)
            Spacer(minLength: 0)
            if chevron {
                Image(systemName: "chevron.right").font(.system(size: 13, weight: .medium))
                    .foregroundStyle(DeckTheme.muted).accessibilityHidden(true)
            }
        }
        .padding(.horizontal, 16).padding(.vertical, 12)
        .frame(maxWidth: .infinity, minHeight: 48, alignment: .leading)
        .contentShape(Rectangle())
    }
}

/// A request in flight: a breathing mark while it generates, otherwise the form of
/// its state, the model, its reading on the same line, and the detail beneath both.
private struct InFlightRow: View {
    @Environment(\.dynamicTypeSize) private var typeSize
    let trace: RequestTrace
    let title: String
    let detail: String
    let promptShare: String?
    let divider: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            VStack(alignment: .leading, spacing: 3) {
                if typeSize.isAccessibilitySize {
                    heading
                    detailText
                    reading.padding(.top, 3)
                } else {
                    HStack(alignment: .firstTextBaseline, spacing: 12) {
                        heading.frame(maxWidth: .infinity, alignment: .leading)
                        reading
                    }
                    detailText
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.horizontal, 16).padding(.vertical, 12)
            .frame(minHeight: 44)
            .accessibilityElement(children: .combine)
            if divider { DeckRule() }
        }
        .contentShape(Rectangle())
    }

    private var heading: some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Group {
                if trace.status == "generating" {
                    BreathingMark()
                } else {
                    StateMark(RequestStatusLook.form(trace.status))
                }
            }
            .centredOnCapitals(of: .callout)
            Text(title).font(.deck(.callout, .semibold)).foregroundStyle(DeckTheme.text)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    private var detailText: some View {
        Text(detail).font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
            .fixedSize(horizontal: false, vertical: true)
    }

    private var reading: some View {
        Group {
            switch trace.status {
            case "generating":
                Text(LiveMetrics.outputTokens(trace).map { DeckFormat.tokens($0) + " tok" } ?? "—")
            case "processing":
                Text(promptShare.map { "prompt \($0)" } ?? "prompt")
            case "queued":
                HStack(alignment: .firstTextBaseline, spacing: 4) {
                    Text("queued")
                    LiveElapsed(trace: trace)
                }
            default:
                Text("—")
            }
        }
        .font(.deckMono(.caption)).foregroundStyle(DeckTheme.muted)
        .lineLimit(1)
    }
}

/// One line of the request log: the clock in mono, then the event in muted text
/// with its measurements picked out.
private struct RequestLogRow: View {
    @Environment(\.dynamicTypeSize) private var typeSize
    let clock: String
    let line: LiveMetrics.LogLine
    let divider: Bool

    private static let figures = [
        #"^(?:prompt|finished) ([0-9][0-9.,]*[KMBT]?)"#,
        #"([0-9][0-9.,]*[KMBT]? tok/s)"#,
        #"(?:first token after|waited) ([0-9]+m [0-9]+s|[0-9][0-9.,]* m?s)"#,
    ].map { try! NSRegularExpression(pattern: $0) }

    var body: some View {
        let layout = typeSize.isAccessibilitySize
            ? AnyLayout(VStackLayout(alignment: .leading, spacing: 2))
            : AnyLayout(HStackLayout(alignment: .firstTextBaseline, spacing: 8))
        VStack(alignment: .leading, spacing: 0) {
            layout {
                Text(clock).font(.deckMono(.caption)).foregroundStyle(DeckTheme.muted)
                event.font(.deck(.footnote)).frame(maxWidth: .infinity, alignment: .leading)
            }
            .fixedSize(horizontal: false, vertical: true)
            .padding(.horizontal, 16).padding(.vertical, 8)
            .accessibilityElement(children: .combine)
            if divider { DeckRule() }
        }
    }

    private var event: Text {
        let text = line.text
        guard line.kind != .failed else { return Text(text).foregroundStyle(DeckTheme.error) }
        let whole = NSRange(text.startIndex..., in: text)
        let ranges = Self.figures
            .flatMap { $0.matches(in: text, range: whole) }
            .compactMap { Range($0.range(at: 1), in: text) }
            .sorted { $0.lowerBound < $1.lowerBound }
        var styled = Text("")
        var cursor = text.startIndex
        for range in ranges where range.lowerBound >= cursor {
            styled = styled
                + Text(text[cursor..<range.lowerBound]).foregroundStyle(DeckTheme.muted)
                + Text(text[range]).foregroundStyle(DeckTheme.text)
            cursor = range.upperBound
        }
        return styled + Text(text[cursor...]).foregroundStyle(DeckTheme.muted)
    }
}

/// A recorded request: its source as the title, the model, machine and measurements
/// beneath, and at the trailing edge its rate over the time it started.
private struct RequestRow: View {
    @Environment(\.dynamicTypeSize) private var typeSize
    let trace: RequestTrace
    let source: String
    let detail: String
    let divider: Bool

    var body: some View {
        DeckRow(source, detail: detail, divider: divider, chevron: false, trailing: {
            // Under the accessibility sizes the row stacks this column under its text.
            VStack(alignment: typeSize.isAccessibilitySize ? .leading : .trailing, spacing: 3) {
                Text(trace.decodeTps.map(DeckFormat.rate) ?? "—").foregroundStyle(rateInk)
                Text(DeckFormat.time(trace.startedAt)).foregroundStyle(DeckTheme.muted)
            }
            .font(.deckMono(.caption))
            .lineLimit(1)
        })
    }

    private var rateInk: Color {
        if ["failed", "rejected"].contains(trace.status) { return DeckTheme.error }
        return trace.decodeTps == nil ? DeckTheme.muted : DeckTheme.text
    }
}

struct RequestDetailView: View {
    @Environment(DeckStore.self) private var store
    /// The row that opened this screen. The live feed replaces it while the request
    /// runs; a row from an earlier session only exists here.
    let opened: RequestTrace
    @State private var detail: RequestDetail?
    @State private var detailError: String?

    init(trace: RequestTrace) { opened = trace }

    private var requestID: String { opened.id }
    private var trace: RequestTrace? { store.traces.first { $0.id == requestID } ?? opened }

    var body: some View {
        ScrollView {
            if let trace {
                let model = store.models.first { $0.id == trace.model }
                VStack(alignment: .leading, spacing: 22) {
                    VStack(alignment: .leading, spacing: 6) {
                        Text(model.map(store.fleet.modelTitle) ?? trace.model)
                            .font(.deck(.title3, .semibold)).foregroundStyle(DeckTheme.text)
                            .fixedSize(horizontal: false, vertical: true)
                        RequestStatusLook.badge(trace.status)
                        Text([LiveMetrics.sourceLabel(trace.source), model.map(store.fleet.modelMachine), DeckFormat.time(trace.startedAt)]
                                .compactMap { $0 }.joined(separator: " · "))
                            .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted).fixedSize(horizontal: false, vertical: true)
                    }
                    .padding(.horizontal, 4)
                    DeckGroup {
                        VStack(alignment: .leading, spacing: 14) {
                            VStack(alignment: .leading, spacing: 3) {
                                Text(trace.api ?? "Model API").font(.deck(.callout, .semibold)).foregroundStyle(DeckTheme.text)
                                    .fixedSize(horizontal: false, vertical: true)
                                Text([trace.engine ?? "Runtime unrecorded", trace.stream == false ? "JSON response" : "streaming"].joined(separator: " · "))
                                    .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted).fixedSize(horizontal: false, vertical: true)
                            }
                            RequestProgressView(trace: trace)
                        }
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(16)
                    }
                    section("Prompt processing") {
                        DeckFactRow("Input tokens", value: DeckFormat.tokens(trace.totalPromptTokens ?? trace.promptTokens))
                        DeckFactRow("Prompt speed", value: DeckFormat.rate(trace.promptTps))
                        DeckFactRow("Time to first token", value: DeckFormat.duration(trace.ttftMs))
                        DeckFactRow("Queued", value: DeckFormat.duration(trace.queuedMs))
                        DeckFactRow("Context used", value: LiveMetrics.contextUse(trace).map { LiveMetrics.percent($0.percent) } ?? "—")
                        DeckFactRow("Model start", value: trace.cold ? "Cold start" : "Already loaded", divider: false)
                    }
                    section("Generation") {
                        DeckFactRow("Output tokens", value: DeckFormat.tokens(trace.totalCompletionTokens ?? LiveMetrics.outputTokens(trace)))
                        DeckFactRow("Generation rate", value: DeckFormat.rate(trace.decodeTps) + (trace.decodeTpsEstimated == true ? ", estimated" : ""))
                        DeckFactRow("Finish reason", value: trace.finishReason ?? "Pending", divider: trace.error != nil)
                        if let error = trace.error {
                            Text(error).font(.deck(.footnote)).foregroundStyle(DeckTheme.error)
                                .fixedSize(horizontal: false, vertical: true)
                                .padding(.horizontal, 16).padding(.vertical, 12)
                        }
                    }
                    section("Payloads") {
                        Group {
                            if let detail {
                                RequestPayloadsView(detail: detail, defaultTab: LiveMetrics.activeStatus(trace.status) ? .reply : .response)
                            } else if let detailError {
                                Label(detailError, systemImage: "exclamationmark.circle")
                                    .font(.deck(.footnote)).foregroundStyle(DeckTheme.error).fixedSize(horizontal: false, vertical: true)
                            } else {
                                Text("Loading request payloads…").font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                            }
                        }
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(16)
                    }
                    VStack(alignment: .leading, spacing: 12) {
                        if let chatID = trace.chatId {
                            Button { Task { await store.openChat(chatID) } } label: {
                                Label("Open conversation", systemImage: "bubble.left").frame(maxWidth: .infinity, minHeight: 44)
                            }.buttonStyle(.deckProminent)
                        }
                        VStack(alignment: .leading, spacing: 6) {
                            Text("Request ID \(requestID)").font(.deckMono(.footnote)).foregroundStyle(DeckTheme.faint)
                                .textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
                            Text("Measurements are reported by the server. Customer prompt content never enters the request monitor.")
                                .font(.deck(.footnote)).foregroundStyle(DeckTheme.faint).fixedSize(horizontal: false, vertical: true)
                        }
                        .padding(.horizontal, 4)
                    }
                }
                .padding(.horizontal, 16).padding(.top, 8).padding(.bottom, 32)
                .frame(maxWidth: 720).frame(maxWidth: .infinity)
            } else {
                EmptyState(title: "Request no longer available", message: "This entry may have expired or been deleted. Return to Activity to see current requests.", symbol: "clock")
            }
        }
        .keepsPlace(requestID)
        .background(DeckTheme.background).navigationTitle("Request details").navigationBarTitleDisplayMode(.inline)
        .deckNavigationBar()
        .task(id: requestID) { await followDetail() }
    }

    private func section<Rows: View>(_ title: String, @ViewBuilder rows: () -> Rows) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            ScreenSection(title) { EmptyView() }
            DeckGroup { rows() }
        }
    }

    private func followDetail() async {
        guard let api = store.api else { return }
        while !Task.isCancelled {
            do {
                let loaded: RequestDetail = try await api.request("requests/\(requestID)")
                guard api === store.api, !Task.isCancelled else { return }
                detail = loaded
                detailError = nil
            } catch is CancellationError {
                return
            } catch {
                guard api === store.api, !Task.isCancelled else { return }
                if detail == nil { detailError = error.localizedDescription }
            }
            guard let status = detail?.status ?? trace?.status, LiveMetrics.activeStatus(status) else { return }
            do { try await Task.sleep(for: .milliseconds(800)) } catch { return }
        }
    }
}

/// The web's streaming request example (components/connect.tsx), with the body's
/// keys in the same order.
enum APIRequestExample {
    static func curl(apiBase: String, model: String) -> String {
        let encoder = JSONEncoder()
        encoder.outputFormatting = .withoutEscapingSlashes
        guard let quoted = try? encoder.encode(model) else { return "" }
        let body = "{\"model\":\(String(decoding: quoted, as: UTF8.self)),\"messages\":[{\"role\":\"user\",\"content\":\"Hello\"}],\"stream\":true}"
        return ["curl \(apiBase)/chat/completions \\", "  -H 'Content-Type: application/json' \\", "  -d '\(body)'"]
            .joined(separator: "\n")
    }
}

/// A configuration or request shown as it will be copied, in its own panel. The sheet
/// scrolls, so a long body is cut to a readable height rather than put in a second
/// scroll view.
private struct ConnectionCode: View {
    let title: String
    let text: String
    private static let shownLines = 24

    var body: some View {
        let lines = (text.isEmpty ? "No runtime profiles available." : text).components(separatedBy: "\n")
        let clipped = lines.count > Self.shownLines
        VStack(alignment: .leading, spacing: 8) {
            VStack(alignment: .leading, spacing: 10) {
                Text(title).font(.deck(.subheadline, .semibold)).fixedSize(horizontal: false, vertical: true)
                Text(lines.prefix(Self.shownLines).joined(separator: "\n"))
                    .font(.deckMono(.footnote)).foregroundStyle(text.isEmpty ? DeckTheme.muted : DeckTheme.text2)
                    .textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
            .padding(16)
            .modifier(DeckGroupSurface())
            if clipped {
                Text("Showing the first \(Self.shownLines) lines of \(lines.count). Copy to take the whole configuration.")
                    .font(.deck(.footnote)).foregroundStyle(DeckTheme.faint).fixedSize(horizontal: false, vertical: true)
                    .padding(.horizontal, 4)
            }
        }
    }
}

/// Mirrors the web client's Connect dialog: the model, the LAN address every model
/// is reached at, and the machine the guard forwards each request to.
private struct APIConnectionView: View {
    private enum Format: Hashable { case openCode, request }
    private enum Export: Hashable { case model, configuration }
    private enum Copied { case address, openCode, request }

    @Environment(DeckStore.self) private var store
    @Environment(\.dismiss) private var dismiss
    @State private var copied: Copied?
    @State private var format = Format.openCode
    @State private var export = Export.model
    @State private var chosenModel = ""

    private var model: DeckModel? { store.models.first { $0.id == chosenModel } ?? store.selectedModel ?? store.models.first }
    private var routeLabels: [String] { model.map { store.fleet.modelMachineIDs($0).map(store.fleet.label) } ?? [] }
    private var routeText: String {
        routeLabels.count > 1 ? routeLabels.dropLast().joined(separator: ", ") + " and " + routeLabels[routeLabels.count - 1] : routeLabels.first ?? ""
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 24) {
                    Text("Use your models from an OpenAI-compatible app on your private network.")
                        .font(.deck(.subheadline)).foregroundStyle(DeckTheme.muted).fixedSize(horizontal: false, vertical: true)
                        .padding(.horizontal, 4)
                    endpoint
                    Picker("Connection format", selection: $format) {
                        Text("OpenCode").tag(Format.openCode)
                        Text("API request").tag(Format.request)
                    }
                    .pickerStyle(.segmented).accessibilityIdentifier("connection-format")
                    switch format {
                    case .openCode: openCodeSetup
                    case .request: requestSetup
                    }
                }
                .padding(.horizontal, 16).padding(.top, 8).padding(.bottom, 32)
                .frame(maxWidth: 650).frame(maxWidth: .infinity)
            }.background(DeckTheme.background).navigationTitle("Connect an app").navigationBarTitleDisplayMode(.inline)
                .deckNavigationBar()
                .toolbar { ToolbarItem(placement: .confirmationAction) { Button("Done") { dismiss() } } }
                .onAppear { chosenModel = store.selectedModel?.id ?? store.models.first?.id ?? "" }
                .onChange(of: chosenModel) { _, _ in copied = nil }
                .onChange(of: export) { _, _ in copied = nil }
        }
    }

    private var endpoint: some View {
        VStack(alignment: .leading, spacing: 0) {
            VStack(alignment: .leading, spacing: 2) {
                fieldLabel("Model")
                Picker("Connection model", selection: $chosenModel) {
                    ForEach(store.models) { candidate in
                        Text("\(store.fleet.modelTitle(candidate)), \(store.fleet.modelMachine(candidate))").tag(candidate.id)
                    }
                }
                .labelsHidden().pickerStyle(.menu).frame(minHeight: 44)
                .accessibilityIdentifier("connection-model")
            }
            .padding(.leading, 16).padding(.trailing, 8).padding(.top, 12).padding(.bottom, 4)
            InstrumentRule().padding(.leading, 16)
            VStack(alignment: .leading, spacing: 2) {
                fieldLabel("API base URL")
                HStack(alignment: .center, spacing: 12) {
                    Text(store.state?.apiBase ?? "Unavailable").font(.deckMono(.subheadline)).foregroundStyle(DeckTheme.text)
                        .textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
                        .frame(maxWidth: .infinity, alignment: .leading)
                    if let base = store.state?.apiBase, !base.isEmpty {
                        Button { copy(base, as: .address) } label: {
                            Label(copied == .address ? "Copied" : "Copy", systemImage: copied == .address ? "checkmark" : "doc.on.doc")
                                .font(.deck(.subheadline, .medium)).frame(minWidth: 44, minHeight: 44)
                        }
                        .accessibilityLabel(copied == .address ? "API base URL copied" : "Copy API base URL")
                        .accessibilityIdentifier("copy-api-base")
                    }
                }
            }
            .padding(.leading, 16).padding(.trailing, 12).padding(.top, 12).padding(.bottom, 4)
            InstrumentRule().padding(.leading, 16)
            VStack(alignment: .leading, spacing: 4) {
                fieldLabel("Model ID")
                Text(model?.id ?? "—").font(.deckMono(.subheadline)).foregroundStyle(DeckTheme.text)
                    .textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.horizontal, 16).padding(.vertical, 12)
            InstrumentRule().padding(.leading, 16)
            VStack(alignment: .leading, spacing: 6) {
                if let model {
                    Text((store.fleet.modelMachineIDs(model).count > 1 ? "Runs across " : "Runs on ") + routeText)
                        .font(.deck(.subheadline, .semibold)).fixedSize(horizontal: false, vertical: true)
                    if routeLabels.count > 1 || store.fleet.modelMachineIDs(model).first != "head" {
                        Text("This address serves every model: \(store.fleet.label("head"))’s server admits each request, queues it, records it in Activity and forwards it to "
                             + (routeLabels.count > 1 ? (routeLabels.count == 2 ? "the runtime on both machines" : "the runtime on all \(routeLabels.count) machines") : routeText) + ".")
                            .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted).fixedSize(horizontal: false, vertical: true)
                    }
                }
                Text(parallelNote).font(.deck(.footnote)).foregroundStyle(DeckTheme.muted).fixedSize(horizontal: false, vertical: true)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.horizontal, 16).padding(.vertical, 12)
        }
        .modifier(DeckGroupSurface())
    }

    private func fieldLabel(_ text: String) -> some View {
        Text(text).font(.deck(.footnote)).foregroundStyle(DeckTheme.muted).fixedSize(horizontal: false, vertical: true)
    }

    private var openCodeSetup: some View {
        VStack(alignment: .leading, spacing: 16) {
            Picker("OpenCode export", selection: $export) {
                Text("OpenCode model").tag(Export.model)
                Text("Whole configuration").tag(Export.configuration)
            }
            .pickerStyle(.segmented).accessibilityIdentifier("opencode-export")
            VStack(alignment: .leading, spacing: 8) {
                switch export {
                case .model:
                    step(1, Text("Paste this entry inside your existing LAN provider’s ") + Text("models").font(.deckMono(.footnote))
                         + Text(" object in ") + Text("opencode.json").font(.deckMono(.footnote))
                         + Text(". Separate it from adjacent entries with a comma. The provider’s base URL should match the address above."))
                case .configuration:
                    step(1, Text("Merge this configuration into ") + Text("~/.config/opencode/opencode.json").font(.deckMono(.footnote))
                         + Text(" for all projects, or ") + Text("opencode.json").font(.deckMono(.footnote))
                         + Text(" in one project. Keep your existing providers and models when merging."))
                }
                step(2, Text("Restart OpenCode, then choose this model in ") + Text("/models").font(.deckMono(.footnote))
                     + Text(". Available reasoning modes appear as variants."))
            }
            .padding(.horizontal, 4)
            ConnectionCode(title: export == .model ? "Model entry" : "opencode.json", text: model == nil ? "" : openCodeText)
                .accessibilityElement(children: .contain).accessibilityIdentifier("opencode-preview")
            Button { copy(openCodeText, as: .openCode) } label: {
                Label(copied == .openCode ? (export == .model ? "Model entry copied" : "Configuration copied")
                      : (export == .model ? "Copy OpenCode model" : "Copy OpenCode configuration"),
                      systemImage: copied == .openCode ? "checkmark" : "doc.on.doc")
                    .frame(maxWidth: .infinity, minHeight: 44)
            }.buttonStyle(.deckProminent).disabled(model == nil)
                .accessibilityIdentifier("copy-opencode")
            VStack(alignment: .leading, spacing: 6) {
                Text("No API key is required on this LAN endpoint. The copied context and output limits match this profile’s current settings; copy again after changing them. OpenCode may compact long conversations to fit these limits.")
                    .font(.deck(.footnote)).foregroundStyle(DeckTheme.faint).fixedSize(horizontal: false, vertical: true)
                Text("Coding tools depend on the model and its runtime’s tool parser.")
                    .font(.deck(.footnote)).foregroundStyle(DeckTheme.faint).fixedSize(horizontal: false, vertical: true)
                if let documentation = URL(string: "https://opencode.ai/docs/providers/#llamacpp") {
                    Link(destination: documentation) {
                        HStack(alignment: .firstTextBaseline, spacing: 4) {
                            Text("OpenCode setup documentation")
                            Image(systemName: "arrow.up.right").font(.deck(.caption, .semibold))
                        }
                        .font(.deck(.subheadline, .medium)).frame(minHeight: 44)
                    }
                    .accessibilityIdentifier("opencode-documentation")
                }
            }
            .padding(.horizontal, 4)
        }
    }

    private var requestSetup: some View {
        VStack(alignment: .leading, spacing: 16) {
            ConnectionCode(title: "Streaming request", text: curl)
                .accessibilityElement(children: .contain).accessibilityIdentifier("curl-preview")
            Button { copy(curl, as: .request) } label: {
                Label(copied == .request ? "Request copied" : "Copy request", systemImage: copied == .request ? "checkmark" : "doc.on.doc")
                    .frame(maxWidth: .infinity, minHeight: 44)
            }.buttonStyle(.deckProminent).disabled(model == nil)
                .accessibilityIdentifier("copy-curl")
            Text("Saved model defaults apply when a request omits those settings. Requests appear in Activity and share the same Model Deck server.")
                .font(.deck(.footnote)).foregroundStyle(DeckTheme.faint).fixedSize(horizontal: false, vertical: true)
                .padding(.horizontal, 4)
        }
    }

    private func step(_ number: Int, _ text: Text) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Text("\(number).").font(.deck(.footnote, .medium)).foregroundStyle(DeckTheme.muted).monospacedDigit()
            text.font(.deck(.footnote)).foregroundStyle(DeckTheme.text2).fixedSize(horizontal: false, vertical: true)
        }
    }

    private func copy(_ text: String, as kind: Copied) {
        UIPasteboard.general.setItems([[UIPasteboard.typeAutomatic: text]], options: [.localOnly: true, .expirationDate: Date().addingTimeInterval(120)])
        copied = kind
    }

    private var parallelNote: String {
        guard let model else { return "Choose a model in Chat to copy its configuration." }
        return (max(1, model.concurrency) > 1
            ? "This profile runs up to \(model.concurrency) requests at once and holds further ones until a sequence frees."
            : "This profile runs one request at a time and holds further ones until it frees.")
            + (model.capabilities?.parallelEditable == true ? " Set Parallel requests in Library, Model settings, to run OpenCode agents side by side." : "")
    }
    private var curl: String {
        guard let model else { return "" }
        return APIRequestExample.curl(apiBase: store.state?.apiBase ?? "", model: model.id)
    }
    private var openCodeText: String {
        guard let model else { return "{}" }
        return export == .model ? OpenCodeConfig.modelEntry(baseURL: store.state?.apiBase ?? "", model: model)
            : OpenCodeConfig.json(baseURL: store.state?.apiBase ?? "", model: model)
    }
}
