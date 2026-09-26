import Foundation

/// A small, explicit JSON type keeps request payloads typed and avoids Any across tasks.
enum JSONValue: Codable, Equatable, Sendable {
    case object([String: JSONValue])
    case array([JSONValue])
    case string(String)
    case number(Double)
    case bool(Bool)
    case null

    init(from decoder: Decoder) throws {
        let value = try decoder.singleValueContainer()
        if value.decodeNil() { self = .null }
        else if let decoded = try? value.decode(Bool.self) { self = .bool(decoded) }
        else if let decoded = try? value.decode(Double.self) { self = .number(decoded) }
        else if let decoded = try? value.decode(String.self) { self = .string(decoded) }
        else if let decoded = try? value.decode([JSONValue].self) { self = .array(decoded) }
        else { self = .object(try value.decode([String: JSONValue].self)) }
    }

    func encode(to encoder: Encoder) throws {
        var value = encoder.singleValueContainer()
        switch self {
        case .object(let object): try value.encode(object)
        case .array(let array): try value.encode(array)
        case .string(let string): try value.encode(string)
        case .number(let number): try value.encode(number)
        case .bool(let bool): try value.encode(bool)
        case .null: try value.encodeNil()
        }
    }

    var object: [String: JSONValue]? { if case .object(let value) = self { return value }; return nil }
    var array: [JSONValue]? { if case .array(let value) = self { return value }; return nil }
    var string: String? { if case .string(let value) = self { return value }; return nil }
    var number: Double? { if case .number(let value) = self { return value }; return nil }
    var bool: Bool? { if case .bool(let value) = self { return value }; return nil }

    static func encoded<T: Encodable>(_ value: T) throws -> JSONValue {
        try JSONDecoder().decode(JSONValue.self, from: JSONEncoder().encode(value))
    }
}

extension JSONValue: ExpressibleByDictionaryLiteral {
    init(dictionaryLiteral elements: (String, JSONValue)...) {
        self = .object(Dictionary(elements, uniquingKeysWith: { _, last in last }))
    }
}
extension JSONValue: ExpressibleByArrayLiteral { init(arrayLiteral elements: JSONValue...) { self = .array(elements) } }
extension JSONValue: ExpressibleByStringLiteral { init(stringLiteral value: String) { self = .string(value) } }
extension JSONValue: ExpressibleByIntegerLiteral { init(integerLiteral value: Int) { self = .number(Double(value)) } }
extension JSONValue: ExpressibleByFloatLiteral { init(floatLiteral value: Double) { self = .number(value) } }
extension JSONValue: ExpressibleByBooleanLiteral { init(booleanLiteral value: Bool) { self = .bool(value) } }
extension JSONValue: ExpressibleByNilLiteral { init(nilLiteral: ()) { self = .null } }

struct GenerationSettings: Codable, Equatable, Sendable {
    var temperature: Double?
    var max_tokens: Int?
    var top_p: Double?
    var seed: Int?
    var reasoning_effort: String?
    var thinking: Bool?
    var system: String?
    var web: Bool?
}

struct ModelCapabilities: Codable, Equatable, Sendable {
    var effortLevels: [String] = []
    var thinking: Bool = false
    var contextEditable: Bool = false
    var contextMax: Int = 262_144
    var contextNote: String = ""
    var contextMode: String?
    var reasoningFormat: String?
    var thinkingKey: String?
    var vision: Bool = false
    var tools: Bool = false
    var toolParser: String?
    var parallelEditable: Bool = false
    var parallelMax: Int?
    var speculationModes: [String]?
    var imagesEditable: Bool = false
    var maxImages: Int?
}

