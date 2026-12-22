import SwiftUI

/// Mirrors the web client's Machines view (model-deck/components/machines.tsx):
/// every machine the guard reports, grouped the way models use them, with its
/// memory, load, the models that run only there and the downloads heading to it.
/// Machines are added on Spark 1, never from the phone.
struct MachinesView: View {
    @Environment(DeckStore.self) private var store
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    private static let addMachineAnchor = "add-machine-section"

    var body: some View {
        NavigationStack {
            ScrollViewReader { proxy in
                ScrollView {
                    VStack(alignment: .leading, spacing: 22) {
                        let fleet = store.fleet
                        if let state = store.state, !fleet.machines.isEmpty {
                            ForEach(fleet.sections) { section in
                                switch section {
                                case .group(let group, let members):
                                    GroupSection(group: group, members: members, state: state, fleet: fleet)
                                        .opensMachines(section)
                                case .machine(let machine):
                                    StandaloneSection(machine: machine, state: state, fleet: fleet)
                                        .opensMachines(section)
                                }
                            }
                            FleetDownloads(fleet: fleet, state: state)
                            if state.machineRegistry != nil {
                                AddMachineSection(fleet: fleet).id(Self.addMachineAnchor)
                            }
                            if !state.operations.isEmpty { operations(state.operations, fleet: fleet) }
                        } else {
                            EmptyState(title: "No machines reported",
                                       message: "Model Deck on \(fleet.label("head")) has not reported any machines or disks. Check that it is running, then retry the connection.",
                                       symbol: "server.rack")
                        }
                    }
                    .padding(.horizontal, 16)
                    .padding(.top, 16)
                    .padding(.bottom, 40)
                    .frame(maxWidth: 760, alignment: .leading)
                    .frame(maxWidth: .infinity)
                }
                .refreshable { await store.refresh() }
                .background(DeckTheme.background)
                .screenChrome {
                    ScreenChrome(title: ScreenTitlePill(title: "Machines", detail: onlineDetail, identifier: "screen-title-machines")) {
                        if store.state?.machineRegistry != nil {
                            Button {
                                if reduceMotion {
                                    proxy.scrollTo(Self.addMachineAnchor, anchor: .top)
                                } else {
                                    withAnimation(.easeOut(duration: 0.3)) { proxy.scrollTo(Self.addMachineAnchor, anchor: .top) }
                                }
                            } label: {
                                Label("Add a machine", systemImage: "externaldrive.badge.plus")
                            }
                            .buttonStyle(.deckGlass)
                            .accessibilityHint("Scrolls to the registry entry for a new machine")
                            .accessibilityIdentifier("open-add-machine")
                        }
                    }
                }
            }
        }
    }

    /// "4 online", or "3 of 4 online" while a machine is away.
    private var onlineDetail: String? {
        let machines = store.fleet.machines
        guard !machines.isEmpty else { return nil }
        let online = machines.filter(\.online).count
        return online == machines.count ? "\(online) online" : "\(online) of \(machines.count) online"
    }

    private func operations(_ operations: [DeckOperation], fleet: Fleet) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            ScreenSection("Model operations", detail: DeckFormat.count(operations.count, "operation", "operations"))
            DeckGroup {
                ForEach(Array(operations.enumerated()), id: \.element.id) { index, operation in
                    let model = store.models.first { $0.id == operation.model }
                    let kind = operation.kind.replacingOccurrences(of: "-", with: " ")
                    DeckRow(kind.prefix(1).uppercased() + kind.dropFirst(),
                            detail: [model.map(fleet.modelTitle) ?? operation.model, operation.error].compactMap { $0 }.filter { !$0.isEmpty }.joined(separator: ". "),
                            divider: index < operations.count - 1, chevron: false,
                            trailing: {
                                StatusBadge(DeckFormat.status(operation.status),
                                            mark: operation.status == "failed" ? .unavailable : operation.status == "completed" ? .live : .changing,
                                            color: operation.status == "failed" ? DeckTheme.error : DeckTheme.muted)
                            })
                }
            }
        }
    }
}

private struct OpensMachines: ViewModifier {
    @Environment(DeckStore.self) private var store
    @Environment(\.deckPane) private var pane
    let section: FleetSection

    func body(content: Content) -> some View {
        if pane == .list {
            let opened = store.shownMachineSection?.id == section.id
            let shape = RoundedRectangle(cornerRadius: DeckTheme.groupRadius + 10, style: .continuous)
            content
                .padding(10)
                .overlay { shape.strokeBorder(opened ? DeckTheme.borderStrong : Color.clear, lineWidth: 1) }
                .padding(.horizontal, -10)
                .contentShape(Rectangle())
                .onTapGesture { store.open.machine = section.id }
                .accessibilityAction(named: "Show requests and profiles") { store.open.machine = section.id }
                .accessibilityAddTraits(opened ? .isSelected : [])
        } else {
            content
        }
    }
}

private extension View {
    /// In a split, a tap anywhere on the machines' section shows them in the other pane.
    func opensMachines(_ section: FleetSection) -> some View { modifier(OpensMachines(section: section)) }
}

/// The other pane beside Machines: what is asked of these machines now, what they
/// render, and every profile that runs on them.
struct MachineSectionDetail: View {
    @Environment(DeckStore.self) private var store
    let section: FleetSection

    private var machines: [FleetMachine] {
        switch section {
        case .group(_, let members): return members
        case .machine(let machine): return [machine]
        }
    }

    private var label: String {
        switch section {
        case .group(let group, _): return group.label
        case .machine(let machine): return machine.label
        }
    }

    var body: some View {
        let fleet = store.fleet
        let ids = machines.map(\.id)
        ScrollView {
            VStack(alignment: .leading, spacing: 24) {
                if let state = store.state {
                    MachineRequests(label: label, machines: ids, lane: state.lane(for: ids), state: state, fleet: fleet)
                    StudioActivity(machines: machines, lane: state.lane(for: ids))
                    let models = state.models.filter { fleet.modelMachineIDs($0).contains(where: ids.contains) }
                    let loaded = models.filter { active(state, $0) }
                    let resting = models.filter { !active(state, $0) }
                    if models.isEmpty {
                        EmptyState(title: "No profiles for \(label)",
                                   message: "Download a model to it from Discover, then create a runtime profile.", symbol: "square.stack.3d.up")
                    }
                    if !loaded.isEmpty { profiles("Loaded", loaded, loaded: true) }
                    if !resting.isEmpty { profiles("On disk", resting, loaded: false) }
                }
            }
            .padding(.horizontal, 16).padding(.top, 16).padding(.bottom, 40)
            .frame(maxWidth: 700, alignment: .leading)
            .frame(maxWidth: .infinity)
        }
        .keepsPlace(section.id)
        .refreshable { await store.refresh() }
        .background(DeckTheme.background)
        .navigationTitle(label)
        .navigationBarTitleDisplayMode(.inline)
        .deckNavigationBar()
        .accessibilityIdentifier("machine-detail")
    }

    private func profiles(_ title: String, _ models: [DeckModel], loaded: Bool) -> some View {
        LibraryShelf(title: title, detail: DeckFormat.count(models.count, "profile", "profiles")) {
            ForEach(Array(models.enumerated()), id: \.element.id) { index, model in
                ModelLibraryRow(model: model, loaded: loaded, divider: index < models.count - 1)
            }
        }
    }
}

