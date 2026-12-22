import Foundation

enum MachineKind: String, Equatable, Sendable {
    case dgxSpark = "dgx-spark"
    case macStudio = "mac-studio"
    case windowsPC = "windows-pc"
    case linuxPC = "linux-pc"
    case machine

    /// A PC with NVIDIA cards, whose graphics memory is apart from the system's.
    var isPC: Bool { self == .windowsPC || self == .linuxPC }

    var label: String {
        switch self {
        case .dgxSpark: return "DGX Spark"
        case .macStudio: return "Mac Studio"
        case .windowsPC: return "Windows PC"
        case .linuxPC: return "Linux PC"
        case .machine: return ""
        }
    }
}

struct FleetMachine: Identifiable, Equatable, Sendable {
    var id: String
    var name: String
    var label: String
    var kind: MachineKind
    var group: String?
    var standalone: Bool
    var online: Bool
    var telemetry: Machine?
    var disk: Disk?
}

enum PowerAction: String, Sendable {
    case wake, sleep
}

extension FleetMachine {
    /// Sent only for a machine whose registry entry declares power control.
    var power: MachinePower? { telemetry?.power }
    /// Put to sleep while the machine answers, Wake up while it does not, and
    /// nothing while a change is under way.
    var powerAction: PowerAction? {
        guard let power, !power.isChanging else { return nil }
        return online ? .sleep : .wake
    }

    /// Why a machine is not answering, read from the power state the guard
    /// reports rather than from reachability, so a machine that crashed or fell
    /// off the network is never called asleep. Chat and Machines both read it.
    enum Away: Equatable { case asleep, waking, offline }

    var away: Away? {
        guard !online else { return nil }
        if power?.isWaking == true { return .waking }
        return power?.isAsleep == true ? .asleep : .offline
    }

    /// A PC reports its GPU memory apart from the system's, and the GPUs lead its
    /// reading. While it answers the reading says so; while it sleeps and sends
    /// its identity only, its kind does, so the label does not change with power.
    var gpuMemoryLeads: Bool {
        guard online, let telemetry else { return kind.isPC }
        return telemetry.gpuMemoryTotalGiB != nil
    }
}

struct FleetGroup: Identifiable, Equatable, Sendable {
    var id: String
    var name: String
    var label: String
    var members: [String]
}

/// A group takes the place of its first member in fleet order.
enum FleetSection: Identifiable {
    case group(FleetGroup, members: [FleetMachine])
    case machine(FleetMachine)

    var id: String {
        switch self {
        case .group(let group, _): return "group-" + group.id
        case .machine(let machine): return machine.id
        }
    }
}

struct MemoryReading: Equatable {
    var free: Double
    var total: Double
    /// True when the headline is a PC's GPU memory rather than the whole machine's.
    var gpu = false
    var usedPercent: Double { min(100, max(0, (1 - free / total) * 100)) }
}

/// Mirrors the web client's lib/machines.ts. The guard's telemetry (ids such as
/// spark-1 from guards without a machine registry) is joined to the disks,
/// profiles and copies that name machines by role, and registry fields (label,
/// kind, group, power) are taken when the guard sends them, so a machine the guard adds
/// appears without an app change. Change the two files together.
struct Fleet: Equatable, Sendable {
    private(set) var machines: [FleetMachine]
    private(set) var groups: [FleetGroup]

    static let sparkPair = FleetGroup(id: "spark-pair", name: "DGX Spark pair", label: "Spark pair", members: ["head", "worker"])
    /// No state yet: the labels the guard has always used, and the Spark pair.
    static let empty = Fleet(machines: [], groups: [sparkPair])

    private static let known: [String: (label: String, kind: MachineKind)] = [
        "head": ("Spark 1", .dgxSpark), "worker": ("Spark 2", .dgxSpark), "m3-ultra": ("M3 Ultra", .macStudio)
    ]
    private static let telemetryAliases = ["spark-1": "head", "spark-2": "worker"]

    private init(machines: [FleetMachine], groups: [FleetGroup]) {
        self.machines = machines
        self.groups = groups
    }

    init(_ state: DeckState) {
        self.init(machines: state.machines, disks: state.disks, groups: state.groups)
    }