extension ModelCapabilities {
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        effortLevels = try c.decodeIfPresent([String].self, forKey: .effortLevels) ?? []
        thinking = try c.decodeIfPresent(Bool.self, forKey: .thinking) ?? false
        contextEditable = try c.decodeIfPresent(Bool.self, forKey: .contextEditable) ?? false
        contextMax = try c.decodeIfPresent(Int.self, forKey: .contextMax) ?? 262_144
        contextNote = try c.decodeIfPresent(String.self, forKey: .contextNote) ?? ""
        contextMode = try c.decodeIfPresent(String.self, forKey: .contextMode)
        reasoningFormat = try c.decodeIfPresent(String.self, forKey: .reasoningFormat)
        thinkingKey = try c.decodeIfPresent(String.self, forKey: .thinkingKey)
        vision = try c.decodeIfPresent(Bool.self, forKey: .vision) ?? false
        tools = try c.decodeIfPresent(Bool.self, forKey: .tools) ?? false
        toolParser = try c.decodeIfPresent(String.self, forKey: .toolParser)
        parallelEditable = try c.decodeIfPresent(Bool.self, forKey: .parallelEditable) ?? false
        parallelMax = try c.decodeIfPresent(Int.self, forKey: .parallelMax)
        speculationModes = try c.decodeIfPresent([String].self, forKey: .speculationModes)
        imagesEditable = try c.decodeIfPresent(Bool.self, forKey: .imagesEditable) ?? false
        maxImages = try c.decodeIfPresent(Int.self, forKey: .maxImages)
    }
}

struct RuntimeSettings: Codable, Equatable, Sendable {
    var cpu: Bool?
    var memoryFraction: Double?
    var eager: Bool?
    var maxImages: Int?
    var loadFormat: String?
    var ninfer: NInferSettings?
}

/// An NInfer profile's launch settings, as the guard validates them in deck_ninfer.py.
struct NInferSettings: Codable, Equatable, Sendable {
    /// Shared KV capacity: sized at load, or a fixed number of tokens.
    enum KVCapacity: Codable, Equatable, Sendable {
        case auto
        case tokens(Int)

        init(from decoder: Decoder) throws {
            let value = try decoder.singleValueContainer()
            if let tokens = try? value.decode(Int.self) {
                self = .tokens(tokens)
            } else if try value.decode(String.self) == "auto" {
                self = .auto
            } else {
                throw DecodingError.dataCorruptedError(in: value, debugDescription: "KV capacity is \"auto\" or a whole number of tokens.")
            }
        }

        func encode(to encoder: Encoder) throws {
            var value = encoder.singleValueContainer()
            switch self {
            case .auto: try value.encode("auto")
            case .tokens(let tokens): try value.encode(tokens)
            }
        }
    }

    var device: Int
    /// none, mtp, dflash or dflash2.
    var speculation: String
    var draftTokens: Int
    /// bf16, int8, fp8, nvfp4 or k8v4.
    var kvDtype: String
    var kvCapacity: KVCapacity
    var prefillChunk: Int
    var hostKvMiB: Int
    var deviceStateSlots: Int
    var hostStateSlots: Int
    var vision: Bool
    var preserveThinking: Bool
    var cudaGraphs: Bool
    var prefixReuse: Bool
    var draftHead: Bool
}

struct DeckModel: Codable, Identifiable, Equatable, Sendable {
    var id: String
    var name: String
    var context: Int
    var nodes: Int
    var machine: String?
    var concurrency: Int
    var format: String
    var ttl: Int
    var memoryGiB: Double
    var diagnostic: Bool?
    var status: String
    var engine: String
    var managed: Bool
    var artifactId: String?
    var defaults: GenerationSettings?
    var capabilities: ModelCapabilities?
    var runtimeSettings: RuntimeSettings?
    var available: Bool?
    var typicalLoadSeconds: Double?
}

struct Disk: Codable, Identifiable, Equatable, Sendable {
    var id: String
    var name: String
    var online: Bool
    var total: Int
    var free: Int
    var reserved: Int
}

/// Wake-on-LAN and sleep state for a machine whose registry entry declares power control.
struct MachinePower: Codable, Equatable, Sendable {
    var control: Bool?
    /// awake, asleep, waking or sleeping; any other value is shown by `online`.
    var state: String?
    var since: Double?
    /// Present when a requested change did not happen.
    var note: String?

    var isAsleep: Bool { state == "asleep" }
    var isWaking: Bool { state == "waking" }
    var isSleeping: Bool { state == "sleeping" }
    var isChanging: Bool { isWaking || isSleeping }
}

/// One NVIDIA card in a PC's reading; the guard sends a reading nvidia-smi lacks as null.
struct MachineGPU: Codable, Identifiable, Equatable, Sendable {
    var index: Int
    var name: String
    var memoryTotalGiB: Double
    var memoryUsedGiB: Double
    var utilization: Double?
    var temperature: Double?
    var powerWatts: Double?
    var id: Int { index }
}