private func active(_ state: DeckState, _ model: DeckModel) -> Bool {
    state.running.contains(model.id) || state.loading?.model == model.id
}

/// The profiles that run only on this machine.
private func ownModels(_ machine: FleetMachine, _ state: DeckState, _ fleet: Fleet) -> [DeckModel] {
    state.models.filter { model in
        let ids = fleet.modelMachineIDs(model)
        return ids.count == 1 && ids[0] == machine.id
    }
}

/// The profiles answering on this machine alone. A pair member that cannot run a
/// model by itself has none: those models are loaded for the pair.
private func loadedOwnModels(_ machine: FleetMachine, _ state: DeckState, _ fleet: Fleet) -> [DeckModel] {
    machine.standalone ? ownModels(machine, state, fleet).filter { active(state, $0) } : []
}

/// What the card leaves out, for the mono note under it: "No model loaded · 3
/// profiles on disk", "2 more profiles on disk", or that nothing runs on these
/// machines yet. The guard lists a sleeping machine's profiles only once it answers.
private func profileNote(_ models: [DeckModel], state: DeckState, machine: FleetMachine?) -> String? {
    let loaded = models.filter { active(state, $0) }.count
    let idle = models.count - loaded
    if models.isEmpty {
        guard let machine else { return "No profile for these machines yet" }
        return machine.power != nil && !machine.online ? "Profiles show once it wakes" : "No profile runs only on \(machine.label) yet"
    }
    guard idle > 0 else { return nil }
    if loaded > 0 { return DeckFormat.count(idle, "more profile", "more profiles") + " on disk" }
    return "No model loaded · " + DeckFormat.count(idle, "profile", "profiles") + " on disk"
}

/// "1.39 TB free on Spark 1, 1.86 TB on Spark 2": the space left on the disks the
/// card does not already print, saying free once and naming the machine in a group.
private func storageNote(_ machines: [FleetMachine]) -> String? {
    var parts: [String] = []
    for machine in machines where !MachineBlock.printsFreeSpace(machine) {
        guard let disk = machine.disk, disk.online else { continue }
        parts.append(unbroken(DeckFormat.bytes(disk.free)) + (parts.isEmpty ? " free" : "") + (machines.count > 1 ? " on \(machine.label)" : ""))
    }
    return parts.isEmpty ? nil : parts.joined(separator: ", ")
}

/// A figure and its unit on one line, so a wrapped reading breaks only between readings.
private func unbroken(_ figure: String) -> String {
    figure.replacingOccurrences(of: " ", with: "\u{00A0}")
}

/// A mono line in the reading vocabulary: figures in the legend colour, words muted,
/// a missing figure printed as a muted dash, and a dot between readings.
private struct MonoReading: View {
    enum Part {
        case figure(String?)
        case word(String)
        case dot
    }

    let parts: [Part]

    var body: some View {
        parts.reduce(Text("")) { line, part in
            switch part {
            case .figure(let value?): return line + Text(value).foregroundStyle(DeckTheme.text)
            case .figure(nil): return line + Text("—")
            case .word(let value): return line + Text(value)
            case .dot: return line + Text(" · ")
            }
        }
        .font(.deckMono(.caption)).foregroundStyle(DeckTheme.muted)
        .fixedSize(horizontal: false, vertical: true)
    }
}

private struct GroupSection: View {
    @Environment(\.deckPane) private var pane
    let group: FleetGroup
    let members: [FleetMachine]
    let state: DeckState
    let fleet: Fleet

    var body: some View {
        let shared = state.models.filter { $0.nodes > 1 && fleet.modelMachineIDs($0).contains(where: group.members.contains) }
        let sharedLoaded = shared.filter { active(state, $0) }
        let ownLoaded = members.contains { !loadedOwnModels($0, state, fleet).isEmpty }
        let all = shared + members.flatMap { ownModels($0, state, fleet) }
        VStack(alignment: .leading, spacing: 8) {
            ScreenSection(group.name) {
                SectionStatus(lane: state.lane(for: group.members), machines: members)
            }
            DeckGroup {
                ForEach(Array(members.enumerated()), id: \.element.id) { index, member in
                    if index > 0 { DeckRule() }
                    MachineBlock(machine: member, title: member.name)
                    MachineFacts(machine: member)
                }
                // Every model answering in this section reads at the card's foot, so
                // each machine above keeps the same form: name, memory, readings.
                if !sharedLoaded.isEmpty || ownLoaded {
                    DeckRule()
                    VStack(alignment: .leading, spacing: 0) {
                        ForEach(sharedLoaded) { model in
                            LoadedRow(place: members.count == 2 ? "Loaded on both" : "Loaded on all \(members.count)",
                                      model: model, state: state, fleet: fleet)
                        }
                        ForEach(members) { member in
                            ForEach(loadedOwnModels(member, state, fleet)) { model in
                                LoadedRow(place: "Loaded on \(member.label)", model: model, state: state, fleet: fleet)
                            }
                        }
                    }
                    .padding(.vertical, 6)
                }
            }
            SectionFooter(parts: [profileNote(all, state: state, machine: nil), storageNote(members)].compactMap { $0 },
                          offersLibrary: true)
            if pane == .single {
                MachineRequests(label: group.label, machines: group.members, lane: state.lane(for: group.members), state: state, fleet: fleet)
                StudioActivity(machines: members, lane: state.lane(for: group.members))
            }
        }
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("fleet-group-\(group.id)")
    }
}

private struct StandaloneSection: View {
    @Environment(\.deckPane) private var pane
    let machine: FleetMachine
    let state: DeckState
    let fleet: Fleet

    var body: some View {
        let own = ownModels(machine, state, fleet)
        let loaded = loadedOwnModels(machine, state, fleet)
        let resting = machine.power != nil && !machine.online
        VStack(alignment: .leading, spacing: 8) {
            ScreenSection(machine.name) {
                SectionStatus(lane: state.lane(for: [machine.id]), machines: [machine])
            }
            DeckGroup {
                MachineBlock(machine: machine, title: machine.label)
                MachineFacts(machine: machine)
                if !loaded.isEmpty {
                    DeckRule()
                    VStack(alignment: .leading, spacing: 0) {
                        ForEach(loaded) { model in
                            LoadedRow(place: "Loaded", model: model, state: state, fleet: fleet)
                        }
                    }
                    .padding(.vertical, 6)
                }
            }
            SectionFooter(parts: [profileNote(own, state: state, machine: machine), storageNote([machine])].compactMap { $0 },
                          offersLibrary: !(resting && own.isEmpty))
            if pane == .single {
                MachineRequests(label: machine.label, machines: [machine.id], lane: state.lane(for: [machine.id]), state: state, fleet: fleet)
                StudioActivity(machines: [machine], lane: state.lane(for: [machine.id]))
            }
        }
    }
}

/// Mirrors the web's "Requests on" rows: what the lane holds now, and today's
/// requests to the models that run on these machines with their average generation.
struct MachineRequests: View {
    @Environment(DeckStore.self) private var store
    let label: String
    let machines: [String]
    let lane: Lane?
    let state: DeckState
    let fleet: Fleet