    init(machines readings: [Machine], disks: [Disk], groups registry: [MachineGroup]?) {
        var ordered: [FleetMachine] = []
        func entry(_ id: String, _ name: String, _ source: Machine?) -> Int {
            if let index = ordered.firstIndex(where: { $0.id == id }) { return index }
            let label = source?.label.flatMap { $0.isEmpty ? nil : $0 } ?? Self.known[id]?.label ?? Self.shortName(name)
            let kind = source?.kind.flatMap(MachineKind.init(rawValue:)) ?? Self.kind(of: id, name: name)
            ordered.append(FleetMachine(id: id, name: name, label: label, kind: kind, group: source?.group,
                                        standalone: source?.standalone ?? (id != "worker"), online: false))
            return ordered.count - 1
        }
        for reading in readings {
            let stored = disks.contains { $0.id == reading.id }
            let id = stored ? reading.id
                : Self.telemetryAliases[reading.id] ?? disks.first { $0.name == reading.name }?.id ?? reading.id
            let index = entry(id, reading.name, reading)
            ordered[index].telemetry = reading
            ordered[index].online = reading.online
        }
        for disk in disks {
            let index = entry(disk.id, disk.name, nil)
            ordered[index].disk = disk
            if ordered[index].telemetry == nil { ordered[index].online = disk.online }
        }
        let resolved: [FleetGroup]
        if let registry {
            resolved = registry.map { FleetGroup(id: $0.id, name: $0.name, label: $0.label, members: $0.members) }
        } else if ordered.first(where: { $0.id == "head" })?.kind == .dgxSpark,
                  ordered.first(where: { $0.id == "worker" })?.kind == .dgxSpark {
            resolved = [Self.sparkPair]
        } else {
            resolved = []
        }
        for group in resolved {
            for member in group.members {
                if let index = ordered.firstIndex(where: { $0.id == member }), ordered[index].group == nil {
                    ordered[index].group = group.id
                }
            }
        }
        machines = ordered
        groups = resolved
    }

    private static func shortName(_ name: String) -> String {
        var short = name
        for prefix in ["NVIDIA DGX ", "DGX ", "Mac Studio "] where short.hasPrefix(prefix) {
            short.removeFirst(prefix.count)
        }
        return short
    }