struct Machine: Codable, Identifiable, Equatable, Sendable {
    var id: String
    var name: String
    var role: String
    var online: Bool
    /// Registry fields a guard with a machine registry sends beside its telemetry.
    var label: String?
    var kind: String?
    var group: String?
    var standalone: Bool?
    var engines: [String]?
    var power: MachinePower?
    /// On a Windows PC these are its GPU memory and system RAM together, the figure models are admitted against.
    var memoryTotalGiB: Double?
    var memoryUsedGiB: Double?
    var memoryAvailableGiB: Double?
    var systemMemoryTotalGiB: Double?
    var systemMemoryAvailableGiB: Double?
    var gpuMemoryTotalGiB: Double?
    var gpuMemoryUsedGiB: Double?
    var gpus: [MachineGPU]?
    var gpuUtilization: Double?
    var temperature: Double?
    var powerWatts: Double?
    var fabricMbps: Double?
    /// Plain sentences from Duet Studio for the machines it reports on.
    var activity: [String]? = nil
}

struct MachineGroup: Codable, Identifiable, Equatable, Sendable {
    var id: String
    var name: String
    var label: String
    var members: [String]
}

struct ModelFile: Codable, Identifiable, Equatable, Sendable {
    var name: String
    var size: Int
    var sha256: String?
    var oid: String?
    var id: String { name }
}

struct Artifact: Codable, Identifiable, Equatable, Sendable {
    var id: String
    var repo: String
    var revision: String
    var name: String
    var format: String
    var files: [ModelFile]
    var total: Int
    var destinations: [String]
    var completedAt: Double
}

struct DownloadTarget: Codable, Equatable, Sendable {
    var bytes: Int
    var status: String
    var total: Int
}

struct DeckDownload: Codable, Identifiable, Equatable, Sendable {
    var id: String
    var repo: String
    var revision: String
    var name: String
    var format: String
    var files: [ModelFile]
    var total: Int
    var destinations: [String]
    var completedAt: Double?
    var option: String
    var bytes: Int
    var speed: Double
    var file: String
    var status: String
    var intent: String?
    var error: String?
    var currentTarget: String?
    var createdAt: Double
    var targets: [String: DownloadTarget]
}

struct DeckOperation: Codable, Identifiable, Equatable, Sendable {
    var id: String
    var kind: String
    var model: String
    var status: String
    var startedAt: Double
    var completedAt: Double?
    var error: String?
}

struct LoadProgress: Codable, Equatable, Sendable {
    var model: String
    var fraction: Double
    var elapsedSeconds: Double
    var typicalSeconds: Double
    var source: String
}

/// One runtime's own scheduler counters, polled from its metrics endpoint.
struct RuntimeCounters: Codable, Identifiable, Equatable, Sendable {
    var model: String
    var engine: String
    var at: Double
    var slotsTotal: Int?
    var requestsProcessing: Int
    var requestsDeferred: Int
    // The runtime reports these as gauge averages, so they arrive fractional.
    var busySlots: Double?
    var kvCacheUsage: Double?
    var kvCacheTokens: Double?
    var promptTps: Double?
    var decodeTps: Double?
    var id: String { model }
}

struct DeckEngine: Codable, Identifiable, Equatable, Sendable {
    var id: String
    var available: Bool
    var promptProgress: Bool
}

/// One admission lane: the Spark pair shares one, each standalone machine has its own.
struct Lane: Codable, Identifiable, Equatable, Sendable {
    var id: String
    var machines: [String]
    var activeRequests: Int
    var queuedRequests: Int
    var held: Bool
    var operation: String?
    var model: String?
    /// The studio job holding the lane, present only while Duet Studio holds it.
    var label: String? = nil
    var project: String? = nil
}

extension Lane {
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(String.self, forKey: .id)
        machines = try c.decodeIfPresent([String].self, forKey: .machines) ?? []
        activeRequests = try c.decodeIfPresent(Int.self, forKey: .activeRequests) ?? 0
        queuedRequests = try c.decodeIfPresent(Int.self, forKey: .queuedRequests) ?? 0
        held = try c.decodeIfPresent(Bool.self, forKey: .held) ?? false
        operation = try c.decodeIfPresent(String.self, forKey: .operation)
        model = try c.decodeIfPresent(String.self, forKey: .model)
        label = try c.decodeIfPresent(String.self, forKey: .label)
        project = try c.decodeIfPresent(String.self, forKey: .project)
    }
}