    var body: some View {
        let facts = Self.facts(machines: machines, lane: lane, state: state, fleet: fleet, traces: store.traces)
        LibraryShelf(title: "Requests on \(label)") {
            ForEach(facts.indices, id: \.self) { index in
                DeckFactRow(facts[index].title, value: facts[index].value, divider: index < facts.count - 1)
            }
        }
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("machine-requests-\(machines.joined(separator: "-"))")
    }

    static func facts(machines: [String], lane: Lane?, state: DeckState, fleet: Fleet, traces: [RequestTrace],
                      now: Date = Date()) -> [(title: String, value: String)] {
        let own = Set(state.models.filter { fleet.modelMachineIDs($0).contains(where: machines.contains) }.map(\.id))
        let today = Calendar.current.startOfDay(for: now).timeIntervalSince1970
        let todays = traces.filter { own.contains($0.model) && $0.startedAt >= today }
        let rates = todays.filter { $0.status == "completed" }.compactMap(\.decodeTps).filter(\.isFinite)
        let flight = lane.map { lane in
            [lane.activeRequests > 0 ? "\(lane.activeRequests) running" : nil, lane.queuedRequests > 0 ? "\(lane.queuedRequests) queued" : nil]
                .compactMap { $0 }.joined(separator: ", ")
        } ?? ""
        return [("In flight", flight.isEmpty ? "None" : flight),
                ("Today", DeckFormat.count(todays.count, "request", "requests")),
                ("Average generation", DeckFormat.rate(rates.isEmpty ? nil : rates.reduce(0, +) / Double(rates.count)))]
    }
}

/// What the card leaves out, in mono on the canvas under it: the profiles still on
/// disk for these machines and the space left on the disks the card does not print,
/// with the way into Library beside it.
private struct SectionFooter: View {
    @Environment(DeckStore.self) private var store
    @Environment(\.dynamicTypeSize) private var typeSize
    let parts: [String]
    let offersLibrary: Bool

    var body: some View {
        if !parts.isEmpty {
            let note = ReadingLine.text(parts.joined(separator: " · "), .footnote)
                .fixedSize(horizontal: false, vertical: true)
            Group {
                if !offersLibrary {
                    note
                } else if typeSize.isAccessibilitySize {
                    VStack(alignment: .leading, spacing: 0) {
                        note
                        library
                    }
                } else {
                    HStack(alignment: .lastTextBaseline, spacing: 12) {
                        note.frame(maxWidth: .infinity, alignment: .leading)
                        library.fixedSize()
                    }
                }
            }
            .padding(.horizontal, 4)
        }
    }

    private var library: some View {
        Button("Show in Library") { store.selectedTab = .library }
            .font(.deck(.footnote, .medium)).foregroundStyle(DeckTheme.accent)
            .buttonStyle(.borderless)
            .frame(minHeight: 44)
            .contentShape(Rectangle())
    }
}

/// What a section's machines are doing, on its heading's baseline: the lane's
/// requests or operation, else asleep, offline or idle. A power change under way
/// is said beside the machine instead.
private struct SectionStatus: View {
    let lane: Lane?
    let machines: [FleetMachine]

    var body: some View {
        if let lane, lane.held || lane.activeRequests + lane.queuedRequests > 0 {
            LaneActivity(lane: lane)
        } else if let phrase {
            Text(phrase).font(.deck(.footnote)).foregroundStyle(DeckTheme.muted).monospacedDigit()
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    private var phrase: String? {
        if machines.count == 1, let power = machines[0].power {
            if power.isChanging { return nil }
            // The guard sends 0 for a sleep it did not time, which is no clock time.
            if power.isAsleep {
                return power.since.flatMap { $0 > 0 ? "Asleep since " + DeckFormat.time($0) : nil } ?? "Asleep"
            }
        }
        let offline = machines.filter { !$0.online }
        if offline.count == machines.count { return "Offline" }
        // A pair cannot run its two-machine models while one member is missing.
        if !offline.isEmpty {
            return offline.map(\.label).joined(separator: " and ") + (offline.count == 1 ? " is offline" : " are offline")
        }
        // An idle section says nothing: activity, sleep and absence are what the heading reports.
        return nil
    }
}

/// A machine or group's requests in flight behind a breathing signal mark, or the
/// operation that has it to itself behind a dashed one.
private struct LaneActivity: View {
    let lane: Lane

    private static let operations = [
        "load": "Loading", "unload": "Unloading", "configure": "Updating profile", "remove-profile": "Removing profile",
        "delete-artifact": "Deleting files", "delete-download": "Deleting files", "delete-storage": "Deleting files",
        "render": "Rendering in Duet Studio", "upscale": "Upscaling in Duet Studio", "image-generation": "ComfyUI work"
    ]

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 6) {
            if lane.held {
                StateMark(.changing).centredOnCapitals(of: .footnote)
            } else {
                BreathingMark(diameter: 6).centredOnCapitals(of: .footnote)
            }
            Text(lane.held ? (Self.operations[lane.operation ?? ""] ?? "Working")
                 : DeckFormat.count(lane.activeRequests + lane.queuedRequests, "request", "requests"))
                .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted).monospacedDigit()
                .fixedSize(horizontal: false, vertical: true)
        }
        .accessibilityElement(children: .combine)
        .accessibilityIdentifier("lane-activity-\(lane.id)")
    }
}

/// One machine inside its section's card: state mark and name with the memory figure
/// at the right, the grille, then one mono line of the readings it reports with its
/// fabric, free space or power control at the right edge. What it has loaded reads
/// at the foot of the card, so every machine keeps this form.
private struct MachineBlock: View {
    @Environment(\.dynamicTypeSize) private var typeSize
    let machine: FleetMachine
    let title: String

    /// What the readings line carries at its right edge. Power control comes first,
    /// then the pair's fabric, then the space left on the machine's model disk.
    enum Trailing {
        case power(MachinePower)
        case fabric(Double)
        case free(Int)
        case nothing
    }

    static func trailing(_ machine: FleetMachine) -> Trailing {
        if let power = machine.power { return .power(power) }
        if let fabric = machine.telemetry?.fabricMbps { return .fabric(fabric) }
        if let disk = machine.disk, disk.online { return .free(disk.free) }
        return .nothing
    }

    /// True when the readings line already prints the disk's free space.
    static func printsFreeSpace(_ machine: FleetMachine) -> Bool {
        if case .free = trailing(machine) { return true }
        return false
    }

