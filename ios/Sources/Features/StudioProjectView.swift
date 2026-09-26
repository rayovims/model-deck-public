import SwiftUI

/// One Duet Studio project: its steps, the job running on it with its live log
/// and Stop, the final video, the two singers, every shot with its keyframe and
/// preview, the settings it renders with, and the GPUs the studio runs on.
struct StudioProjectView: View {
    @Environment(DeckStore.self) private var store
    let name: String
    @State private var runPresented = false
    @State private var stopping: StudioJob?
    @State private var openShot: Int?

    private var studio: StudioMonitor { store.studio }
    private var detail: StudioProjectDetail? { studio.details[name] }
    /// The job this project shows: the one the log follows, else the project's latest.
    private var job: StudioJob? {
        if let followed = studio.log.job, followed.project == name { return followed }
        return detail?.job
    }
    private var runningStep: String? { job?.isRunning == true ? job?.current : nil }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 22) {
                if let problem = studio.detailProblems[name] { TaskProblemLine(problem) }
                if let detail {
                    pipeline(detail)
                    if let job { jobSection(job) }
                    if detail.final != nil { finalVideo(detail) }
                    singers(detail)
                    shots(detail)
                    settings(detail.project)
                } else if studio.detailProblems[name] == nil {
                    HStack(spacing: 10) {
                        ProgressView().controlSize(.small)
                        Text("Reading \(name)").font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                    }
                    .padding(.horizontal, 4)
                }
                StudioMachinesSection()
            }
            .padding(.horizontal, 16).padding(.top, 8).padding(.bottom, 40)
            .frame(maxWidth: 700, alignment: .leading)
            .frame(maxWidth: .infinity)
        }
        .refreshable { await store.refreshStudio() }
        .background(DeckTheme.background)
        .navigationTitle(name)
        .navigationBarTitleDisplayMode(.inline)
        .toolbar(.visible, for: .navigationBar)
        .deckNavigationBar()
        .toolbar {
            ToolbarItem(placement: .primaryAction) {
                Button("Run steps") { runPresented = true }
                    .disabled(detail == nil || !store.isReachable)
                    .accessibilityIdentifier("studio-run")
            }
        }
        .sheet(isPresented: $runPresented) {
            if let detail { StudioRunSheet(detail: detail) }
        }
        .sheet(item: Binding(get: { openShot.map(ShotID.init) }, set: { openShot = $0?.id })) { shot in
            if let detail { StudioShotSheet(detail: detail, shot: shot.id) }
        }
        .alert("Stop this job?", isPresented: Binding(get: { stopping != nil }, set: { if !$0 { stopping = nil } })) {
            Button("Keep running", role: .cancel) { stopping = nil }
            Button("Stop job", role: .destructive) {
                if let id = stopping?.id { Task { await stop(id) } }
                stopping = nil
            }
        } message: {
            Text(stopMessage)
        }
        .task(id: name) {
            studio.focusedProject = name
            await store.refreshStudio()
        }
        .onDisappear { if studio.focusedProject == name { studio.focusedProject = nil } }
    }

    private struct ShotID: Identifiable { let id: Int }

    private var stopMessage: String {
        guard let stopping else { return "" }
        var words = "“\(StudioWords.sentence(stopping.label))” on \(stopping.project) stops now and its unfinished files are not saved."
        if stopping.groups?.contains("5090s") == true { words += " A prompt already sent to ComfyUI finishes there first." }
        return words + (store.isDemo ? " This is the demo; nothing runs." : "")
    }

    private func stop(_ id: String) async {
        guard let api = store.api else { return }
        await store.perform { try await store.studio.stop(api, job: id) }
    }

    // MARK: Pipeline

    private func pipeline(_ detail: StudioProjectDetail) -> some View {
        let shots = detail.shots ?? []
        let done = StudioStep.allCases.filter { detail.steps?[$0.rawValue] == true }.count
        return VStack(alignment: .leading, spacing: 8) {
            ScreenSection("Steps", detail: "\(done) of 7 done")
            DeckGroup {
                ForEach(Array(StudioStep.allCases.enumerated()), id: \.element) { offset, step in
                    let finished = detail.steps?[step.rawValue] == true
                    let running = runningStep == step.rawValue
                    DeckRow(step.title, detail: running ? "Running now" : finished ? nil : step.note,
                            mark: running ? .answering : finished ? .live : .idle,
                            divider: offset < StudioStep.allCases.count - 1, chevron: false, trailing: {
                        if step.perShot {
                            Text("\(count(step, shots, detail))/\(shots.count)").font(.deckMono(.caption)).foregroundStyle(DeckTheme.text)
                        }
                    })
                    .accessibilityElement(children: .combine)
                    .accessibilityIdentifier("studio-step-\(step.rawValue)")
                }
            }
        }
    }

    private func count(_ step: StudioStep, _ shots: [StudioShotState], _ detail: StudioProjectDetail) -> Int {
        switch step {
        case .keyframes: return detail.keyframes?.count ?? 0
        case .render: return shots.filter { $0.rendered == true }.count
        case .upscale: return shots.filter { $0.upscaled == true }.count
        default: return 0
        }
    }

    // MARK: Job

    private func jobSection(_ job: StudioJob) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            ScreenSection(job.isRunning ? "Running now" : "Last job", detail: jobState(job))
            DeckGroup {
                HStack(alignment: .firstTextBaseline, spacing: 10) {
                    if job.isRunning { BreathingMark().centredOnCapitals(of: .callout) }
                    VStack(alignment: .leading, spacing: 3) {
                        Text(job.isRunning ? StudioWords.reading(step: job.current, project: job.project, label: job.label)
                                           : StudioWords.sentence(job.label))
                            .font(.deck(.callout, .semibold)).foregroundStyle(DeckTheme.text)
                            .fixedSize(horizontal: false, vertical: true)
                        Text(jobTiming(job)).font(.deck(.footnote)).foregroundStyle(DeckTheme.muted).fixedSize(horizontal: false, vertical: true)
                        if let note = job.note, !note.isEmpty {
                            Text(note).font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    if job.isRunning {
                        Button("Stop") { stopping = job }
                            .buttonStyle(.deckPill(.destructive))
                            .disabled(!store.isReachable || store.isBusy)
                            .accessibilityIdentifier("studio-stop")
                    }
                }
                .padding(.horizontal, 16).padding(.vertical, 12)
                .accessibilityElement(children: .contain)
                ForEach(studio.log.upscale, id: \.name) { tail in
                    DeckRule()
                    HStack(alignment: .firstTextBaseline, spacing: 10) {
                        Text(tail.name).font(.deckMono(.caption)).foregroundStyle(DeckTheme.text)
                        Text(tail.tail.last ?? "—").font(.deckMono(.caption)).foregroundStyle(DeckTheme.muted)
                            .lineLimit(2)
                    }
                    .padding(.horizontal, 16).padding(.vertical, 10)
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
            }
            if studio.log.jobID == job.id { StudioLogView(text: studio.log.text, live: job.isRunning) }
        }
    }

    private func jobState(_ job: StudioJob) -> String {
        switch job.state {
        case "running": return job.current.flatMap(StudioStep.init(rawValue:))?.title ?? "Starting"
        case "done": return "Finished"
        case "failed": return job.exitCode.map { "Failed with exit code \($0)" } ?? "Failed"
        case "stopped": return "Stopped"
        default: return "Outcome not recorded"
        }
    }

    private func jobTiming(_ job: StudioJob) -> String {
        let now = store.state?.serverTime ?? Date().timeIntervalSince1970
        guard let started = job.started else { return "Started —" }
        if job.isRunning { return "Started " + DeckFormat.recency(started) + ", running " + StudioWords.elapsed(now - started) }
        return "Started " + DeckFormat.recency(started) + ", took " + StudioWords.elapsed((job.ended ?? now) - started)
    }

    // MARK: Final video

    private func finalVideo(_ detail: StudioProjectDetail) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            ScreenSection("Final video", detail: detail.project.videoSize.map(size) ?? "")
            StudioVideo(path: StudioPath.media(detail.final), poster: StudioPath.media(detail.finalPreview),
                        title: "the final video", identifier: "studio-play-final")
        }
    }

    private func size(_ pair: [Int]) -> String {
        pair.count == 2 ? "\(pair[0]) × \(pair[1])" : "—"
    }

    // MARK: Singers

    private func singers(_ detail: StudioProjectDetail) -> some View {
        let sides = ["left", "right"].compactMap { side in detail.project.characters?[side].map { (side, $0) } }
        return VStack(alignment: .leading, spacing: 8) {
            ScreenSection("Singers", detail: DeckFormat.count(sides.count, "singer", "singers"))
            DeckGroup {
                if sides.isEmpty {
                    Text("This project names no singers.").font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                        .padding(.horizontal, 16).padding(.vertical, 14)
                }
                ForEach(Array(sides.enumerated()), id: \.element.0) { offset, pair in
                    let (side, singer) = pair
                    HStack(alignment: .top, spacing: 12) {
                        StudioImage(path: StudioPath.thumbnail(project: name, file: singer.photo))
                            .frame(width: 56, height: 56)
                            .clipShape(RoundedRectangle(cornerRadius: 8, style: .continuous))
                        VStack(alignment: .leading, spacing: 3) {
                            Text(side == "left" ? "Left singer" : "Right singer")
                                .font(.deck(.callout, .semibold)).foregroundStyle(DeckTheme.text)
                            Text(singer.describe.flatMap { $0.isEmpty ? nil : $0 } ?? "No description")
                                .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                                .fixedSize(horizontal: false, vertical: true)
                            Text(voice(singer)).font(.deck(.footnote)).foregroundStyle(DeckTheme.muted).fixedSize(horizontal: false, vertical: true)
                        }
                        .frame(maxWidth: .infinity, alignment: .leading)
                    }
                    .padding(.horizontal, 16).padding(.vertical, 12)
                    .accessibilityElement(children: .combine)
                    if offset < sides.count - 1 { DeckRule() }
                }
            }
        }
    }

    private func voice(_ singer: StudioCharacter) -> String {
        let sample = singer.voice.flatMap { $0.isEmpty ? nil : $0.split(separator: "/").last.map(String.init) }
        let words = sample.map { "Voice from \($0)" } ?? "Keeps the original voice"
        guard let semitones = singer.semitones, semitones != 0 else { return words }
        return words + ", " + String(format: "%+.0f", semitones) + " semitones"
    }

    // MARK: Shots

    private func shots(_ detail: StudioProjectDetail) -> some View {
        let shots = detail.shots ?? []
        let plans = detail.project.shots ?? []
        let seeds = Dictionary((detail.keyframes ?? []).map { ($0.shot, $0) }, uniquingKeysWith: { _, last in last })
        return VStack(alignment: .leading, spacing: 8) {
            ScreenSection("Shots", detail: shots.isEmpty ? "—" : StudioWords.length(shots.last.map { $0.end - (shots.first?.start ?? 0) }))
            DeckGroup {
                if shots.isEmpty {
                    Text("No shots yet. Run Split singers to cut the song into shots.").font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                        .fixedSize(horizontal: false, vertical: true)
                        .padding(.horizontal, 16).padding(.vertical, 14)
                }
                ForEach(Array(shots.enumerated()), id: \.element.id) { offset, shot in
                    let plan = offset < plans.count ? plans[offset] : nil
                    Button { openShot = shot.shot } label: {
                        HStack(alignment: .top, spacing: 12) {
                            StudioImage(path: seeds[shot.shot].flatMap { thumbnail(of: $0.url) })
                                .frame(width: 64, height: 36)
                                .clipShape(RoundedRectangle(cornerRadius: 6, style: .continuous))
                            VStack(alignment: .leading, spacing: 3) {
                                HStack(alignment: .firstTextBaseline, spacing: 8) {
                                    Text("Shot \(shot.shot)").font(.deck(.callout, .semibold)).foregroundStyle(DeckTheme.text)
                                    Spacer(minLength: 0)
                                    Text("\(StudioWords.clock(shot.start))–\(StudioWords.clock(shot.end))")
                                        .font(.deckMono(.caption)).foregroundStyle(DeckTheme.muted)
                                }
                                Text(plan?.camera ?? "—").font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                                    .lineLimit(2).fixedSize(horizontal: false, vertical: true)
                                HStack(spacing: 12) {
                                    shotState("Keyframe", seeds[shot.shot] != nil)
                                    shotState("Rendered", shot.rendered == true)
                                    shotState("Upscaled", shot.upscaled == true)
                                }
                            }
                            .frame(maxWidth: .infinity, alignment: .leading)
                        }
                        .padding(.horizontal, 16).padding(.vertical, 12)
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.deckPressedRow)
                    .accessibilityElement(children: .combine)
                    .accessibilityIdentifier("studio-shot-\(shot.shot)")
                    if offset < shots.count - 1 { DeckRule(inset: 92) }
                }
            }
        }
    }

    private func shotState(_ title: String, _ done: Bool) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 5) {
            StateMark(done ? .live : .idle).centredOnCapitals(of: .caption)
            Text(title).font(.deck(.caption)).foregroundStyle(DeckTheme.muted)
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(title + (done ? "" : ", not yet"))
    }

    private func thumbnail(of url: String) -> String? {
        guard let path = StudioPath.media(url), path.hasPrefix("studio/file/") else { return StudioPath.media(url) }
        return StudioPath.media("studio/thumb/" + path.dropFirst("studio/file/".count) + "?w=480")
    }

    // MARK: Settings

    private func settings(_ project: StudioProjectConfig) -> some View {
        let rows: [(String, String)] = [
            ("Video", project.videoSize.map(size) ?? "—"),
            ("Keyframes", project.keyframeSize.map(size) ?? "—"),
            ("Keyframe steps", project.keyframeSteps.map(String.init) ?? "—"),
            ("Keyframe guidance", project.keyframeCfg.map { String(format: "%.1f", $0) } ?? "—"),
            ("Render steps", project.renderSteps.map(String.init) ?? "—"),
            ("Audio guidance", project.audioCfg.map { String(format: "%.1f", $0) } ?? "—")
        ]
        return VStack(alignment: .leading, spacing: 8) {
            ScreenSection("Scene", detail: project.song ?? "")
            DeckGroup {
                prose("Scene", project.scene)
                DeckRule()
                prose("Motion", project.motionPrompt)
                DeckRule()
                ForEach(Array(rows.enumerated()), id: \.offset) { offset, row in
                    DeckFactRow(row.0, value: row.1, divider: offset < rows.count - 1)
                }
            }
        }
    }

    private func prose(_ title: String, _ text: String?) -> some View {
        VStack(alignment: .leading, spacing: 3) {
            Text(title).font(.deck(.subheadline)).foregroundStyle(DeckTheme.muted)
            Text(text.flatMap { $0.isEmpty ? nil : $0 } ?? "—").font(.deck(.subheadline)).foregroundStyle(DeckTheme.text)
                .fixedSize(horizontal: false, vertical: true)
        }
        .padding(.horizontal, 16).padding(.vertical, 11)
        .frame(maxWidth: .infinity, alignment: .leading)
        .accessibilityElement(children: .combine)
    }
}

