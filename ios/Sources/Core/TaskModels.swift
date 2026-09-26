import Foundation

/// Mirrors the web client's lib/task-types.ts: the projects, tasks and assistant
/// conversations the orchestration service on Spark 1 keeps. Change them together.
struct AssistantComputer: Codable, Equatable, Sendable {
    var machine: String
    var hostname: String
    var user: String
    var platform: String
    var architecture: String
    var home: String
    var workspace: String?
    var access: String
    var enabled: Bool
}

struct TaskProject: Codable, Identifiable, Equatable, Sendable {
    var id: String
    var name: String
    var source: String
    /// ready, importing or failed.
    var status: String
    var error: String?
    var testCommand: String
    /// coding or assistant; older services leave it out for coding.
    var kind: String?
    var computer: AssistantComputer?

    var isAssistant: Bool { kind == "assistant" }
}

struct AgentStep: Codable, Identifiable, Equatable, Sendable {
    var id: String
    var title: String
    var goal: String
    var dependsOn: [String]
    var status: String
    var model: String?
    var summary: String?
    var error: String?
    var startedAt: Double?
    var completedAt: Double?
}

struct TaskMessage: Codable, Identifiable, Equatable, Sendable {
    var id: String
    /// user or assistant.
    var role: String
    var content: String
    var status: String
    var at: Double
}

struct TaskReview: Codable, Equatable, Sendable {
    var approved: Bool
    var summary: String
}

struct TaskTest: Codable, Equatable, Sendable {
    var command: String
    var exitCode: Int
    var output: String
}

struct CodingTask: Codable, Identifiable, Equatable, Sendable {
    var id: String
    var projectId: String
    var title: String
    var prompt: String
    var coordinator: String
    var workers: [String]
    var status: String
    var phase: String
    var preparation: String?
    var wakeSleeping: Bool?
    var createdAt: Double
    var updatedAt: Double
    var steps: [AgentStep]
    var summary: String?
    var error: String?
    var review: TaskReview?
    var test: TaskTest?
    var branch: String?
    var baseCommit: String?
    var resultCommit: String?
    var parentId: String?
    var kind: String?
    var computer: AssistantComputer?
    var historyLimited: Bool?
    var messages: [TaskMessage]?

    var isAssistant: Bool { kind == "assistant" }
}

struct TaskEvent: Codable, Identifiable, Equatable, Sendable {
    var id: Int
    var at: Double
    var kind: String
    var step: String
    var message: String
}

/// One row of the task list: what the index carries for each task.
struct TaskSummary: Codable, Identifiable, Equatable, Sendable {
    var id: String
    var title: String
    var status: String
    var kind: String?

    var isAssistant: Bool { kind == "assistant" }
}

struct TaskDefaults: Codable, Equatable, Sendable {
    var coordinator: String
    var workers: [String]
    var project: String?
}

extension TaskDefaults {
    /// The orchestrator passes its configured defaults through as they are, so a
    /// configuration without a coordinator or workers leaves them out.
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        coordinator = try c.decodeIfPresent(String.self, forKey: .coordinator) ?? ""
        workers = try c.decodeIfPresent([String].self, forKey: .workers) ?? []
        project = try c.decodeIfPresent(String.self, forKey: .project)
    }
}

struct TaskRuntime: Codable, Equatable, Sendable {
    var name: String
    var ready: Bool
    var detail: String
    var computer: AssistantComputer?
}

struct TaskIndex: Codable, Equatable, Sendable {
    var sleepingModels: [DeckModel]?
    var projects: [TaskProject]
    var tasks: [TaskSummary]
    var defaults: TaskDefaults
    var runtime: TaskRuntime
}

struct TaskDetail: Codable, Equatable, Sendable {
    var task: CodingTask
    var events: [TaskEvent]
    var diff: String
}

struct CreatedTask: Codable, Equatable, Sendable { var id: String }