    private var telemetry: Machine? { machine.telemetry }
    private var reading: MemoryReading? { Fleet.memoryReading(machine) }
    private var memoryTitle: String { machine.gpuMemoryLeads ? "GPU memory" : "Memory" }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            nameRow
            MemoryGrille(title: "\(memoryTitle), \(machine.label)", used: reading.map { $0.total - $0.free },
                         total: reading?.total, state: grilleMode)
                .accessibilityIdentifier("memory-grille-\(machine.id)")
            readingsRow
            if let power = machine.power, let note = power.note, !power.isChanging {
                Text(note).font(.deck(.footnote)).foregroundStyle(DeckTheme.error)
                    .fixedSize(horizontal: false, vertical: true)
                    .accessibilityIdentifier("machine-power-note-\(machine.id)")
            }
        }
        .padding(.horizontal, 16).padding(.vertical, 14)
        .frame(maxWidth: .infinity, alignment: .leading)
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("machine-\(machine.id)")
    }

    private var nameRow: some View {
        let name = HStack(alignment: .firstTextBaseline, spacing: 8) {
            StateMark(markForm, label: markLabel).centredOnCapitals(of: .callout)
            Text(title).font(.deck(.callout, .semibold)).foregroundStyle(DeckTheme.text)
                .fixedSize(horizontal: false, vertical: true)
        }
        .accessibilityElement(children: .combine)
        .accessibilityAddTraits(.isHeader)
        // The grille below speaks the same reading.
        let figure = ReadingLine.text(memoryFigure, .caption)
            .fixedSize(horizontal: false, vertical: true)
            .accessibilityHidden(true)
        return Group {
            if typeSize.isAccessibilitySize {
                VStack(alignment: .leading, spacing: 4) {
                    name
                    figure
                }
            } else {
                HStack(alignment: .firstTextBaseline, spacing: 12) {
                    name.frame(maxWidth: .infinity, alignment: .leading)
                    figure.layoutPriority(1)
                }
            }
        }
    }

    /// "35 of 128 GiB", led by GPU when the GPUs lead, or a dash without a reading.
    private var memoryFigure: String {
        guard let reading else { return "—" }
        let figure = String(format: "%.0f of %.0f GiB", reading.total - reading.free, reading.total)
        return reading.gpu ? figure + " VRAM" : figure
    }

    private var markForm: StateMark.Form {
        if machine.power?.isChanging == true { return .changing }
        return machine.online ? .live : .idle
    }

    /// Nil while a power change is under way, because the text beside the mark says it.
    private var markLabel: String? {
        if machine.power?.isChanging == true { return nil }
        return machine.online ? "Online" : machine.power?.isAsleep == true ? "Asleep" : "Offline"
    }

    private var grilleMode: MemoryGrille.Mode {
        if machine.online { return .reading }
        return machine.power?.isAsleep == true || machine.power?.isWaking == true ? .asleep : .offline
    }

    /// The readings, or why the machine is not answering, with the trailing reading
    /// or control at the right edge; the two stack under the accessibility sizes.
    @ViewBuilder private var readingsRow: some View {
        if typeSize.isAccessibilitySize {
            VStack(alignment: .leading, spacing: 8) {
                leadingReading
                trailingReading
            }
        } else {
            HStack(alignment: .firstTextBaseline, spacing: 12) {
                leadingReading
                Spacer(minLength: 0)
                trailingReading
            }
        }
    }

    @ViewBuilder private var leadingReading: some View {
        if machine.online, let telemetry,
           telemetry.gpuUtilization != nil || telemetry.powerWatts != nil || telemetry.temperature != nil {
            readingsLine
        } else if machine.online {
            Text("No GPU, power or temperature readings").font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                .fixedSize(horizontal: false, vertical: true)
        } else if let away = awayNote {
            Text(away.text).font(.deck(.footnote))
                .foregroundStyle(away.warning ? DeckTheme.warn : DeckTheme.muted)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    /// GPU load, power and temperature in that order, each a dash when the machine
    /// does not report it; a Mac reports none of them.
    private var readingsLine: some View {
        MonoReading(parts: [
            .word("GPU\u{00A0}"), .figure(telemetry?.gpuUtilization.map { String(format: "%.0f%%", $0) }), .dot,
            .figure(telemetry?.powerWatts.map { String(format: "%.0f", $0) }), .word("\u{00A0}W"), .dot,
            .figure(telemetry?.temperature.map { String(format: "%.0f", $0) }), .word("\u{00A0}°C")
        ])
        .accessibilityLabel(spokenReadings)
    }

    private var spokenReadings: String {
        [telemetry?.gpuUtilization.map { String(format: "GPU %.0f percent", $0) } ?? "GPU load not reported",
         telemetry?.powerWatts.map { String(format: "%.0f watts", $0) } ?? "power not reported",
         telemetry?.temperature.map { String(format: "%.0f degrees Celsius", $0) } ?? "temperature not reported"]
            .joined(separator: ", ")
    }

    @ViewBuilder private var trailingReading: some View {
        switch Self.trailing(machine) {
        case .power(let power):
            PowerControl(machine: machine, power: power)
        case .fabric(let mbps):
            let figure = mbps >= 1000 ? "\(Int((mbps / 1000).rounded()))\u{00A0}Gbps" : "\(Int(mbps.rounded()))\u{00A0}Mbps"
            ReadingLine.text(figure + " fabric", .footnote)
                .accessibilityLabel((mbps >= 1000 ? "\(Int((mbps / 1000).rounded())) gigabit" : "\(Int(mbps.rounded())) megabit") + " per second fabric")
        case .free(let bytes):
            ReadingLine.text(unbroken(DeckFormat.bytes(bytes)) + " free", .footnote)
        case .nothing:
            EmptyView()
        }
    }

    private var awayNote: (text: String, warning: Bool)? {
        guard let power = machine.power else {
            return ("\(Brand.name) cannot reach \(machine.label). Check that it is awake and on the network.", true)
        }
        if power.isAsleep { return ("\(machine.label) is asleep. Wake it to use its models.", false) }
        if power.isWaking { return ("Waking \(machine.label). It answers within about a minute.", false) }
        if power.isSleeping { return nil }
        return ("\(Brand.name) cannot reach \(machine.label). Check that it is awake and on the network.", true)
    }
}

/// A PC's other memory readings as fact rows under its instrument: its system memory
/// and the whole it admits models against.
private struct MachineFacts: View {
    let machine: FleetMachine

    var body: some View {
        let facts = self.facts
        if !facts.isEmpty {
            DeckRule()
            ForEach(Array(facts.enumerated()), id: \.offset) { index, fact in
                DeckFactRow(fact.title, value: fact.value, divider: index < facts.count - 1)
            }
        }
    }

    private var facts: [(title: String, value: String)] {
        guard machine.online, let telemetry = machine.telemetry else { return [] }
        var rows: [(title: String, value: String)] = []
        if let total = telemetry.systemMemoryTotalGiB {
            rows.append(("System memory", MemoryGrille.reading(used: telemetry.systemMemoryAvailableGiB.map { total - $0 }, total: total)))
        }
        if machine.gpuMemoryLeads {
            rows.append(("All memory", MemoryGrille.reading(used: telemetry.memoryTotalGiB.flatMap { total in
                telemetry.memoryAvailableGiB.map { total - $0 }
            }, total: telemetry.memoryTotalGiB)))
        }
        return rows
    }
}

/// Put to sleep and Wake up for a machine whose registry entry declares power
/// control, through the store's one path. Whether the change happened is read from
/// the guard's next state, never assumed; a refusal comes back as the store's error.
private struct PowerControl: View {
    @Environment(DeckStore.self) private var store
    let machine: FleetMachine
    let power: MachinePower

    var body: some View {
        Group {
            if power.isChanging {
                // Once the PC is away, the note beside says it is waking.
                if machine.online || power.isSleeping {
                    Text(power.isSleeping ? "Going to sleep." : "Waking up.")
                        .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                        .fixedSize(horizontal: false, vertical: true)
                }
            } else if let action = machine.powerAction {
                MachinePowerButton(machine: machine, action: action, identifier: "machine-\(action.rawValue)-\(machine.id)")
            }
        }
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("machine-power-\(machine.id)")
    }
}

/// Wake up, or Put to sleep, which asks first when the machine holds loaded
/// models or requests, and waits while a load or control operation holds it.
struct MachinePowerButton: View {
    @Environment(DeckStore.self) private var store
    let machine: FleetMachine
    let action: PowerAction
    let identifier: String
    @State private var warning: String?

    var body: some View {
        Button(action == .sleep ? "Put to sleep" : "Wake up") {
            if action == .sleep, let state = store.state, let text = Self.sleepWarning(machine, state: state, fleet: store.fleet) {
                warning = text
                return
            }
            Task { await change() }
        }
        .buttonStyle(.deckPill(action == .sleep ? .quiet : .primary))
        .disabled(!store.isReachable || store.powerRequests.contains(machine.id)
                  || (action == .sleep && store.state?.laneHeld([machine.id]) == true))
        .accessibilityIdentifier(identifier)
        .alert("Put \(machine.label) to sleep?", isPresented: Binding(get: { warning != nil }, set: { if !$0 { warning = nil } })) {
            Button("Put to sleep", role: .destructive) { Task { await change() } }
            Button("Keep it awake", role: .cancel) {}
        } message: {
            Text(warning ?? "")
        }
    }

    private func change() async {
        switch action {
        case .wake: await store.wake(machine: machine.id)
        case .sleep: await store.sleep(machine: machine.id)
        }
    }

    /// Mirrors the web's sleepWarning: what sleep would unload and cut off, or nil
    /// when the machine holds neither loaded models nor requests.
    static func sleepWarning(_ machine: FleetMachine, state: DeckState, fleet: Fleet) -> String? {
        let models = state.models.filter { model in
            (state.running.contains(model.id) || state.loading?.model == model.id) && fleet.modelMachineIDs(model).contains(machine.id)
        }.map(fleet.modelTitle)
        let lane = state.lane(for: [machine.id])
        let requests = (lane?.activeRequests ?? 0) + (lane?.queuedRequests ?? 0)
        guard !models.isEmpty || requests > 0 else { return nil }
        let loaded = models.isEmpty ? "" : "\(listed(models)) \(models.count == 1 ? "is" : "are") loaded on \(machine.label)"
        let flight = requests > 0 ? "\(DeckFormat.count(requests, "request is", "requests are")) in flight" : ""
        let effects = [models.isEmpty ? "" : models.count == 1 ? "unloads the model" : "unloads the models",
                       requests == 0 ? "" : requests == 1 ? "cuts off the request" : "cuts off the requests"]
            .filter { !$0.isEmpty }.joined(separator: " and ")
        let facts = !loaded.isEmpty && !flight.isEmpty ? "\(loaded), and \(flight)" : loaded.isEmpty ? "\(flight) on \(machine.label)" : loaded
        return "\(facts). Putting it to sleep \(effects)."
    }

    private static func listed(_ names: [String]) -> String {
        names.count > 1 ? names.dropLast().joined(separator: ", ") + " and " + names[names.count - 1] : names.joined()
    }
}

/// One model answering here, at the foot of the card: where it is loaded, its name
/// behind a signal mark, and the way into Chat.
private struct LoadedRow: View {
    @Environment(DeckStore.self) private var store
    @Environment(\.dynamicTypeSize) private var typeSize
    let place: String
    let model: DeckModel
    let state: DeckState
    let fleet: Fleet

    var body: some View {
        let title = fleet.modelTitle(model)
        let loading = state.loading?.model == model.id
        let chat = Button("Chat") { store.newConversation(modelID: model.id) }
            .buttonStyle(.deckPill)
            .accessibilityLabel("Open chat with \(title)")
            .accessibilityIdentifier("machine-chat-\(model.id)")
            .disabled(!store.isReachable || store.isBusy)
        Group {
            if typeSize.isAccessibilitySize {
                VStack(alignment: .leading, spacing: 6) {
                    placeText(loading: loading, wraps: true)
                    name(title, loading: loading, wraps: true)
                    chat
                }
            } else {
                ViewThatFits(in: .horizontal) {
                    HStack(alignment: .firstTextBaseline, spacing: 12) {
                        placeText(loading: loading, wraps: false)
                        Spacer(minLength: 0)
                        name(title, loading: loading, wraps: false)
                        chat
                    }
                    HStack(alignment: .firstTextBaseline, spacing: 12) {
                        VStack(alignment: .leading, spacing: 3) {
                            placeText(loading: loading, wraps: true)
                            name(title, loading: loading, wraps: true)
                        }
                        .frame(maxWidth: .infinity, alignment: .leading)
                        chat
                    }
                }
            }
        }
        .padding(.horizontal, 16).padding(.vertical, 6)
    }

    private func placeText(loading: Bool, wraps: Bool) -> some View {
        Text(loading ? "Loading" : place).font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
            .fixedSize(horizontal: !wraps, vertical: true)
    }

    private func name(_ title: String, loading: Bool, wraps: Bool) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 6) {
            if loading {
                StateMark(.changing).centredOnCapitals(of: .footnote)
            } else {
                Circle().fill(DeckTheme.accent).frame(width: 6, height: 6)
                    .centredOnCapitals(of: .footnote)
                    .accessibilityHidden(true)
            }
            Text(title).font(.deck(.footnote)).foregroundStyle(DeckTheme.text)
                .fixedSize(horizontal: !wraps, vertical: true)
        }
    }
}