struct DeckState: Codable, Equatable, Sendable {
    var online: Bool
    var serverTime: Double
    var locked: Bool
    var lockReason: String
    var maintenance: Bool
    var machines: [Machine]
    var groups: [MachineGroup]?
    /// Reported once the guard reads its machines from a registry, as "file" or "environment".
    var machineRegistry: String?
    var running: [String]
    var loading: LoadProgress?
    var activeRequests: Int
    var queuedRequests: Int = 0
    var lanes: [Lane]?
    var residentModels: Bool = false
    var runtime: [RuntimeCounters] = []
    var models: [DeckModel]
    var disks: [Disk]
    var downloads: [DeckDownload]
    var artifacts: [Artifact]
    var operations: [DeckOperation]
    var hasHubToken: Bool
    var hasBraveKey: Bool = false
    var apiBase: String
    var engines: [DeckEngine]
    /// Nil when the server has no Duet Studio configured, or predates it.
    var studio: StudioStatus? = nil
}

extension DeckState {
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        online = try c.decode(Bool.self, forKey: .online)
        serverTime = try c.decode(Double.self, forKey: .serverTime)
        locked = try c.decode(Bool.self, forKey: .locked)
        lockReason = try c.decode(String.self, forKey: .lockReason)
        maintenance = try c.decode(Bool.self, forKey: .maintenance)
        machines = try c.decode([Machine].self, forKey: .machines)
        groups = try c.decodeIfPresent([MachineGroup].self, forKey: .groups)
        machineRegistry = try c.decodeIfPresent(String.self, forKey: .machineRegistry)
        running = try c.decode([String].self, forKey: .running)
        loading = try c.decodeIfPresent(LoadProgress.self, forKey: .loading)
        activeRequests = try c.decode(Int.self, forKey: .activeRequests)
        queuedRequests = try c.decodeIfPresent(Int.self, forKey: .queuedRequests) ?? 0
        lanes = try c.decodeIfPresent([Lane].self, forKey: .lanes)
        residentModels = try c.decodeIfPresent(Bool.self, forKey: .residentModels) ?? false
        runtime = try c.decodeIfPresent([RuntimeCounters].self, forKey: .runtime) ?? []
        models = try c.decode([DeckModel].self, forKey: .models)
        disks = try c.decode([Disk].self, forKey: .disks)
        downloads = try c.decode([DeckDownload].self, forKey: .downloads)
        artifacts = try c.decode([Artifact].self, forKey: .artifacts)
        operations = try c.decode([DeckOperation].self, forKey: .operations)
        hasHubToken = try c.decode(Bool.self, forKey: .hasHubToken)
        hasBraveKey = try c.decodeIfPresent(Bool.self, forKey: .hasBraveKey) ?? false
        apiBase = try c.decode(String.self, forKey: .apiBase)
        engines = try c.decode([DeckEngine].self, forKey: .engines)
        studio = try c.decodeIfPresent(StudioStatus.self, forKey: .studio)
    }
}

struct HubModel: Codable, Identifiable, Equatable, Sendable {
    var id: String
    var downloads: Int
    var likes: Int
    var gated: Bool
    var `private`: Bool
    var pipeline: String
    var formats: [String]
    var license: String?
}

struct DownloadOption: Codable, Identifiable, Equatable, Sendable {
    var id: String
    var label: String
    var format: String
    var size: Int
    var fileCount: Int
    var files: [String]
}

struct HubRepository: Codable, Equatable, Sendable {
    var repo: String
    var revision: String
    var summary: HubModel
    var options: [DownloadOption]
    var files: [ModelFile]
}

struct PromptProgress: Codable, Equatable, Sendable {
    var total: Int
    var processed: Int
    var cache: Int
    var time_ms: Double
}