enum TaskWords {
    /// A task or step status in the words the web client prints.
    static func status(_ value: String) -> String {
        [
            "queued": "Queued", "running": "Working", "stopping": "Stopping", "cancelled": "Stopped",
            "interrupted": "Interrupted", "failed": "Failed", "blocked": "Needs attention",
            "completed": "Ready for review", "planning": "Planning", "implementing": "Implementing",
            "testing": "Running tests", "reviewing": "Reviewing changes", "preparing": "Preparing workspace",
            "previewing": "Starting preview", "responding": "Responding", "waking": "Waking machines",
            "loading-model": "Loading model", "pending": "Waiting", "importing": "Connecting", "ready": "Ready to chat"
        ][value] ?? value.capitalized
    }

    static func isActive(_ status: String) -> Bool {
        ["queued", "running", "stopping"].contains(status)
    }

    /// A task waiting on the owner: stopped short of its goal, or a coding task's
    /// changes ready for review. A finished assistant conversation waits on no one.
    static func needsOwner(_ task: TaskSummary) -> Bool {
        ["failed", "blocked", "interrupted"].contains(task.status) || (task.status == "completed" && !task.isAssistant)
    }

    /// The state mark's form for a task status: live while working, changing while
    /// stopping, unavailable when it needs attention, idle otherwise.
    static func mark(_ status: String) -> StateMark.Form {
        switch status {
        case "running": return .answering
        case "stopping", "queued": return .changing
        case "failed", "blocked", "interrupted": return .unavailable
        default: return .idle
        }
    }
}

extension TaskWords {
    /// A step's status: a finished step says Completed, not Ready for review.
    static func stepStatus(_ value: String) -> String {
        value == "completed" ? "Completed" : status(value)
    }

    /// How the task screens name a coordinator or worker: the model over its
    /// machine, or a note when the profile has left the catalog.
    static func modelTitle(_ id: String, models: [DeckModel], fleet: Fleet) -> String {
        guard let model = models.first(where: { $0.id == id }) else { return "Model unavailable" }
        // Two NInfer profiles of one model on the same PC differ only by their card.
        var title = "\(fleet.modelTitle(model)) on \(fleet.modelMachine(model))"
        if let device = model.runtimeSettings?.ninfer?.device, !model.name.contains("GPU \(device)") { title += " GPU \(device)" }
        return title
    }

    /// The models a task may use: tool support and at least 65,536 tokens of context.
    static func qualifies(_ model: DeckModel) -> Bool {
        model.capabilities?.tools == true && model.context >= 65_536
    }
}

/// The web's input limits for tasks (components/tasks.tsx maxLength): past one,
/// the action waits and the form says by how much.
enum TaskLimit {
    static let prompt = 12_000
    static let message = 12_000
    static let guidance = 4_000
    static let projectName = 100
    static let testCommand = 1_000

    /// Nil within the limit; otherwise what to shorten, in characters as typed.
    static func problem(_ text: String, limit: Int) -> String? {
        guard text.count > limit else { return nil }
        return "\(text.count.formatted()) characters. Shorten this to \(limit.formatted()) or fewer to continue."
    }
}

/// The request id the web client sends with a new task or message: a UUID without
/// its dashes, cut to 24 hex characters, made once per draft so a retried send never
/// repeats an accepted message.
enum TaskRequestID {
    static func make() -> String {
        String(UUID().uuidString.lowercased().replacingOccurrences(of: "-", with: "").prefix(24))
    }
}

/// Mirrors the web client's components/task-wake-option.tsx: which computers a
/// task's models would wake, and the sentence that says so.
enum TaskWake {
    /// The machines hosting these models that are asleep or waking, in fleet order.
    static func sleepingMachines(hosting modelIDs: [String], models: [DeckModel], fleet: Fleet) -> [FleetMachine] {
        let hosts = Set(models.filter { modelIDs.contains($0.id) }.flatMap(fleet.modelMachineIDs))
        return fleet.machines.filter { hosts.contains($0.id) && ($0.power?.isAsleep == true || $0.power?.isWaking == true) }
    }

    static func helper(sleeping: [FleetMachine]) -> String {
        var text = ""
        if !sleeping.isEmpty {
            text = sleeping.map(\.label).joined(separator: " and ") + (sleeping.count == 1 ? " is" : " are") + " asleep or waking. "
        }
        return text + "Only computers used by the selected models will wake. \(Brand.name) waits for them and reloads those models if needed. Other loaded models stay in memory."
    }
}