/// The transfers under way, kept after the machines themselves so a download never
/// cuts the fleet in half at the fold. Only a destination with a transfer appears.
private struct FleetDownloads: View {
    let fleet: Fleet
    let state: DeckState

    private var destinations: [(id: String, title: String, machines: [FleetMachine])] {
        fleet.sections.compactMap { section in
            let destination: (id: String, title: String, machines: [FleetMachine])
            switch section {
            case .group(let group, let members):
                destination = (section.id, "Downloads to the \(group.name)", members)
            case .machine(let machine):
                destination = (section.id, "Downloads to \(machine.label)", [machine])
            }
            return MachineDownloads.transfers(state, to: destination.machines).isEmpty ? nil : destination
        }
    }

    var body: some View {
        ForEach(destinations, id: \.id) { destination in
            MachineDownloads(title: destination.title, machines: destination.machines, state: state)
        }
    }
}

/// The downloads heading to a section's machines: one block per model, and inside it
/// one reading and meter for each machine the files are going to, so a pair reads a
/// transfer once instead of twice.
private struct MachineDownloads: View {
    @Environment(\.dynamicTypeSize) private var typeSize
    let title: String
    let machines: [FleetMachine]
    let state: DeckState

    private func destinations(_ job: DeckDownload) -> [FleetMachine] {
        machines.filter { job.destinations.contains($0.id) || job.targets[$0.id] != nil }
    }

    /// The transfers still under way to any of these machines.
    static func transfers(_ state: DeckState, to machines: [FleetMachine]) -> [DeckDownload] {
        state.downloads.filter { job in
            LiveMetrics.activeStatus(job.status)
                && machines.contains { job.destinations.contains($0.id) || job.targets[$0.id] != nil }
        }
    }

    private var transfers: [DeckDownload] { Self.transfers(state, to: machines) }

    /// What these machines' disks hold for transfers still under way.
    private var reserved: Int {
        machines.compactMap { $0.disk?.reserved }.reduce(0, +)
    }