    private static func kind(of id: String, name: String) -> MachineKind {
        if let known = known[id] { return known.kind }
        if name.range(of: #"\bSpark\b"#, options: .regularExpression) != nil { return .dgxSpark }
        if name.range(of: #"^Mac\b"#, options: .regularExpression) != nil { return .macStudio }
        return name.range(of: #"\b(PC|Windows|desktop)\b"#, options: [.regularExpression, .caseInsensitive]) != nil ? .windowsPC : .machine
    }

    func machine(_ id: String) -> FleetMachine? { machines.first { $0.id == id } }

    /// The short machine names used everywhere but the sidebar and the disks.
    func label(_ id: String) -> String {
        machine(id)?.label ?? Self.known[id]?.label ?? id
    }

    func group(of machine: String) -> FleetGroup? {
        groups.first { $0.members.contains(machine) }
    }

    func modelMachineIDs(machine: String?, nodes: Int) -> [String] {
        let machine = machine ?? "head"
        return nodes > 1 ? (group(of: machine)?.members ?? [machine]) : [machine]
    }

    func modelMachineIDs(_ model: DeckModel) -> [String] {
        modelMachineIDs(machine: model.machine, nodes: model.nodes)
    }

    func modelMachine(machine: String?, nodes: Int) -> String {
        let machine = machine ?? "head"
        return nodes > 1 ? (group(of: machine)?.label ?? label(machine)) : label(machine)
    }

    func modelMachine(_ model: DeckModel) -> String {
        modelMachine(machine: model.machine, nodes: model.nodes)
    }

    private static let machineSuffix = try! NSRegularExpression(pattern: #"^(.*\S)\s+\(([^()]+)\)$"#)

    /// Profile names often end with the machine in parentheses. Where the machine
    /// is shown beside the name, that suffix only repeats it.
    func modelTitle(_ model: DeckModel) -> String {
        let name = model.name
        guard let match = Self.machineSuffix.firstMatch(in: name, range: NSRange(name.startIndex..., in: name)),
              let titleRange = Range(match.range(at: 1), in: name),
              let suffixRange = Range(match.range(at: 2), in: name) else { return name }
        let suffix = name[suffixRange].lowercased()
        let machine = model.machine ?? "head"
        let names: [String]
        if model.nodes > 1 {
            guard let group = group(of: machine) else { return name }
            names = [group.label, group.name, "\(group.members.count) Sparks", "Both Sparks", "Dual DGX Spark"]
        } else {
            names = [label(machine), self.machine(machine)?.name ?? ""]
        }
        return names.contains { !$0.isEmpty && $0.lowercased() == suffix } ? String(name[titleRange]) : name
    }

    func destinationLabel(_ destinations: [String]) -> String {
        if let pair = groups.first(where: { $0.members.count == destinations.count && $0.members.allSatisfy(destinations.contains) }) {
            return pair.id == Self.sparkPair.id ? "both Sparks" : pair.label
        }
        let labels = destinations.map(label)
        return labels.isEmpty ? "—" : labels.joined(separator: " and ")
    }

    /// The guard builds an MLX profile on a Mac that holds the copy, an NInfer
    /// profile on a PC that holds it, a GGUF profile on Spark 1 or else on
    /// a Mac or PC that holds it, and every other profile on Spark 1.
    func profileMachine(_ artifact: Artifact) -> String? {
        if artifact.format == "mlx" { return artifact.destinations.first { machine($0)?.kind == .macStudio } }
        if artifact.format == "ninfer" { return artifact.destinations.first { machine($0)?.kind.isPC == true } }
        if artifact.destinations.contains("head") { return "head" }
        return artifact.format == "gguf"
            ? artifact.destinations.first { machine($0).map { $0.kind == .macStudio || $0.kind.isPC } == true } : nil
    }

    var sections: [FleetSection] {
        var sections: [FleetSection] = []
        for machine in machines {
            guard let group = groups.first(where: { $0.id == machine.group }) else {
                sections.append(.machine(machine))
                continue
            }
            if !sections.contains(where: { $0.id == "group-" + group.id }) {
                sections.append(.group(group, members: machines.filter { $0.group == group.id }))
            }
        }
        return sections
    }

    /// A PC's GPUs are what its models fill first, so they lead its reading; the
    /// whole machine, GPUs plus the system RAM llama.cpp maps the rest of a model
    /// from, is one of its rows.
    static func memoryReading(_ machine: FleetMachine) -> MemoryReading? {
        guard machine.online, let reading = machine.telemetry else { return nil }
        let gpu = reading.gpuMemoryTotalGiB
        guard let total = gpu ?? reading.memoryTotalGiB, total > 0 else { return nil }
        // A PC that reports its GPU total without the used figure has no reading:
        // calling its GPUs empty would light a grille as confidently as a measurement.
        let free: Double? = gpu != nil
            ? reading.gpuMemoryUsedGiB.map { total - $0 }
            : reading.memoryAvailableGiB ?? reading.memoryUsedGiB.map { total - $0 }
        return free.map { MemoryReading(free: $0, total: total, gpu: gpu != nil) }
    }

    /// The loaded models that run on exactly these machines: a two-machine model
    /// is listed once, under its group, not under each member.
    func loadedModels(_ state: DeckState, on machines: [String]) -> [DeckModel] {
        state.models.filter { model in
            let ids = modelMachineIDs(model)
            return state.running.contains(model.id) && ids.count == machines.count && machines.allSatisfy(ids.contains)
        }
    }

    enum MemoryFit: Equatable {
        case fits(freeGiB: Double)
        case short(byGiB: Double, machine: String)
    }

    /// Whether a model on disk fits the memory its machines report free now, with
    /// its size split evenly across a group. An estimate from the profile's size, and
    /// nil unless every machine it needs has a reading; the guard decides at load.
    func memoryFit(_ model: DeckModel) -> MemoryFit? {
        let ids = modelMachineIDs(model)
        guard !ids.isEmpty, model.memoryGiB > 0 else { return nil }
        let share = model.memoryGiB / Double(ids.count)
        var readings: [(free: Double, label: String)] = []
        for id in ids {
            guard let machine = machine(id), let reading = Self.memoryReading(machine) else { return nil }
            readings.append((reading.free, machine.label))
        }
        guard let tightest = readings.min(by: { $0.free < $1.free }) else { return nil }
        return tightest.free >= share ? .fits(freeGiB: tightest.free) : .short(byGiB: share - tightest.free, machine: tightest.label)
    }

    /// One line of load for the Developer facts: GPU, temperature and power when
    /// the machine reports them, memory otherwise.
    func machineSummary(_ id: String) -> String {
        guard let machine = machine(id) else { return "—" }
        guard machine.online else {
            return machine.power?.isAsleep == true ? "Asleep" : machine.power?.isWaking == true ? "Waking up" : "Offline"
        }
        let reading = machine.telemetry
        var parts: [String] = []
        if let gpu = reading?.gpuUtilization { parts.append(String(format: "%.0f%% GPU", gpu)) }
        if let temperature = reading?.temperature { parts.append(String(format: "%.0f °C", temperature)) }
        if let watts = reading?.powerWatts { parts.append(String(format: "%.0f W", watts)) }
        if !parts.isEmpty { return parts.joined(separator: ", ") }
        if let total = reading?.memoryTotalGiB,
           let used = reading?.memoryUsedGiB ?? reading?.memoryAvailableGiB.map({ total - $0 }) {
            return String(format: "%.0f of %.0f GiB used", used, total)
        }
        return "Connected"
    }
}

func formatLabel(_ format: String) -> String {
    if format == "ninfer" { return "NInfer" }
    return format == "gguf" ? "GGUF" : format == "mlx" ? "MLX" : "Safetensors"
}

extension DeckState {
    /// The admission lane serving all of these machines, if the guard reports lanes.
    func lane(for machines: [String]) -> Lane? {
        lanes?.first { lane in machines.allSatisfy(lane.machines.contains) }
    }

    /// True while a load or control operation has these machines to itself.
    func laneHeld(_ machines: [String]) -> Bool {
        lane(for: machines)?.held == true
    }
}