/// The job's log as Duet Studio writes it: the last lines, newest at the foot,
/// in the measuring face because it is the tools' own output.
struct StudioLogView: View {
    let text: String
    let live: Bool
    /// The screen shows the last 80 lines; the whole log stays on the studio.
    private var lines: [Substring] { Array(text.split(separator: "\n", omittingEmptySubsequences: false).suffix(80)) }

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Text("Log").font(.deck(.footnote, .medium)).foregroundStyle(DeckTheme.muted)
                if live { BreathingMark(diameter: 6) }
                Spacer(minLength: 0)
                Text(live ? "live" : "ended").font(.deckMono(.caption)).foregroundStyle(DeckTheme.muted)
            }
            .padding(.horizontal, 4)
            ScrollViewReader { proxy in
                ScrollView {
                    Text(lines.isEmpty ? "No output yet." : lines.joined(separator: "\n"))
                        .font(.deckMono(.caption)).foregroundStyle(DeckTheme.text2)
                        .textSelection(.enabled)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(12)
                        .id("log-end")
                }
                .frame(maxHeight: 240)
                .background(DeckTheme.hole, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                .onAppear { proxy.scrollTo("log-end", anchor: .bottom) }
                .onChange(of: text) { _, _ in proxy.scrollTo("log-end", anchor: .bottom) }
            }
            .accessibilityIdentifier("studio-log")
        }
    }
}