    var body: some View {
        let transfers = self.transfers
        if !transfers.isEmpty {
            VStack(alignment: .leading, spacing: 8) {
                ScreenSection(title) {
                    if reserved > 0 {
                        Text("\(DeckFormat.bytes(reserved)) reserved").font(.deck(.footnote))
                            .foregroundStyle(DeckTheme.muted).monospacedDigit()
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
                DeckGroup {
                    ForEach(Array(transfers.enumerated()), id: \.element.id) { index, job in
                        if index > 0 { DeckRule() }
                        transfer(job)
                    }
                }
            }
        }
    }

    private func transfer(_ job: DeckDownload) -> some View {
        let targets = destinations(job)
        let name = Text(job.name).font(.deck(.callout, .semibold)).foregroundStyle(DeckTheme.text)
            .fixedSize(horizontal: false, vertical: true)
        let badge = StatusBadge(DeckFormat.status(job.status), mark: mark(job.status),
                                color: job.status == "failed" ? DeckTheme.error : DeckTheme.muted)
        return VStack(alignment: .leading, spacing: 8) {
            if typeSize.isAccessibilitySize {
                VStack(alignment: .leading, spacing: 4) {
                    name
                    badge
                }
            } else {
                HStack(alignment: .firstTextBaseline, spacing: 12) {
                    name.frame(maxWidth: .infinity, alignment: .leading)
                    badge
                }
            }
            ForEach(targets) { machine in
                target(job, to: machine, named: targets.count > 1)
            }
        }
        .padding(.horizontal, 16).padding(.vertical, 12)
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    /// One destination's share of a transfer: how far it has come, then its meter. A
    /// machine whose own state differs from the transfer's says so before its figures.
    private func target(_ job: DeckDownload, to machine: FleetMachine, named: Bool) -> some View {
        let progress = job.targets[machine.id]
            ?? (job.destinations.count == 1
                ? DownloadTarget(bytes: job.bytes, status: job.status, total: job.total)
                : DownloadTarget(bytes: 0, status: "queued", total: job.total))
        let speed = job.currentTarget == machine.id || (job.currentTarget == nil && job.destinations.count == 1) ? job.speed : 0
        let figures = (progress.status == job.status ? "" : DeckFormat.status(progress.status) + ", ")
            + "\(DeckFormat.bytes(progress.bytes)) of \(DeckFormat.bytes(progress.total))"
            + (speed > 0 ? " at \(DeckFormat.bytes(Int(min(speed, 9_000_000_000_000_000))))/s" : "")
        let reading = Text(figures).font(.deckMono(.caption)).foregroundStyle(DeckTheme.muted)
            .fixedSize(horizontal: false, vertical: true)
        return VStack(alignment: .leading, spacing: 6) {
            if named {
                ViewThatFits(in: .horizontal) {
                    HStack(alignment: .firstTextBaseline, spacing: 12) {
                        Text(machine.label).font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                        Spacer(minLength: 0)
                        reading.multilineTextAlignment(.trailing)
                    }
                    VStack(alignment: .leading, spacing: 2) {
                        Text(machine.label).font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                        reading
                    }
                }
                .accessibilityElement(children: .combine)
            } else {
                reading
            }
            DeckMeter(fraction: progress.total > 0 ? Double(progress.bytes) / Double(progress.total) : 0,
                      live: progress.status == "downloading")
                .accessibilityLabel("\(job.name) download progress on \(machine.label)")
                .accessibilityValue(progress.total > 0 ? "\(Int(Double(progress.bytes) / Double(progress.total) * 100)) percent" : "No reading")
        }
    }

    private func mark(_ status: String) -> StateMark.Form {
        switch status {
        case "failed": return .unavailable
        case "queued", "paused": return .idle
        default: return .changing
        }
    }
}

private struct AddMachineSection: View {
    let fleet: Fleet
    @State private var name = ""
    @State private var label = ""
    @State private var ssh = ""
    @State private var swapURL = ""
    @State private var python = ""
    @State private var kind = MachineRegistryDraft.Kind.macStudio
    @State private var home = ""
    @State private var models = ""
    @State private var mac = ""
    @State private var broadcast = ""
    @State private var visited: Set<String> = []
    @State private var copied = false
    @FocusState private var focused: String?

    private var draft: MachineRegistryDraft {
        MachineRegistryDraft(name: name, label: label, ssh: ssh, swapURL: swapURL, python: python,
                             kind: kind, home: home, models: models, mac: mac, broadcast: broadcast)
    }
    private var errors: [String: String] { draft.errors(fleet: fleet) }
    private var entry: String { draft.entry }
    private var complete: Bool { errors.values.allSatisfy(\.isEmpty) }

    var body: some View {
        let head = fleet.label("head")
        let user = ssh.trimmingCharacters(in: .whitespaces).split(separator: "@").first.map(String.init) ?? ""
        let windows = kind == .windowsPC
        let machineID = MachineRegistryDraft.machineID(label)
        VStack(alignment: .leading, spacing: 12) {
            ScreenSection("Add a machine") { EmptyView() }
            VStack(alignment: .leading, spacing: 12) {
                Text("Machines are added on \(head), not from the phone. The server reads its machine list from a file on \(head), so no phone or browser session can grant a machine access to your rack.")
                    .font(.deck(.subheadline)).foregroundStyle(DeckTheme.muted).fixedSize(horizontal: false, vertical: true)
                VStack(alignment: .leading, spacing: 8) {
                    if windows {
                        step(1, "Install a CUDA build of llama.cpp, llama-swap and Python on the PC, copy deck_pc.py and deck_transfer.py into its model-deck folder, and let llama-swap through Windows Firewall for this network.")
                        step(2, "Authorize \(head)’s SSH key\(user.isEmpty ? "" : " for \(user)") on the PC, in administrators_authorized_keys for an administrator account.")
                        step(3, "Turn on Wake on Magic Packet for its network adapter, so \(head) can wake it from sleep.")
                    } else {
                        step(1, "Set up llama-swap and the MLX environment on the Mac the same way as the \(fleet.label("m3-ultra")).")
                        step(2, "Authorize \(head)’s SSH key\(user.isEmpty ? "" : " for \(user)") on the Mac.")
                    }
                    step(windows ? 4 : 3, "Add the entry to machines in ~/.config/model-deck/config.json on \(head).")
                    step(windows ? 5 : 4, "Restart the Model Deck server when no request is running. Loaded models stay loaded across the restart; requests in flight are cut.")
                }
            }
            .padding(.horizontal, 4)
            DeckGroup {
                VStack(alignment: .leading, spacing: 8) {
                    Text("Machine kind").font(.deck(.footnote, .medium)).foregroundStyle(DeckTheme.muted).accessibilityHidden(true)
                    Picker("Machine kind", selection: $kind) {
                        Text(MachineKind.macStudio.label).tag(MachineRegistryDraft.Kind.macStudio)
                        Text(MachineKind.windowsPC.label).tag(MachineRegistryDraft.Kind.windowsPC)
                    }
                    .pickerStyle(.segmented)
                    .frame(minHeight: 44)
                    .accessibilityIdentifier("add-machine-kind")
                }
                .padding(.horizontal, 16).padding(.top, 12).padding(.bottom, 8)
                DeckRule()
                field("name", "Machine name", placeholder: windows ? "" : "Mac Studio M3 Ultra", text: $name)
                field("label", "Short label", placeholder: windows ? "" : "M3 Ultra", text: $label, divider: false)
                Text("Machine id: \(Text(machineID.isEmpty ? "—" : machineID).font(.deckMono(.footnote)))")
                    .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                    .fixedSize(horizontal: false, vertical: true)
                    .padding(.horizontal, 16).padding(.bottom, 12)
                DeckRule()
                field("ssh", "SSH address", placeholder: "user@host", text: $ssh)
                field("swapUrl", "llama-swap URL", placeholder: "http://host:9293", text: $swapURL)
                if windows {
                    field("python", "Python on the PC", placeholder: MachineRegistryDraft.pythonExample, text: $python)
                    field("home", "Home folder", placeholder: "C:/Users/name", text: $home)
                    field("models", "Model storage folder", placeholder: "D:/model-deck/models", text: $models)
                    field("mac", "Wake-on-LAN MAC address", placeholder: "00:00:5e:00:53:01", text: $mac)
                    field("broadcast", "Network broadcast address", placeholder: "192.168.1.255", text: $broadcast, divider: false)
                } else {
                    field("python", "Python for MLX", placeholder: "/Users/user/mlx/.venv/bin/python", text: $python, divider: false)
                }
            }
            .accessibilityElement(children: .contain)
            .accessibilityLabel(windows ? "Registry entry for a Windows PC" : "Registry entry for a Mac")
            if complete {
                DeckGroup {
                    Text(entry).font(.deckMono(.footnote)).foregroundStyle(DeckTheme.text).textSelection(.enabled)
                        .fixedSize(horizontal: false, vertical: true).frame(maxWidth: .infinity, alignment: .leading)
                        .padding(16)
                        .accessibilityIdentifier("registry-entry")
                }
                Button {
                    UIPasteboard.general.setItems([[UIPasteboard.typeAutomatic: entry]],
                                                  options: [.localOnly: true, .expirationDate: Date().addingTimeInterval(120)])
                    copied = true
                } label: {
                    Label(copied ? "Registry entry copied" : "Copy registry entry", systemImage: copied ? "checkmark" : "doc.on.doc")
                        .frame(maxWidth: .infinity, minHeight: 44)
                }
                .buttonStyle(.deckProminent).accessibilityIdentifier("copy-registry-entry")
            } else {
                Text("Fill in every field to produce the entry for config.json.")
                    .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                    .fixedSize(horizontal: false, vertical: true)
                    .padding(.horizontal, 4)
            }
        }
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("add-machine")
        .onChange(of: focused) { previous, _ in if let previous { visited.insert(previous) } }
        .onChange(of: entry) { _, _ in copied = false }
    }

    private func step(_ number: Int, _ text: String) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Text("\(number).").font(.deck(.subheadline)).monospacedDigit().foregroundStyle(DeckTheme.faint)
            Text(text).font(.deck(.subheadline)).foregroundStyle(DeckTheme.text2).fixedSize(horizontal: false, vertical: true)
        }
    }

    private func field(_ key: String, _ title: String, placeholder: String, text: Binding<String>, divider: Bool = true) -> some View {
        VStack(alignment: .leading, spacing: 0) {
            VStack(alignment: .leading, spacing: 0) {
                Text(title).font(.deck(.footnote, .medium)).foregroundStyle(DeckTheme.muted)
                    .fixedSize(horizontal: false, vertical: true)
                TextField(title, text: text, prompt: Text(placeholder).foregroundStyle(DeckTheme.muted))
                    .font(.deck(.body)).foregroundStyle(DeckTheme.text).tint(DeckTheme.accent)
                    .textInputAutocapitalization(.never).autocorrectionDisabled()
                    .keyboardType(key == "swapUrl" ? .URL : key == "broadcast" ? .numbersAndPunctuation : .default)
                    .focused($focused, equals: key)
                    .frame(minHeight: 44)
                    .accessibilityIdentifier("add-machine-\(key)")
                if visited.contains(key), let error = errors[key], !error.isEmpty {
                    Text(error).font(.deck(.footnote)).foregroundStyle(DeckTheme.error).fixedSize(horizontal: false, vertical: true)
                        .padding(.bottom, 10)
                        .accessibilityIdentifier("add-machine-\(key)-error")
                }
            }
            .padding(.horizontal, 16).padding(.top, 10)
            if divider { DeckRule() }
        }
    }
}

/// The checks the web client runs on a registry entry, so the guard never sees
/// an entry it would refuse.
struct MachineRegistryDraft {
    var name: String
    var label: String
    var ssh: String
    var swapURL: String
    var python: String
    var kind: Kind = .macStudio
    var home = ""
    var models = ""
    var mac = ""
    var broadcast = ""