struct RequestTrace: Codable, Identifiable, Equatable, Sendable {
    var id: String
    var model: String
    var source: String
    var status: String
    var startedAt: Double
    var updatedAt: Double
    var completedAt: Double?
    var cold: Bool
    var promptTokens: Int?
    var completionTokens: Int?
    var ttftMs: Double?
    var decodeTps: Double?
    var promptTps: Double?
    var promptProgress: PromptProgress?
    var finishReason: String?
    var error: String?
    var chatId: String?
    var sessionId: String?
    var totalPromptTokens: Int?
    var totalCompletionTokens: Int?
    var promptProgressSource: String?
    var endpoint: String?
    var method: String?
    var api: String?
    var engine: String?
    var stream: Bool?
    var httpStatus: Int?
    var round: Int?
    var phaseStartedAt: Double?
    var processingStartedAt: Double?
    var generatedChunks: Int?
    var responseBytes: Int?
    var detailsAvailable: Bool?
    var queuedAt: Double?
    var admittedAt: Double?
    var queuedMs: Double?
    var contextTotal: Int?
    var contextUsed: Int?
    var cacheTokens: Int?
    var decodeTpsEstimated: Bool?
}

/// One Developer session: durable counts and timings kept on Spark 1.
struct RequestSession: Codable, Identifiable, Equatable, Sendable {
    var id: String
    var name: String
    var startedAt: Double
    var endedAt: Double?
    var requestCount: Int
    var outputTokens: Int
    var inputTokens: Int
    var missingOutputCounts: Int
    var errors: Int
    var activeRequests: Int
    var averageDurationMs: Double?
    var averageTtftMs: Double?
    var averageQueuedMs: Double?
    var averageDecodeTps: Double?
    var averagePromptTps: Double?
}

struct SessionsResponse: Codable, Equatable, Sendable {
    var sessions: [RequestSession]
    var serverTime: Double?
}

struct CreatedSession: Codable, Equatable, Sendable { var id: String }

struct RequestEvent: Codable, Equatable, Sendable {
    var at: Double
    var data: JSONValue?
}

/// One model call inside a request: the body sent, the reply assembled, its events.
struct RequestRound: Codable, Identifiable, Equatable, Sendable {
    var number: Int
    var endpoint: String
    var method: String
    var engine: String
    var stream: Bool
    var httpStatus: Int?
    var startedAt: Double
    var completedAt: Double?
    var request: JSONValue?
    var response: JSONValue?
    var requestTruncated: Bool
    var responseTruncated: Bool
    var eventCount: Int
    var events: [RequestEvent]
    var id: Int { number }
}

struct RequestDetails: Codable, Equatable, Sendable {
    var previewBytes: Int
    var rounds: [RequestRound]
}

struct RequestDetail: Codable, Identifiable, Equatable, Sendable {
    var id: String
    var model: String
    var source: String
    var status: String
    var details: RequestDetails?
}

struct TunedSettings: Codable, Equatable, Sendable {
    var context: Int
    var parallel: Int
    var memoryFraction: Double?
    var maxImages: Int?
    var loadFormat: String?
}

struct TuningFacts: Codable, Equatable, Sendable {
    var weightsGiBPerMachine: Double
    var machineGiB: Double
    var runtimeGiB: Double
    var freeGiBNow: Double?
    var kvBytesPerToken: Double
    var kvCacheGiB: Double
    var contextCeiling: Int
    var machines: Int
    var architecture: String
    var quantization: String?
    var attentionLayers: Int
    var kvHeads: Int
    var headDim: Int
}

struct Tuning: Codable, Equatable, Sendable {
    var engine: String
    var machines: Int
    var facts: TuningFacts
    var limits: [String: [Double]]
    var computed: TunedSettings
    var settings: TunedSettings
    var reviewed: Bool
    var reviewing: Bool
    var note: String?
}

struct ChatSummary: Codable, Identifiable, Equatable, Sendable {
    var id: String
    var title: String
    var model: String
    var createdAt: Double
    var updatedAt: Double
    var activeRequest: String?
}

struct ChatMessage: Codable, Identifiable, Equatable, Sendable {
    var id: String
    var role: String
    var content: String
    var reasoning: String?
    var status: String?
    var error: String?
    var createdAt: Double
    var requestId: String?
    var model: String?
    var images: [JSONValue]?
    var toolEvents: [JSONValue]?
}