// MARK: - Machines

/// The GPUs and Sparks as Duet Studio reads them, each with its load as the one
/// figure, its memory and what runs on it, then DeepSeek, which an upscale on
/// the Sparks has to share memory with.
struct StudioMachinesSection: View {
    @Environment(DeckStore.self) private var store
    @State private var confirmingDeepSeek: Bool?

    private var answer: StudioMachinesResponse? { store.studio.machines }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            ScreenSection("Studio machines", detail: answer?.updated.map { "read " + DeckFormat.recency($0) } ?? "")
            DeckGroup {
                let rows = answer?.rows ?? []
                if rows.isEmpty {
                    Text(answer == nil ? "Reading the studio’s machines." : "Duet Studio has not read its machines yet.")
                        .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                        .padding(.horizontal, 16).padding(.vertical, 14)
                }
                ForEach(Array(rows.enumerated()), id: \.element.id) { offset, row in
                    StudioMachineRowView(row: row, place: row.machine.map { store.fleet.label($0) }.flatMap { $0 == row.name ? nil : $0 })
                    if offset < rows.count - 1 { DeckRule() }
                }
                if let deepseek = answer?.deepseek ?? store.state?.studio?.deepseek {
                    DeckRule()
                    deepSeekRow(deepseek)
                }
            }
            .accessibilityIdentifier("studio-machines")
        }
        .alert(confirmingDeepSeek == true ? "Start DeepSeek?" : "Stop DeepSeek?",
               isPresented: Binding(get: { confirmingDeepSeek != nil }, set: { if !$0 { confirmingDeepSeek = nil } })) {
            Button("Cancel", role: .cancel) { confirmingDeepSeek = nil }
            Button(confirmingDeepSeek == true ? "Start DeepSeek" : "Stop DeepSeek", role: confirmingDeepSeek == true ? nil : .destructive) {
                let start = confirmingDeepSeek == true
                confirmingDeepSeek = nil
                Task { await deepSeek(start: start) }
            }
        } message: {
            Text(confirmingDeepSeek == true
                 ? "DeepSeek takes about 100 GB on each Spark. An upscale cannot run on the Sparks while it does."
                 : "DeepSeek stops on both Sparks and anything using it loses its answers.")
        }
    }

    private func deepSeekRow(_ deepseek: StudioDeepSeek) -> some View {
        let running = ["running", "partly"].contains(deepseek.state)
        let blocked = deepseek.blocked.flatMap { $0.isEmpty ? nil : $0 }
        let detail = [blocked, deepseek.action?.message].compactMap { $0 }.joined(separator: " ")
        return DeckRow("DeepSeek", detail: [stateWords(deepseek.state), detail.isEmpty ? nil : detail].compactMap { $0 }.joined(separator: ". "),
                       mark: running ? .live : deepseek.state == "unknown" ? .unavailable : .idle, divider: false, chevron: false, trailing: {
            if deepseek.canStop == true {
                Button("Stop") { confirmingDeepSeek = false }
                    .buttonStyle(.deckPill(.destructive))
                    .disabled(!store.isReachable || store.isBusy)
                    .accessibilityIdentifier("deepseek-stop")
            } else {
                Button("Start") { confirmingDeepSeek = true }
                    .buttonStyle(.deckPill)
                    .disabled(deepseek.canStart != true || !store.isReachable || store.isBusy)
                    .accessibilityIdentifier("deepseek-start")
            }
        })
    }

    private func stateWords(_ state: String) -> String {
        switch state {
        case "running": return "Running on both Sparks"
        case "partly": return "Running on one Spark"
        case "stopped": return "Not running"
        default: return "State unknown"
        }
    }

    private func deepSeek(start: Bool) async {
        guard let api = store.api else { return }
        var said: String?
        await store.perform { said = try await store.studio.deepSeek(api, start: start) }
        if let said { store.notice = said }
    }
}