    enum Kind: String {
        case macStudio = "mac-studio", windowsPC = "windows-pc"
    }

    static let pythonExample = "C:/Users/name/AppData/Local/Programs/Python/Python312/python.exe"
    private static let registryID = #"^[a-z0-9][a-z0-9-]{1,31}$"#
    private static let sshAddress = #"^[A-Za-z0-9_][A-Za-z0-9._-]*@[A-Za-z0-9][A-Za-z0-9.-]*$"#
    private static let remotePath = #"^/[A-Za-z0-9._/+-]*$"#
    private static let windowsPath = #"^[A-Za-z]:(/[A-Za-z0-9._+-]+)+$"#
    private static let macAddress = #"^([0-9a-f]{2}[:-]){5}[0-9a-f]{2}$"#
    private static let ipv4 = #"^(25[0-5]|2[0-4][0-9]|1[0-9][0-9]|[1-9]?[0-9])(\.(25[0-5]|2[0-4][0-9]|1[0-9][0-9]|[1-9]?[0-9])){3}$"#

    static func machineID(_ label: String) -> String {
        let lowered = label.lowercased()
        var id = ""
        var pendingDash = false
        for scalar in lowered.unicodeScalars {
            if ("a"..."z").contains(scalar) || ("0"..."9").contains(scalar) {
                if pendingDash, !id.isEmpty { id.append("-") }
                pendingDash = false
                id.unicodeScalars.append(scalar)
            } else {
                pendingDash = true
            }
        }
        return id
    }

    var entry: String {
        let user = ssh.trimmingCharacters(in: .whitespaces).split(separator: "@").first.map(String.init) ?? ""
        var fields: [String: JSONValue] = [
            "id": .string(Self.machineID(label.trimmingCharacters(in: .whitespaces))),
            "name": .string(name.trimmingCharacters(in: .whitespaces)),
            "label": .string(label.trimmingCharacters(in: .whitespaces)),
            "kind": .string(kind.rawValue),
            "role": .string("standalone"),
            "ssh": .string(ssh.trimmingCharacters(in: .whitespaces)),
            "swapUrl": .string(swapURL.trimmingCharacters(in: .whitespaces)),
            "python": .string(python.trimmingCharacters(in: .whitespaces))
        ]
        switch kind {
        case .macStudio:
            fields["home"] = .string("/Users/" + user)
        case .windowsPC:
            fields["home"] = .string(home.trimmingCharacters(in: .whitespaces))
            fields["models"] = .string(models.trimmingCharacters(in: .whitespaces))
            fields["power"] = .object([
                "mac": .string(mac.trimmingCharacters(in: .whitespaces).lowercased().replacingOccurrences(of: "-", with: ":")),
                "broadcast": .string(broadcast.trimmingCharacters(in: .whitespaces))
            ])
        }
        let value: JSONValue = .object(fields)
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys, .withoutEscapingSlashes]
        guard let data = try? encoder.encode(value) else { return "{}" }
        return String(decoding: data, as: UTF8.self)
    }