struct DeckChat: Codable, Identifiable, Equatable, Sendable {
    var id: String
    var title: String
    var model: String
    var createdAt: Double
    var updatedAt: Double
    var activeRequest: String?
    var messages: [ChatMessage]
    var parameters: GenerationSettings

    var summary: ChatSummary {
        ChatSummary(id: id, title: title, model: model, createdAt: createdAt, updatedAt: updatedAt, activeRequest: activeRequest)
    }
}

extension DeckChat {
    /// The web's Copy conversation text: each message with content under "You" or
    /// the model's name, separated by a blank line.
    func transcript(modelName: String) -> String {
        messages.filter { !$0.content.isEmpty }
            .map { ($0.role == "user" ? "You" : modelName) + ":\n" + $0.content }
            .joined(separator: "\n\n")
    }
}

extension ChatSummary {
    /// The web's conversation list heading for this conversation's last change.
    func day(now: Date = Date(), calendar: Calendar = .current) -> String {
        let date = Date(timeIntervalSince1970: updatedAt)
        if calendar.isDate(date, inSameDayAs: now) { return "Today" }
        guard let yesterday = calendar.date(byAdding: .day, value: -1, to: now) else { return "Earlier" }
        return calendar.isDate(date, inSameDayAs: yesterday) ? "Yesterday" : "Earlier"
    }
}

struct ChatsResponse: Codable, Equatable, Sendable { var chats: [ChatSummary] }
struct RequestsResponse: Codable, Equatable, Sendable {
    var requests: [RequestTrace]
    var retentionHours: Int?
    var serverTime: Double?
    var currentSessionId: String?
    var nextBefore: String?
}
struct SearchResponse: Codable, Equatable, Sendable { var models: [HubModel] }

struct StorageItem: Codable, Identifiable, Equatable, Sendable {
    var id: String
    var name: String
    var origin: String
    var destination: String
    var bytes: Int
    var reclaimBytes: Int
    var profiles: [String]
    var `protected`: Bool
    var reason: String
    var artifactId: String?
}

struct StorageResponse: Codable, Equatable, Sendable {
    var items: [StorageItem]
    var disks: [Disk]
}

struct StorageDeletePreview: Codable, Identifiable, Equatable, Sendable {
    var id: String
    var name: String
    var origin: String
    var destination: String
    var bytes: Int
    var reclaimBytes: Int
    var profiles: [String]
    var `protected`: Bool
    var reason: String
    var artifactId: String?
    var token: String
    var expiresAt: Double

    var item: StorageItem {
        StorageItem(id: id, name: name, origin: origin, destination: destination, bytes: bytes,
                    reclaimBytes: reclaimBytes, profiles: profiles, protected: protected, reason: reason, artifactId: artifactId)
    }
}

/// The guard's bounded model-selection response when a load needs memory that
/// resident models hold. Only these fields are forwarded, and only in this shape.
struct MemoryChoice: Codable, Equatable, Sendable {
    struct MachineNeed: Codable, Equatable, Sendable {
        var name: String
        var availableGiB: Double
        var neededGiB: Double
    }
    struct Candidate: Codable, Equatable, Identifiable, Sendable {
        var id: String
        var name: String
        var nodes: Int
        var machine: String?
        var estimatedGiB: Double
    }
    var token: String
    var model: String
    var name: String
    var requiredGiB: Double
    var machines: [MachineNeed]
    var models: [Candidate]

    static func validated(_ value: JSONValue?) -> MemoryChoice? {
        guard let value, let plan = try? JSONDecoder().decode(MemoryChoice.self, from: JSONEncoder().encode(value)) else { return nil }
        func text(_ value: String) -> Bool { value.count <= 500 }
        func number(_ value: Double) -> Bool { value.isFinite && value >= 0 }
        guard plan.token.range(of: "^[a-f0-9]{48}$", options: .regularExpression) != nil,
              text(plan.model), text(plan.name), number(plan.requiredGiB),
              (1...8).contains(plan.machines.count),
              plan.machines.allSatisfy({ text($0.name) && number($0.availableGiB) && number($0.neededGiB) }),
              (1...100).contains(plan.models.count),
              plan.models.allSatisfy({ text($0.id) && text($0.name) && (1...8).contains($0.nodes) && ($0.machine.map(text) ?? true) && number($0.estimatedGiB) })
        else { return nil }
        return plan
    }
}