/// One studio machine: its name and place, its load as the dominant figure, its
/// memory as a reading, and the activity lines the studio writes for it.
private struct StudioMachineRowView: View {
    @Environment(\.dynamicTypeSize) private var typeSize
    let row: StudioMachineRow
    let place: String?

    var body: some View {
        let layout = typeSize.isAccessibilitySize
            ? AnyLayout(VStackLayout(alignment: .leading, spacing: 6))
            : AnyLayout(HStackLayout(alignment: .top, spacing: 12))
        VStack(alignment: .leading, spacing: 6) {
            layout {
                VStack(alignment: .leading, spacing: 3) {
                    HStack(alignment: .firstTextBaseline, spacing: 8) {
                        StateMark(row.online ? (busy ? .answering : .live) : .unavailable).centredOnCapitals(of: .callout)
                        Text(row.name).font(.deck(.callout, .semibold)).foregroundStyle(DeckTheme.text)
                    }
                    Text([row.where, place.map { "on \($0)" }].compactMap { $0 }.joined(separator: ", "))
                        .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                        .fixedSize(horizontal: false, vertical: true)
                }
                .frame(maxWidth: typeSize.isAccessibilitySize ? nil : .infinity, alignment: .leading)
                VStack(alignment: typeSize.isAccessibilitySize ? .leading : .trailing, spacing: 2) {
                    HStack(alignment: .firstTextBaseline, spacing: 3) {
                        if let load = row.load, row.online {
                            Text(String(format: "%.0f", load)).font(.deckFigure(.title3)).foregroundStyle(DeckTheme.text)
                            Text("%").font(.deckMono(.caption)).foregroundStyle(DeckTheme.muted)
                        } else {
                            Text("—").font(.deckMono(.title3)).foregroundStyle(DeckTheme.muted)
                        }
                    }
                    Text(memory).font(.deckMono(.caption)).foregroundStyle(DeckTheme.muted)
                }
                .accessibilityElement(children: .ignore)
                .accessibilityLabel(row.load.map { String(format: "Load %.0f percent", $0) } ?? "No load reading")
                .accessibilityValue(memory)
            }
            if let problem = row.problem, !problem.isEmpty {
                Text(problem).font(.deck(.footnote)).foregroundStyle(DeckTheme.error)
                    .fixedSize(horizontal: false, vertical: true)
            }
            ForEach(Array((row.activity ?? []).enumerated()), id: \.offset) { _, line in
                Text(line).font(.deck(.footnote)).foregroundStyle(DeckTheme.muted).fixedSize(horizontal: false, vertical: true)
            }
        }
        .padding(.horizontal, 16).padding(.vertical, 12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("studio-machine-\(row.name)")
    }

    private var busy: Bool { (row.load ?? 0) >= 50 }

    private var memory: String {
        guard row.online, let used = row.memUsed, let total = row.memTotal else { return "— GB" }
        return String(format: "%.1f / %.1f GB", used, total)
    }
}

/// Under a machine section in Machines: the studio job holding these machines' lane,
/// as the web client says it, and what Duet Studio says they are doing, from the lines
/// the server adds to their readings. Nothing shows for a machine the studio leaves alone.
struct StudioActivity: View {
    @Environment(DeckStore.self) private var store
    let machines: [FleetMachine]
    var lane: Lane? = nil