    func errors(fleet: Fleet) -> [String: String] {
        let name = name.trimmingCharacters(in: .whitespaces)
        let label = label.trimmingCharacters(in: .whitespaces)
        let id = Self.machineID(label)
        let ssh = ssh.trimmingCharacters(in: .whitespaces)
        let python = python.trimmingCharacters(in: .whitespaces)
        let sameLabel = fleet.machines.first { $0.label.lowercased() == label.lowercased() }
        let sameID = fleet.machines.first { $0.id == id }
        var errors: [String: String] = [:]
        errors["name"] = name.isEmpty ? "Enter the name the sidebar shows, such as Mac Studio M3 Ultra."
            : name.count > 100 ? "Shorten the machine name to 100 characters. It has \(name.count)." : ""
        errors["label"] = label.isEmpty ? "Enter a short label, such as M3 Ultra."
            : label.count > 40 ? "Shorten the short label to 40 characters. It has \(label.count)."
            : id.range(of: Self.registryID, options: .regularExpression) == nil
                ? (id.count < 2 ? "Use at least 2 letters or digits in the short label. They form the machine id."
                   : "The machine id \(id) has \(id.count) characters and the server allows 32. Shorten the short label.")
            : sameLabel.map { "\($0.name) already uses this label." }
            ?? sameID.map { "\($0.name) already uses the id \(id). Choose another short label." }
            ?? (id == "both" || fleet.groups.contains { $0.id == id } ? "The id \(id) is reserved for a machine group. Choose another short label." : "")
        errors["ssh"] = ssh.isEmpty ? "Enter the SSH address as user@host."
            : ssh.range(of: Self.sshAddress, options: .regularExpression) != nil ? ""
            : "Enter the SSH address as user@host. The user uses letters, digits, _ . and - and cannot start with . or -; the host uses letters, digits, . and - and starts with a letter or digit."
        errors["swapUrl"] = Self.swapURLError(swapURL.trimmingCharacters(in: .whitespaces))
        let windows = kind == .windowsPC
        if windows {
            errors["python"] = Self.windowsPathError(python, "the path of the Python that runs the helper on the PC", Self.pythonExample)
        } else {
            errors["python"] = !python.hasPrefix("/") ? "Enter the absolute path of the Python that runs MLX on the Mac."
                : python.range(of: Self.remotePath, options: .regularExpression) == nil
                    ? "Use only letters, digits and . _ + - / in the Python path. The server passes it to a shell over SSH, so spaces and other symbols are refused."
                : python.split(separator: "/").contains("..") ? "Remove the .. segments and enter the direct path to the Python that runs MLX." : ""
        }
        errors["home"] = windows ? Self.windowsPathError(home.trimmingCharacters(in: .whitespaces), "the PC user’s home folder", "C:/Users/name") : ""
        errors["models"] = windows
            ? Self.windowsPathError(models.trimmingCharacters(in: .whitespaces), "the folder that holds downloaded models", "D:/model-deck/models") : ""
        errors["mac"] = windows && mac.trimmingCharacters(in: .whitespaces).range(of: Self.macAddress, options: [.regularExpression, .caseInsensitive]) == nil
            ? "Enter the network adapter’s MAC address as six hex pairs, such as 00:00:5e:00:53:01." : ""
        errors["broadcast"] = windows && broadcast.trimmingCharacters(in: .whitespaces).range(of: Self.ipv4, options: .regularExpression) == nil
            ? "Enter the LAN’s broadcast address, such as 192.168.1.255." : ""
        return errors
    }

    private static func windowsPathError(_ value: String, _ what: String, _ example: String) -> String {
        if value.isEmpty { return "Enter \(what), such as \(example)." }
        if value.range(of: windowsPath, options: .regularExpression) == nil {
            return "Write \(what) as an absolute Windows path with forward slashes and no spaces, such as \(example)."
        }
        return value.split(separator: "/").contains("..") ? "Remove the .. segments and enter the direct path of \(what)." : ""
    }

    /// fleet.py reads swapUrl with Python's urlsplit, which keeps what a URL parser
    /// would normalize away, such as http:host:9293 or a /. path.
    static func swapURLError(_ swap: String) -> String {
        guard let scheme = swap.range(of: #"^https?://"#, options: [.regularExpression, .caseInsensitive]) else {
            return "Start the llama-swap URL with http:// or https://, such as http://host:9293."
        }
        let remainder = swap[scheme.upperBound...]
        let netlocEnd = remainder.firstIndex { "/?#".contains($0) } ?? remainder.endIndex
        let netloc = String(remainder[..<netlocEnd])
        let rest = String(remainder[netlocEnd...])
        let at = netloc.lastIndex(of: "@")
        let hostinfo = at.map { String(netloc[netloc.index(after: $0)...]) } ?? netloc
        let credentials = at.map { String(netloc[..<$0]) } ?? ""
        if !credentials.replacingOccurrences(of: ":", with: "").isEmpty {
            return "Remove the user name and password from the llama-swap URL. The server refuses credentials in it."
        }
        var host = ""
        var port = ""
        if hostinfo.hasPrefix("[") {
            if let close = hostinfo.firstIndex(of: "]") {
                host = String(hostinfo[hostinfo.index(after: hostinfo.startIndex)..<close])
                let after = hostinfo[hostinfo.index(after: close)...]
                port = after.hasPrefix(":") ? String(after.dropFirst()) : String(after)
            }
        } else if let colon = hostinfo.firstIndex(of: ":") {
            host = String(hostinfo[..<colon])
            port = String(hostinfo[hostinfo.index(after: colon)...])
        } else {
            host = hostinfo
        }
        let bracketed = hostinfo.hasPrefix("[")
        let stripped = netloc.replacingOccurrences(of: "[@:#?]", with: "", options: .regularExpression)
            .precomposedStringWithCompatibilityMapping
        if host.isEmpty || (bracketed ? !bracketedHost(host) : hostinfo.contains(where: { "[]".contains($0) }))
            || stripped.contains(where: { "/?#@:".contains($0) }) {
            return "Enter the machine’s host name or IP address after http://, such as http://host:9293."
        }
        if port.range(of: #"^[0-9]+$"#, options: .regularExpression) == nil || (Int(port) ?? 0) > 65_535 {
            return "Add the port llama-swap listens on after the host, a number up to 65535, such as http://host:9293."
        }
        if rest.range(of: #"^/?\??#?$"#, options: .regularExpression) == nil {
            return "Remove \(rest) after the port. The server needs only the scheme, host and port, such as http://host:9293."
        }
        return ""
    }

    /// Python's urlsplit takes an IPv6 address, with an optional %zone, or an
    /// IPvFuture literal between brackets.
    private static func bracketedHost(_ host: String) -> Bool {
        if host.hasPrefix("v") { return host.range(of: #"^v[a-fA-F0-9]+\..+$"#, options: .regularExpression) != nil }
        let parts = host.split(separator: "%", omittingEmptySubsequences: false)
        guard parts.count <= 2, parts.count == 1 || !parts[1].isEmpty else { return false }
        return URL(string: "http://[\(parts[0])]")?.host != nil
    }
}