    var body: some View {
        let lines = machines.flatMap { machine in
            (machine.telemetry?.activity ?? []).map { machines.count > 1 ? "\(machine.label): \($0)" : $0 }
        }
        if !lines.isEmpty || lane?.label != nil {
            let ids = Set(machines.map(\.id))
            let working = store.state?.studio?.jobs?.contains { !ids.isDisjoint(with: $0.machines ?? []) } == true
            Button { store.selectedTab = .images } label: {
                VStack(alignment: .leading, spacing: 4) {
                    HStack(alignment: .firstTextBaseline, spacing: 6) {
                        if working { BreathingMark(diameter: 6).centredOnCapitals(of: .footnote) }
                        Text("AI activity").font(.deck(.footnote, .medium)).foregroundStyle(DeckTheme.muted)
                        Spacer(minLength: 0)
                        Text("Open Create").font(.deck(.footnote, .medium)).foregroundStyle(DeckTheme.accent)
                    }
                    if let hold = holdSentence {
                        HStack(alignment: .firstTextBaseline, spacing: 6) {
                            StateMark(.changing).centredOnCapitals(of: .footnote)
                            Text(hold).font(.deck(.footnote)).foregroundStyle(DeckTheme.text)
                                .fixedSize(horizontal: false, vertical: true)
                                .frame(maxWidth: .infinity, alignment: .leading)
                        }
                        .accessibilityIdentifier("studio-hold")
                    }
                    ForEach(Array(lines.enumerated()), id: \.offset) { _, line in
                        Text(line).font(.deck(.footnote)).foregroundStyle(DeckTheme.muted).fixedSize(horizontal: false, vertical: true)
                            .frame(maxWidth: .infinity, alignment: .leading)
                    }
                }
                .padding(.horizontal, 4)
                .frame(minHeight: 44)
                .contentShape(Rectangle())
            }
            .buttonStyle(PressDimStyle())
            .accessibilityElement(children: .combine)
            .accessibilityIdentifier("studio-activity-\(machines.map(\.id).joined(separator: "-"))")
        }
    }

    /// "Render on Night market has the GPUs. Model loads and profile changes on Dual 5090
    /// are refused until it finishes."
    private var holdSentence: String? {
        guard let label = lane?.label else { return nil }
        let place = machines.map(\.label).joined(separator: " and ")
        return label + (lane?.project.map { " on \($0)" } ?? "")
            + " has the GPUs. Model loads and profile changes on \(place) are refused until it finishes."
    }
}
