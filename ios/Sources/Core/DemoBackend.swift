import Foundation
import ImageIO
import UniformTypeIdentifiers

/// In-memory fixtures only. This actor never owns a URLSession, key, file or live model ID.
actor DemoBackend {
    private var deck: DeckState
    private var conversations: [String: DeckChat]
    private var traces: [RequestTrace]
    private var generations: [String: Generation] = [:]
    private var pendingControls: [Control] = []
    private var nextID = 100
    private var lastAdvance = Date().timeIntervalSince1970
    private let scenario: String
    private var removedExistingStorage: Set<String> = []
    private var deletionPreviews: [String: PreviewSnapshot] = [:]
    private var sessions: [DemoSession]
    private var details: [String: RequestDetails] = [:]
    private var lanRequests: [LANRequest] = []
    private var unloadTickets: [String: String] = [:]
    private var tunedArtifacts: Set<String> = []
    private var images = DemoImages()
    private var studio = DemoStudio(now: Date().timeIntervalSince1970)
    /// Clips made once per backend, by the tone they are drawn in.
    private var studioClips: [Int: Data] = [:]

    private struct DemoSession {
        var id: String
        var name: String
        var started: Double
        var ended: Double?
    }
    /// A request arriving over the LAN, so the monitor shows traffic the phone did not start.
    private struct LANRequest {
        var requestID: String
        var model: String
        var began: Double
        var duration: Double
        var promptTokens: Int
        var outputTokens: Int
        var admitted: Double
        /// A runtime that has not yet learned the size of its cache reports no
        /// percentage for the prompt, only elapsed time.
        var measured = true
    }
    private struct Generation {
        var requestID: String
        var began: Double
        var duration: Double
        var answer: String
        var shouldFail: Bool
    }
    private struct Control {
        var operationID: String
        var completes: Double
        var kind: String
        var data: [String: JSONValue]
        /// The lane it needs to itself: its model's machine, "" for the whole fleet, nil when it only touches files.
        var lane: String?
        /// Where a profile created from downloaded files runs.
        var host: String?
    }
    private struct PreviewSnapshot {
        var preview: StorageDeletePreview
        var artifact: Artifact?
    }

    init(scenario: String = "standard") {
        self.scenario = scenario
        // Everything the fixture starts with is built before `self` exists, so the
        // actor's state is never touched from this nonisolated initializer.
        let seed = Self.seed(scenario: scenario)
        deck = seed.deck
        conversations = seed.conversations
        traces = seed.traces
        sessions = seed.sessions
        details = seed.details
        lanRequests = seed.lanRequests
        nextID = seed.nextID
    }

    private struct Seed {
        var deck: DeckState
        var conversations: [String: DeckChat]
        var traces: [RequestTrace]
        var sessions: [DemoSession]
        var details: [String: RequestDetails]
        var lanRequests: [LANRequest]
        var nextID: Int
    }

    private static func seed(scenario: String) -> Seed {
        let fixture = fixtures(scenario: scenario)
        var seed = Seed(deck: fixture.0, conversations: fixture.1, traces: fixture.2, sessions: fixture.3,
                        details: [:], lanRequests: [], nextID: 100)
        let now = Date().timeIntervalSince1970
        seed.details["dddd00000000000000000031"] = seededDetails(
            model: "demo-qwen-32b", engine: "llama.cpp", started: now - 3_600, completed: now - 3_592, round: 1,
            prompt: "How can I use \(Brand.name) from my iPhone?",
            reply: "Your models stay on your own machines. \(Brand.name) gives you a native workspace to chat, explore models and manage downloads from your iPhone.",
            promptTokens: 384, completionTokens: 158)
        seed.details["dddd00000000000000000033"] = seededDetails(
            model: "demo-qwen-32b", engine: "llama.cpp", started: now - 2_400, completed: now - 2_361, round: 2,
            prompt: "Summarise the server’s admission rules for a connected app.",
            reply: "A ready model serves personal requests side by side up to its parallel setting. Requests beyond it wait in a first-come queue, and a load, an unload or a customer lease still needs the machine to itself.",
            promptTokens: 12_480, completionTokens: 1_902)
        guard scenario == "parallel",
              let model = seed.deck.models.first(where: { seed.deck.running.contains($0.id) }),
              let session = seed.sessions.first(where: { $0.ended == nil })?.id else { return seed }
        // Four LAN requests running side by side on one loaded model, each at its own
        // stage, and a fifth waiting for a free sequence.
        let stages: [(offset: Double, duration: Double, prompt: Int, measured: Bool, admitted: Bool)] = [
            (46, 110, 24_000, true, true), (30, 90, 12_800, true, true),
            (17, 70, 6_400, true, true), (6, 120, 48_000, false, true), (2, 80, 3_200, true, false)
        ]
        for stage in stages {
            let id = String(format: "dddd%020x", seed.nextID)
            seed.nextID += 1
            let request = LANRequest(requestID: id, model: model.id, began: now - stage.offset,
                                     duration: stage.duration, promptTokens: stage.prompt, outputTokens: 900,
                                     admitted: now - stage.offset, measured: stage.measured)
            seed.lanRequests.append(request)
            seed.traces.insert(lanTrace(request, model: model, session: session, now: now, admitted: stage.admitted), at: 0)
        }
        return seed
    }

    private var currentSessionID: String { sessions.first(where: { $0.ended == nil })?.id ?? sessions.first?.id ?? "" }

    /// The state a scenario starts from, for tests that need no transport.
    nonisolated func initialState() -> DeckState { Self.fixtures(scenario: scenario).0 }

    func respond(_ path: String, method: String = "GET", body: JSONValue? = nil) throws -> Data {
        let route = try DeckAPI.validatePath(path, method: method)
        let now = Date().timeIntervalSince1970
        advance(now)
        let payload = body?.object ?? [:]
        if body != nil && body?.object == nil { throw conflict("Send a JSON object.") }
        if scenario == "offline", !(method == "GET" && ["state", "chats", "requests"].contains(route.path)) {
            throw DeckAPIError("The demo fleet is offline. Open Connection and restart the standard demo to continue.")
        }
        if route.path == "orchestration" || route.path.hasPrefix("orchestration/") {
            return try respondTasks(method: method, path: route.path, payload: payload, now: now)
        }
        if route.path == "images" || route.path.hasPrefix("images/") {
            return try images.respond(route.path, method: method, payload: payload, locked: deck.locked)
        }
        if route.path.hasPrefix("studio/") {
            return try studio.respond(method: method, route: route, payload: payload, now: now, pcAwake: studioPCAwake)
        }
        switch (method, route.path) {
        case ("GET", "state"): return try encode(visibleState)
        case ("GET", "storage"): return try encode(StorageResponse(items: storageItems(), disks: deck.disks))
        case ("POST", "storage/preview-delete"):
            guard let id = payload["id"]?.string, let row = storageItems().first(where: { $0.id == id }) else {
                throw conflict("This model copy is no longer available. Refresh storage.")
            }
            guard !row.protected else { throw conflict(row.reason) }
            let token = "demo-preview-" + makeID()
            let preview = StorageDeletePreview(id: row.id, name: row.name, origin: row.origin, destination: row.destination,
                bytes: row.bytes, reclaimBytes: row.reclaimBytes, profiles: row.profiles, protected: row.protected,
                reason: row.reason, artifactId: row.artifactId, token: token, expiresAt: now + 300)
            deletionPreviews = deletionPreviews.filter { $0.value.preview.expiresAt > now }
            deletionPreviews[token] = PreviewSnapshot(preview: preview, artifact: deck.artifacts.first(where: { $0.id == row.artifactId }))
            return try encode(preview)
        case ("POST", "storage/delete"):
            return try encode(startControl("delete-storage", payload: payload, now: now))
        case ("GET", "chats"):
            return try encode(ChatsResponse(chats: conversations.values.map(\.summary).sorted { $0.updatedAt > $1.updatedAt }))
        case ("GET", "requests"):
            let query = Dictionary(uniqueKeysWithValues: (route.queryItems ?? []).map { ($0.name, $0.value ?? "") })
            return try encode(requestPage(since: Double(query["since"] ?? "") ?? 0,
                                          session: query["session"], before: query["before"], now: now))
        case ("GET", "sessions"): return try encode(sessionSummaries(now: now))
        case ("POST", "sessions"):
            for index in sessions.indices where sessions[index].ended == nil { sessions[index].ended = now }
            sessions.insert(DemoSession(id: makeID(), name: "Session \(sessions.count + 1)", started: now, ended: nil), at: 0)
            return try encode(CreatedSession(id: currentSessionID))
        case ("DELETE", "requests"), ("DELETE", "sessions"):
            traces = []
            details = [:]
            sessions = [DemoSession(id: makeID(), name: "Session 1", started: now, ended: nil)]
            return try encode(JSONValue(["cleared": true]))
        case ("POST", "models/tune"):
            return try encode(tuning(artifactID: payload["artifactId"]?.string ?? ""))
        case ("GET", "hub/search"):
            let query = route.queryItems?.first(where: { $0.name == "q" })?.value ?? ""
            let format = route.queryItems?.first(where: { $0.name == "format" })?.value ?? "all"
            let matches = Self.repositories.filter {
                (query.isEmpty || $0.repo.localizedCaseInsensitiveContains(query) || query.localizedCaseInsensitiveContains($0.repo)) &&
                (format == "all" || $0.summary.formats.contains(format))
            }
            return try encode(SearchResponse(models: matches.map(\.summary)))
        case ("GET", "hub/repository"):
            let id = route.queryItems?.first(where: { $0.name == "repo" })?.value ?? ""
            guard let repository = Self.repositories.first(where: { $0.repo == id }) else { throw conflict("This repository is not included in the offline demo. Search for Qwen, Llama or MiniMax.") }
            return try encode(repository)
        case ("POST", "chats"):
            let model = try requireModel(payload["model"]?.string).id
            let id = makeID()
            let chat = DeckChat(id: id, title: "New conversation", model: model, createdAt: now, updatedAt: now,
                                messages: [], parameters: defaults(for: model))
            conversations[id] = chat
            return try encode(chat)
        case ("POST", "downloads"): return try encode(startDownload(payload, now: now))
        case ("PUT", "models/settings"):
            try requireOnline()
            let model = try requireModel(payload["model"]?.string)
            try requireLaneFree(modelLane(model))
            let settings = try parameters(payload["parameters"]?.object ?? [:], for: model)
            if let index = deck.models.firstIndex(where: { $0.id == model.id }) { deck.models[index].defaults = settings }
            return try encode(JSONValue(["model": .string(model.id), "parameters": try .encoded(settings)]))
        case ("PUT", "settings/huggingface"):
            let token = payload["token"]?.string ?? ""
            guard token.isEmpty || token.range(of: "^hf_[A-Za-z0-9]{10,250}$", options: .regularExpression) != nil else {
                throw conflict("Enter a valid Hugging Face read token, or leave it empty to remove it.")
            }
            deck.hasHubToken = !token.isEmpty
            return try encode(JSONValue(["hasHubToken": .bool(deck.hasHubToken)]))
        case ("PUT", "settings/brave"):
            deck.hasBraveKey = !(payload["key"]?.string ?? "").isEmpty
            return try encode(JSONValue(["hasBraveKey": .bool(deck.hasBraveKey)]))
        case ("POST", "recovery/resume"):
            // The guard unloads every machine before it reopens admission, and only
            // clears a leftover maintenance flag when nothing is quarantined.
            if deck.locked {
                guard liveRequests.isEmpty, pendingControls.isEmpty else {
                    throw conflict("Recovery waits until running requests and model operations finish.")
                }
                deck.running = []
                deck.locked = false
                deck.lockReason = ""
            }
            deck.maintenance = false
            return try encode(JSONValue(["quarantined": false]))
        case ("POST", "models/load"), ("POST", "models/unload"), ("POST", "models/configure"), ("POST", "models/remove-profile"):
            return try encode(startControl(String(route.path.split(separator: "/").last!), payload: payload, now: now))
        default: break
        }

        let segments = route.path.split(separator: "/").map(String.init)
        if method == "POST", segments.first == "machines", segments.count == 3 {
            return try encode(changePower(segments[1], action: segments[2], now: now))
        }
        if segments.first == "chats", segments.count >= 2 {
            let id = segments[1]
            guard var chat = conversations[id] else { throw conflict("Conversation not found.") }
            let action = segments.count == 3 ? segments[2] : ""
            switch (method, action) {
            case ("GET", ""): return try encode(chat)
            case ("DELETE", ""):
                stopGeneration(id, now: now)
                conversations.removeValue(forKey: id)
                return try encode(JSONValue(["deleted": true]))
            case ("PUT", "settings"):
                guard chat.activeRequest == nil else { throw conflict("Stop the response before changing its settings.") }
                let model = try requireModel(payload["model"]?.string ?? chat.model)
                chat.model = model.id
                chat.parameters = try parameters(payload, for: model)
                chat.updatedAt = now
                conversations[id] = chat
                return try encode(chat)
            case ("POST", "messages"): return try encode(sendMessage(id, payload: payload, now: now))
            case ("POST", "stop"):
                stopGeneration(id, now: now)
                return try encode(conversations[id]!)
            default: break
            }
        }
        if segments.first == "downloads", segments.count >= 2 {
            let id = segments[1]
            guard let index = deck.downloads.firstIndex(where: { $0.id == id }) else { throw conflict("Download not found.") }
            if method == "DELETE" && segments.count == 2 {
                return try encode(startControl("delete-download", payload: ["artifactId": .string(id)], now: now))
            }
            if method == "POST" && segments.count == 3 {
                var download = deck.downloads[index]
                guard download.status != "completed" else { return try encode(download) }
                switch segments[2] {
                case "pause": download.status = "paused"; download.intent = "pause"
                case "cancel": download.status = "cancelled"; download.intent = "cancel"
                case "resume", "retry":
                    try requireOnline()
                    download.status = "downloading"
                    download.intent = nil
                    download.error = nil
                default: throw conflict("Invalid download action.")
                }
                download.speed = download.status == "downloading" ? 150_000_000 : 0
                let targetProgress = DownloadTarget(bytes: download.bytes, status: download.status, total: download.total)
                for target in download.destinations {
                    download.targets[target] = targetProgress
                }
                deck.downloads[index] = download
                return try encode(download)
            }
        }
        if method == "GET", segments.count == 2, segments.first == "requests" {
            guard let trace = traces.first(where: { $0.id == segments[1] }) else {
                throw DeckAPIError("This request is no longer in the retained history.", statusCode: 404)
            }
            return try encode(RequestDetail(id: trace.id, model: trace.model, source: trace.source, status: trace.status,
                                            details: trace.source == "customer" ? nil : details[trace.id]))
        }
        if method == "DELETE", segments.count == 2, segments.first == "artifacts" {
            return try encode(startControl("delete-artifact", payload: ["artifactId": .string(segments[1])], now: now))
        }
        throw DeckAPIError("This operation is not included in the offline demo.", statusCode: 404)
    }

    // MARK: Studio

    /// Duet Studio runs on the PC, so it answers only while the PC does.
    private var studioPCAwake: Bool {
        deck.online && deck.machines.first { $0.id == DemoStudio.pcID }?.online == true
    }

    /// A studio image or clip, or the bytes of it a range asks for.
    func respondMedia(_ path: String, range: ClosedRange<Int>?) async throws -> DeckMedia {
        _ = try DeckAPI.validatePath(path, method: "GET")
        guard deck.online else { throw DeckAPIError("The demo fleet is offline. Open Connection and restart the standard demo to continue.") }
        if path.hasPrefix("images/jobs/") {
            guard let job = images.jobs.first(where: { $0.media?.contains { $0.path == path } == true || $0.images.contains(path) }) else { throw DeckAPIError("Generated media not found.", statusCode: 404) }
            let data = job.kind == "video" ? try await DemoStudioMedia.video(tone: 0) : DemoImages.pixel
            let part = range.map { data.subdata(in: min($0.lowerBound, data.count)..<min($0.upperBound + 1, data.count)) } ?? data
            return DeckMedia(data: part, contentType: job.kind == "video" ? "video/mp4" : "image/png", totalLength: data.count)
        }
        guard studioPCAwake else {
            throw DeckAPIError("Duet Studio on Dual 5090 did not answer. Wake the PC in Machines, then refresh.", statusCode: 503, code: "studio_unavailable")
        }
        let route = String(path.split(separator: "?").first ?? "")
        let segments = route.split(separator: "/").map(String.init)
        guard segments.count >= 3, studio.hasProject(segments[2]) else {
            throw DeckAPIError("There is no such file on Duet Studio.", statusCode: 404, code: "not_found")
        }
        let project = segments[2]
        let file = segments.dropFirst(3).joined(separator: "/")
        let tone = project.unicodeScalars.reduce(0) { $0 + Int($1.value) }
        let shot = file.range(of: #"shot[0-9]{2}"#, options: .regularExpression).flatMap { Int(file[$0].dropFirst(4)) }
        let whole: Data
        let type: String
        if file.hasSuffix(".mp4") {
            let clipTone = tone + (shot ?? 0)
            if let made = studioClips[clipTone] { whole = made } else {
                let made = try await DemoStudioMedia.video(tone: clipTone)
                studioClips[clipTone] = made
                whole = made
            }
            type = "video/mp4"
        } else if segments[1] == "poster" || file.hasPrefix("keyframes/") {
            whole = DemoStudioMedia.image(caption: shot.map { "Demo keyframe, shot \($0)" } ?? "Demo final video", tone: tone + (shot ?? 0))
            type = "image/jpeg"
        } else if file.hasPrefix("chars/") {
            whole = DemoStudioMedia.image(caption: file.contains("left") ? "Demo singer, left" : "Demo singer, right",
                                          tone: tone + (file.contains("left") ? 1 : 2), singers: 1, size: CGSize(width: 320, height: 320))
            type = "image/jpeg"
        } else {
            throw DeckAPIError("There is no such file on Duet Studio.", statusCode: 404, code: "not_found")
        }
        guard let range else { return DeckMedia(data: whole, contentType: type, totalLength: whole.count) }
        let part = whole.subdata(in: min(range.lowerBound, whole.count)..<min(range.upperBound + 1, whole.count))
        return DeckMedia(data: part, contentType: type, totalLength: whole.count)
    }

    // MARK: Tasks

    private static let assistantComputer = AssistantComputer(
        machine: "head", hostname: "spark-1", user: "owner", platform: "linux", architecture: "arm64",
        home: "/home/owner", workspace: nil, access: "owner", enabled: true)
    private static let assistantProjectID = "dddd00000000000000000071"
    private static let codingProjectID = "dddd00000000000000000072"

    /// What the demo's task service keeps: projects, tasks with their events and
    /// diffs, and the schedules of the replies and coding runs still in progress.
    private struct DemoTasks {
        var projects: [TaskProject] = []
        var tasks: [CodingTask] = []
        var defaults = TaskDefaults(coordinator: "", workers: [], project: assistantProjectID)
        var events: [String: [TaskEvent]] = [:]
        var diffs: [String: String] = [:]
        var replies: [String: DemoReply] = [:]
        var runs: [String: DemoRun] = [:]
        /// When an imported repository is ready, by project id.
        var imports: [String: Double] = [:]
        var nextEvent = 1
    }
    /// An assistant reply streaming into its conversation from `began`.
    private struct DemoReply {
        var messageID: String
        var began: Double
        var answer: String
        var duration: Double = 4
    }
    /// A coding task moving through its phases; `stage` is the last one applied.
    private struct DemoRun {
        var began: Double
        var stage = 0
    }
    private var demoTasks = DemoTasks()
    private var tasksSeeded = false

    private func respondTasks(method: String, path: String, payload: [String: JSONValue], now: Double) throws -> Data {
        seedTasks(now: now)
        advanceTasks(now)
        let segments = path.split(separator: "/").map(String.init)
        switch (method, segments.count) {
        case ("GET", 1): return try encode(taskIndex())
        case ("POST", 2) where segments[1] == "tasks": return try encode(startTask(payload, now: now))
        case ("POST", 2) where segments[1] == "projects": return try encode(addProject(payload, now: now))
        case ("GET", 3) where segments[1] == "tasks": return try encode(taskDetail(segments[2]))
        case ("POST", 4) where segments[1] == "tasks":
            switch segments[3] {
            case "stop": return try encode(stopTask(segments[2], now: now))
            case "retry": return try encode(retryTask(segments[2], now: now))
            case "guidance": return try encode(sendGuidance(segments[2], payload: payload, now: now))
            default: break
            }
        default: break
        }
        throw DeckAPIError("This operation is not included in the offline demo.", statusCode: 404)
    }

    private func taskIndex() -> TaskIndex {
        let sleeping = deck.models.filter(unreachable)
        return TaskIndex(
            sleepingModels: sleeping.isEmpty ? nil : sleeping,
            projects: demoTasks.projects,
            tasks: demoTasks.tasks.map { TaskSummary(id: $0.id, title: $0.title, status: $0.status, kind: $0.kind) },
            defaults: demoTasks.defaults,
            runtime: TaskRuntime(name: "Hermes on Spark 1", ready: true, detail: "Ready", computer: Self.assistantComputer))
    }

    private func taskDetail(_ id: String) throws -> TaskDetail {
        guard let task = demoTasks.tasks.first(where: { $0.id == id }) else { throw taskNotFound }
        return TaskDetail(task: task, events: demoTasks.events[id] ?? [], diff: demoTasks.diffs[id] ?? "")
    }

    private var taskNotFound: DeckAPIError {
        DeckAPIError("This task is no longer available. Return to Tasks and choose another.", statusCode: 404)
    }

    /// The projects and tasks the demo starts with: a conversation whose reply is
    /// still arriving, a coding task ready for review and one that failed.
    private func seedTasks(now: Double) {
        guard !tasksSeeded else { return }
        tasksSeeded = true
        let coordinator = deck.models.first { TaskWords.qualifies($0) }?.id ?? ""
        let workers = Array(deck.models.filter { $0.id != coordinator && TaskWords.qualifies($0) }.prefix(2).map(\.id))
        demoTasks.defaults = TaskDefaults(coordinator: coordinator, workers: workers, project: Self.assistantProjectID)
        demoTasks.projects = [
            TaskProject(id: Self.assistantProjectID, name: "General assistant", source: "", status: "ready", error: nil,
                        testCommand: "", kind: "assistant", computer: Self.assistantComputer),
            TaskProject(id: Self.codingProjectID, name: "model-deck-ios", source: "https://github.com/demo-lab/model-deck-ios",
                        status: "ready", error: nil, testCommand: "swift test", kind: "coding", computer: nil)
        ]

        let conversationID = "dddd00000000000000000081"
        let replyID = "dddd00000000000000000092"
        demoTasks.tasks.append(CodingTask(
            id: conversationID, projectId: Self.assistantProjectID, title: "Check the fabric link between the Sparks",
            prompt: "Check the fabric link between the Sparks and tell me whether it is healthy.",
            coordinator: coordinator, workers: [], status: "running", phase: "running", wakeSleeping: false,
            createdAt: now - 20, updatedAt: now, steps: [], kind: "assistant", computer: Self.assistantComputer,
            messages: [TaskMessage(id: "dddd00000000000000000091", role: "user",
                                   content: "Check the fabric link between the Sparks and tell me whether it is healthy.", status: "completed", at: now - 20),
                       TaskMessage(id: replyID, role: "assistant", content: "", status: "running", at: now - 18)]))
        demoTasks.replies[conversationID] = DemoReply(
            messageID: replyID, began: now,
            answer: "The fabric link between Spark 1 and Spark 2 is healthy.\n\n- `enP2p1s0f1np1` is up at 200 Gb/s on both machines\n- No errors or dropped packets in the last hour\n- Round trip between the two is 0.08 ms\n\nA two-machine model can load across the pair without waiting on the link.")
        recordTaskEvent(conversationID, kind: "reply", message: "Reply started", at: now - 18)
        recordTaskEvent(conversationID, kind: "command", message: "ip -br link show enP2p1s0f1np1 && ethtool -S enP2p1s0f1np1 | grep -E 'errors|dropped'", at: now - 16)
        recordTaskEvent(conversationID, kind: "command-result",
                        message: "enP2p1s0f1np1  UP  200000Mb/s full duplex\nrx_errors: 0\ntx_errors: 0\nrx_dropped: 0\ntx_dropped: 0", at: now - 15)

        let reviewID = "dddd00000000000000000082"
        let firstWorker = workers.first ?? coordinator
        let secondWorker = workers.count > 1 ? workers[1] : firstWorker
        demoTasks.tasks.append(CodingTask(
            id: reviewID, projectId: Self.codingProjectID, title: "Add a retry to the download queue",
            prompt: "Add a retry to the download queue so a transfer that fails on a network error is tried again up to three times before it is marked failed. Cover it with a unit test.",
            coordinator: coordinator, workers: workers, status: "completed", phase: "ready", wakeSleeping: false,
            createdAt: now - 5_400, updatedAt: now - 4_800,
            steps: [AgentStep(id: "step-1", title: "Add a retry policy to the download queue",
                              goal: "Retry transfers that fail on a network error up to three times with backoff.",
                              dependsOn: [], status: "completed", model: firstWorker,
                              summary: "Added `RetryPolicy` with three attempts and exponential backoff to `DownloadQueue`. A transfer that fails on a network error goes back on the queue; other failures still mark it failed.",
                              startedAt: now - 5_300, completedAt: now - 5_100),
                    AgentStep(id: "step-2", title: "Cover the retry with a unit test",
                              goal: "Prove a transfer that fails twice completes on the third attempt.",
                              dependsOn: ["step-1"], status: "completed", model: secondWorker,
                              summary: "Added `DownloadQueueTests.testNetworkErrorRetriesThreeTimes`, which fails a transfer twice and asserts the third attempt completes and the fourth is never made.",
                              startedAt: now - 5_100, completedAt: now - 4_950)],
            summary: "Transfers that fail on a network error are retried up to three times with backoff before they are marked failed.\n\n- `DownloadQueue` gained a `RetryPolicy`\n- One new unit test covers the retry path\n- Existing tests still pass",
            review: TaskReview(approved: true, summary: "The change is small and matches the request. The retry count is bounded, network errors are told apart from the rest, and the test exercises the real queue rather than a mock."),
            test: TaskTest(command: "swift test", exitCode: 0,
                           output: "Test Suite 'All tests' passed.\n\t Executed 43 tests, with 0 failures (0 unexpected) in 1.208 (1.315) seconds"),
            branch: "model-deck/task-\(reviewID.suffix(6))", baseCommit: "3a37984", resultCommit: "b71c0de", kind: "coding"))
        demoTasks.diffs[reviewID] = Self.reviewDiff
        for (offset, message) in ["Task queued", "Planning started", "Plan accepted with 2 steps", "Step 1 completed", "Step 2 completed",
                                  "Tests passed", "Review approved"].enumerated() {
            recordTaskEvent(reviewID, kind: "task", message: message, at: now - 5_400 + Double(offset) * 90)
        }

        let failedID = "dddd00000000000000000083"
        demoTasks.tasks.append(CodingTask(
            id: failedID, projectId: Self.codingProjectID, title: "Rename the machines page",
            prompt: "Rename the Machines page to Fleet everywhere in the web client, including the navigation and the page title, and keep the URL unchanged.",
            coordinator: coordinator, workers: workers, status: "failed", phase: "implementing", wakeSleeping: false,
            createdAt: now - 2_700, updatedAt: now - 2_500,
            steps: [AgentStep(id: "step-1", title: "Rename the navigation entry", goal: "Change the Machines entry to Fleet in the navigation.",
                              dependsOn: [], status: "failed", model: firstWorker,
                              error: "The patch did not apply: components/nav.tsx changed after planning.",
                              startedAt: now - 2_650, completedAt: now - 2_500),
                    AgentStep(id: "step-2", title: "Rename the page title and heading", goal: "Change the page title and heading to Fleet.",
                              dependsOn: ["step-1"], status: "cancelled", model: secondWorker)],
            error: "Step “Rename the navigation entry” failed: its patch did not apply to the task branch because components/nav.tsx changed after planning. Retry to plan again from the current branch.",
            branch: "model-deck/task-\(failedID.suffix(6))", baseCommit: "3a37984", kind: "coding"))
        for (offset, message) in ["Task queued", "Planning started", "Plan accepted with 2 steps", "Step 1 failed: the patch did not apply",
                                  "Task failed"].enumerated() {
            recordTaskEvent(failedID, kind: "task", message: message, at: now - 2_700 + Double(offset) * 50)
        }
        demoTasks.tasks.sort { $0.createdAt > $1.createdAt }
    }

    private static let reviewDiff = """
    diff --git a/lib/download-queue.ts b/lib/download-queue.ts
    --- a/lib/download-queue.ts
    +++ b/lib/download-queue.ts
    @@ -12,6 +12,15 @@ export class DownloadQueue {
    +  private readonly retry = new RetryPolicy(3);
    +
       async run(transfer: Transfer) {
    -    await this.transfer(transfer);
    +    try {
    +      await this.transfer(transfer);
    +    } catch (failure) {
    +      if (isNetworkError(failure) && this.retry.allows(transfer.id)) {
    +        await this.retry.wait(transfer.id);
    +        return this.run(transfer);
    +      }
    +      throw failure;
    +    }
       }
    diff --git a/tests/download-queue.test.ts b/tests/download-queue.test.ts
    --- a/tests/download-queue.test.ts
    +++ b/tests/download-queue.test.ts
    @@ -40,3 +40,12 @@ describe('DownloadQueue', () => {
    +  it('retries a network error up to three times', async () => {
    +    const queue = new DownloadQueue(failingTwice());
    +    await queue.run(transfer);
    +    expect(attempts).toBe(3);
    +  });
     });
    """

    private func recordTaskEvent(_ taskID: String, kind: String, step: String = "", message: String, at: Double) {
        demoTasks.events[taskID, default: []].append(TaskEvent(id: demoTasks.nextEvent, at: at, kind: kind, step: step, message: message))
        demoTasks.nextEvent += 1
    }

    /// Replies stream a sentence at a time, coding runs move through their phases,
    /// and an imported repository becomes ready.
    private func advanceTasks(_ now: Double) {
        for (id, reply) in demoTasks.replies {
            guard let index = demoTasks.tasks.firstIndex(where: { $0.id == id }), var messages = demoTasks.tasks[index].messages,
                  let message = messages.firstIndex(where: { $0.id == reply.messageID }) else { continue }
            let fraction = min(1, max(0, (now - reply.began) / reply.duration))
            let finished = fraction >= 1
            // The first tenth is the model reading the request; the text then arrives.
            let shown = max(0, (fraction - 0.1) / 0.9)
            messages[message].content = String(reply.answer.prefix(Int(Double(reply.answer.count) * shown)))
            messages[message].status = finished ? "completed" : "running"
            demoTasks.tasks[index].messages = messages
            demoTasks.tasks[index].updatedAt = now
            if now >= reply.began { demoTasks.tasks[index].preparation = nil }
            if finished {
                demoTasks.tasks[index].status = "completed"
                demoTasks.tasks[index].phase = "ready"
                recordTaskEvent(id, kind: "reply", message: "Reply completed", at: now)
                demoTasks.replies.removeValue(forKey: id)
            }
        }
        for (id, run) in demoTasks.runs {
            guard let index = demoTasks.tasks.firstIndex(where: { $0.id == id }) else { continue }
            var run = run
            let thresholds: [Double] = [2, 5, 6.5, 8]
            while run.stage < thresholds.count, now - run.began >= thresholds[run.stage] {
                run.stage += 1
                applyRunStage(run.stage, to: index, now: now)
            }
            if run.stage == thresholds.count { demoTasks.runs.removeValue(forKey: id) } else { demoTasks.runs[id] = run }
        }
        for (id, ready) in demoTasks.imports where ready <= now {
            if let index = demoTasks.projects.firstIndex(where: { $0.id == id }) { demoTasks.projects[index].status = "ready" }
            demoTasks.imports.removeValue(forKey: id)
        }
    }

    private func applyRunStage(_ stage: Int, to index: Int, now: Double) {
        var task = demoTasks.tasks[index]
        let id = task.id
        let workers = task.workers.isEmpty ? [task.coordinator] : task.workers
        task.updatedAt = now
        task.preparation = nil
        switch stage {
        case 1:
            task.phase = "implementing"
            task.steps = [AgentStep(id: "step-1", title: "Implement the change", goal: task.prompt, dependsOn: [], status: "running",
                                    model: workers[0], startedAt: now),
                          AgentStep(id: "step-2", title: "Cover the change with tests", goal: "Add or update the tests that prove the change.",
                                    dependsOn: ["step-1"], status: "pending", model: workers[workers.count > 1 ? 1 : 0])]
            recordTaskEvent(id, kind: "task", message: "Plan accepted with 2 steps", at: now)
            recordTaskEvent(id, kind: "step", step: "step-1", message: "Step 1 started", at: now)
        case 2:
            task.phase = "testing"
            for step in task.steps.indices {
                task.steps[step].status = "completed"
                task.steps[step].startedAt = task.steps[step].startedAt ?? now
                task.steps[step].completedAt = now
                task.steps[step].summary = step == 0
                    ? "Made the requested change in the smallest set of files and kept the existing behaviour for every other path."
                    : "Added a test for the new behaviour and ran the project's test command in the container; it passes."
            }
            recordTaskEvent(id, kind: "step", step: "step-1", message: "Step 1 completed", at: now)
            recordTaskEvent(id, kind: "step", step: "step-2", message: "Step 2 completed", at: now)
            recordTaskEvent(id, kind: "task", message: "Tests started", at: now)
        case 3:
            task.phase = "reviewing"
            let command = demoTasks.projects.first { $0.id == task.projectId }?.testCommand ?? "swift test"
            task.test = TaskTest(command: command, exitCode: 0, output: "Test Suite 'All tests' passed.\n\t Executed 44 tests, with 0 failures (0 unexpected) in 1.302 (1.410) seconds")
            recordTaskEvent(id, kind: "task", message: "Tests passed", at: now)
            recordTaskEvent(id, kind: "task", message: "Review started", at: now)
        default:
            task.status = "completed"
            task.phase = "ready"
            task.summary = "The change described in the task is on the task branch with a test that covers it.\n\n- Two steps completed\n- Tests pass in the command container"
            task.review = TaskReview(approved: true, summary: "The diff matches the request and the test exercises the new behaviour. Nothing else changed.")
            task.resultCommit = "c" + String(id.suffix(6))
            demoTasks.diffs[id] = Self.reviewDiff
            recordTaskEvent(id, kind: "task", message: "Review approved", at: now)
            recordTaskEvent(id, kind: "task", message: "Task completed", at: now)
        }
        demoTasks.tasks[index] = task
    }

    /// A model a task may use: from the current library, qualified for tools and
    /// context, and awake unless the task may wake its computer.
    private func requireTaskModel(_ id: String?, wake: Bool) throws -> DeckModel {
        guard let id, let model = deck.models.first(where: { $0.id == id }) else { throw conflict("Choose a model from the current library.") }
        guard TaskWords.qualifies(model) else { throw conflict("Choose a model with tool support and at least 65,536 tokens of context.") }
        if unreachable(model), !wake {
            let machine = deck.machines.first { $0.id == model.machine }
            throw conflict("\(machine?.label ?? machine?.name ?? "The model’s computer") is asleep. Wake it in Machines, or allow the task to wake sleeping computers.")
        }
        return model
    }

    private func sleepingMachineName(for models: [DeckModel]) -> String? {
        let names = models.filter(unreachable).compactMap { model in deck.machines.first { $0.id == model.machine } }.map { $0.label ?? $0.name }
        return names.isEmpty ? nil : names.joined(separator: " and ")
    }

    private static let requestIDPattern = "^[a-f0-9]{24}$"

    private func startTask(_ payload: [String: JSONValue], now: Double) throws -> CreatedTask {
        try requireOnline()
        let requestID = payload["id"]?.string ?? ""
        guard requestID.range(of: Self.requestIDPattern, options: .regularExpression) != nil else {
            throw conflict("Send a 24-character request id with the task.")
        }
        let prompt = (payload["prompt"]?.string ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let wake = payload["wakeSleeping"]?.bool ?? false
        if let conversationID = payload["conversationId"]?.string {
            return try continueConversation(conversationID, requestID: requestID, prompt: prompt, wake: wake, now: now)
        }
        // A request the service already accepted, sent again by a retrying network.
        if demoTasks.tasks.contains(where: { $0.id == requestID }) { return CreatedTask(id: requestID) }
        guard let project = demoTasks.projects.first(where: { $0.id == payload["projectId"]?.string }) else {
            throw conflict("Choose a project from the current list.")
        }
        guard project.status == "ready" else { throw conflict("\(project.name) is still connecting. Wait for it to be ready.") }
        let coordinator = try requireTaskModel(payload["coordinator"]?.string, wake: wake)
        guard prompt.count <= 12_000 else { throw conflict("Keep the request under 12,000 characters.") }
        let title = String(prompt.split(separator: "\n").first ?? "").prefix(70)
        if project.isAssistant {
            guard !prompt.isEmpty else { throw conflict("Enter a message to start the conversation.") }
            let replyID = makeID()
            let waking = sleepingMachineName(for: [coordinator])
            demoTasks.tasks.insert(CodingTask(
                id: requestID, projectId: project.id, title: String(title), prompt: prompt, coordinator: coordinator.id, workers: [],
                status: "running", phase: "running", preparation: waking.map { "Waking \($0)" }, wakeSleeping: wake,
                createdAt: now, updatedAt: now, steps: [], kind: "assistant", computer: Self.assistantComputer,
                messages: [TaskMessage(id: makeID(), role: "user", content: prompt, status: "completed", at: now),
                           TaskMessage(id: replyID, role: "assistant", content: "", status: "running", at: now)]), at: 0)
            recordTaskEvent(requestID, kind: "conversation", message: "Conversation started", at: now)
            scheduleReply(for: requestID, messageID: replyID, turn: 0, waking: waking != nil, now: now)
            return CreatedTask(id: requestID)
        }
        guard prompt.count >= 10 else { throw conflict("Describe the task in at least 10 characters.") }
        let workerIDs = payload["workers"]?.array?.compactMap(\.string) ?? []
        guard (1...4).contains(workerIDs.count), Set(workerIDs).count == workerIDs.count, !workerIDs.contains(coordinator.id) else {
            throw conflict("Choose 1 to 4 coding workers other than the coordinator.")
        }
        let workers = try workerIDs.map { try requireTaskModel($0, wake: wake) }
        let waking = sleepingMachineName(for: [coordinator] + workers)
        demoTasks.tasks.insert(CodingTask(
            id: requestID, projectId: project.id, title: String(title), prompt: prompt, coordinator: coordinator.id, workers: workerIDs,
            status: "running", phase: "planning", preparation: waking.map { "Waking \($0)" }, wakeSleeping: wake,
            createdAt: now, updatedAt: now, steps: [], branch: "model-deck/task-\(requestID.suffix(6))", baseCommit: "3a37984", kind: "coding"), at: 0)
        recordTaskEvent(requestID, kind: "task", message: "Task queued", at: now)
        recordTaskEvent(requestID, kind: "task", message: waking.map { "Waking \($0)" } ?? "Planning started", at: now)
        demoTasks.runs[requestID] = DemoRun(began: now)
        return CreatedTask(id: requestID)
    }

    private func continueConversation(_ id: String, requestID: String, prompt: String, wake: Bool, now: Double) throws -> CreatedTask {
        guard let index = demoTasks.tasks.firstIndex(where: { $0.id == id }), demoTasks.tasks[index].isAssistant else {
            throw conflict("Conversation not found.")
        }
        var task = demoTasks.tasks[index]
        if task.messages?.contains(where: { $0.id == requestID }) == true { return CreatedTask(id: id) }
        guard !TaskWords.isActive(task.status) else { throw conflict("Wait for the current reply to finish, or stop it, before sending another message.") }
        guard !prompt.isEmpty, prompt.count <= 12_000 else { throw conflict("Enter a message of up to 12,000 characters.") }
        let model = try requireTaskModel(task.coordinator, wake: wake)
        let replyID = makeID()
        let turn = (task.messages ?? []).filter { $0.role == "assistant" }.count
        let waking = sleepingMachineName(for: [model])
        task.messages = (task.messages ?? []) + [TaskMessage(id: requestID, role: "user", content: prompt, status: "completed", at: now),
                                                TaskMessage(id: replyID, role: "assistant", content: "", status: "running", at: now)]
        task.status = "running"
        task.phase = "running"
        task.wakeSleeping = wake
        task.preparation = waking.map { "Waking \($0)" }
        task.updatedAt = now
        demoTasks.tasks[index] = task
        scheduleReply(for: id, messageID: replyID, turn: turn, waking: waking != nil, now: now)
        return CreatedTask(id: id)
    }

    /// The reply to a message, with the command it runs on Spark 1 as its evidence.
    private func scheduleReply(for taskID: String, messageID: String, turn: Int, waking: Bool, now: Double) {
        let answers = [
            "I checked on Spark 1 as owner.\n\nThis is an offline demo, so no command left your phone; a live Hermes would run it on the assistant computer and report what it saw.\n\n- Hostname: spark-1\n- Uptime: 12 days\n- Load average: 0.42",
            "Done. The change applies to Spark 1 only; nothing else was touched.\n\nTell me if you want the same on Spark 2.",
            "Here is what I found:\n\n| Item | Value |\n| --- | --- |\n| Free disk | 1.4 TB |\n| Loaded models | 1 |\n\nAsk for more detail on either."
        ]
        let began = waking ? now + 2 : now
        demoTasks.replies[taskID] = DemoReply(messageID: messageID, began: began, answer: answers[turn % answers.count])
        recordTaskEvent(taskID, kind: "reply", message: waking ? "Waking the model’s computer before replying" : "Reply started", at: now)
        recordTaskEvent(taskID, kind: "command", message: ["hostname && uptime", "ls -la ~/model-deck", "df -h /"][turn % 3], at: began + 1)
        recordTaskEvent(taskID, kind: "command-result",
                        message: ["spark-1\n 10:14:02 up 12 days,  3:41,  1 user,  load average: 0.42, 0.37, 0.29",
                                  "total 12\ndrwxr-xr-x  4 owner owner 4096 Sep 18 09:58 .\n-rw-r--r--  1 owner owner  812 Sep 18 09:58 config.toml",
                                  "Filesystem      Size  Used Avail Use% Mounted on\n/dev/nvme0n1p2  3.6T  2.1T  1.4T  60% /"][turn % 3], at: began + 1.5)
    }

    private func stopTask(_ id: String, now: Double) throws -> CreatedTask {
        guard let index = demoTasks.tasks.firstIndex(where: { $0.id == id }) else { throw taskNotFound }
        var task = demoTasks.tasks[index]
        guard TaskWords.isActive(task.status) else { throw conflict("This task is not running.") }
        if task.isAssistant {
            if let reply = demoTasks.replies.removeValue(forKey: id), var messages = task.messages,
               let message = messages.firstIndex(where: { $0.id == reply.messageID }) {
                messages[message].status = "cancelled"
                task.messages = messages
            }
            recordTaskEvent(id, kind: "reply", message: "Reply stopped by the owner", at: now)
        } else {
            demoTasks.runs.removeValue(forKey: id)
            for step in task.steps.indices where ["running", "pending"].contains(task.steps[step].status) {
                task.steps[step].status = "cancelled"
            }
            recordTaskEvent(id, kind: "task", message: "Task stopped by the owner", at: now)
        }
        task.status = "cancelled"
        task.preparation = nil
        task.updatedAt = now
        demoTasks.tasks[index] = task
        return CreatedTask(id: id)
    }

    private func retryTask(_ id: String, now: Double) throws -> CreatedTask {
        guard let task = demoTasks.tasks.first(where: { $0.id == id }) else { throw taskNotFound }
        guard !task.isAssistant else { throw conflict("Send a new message to continue this conversation.") }
        guard !TaskWords.isActive(task.status) else { throw conflict("Stop the task before retrying it.") }
        guard task.status != "completed" else { throw conflict("This task is ready for review. Start a new task for further changes.") }
        let newID = makeID()
        demoTasks.tasks.insert(CodingTask(
            id: newID, projectId: task.projectId, title: task.title, prompt: task.prompt, coordinator: task.coordinator, workers: task.workers,
            status: "running", phase: "planning", wakeSleeping: task.wakeSleeping, createdAt: now, updatedAt: now, steps: [],
            branch: "model-deck/task-\(newID.suffix(6))", baseCommit: "3a37984", parentId: id, kind: "coding"), at: 0)
        recordTaskEvent(newID, kind: "task", message: "Task queued", at: now)
        recordTaskEvent(newID, kind: "task", message: "Retrying after the previous attempt \(TaskWords.status(task.status).lowercased()); guidance and its findings carried forward", at: now)
        recordTaskEvent(newID, kind: "task", message: "Planning started", at: now)
        demoTasks.runs[newID] = DemoRun(began: now)
        return CreatedTask(id: newID)
    }

    private func sendGuidance(_ id: String, payload: [String: JSONValue], now: Double) throws -> CreatedTask {
        guard let task = demoTasks.tasks.first(where: { $0.id == id }) else { throw taskNotFound }
        let message = (payload["message"]?.string ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        guard !message.isEmpty, message.count <= 4_000 else { throw conflict("Enter guidance of up to 4,000 characters.") }
        guard TaskWords.isActive(task.status) else { throw conflict("This task is no longer running. Retry it to continue with new guidance.") }
        recordTaskEvent(id, kind: "guidance", message: "Guidance saved for the next stage: \(message)", at: now)
        return CreatedTask(id: id)
    }

    private func addProject(_ payload: [String: JSONValue], now: Double) throws -> CreatedTask {
        try requireOnline()
        let kind = payload["kind"]?.string ?? ""
        guard ["assistant", "coding"].contains(kind) else { throw conflict("Choose a project type.") }
        let name = (payload["name"]?.string ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        guard (1...100).contains(name.count) else { throw conflict("Use a project name of 1 to 100 characters.") }
        let source = (payload["source"]?.string ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let testCommand = (payload["testCommand"]?.string ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        if kind == "coding" {
            guard source.range(of: #"^https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/?$"#, options: .regularExpression) != nil else {
                throw conflict("Enter a public GitHub repository address such as https://github.com/owner/repository.")
            }
            guard (1...1_000).contains(testCommand.count) else { throw conflict("Enter the command that runs the project’s tests.") }
        }
        let id = makeID()
        let coding = kind == "coding"
        demoTasks.projects.append(TaskProject(id: id, name: name, source: coding ? source : "", status: coding ? "importing" : "ready", error: nil,
                                              testCommand: coding ? testCommand : "", kind: kind,
                                              computer: coding ? nil : Self.assistantComputer))
        if coding { demoTasks.imports[id] = now + 2 }
        return CreatedTask(id: id)
    }

    private func requireModel(_ id: String?) throws -> DeckModel {
        guard let id, let model = deck.models.first(where: { $0.id == id }) else { throw conflict("Choose a model from the current library.") }
        guard !unreachable(model) else { throw conflict("This model is not in the qualified live catalog.") }
        return model
    }

    private func requireOnline() throws {
        guard deck.online else { throw conflict("The fleet is offline. Refresh before trying again.") }
        guard !deck.locked else { throw conflict(deck.lockReason) }
    }

    /// The Spark pair shares the head's lane; each standalone machine has its own.
    private func laneID(of machine: String) -> String { ["head", "worker"].contains(machine) ? "head" : machine }
    private func modelLane(_ model: DeckModel) -> String { model.nodes > 1 ? "head" : laneID(of: model.machine ?? "head") }
    private var laneIDs: [String] { ["head"] + deck.disks.map(\.id).filter { !["head", "worker"].contains($0) } }

    /// How the guard names a lane in its messages.
    private func laneName(_ lane: String) -> String {
        lane == "head" ? "the DGX Sparks" : deck.machines.first { $0.id == lane }?.name ?? deck.disks.first { $0.id == lane }?.name ?? lane
    }

    private var liveRequests: [RequestTrace] {
        traces.filter { $0.completedAt == nil && ["processing", "generating", "loading", "tools", "queued"].contains($0.status) }
    }

    private func liveRequests(on lane: String) -> [RequestTrace] {
        liveRequests.filter { trace in (deck.models.first { $0.id == trace.model }.map { modelLane($0) } ?? "head") == lane }
    }

    private func controlHolding(_ lane: String) -> Control? {
        pendingControls.first { $0.lane == lane || $0.lane == "" }
    }

    /// A request waits only while a load or control operation holds its own machine.
    private func requireLaneFree(_ lane: String) throws {
        guard controlHolding(lane) == nil else {
            throw conflict("A model load or control operation is running on \(laneName(lane)) and needs it to itself. Wait for it to finish.")
        }
    }

    /// The guard does not ask a machine that stopped answering for its runtime, so
    /// its profiles leave the catalog. Only machines with power control drop out
    /// here, which keeps the offline scenario's library listed.
    private func unreachable(_ model: DeckModel) -> Bool {
        guard let reading = deck.machines.first(where: { $0.id == model.machine }), reading.power != nil else { return false }
        return !reading.online
    }

    private var visibleState: DeckState {
        let hidden = Set(deck.models.filter { unreachable($0) }.map(\.id))
        var visible = deck
        visible.models.removeAll { hidden.contains($0.id) }
        visible.running.removeAll(where: hidden.contains)
        visible.runtime.removeAll { hidden.contains($0.model) }
        let awake = studioPCAwake
        visible.studio = studio.status(now: deck.serverTime, pcAwake: awake)
        let activity = studio.activity(now: deck.serverTime, pcAwake: awake)
        let fleet = Fleet(visible)
        for index in visible.machines.indices {
            // The demo's telemetry uses the guard's older ids; the studio names deck machines.
            let id = fleet.machines.first { $0.telemetry?.id == visible.machines[index].id }?.id ?? visible.machines[index].id
            visible.machines[index].activity = activity[id]
        }
        return visible
    }

    /// Wake-on-LAN and sleep for a machine whose registry entry declares power
    /// control, refused the way the guard refuses them.
    private func changePower(_ id: String, action: String, now: Double) throws -> JSONValue {
        guard let index = deck.machines.firstIndex(where: { $0.id == id }), deck.machines[index].power != nil else {
            throw conflict("This machine has no power control in the machine registry.")
        }
        let machine = deck.machines[index]
        if action == "sleep" {
            guard machine.online else { throw conflict("\(machine.name) is not answering. It may already be asleep.") }
            guard controlHolding(laneID(of: id)) == nil, liveRequests(on: laneID(of: id)).isEmpty else {
                throw conflict("\(machine.name) is serving a request or a model operation. Wait for it to finish before putting it to sleep.")
            }
            let transferring = ["queued", "downloading", "verifying", "pausing", "cancelling"]
            guard !deck.downloads.contains(where: { $0.destinations.contains(id) && transferring.contains($0.status) }) else {
                throw conflict("A download to \(machine.name) is running. Pause it before putting the machine to sleep.")
            }
        }
        let power = MachinePower(control: true, state: action == "wake" ? (machine.online ? "awake" : "waking") : "sleeping", since: now)
        deck.machines[index].power = power
        let encodedPower = try JSONValue.encoded(power)
        return .object(["machine": .string(id), "power": encodedPower])
    }

    /// The guard reads a wake or sleep from the machine's next probes; the demo
    /// settles it four seconds after it was asked for.
    private func settlePower(_ now: Double) {
        for index in deck.machines.indices {
            guard let power = deck.machines[index].power, power.isChanging, now - (power.since ?? 0) >= 4 else { continue }
            let awake = power.isWaking
            let id = deck.machines[index].id
            deck.machines[index].online = awake
            deck.machines[index].power = MachinePower(control: true, state: awake ? "awake" : "asleep", since: now)
            if let disk = deck.disks.firstIndex(where: { $0.id == id }) { deck.disks[disk].online = awake }
        }
    }

    private func parameters(_ payload: [String: JSONValue], for model: DeckModel) throws -> GenerationSettings {
        let known = ["temperature", "max_tokens", "top_p", "seed", "reasoning_effort", "thinking", "system", "web"]
        let filtered = payload.filter { known.contains($0.key) }
        var values = try JSONDecoder().decode(GenerationSettings.self, from: JSONEncoder().encode(JSONValue.object(filtered)))
        if let temperature = values.temperature, !(0...2).contains(temperature) { throw conflict("Temperature must be between 0 and 2.") }
        if let topP = values.top_p, !(0...1).contains(topP) { throw conflict("Top P must be between 0 and 1.") }
        if let max = values.max_tokens, !(1..<model.context).contains(max) { throw conflict("Maximum output must be smaller than the model’s context window.") }
        if let effort = values.reasoning_effort, !(model.capabilities?.effortLevels.contains(effort) ?? false) { throw conflict("This model does not support that reasoning effort.") }
        if values.thinking != nil, model.capabilities?.thinking != true { throw conflict("This model does not support that thinking setting.") }
        if (values.system?.count ?? 0) > 64_000 { throw conflict("The system prompt must be shorter than 64,000 characters.") }
        if values.web == true, model.capabilities?.tools != true { throw conflict("Choose a model that supports web tools.") }
        values.system = values.system ?? ""
        return values
    }

    private func defaults(for model: String) -> GenerationSettings {
        var values = deck.models.first(where: { $0.id == model })?.defaults ?? GenerationSettings(temperature: 0.7, max_tokens: 4096, top_p: 1)
        values.system = ""
        return values
    }

    private func sendMessage(_ id: String, payload: [String: JSONValue], now: Double) throws -> DeckChat {
        try requireOnline()
        guard var chat = conversations[id] else { throw conflict("Conversation not found.") }
        let model = try requireModel(payload["model"]?.string ?? chat.model)
        try requireLaneFree(modelLane(model))
        let retry = payload["retry"]?.bool == true
        var content = (payload["content"]?.string ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        var images = try validateImages(payload["images"])
        if retry {
            guard let index = chat.messages.lastIndex(where: { $0.role == "user" }) else { throw conflict("There is no message to retry.") }
            content = chat.messages[index].content
            images = try validateImages(chat.messages[index].images.map(JSONValue.array))
            chat.messages = Array(chat.messages.prefix(index))
        }
        guard (!content.isEmpty || !images.isEmpty), content.utf8.count <= 2 * 1_024 * 1_024 else { throw conflict("Enter a message of up to 2 MB.") }
        if !images.isEmpty || chat.messages.contains(where: { !($0.images ?? []).isEmpty }) {
            guard model.capabilities?.vision == true else {
                throw conflict("This model cannot read images. Choose a vision model, or start a text-only conversation.")
            }
        }
        if content.isEmpty { content = "Describe this image." }
        var settings = try JSONValue.encoded(chat.parameters).object ?? [:]
        payload.forEach { settings[$0.key] = $0.value }
        chat.parameters = try parameters(settings, for: model)
        let requestID = makeID()
        chat.model = model.id
        if chat.messages.isEmpty { chat.title = String(content.prefix(70)) }
        chat.messages += [ChatMessage(id: makeID(), role: "user", content: content, createdAt: now, images: images.isEmpty ? nil : images),
                          ChatMessage(id: requestID, role: "assistant", content: "", reasoning: "", status: "running", createdAt: now, requestId: requestID, model: model.id)]
        chat.activeRequest = requestID
        chat.updatedAt = now
        conversations[id] = chat
        let answer = "This is an offline demo response, so no model was contacted.\n\nYou can explore your library, adjust generation settings and watch each request’s progress from your iPhone. Chats stay available when you switch tabs.\n\n| Tab | What it shows |\n| --- | --- |\n| Library | Runtime profiles, loaded first |\n| Machines | Memory, load and disks |\n| Activity | Every request as it streams |\n\nFor your own fleet:\n\n- [x] Open Connection\n- [ ] Add the server’s HTTPS address and owner key\n\nThe server checks availability before each load or request.\n\n```swift\nlet message = \"Hello from \(Brand.name)\"\nprint(message)\n```"
        generations[id] = Generation(requestID: requestID, began: now,
            duration: content == "UI test stop generation" ? 30 : content == "UI test retry response" ? (retry ? 3 : 1.5)
                : content == "UI test quick reply" ? 0.6 : 7,
            answer: answer, shouldFail: content == "UI test retry response" && !retry)
        let resident = deck.running.contains(model.id)
        // A ready model serves personal requests side by side up to its profile's
        // parallel setting; beyond that a request waits for a free sequence.
        let busy = traces.filter { $0.model == model.id && $0.completedAt == nil && $0.status != "queued" }.count
        let admitted = busy < max(1, model.concurrency)
        traces.insert(RequestTrace(id: requestID, model: model.id, source: "ownlight",
                                  status: !admitted ? "queued" : resident ? "processing" : "loading", startedAt: now,
                                  updatedAt: now, cold: !resident, promptTokens: 384, completionTokens: 0,
                                  promptProgress: PromptProgress(total: 384, processed: 0, cache: 128, time_ms: 0), chatId: id,
                                  sessionId: currentSessionID, promptProgressSource: "stream",
                                  endpoint: "/v1/chat/completions", method: "POST", api: "Chat completions",
                                  engine: model.engine, stream: true, httpStatus: 200, round: 1, phaseStartedAt: now,
                                  detailsAvailable: true, queuedAt: now, admittedAt: admitted ? now : nil,
                                  contextTotal: model.context, contextUsed: 384, cacheTokens: 128), at: 0)
        details[requestID] = RequestDetails(previewBytes: 4_096, rounds: [RequestRound(number: 1,
            endpoint: "/v1/chat/completions", method: "POST", engine: model.engine, stream: true, httpStatus: 200,
            startedAt: now, request: requestBody(chat: chat, model: model, content: content), response: nil,
            requestTruncated: false, responseTruncated: false, eventCount: 0, events: [])])
        if !resident { deck.running.append(model.id) }
        updateModelStatuses()
        return chat
    }

    /// The effective JSON the runtime would receive, including saved defaults.
    private func requestBody(chat: DeckChat, model: DeckModel, content: String) -> JSONValue {
        let settings = chat.parameters
        var body: [String: JSONValue] = [
            "model": .string(model.id),
            "stream": .bool(true),
            "messages": .array([
                .object(["role": .string("system"), "content": .string(settings.system ?? "")]),
                .object(["role": .string("user"), "content": .string(content)])
            ])
        ]
        if let temperature = settings.temperature { body["temperature"] = .number(temperature) }
        if let topP = settings.top_p { body["top_p"] = .number(topP) }
        if let output = settings.max_tokens { body["max_tokens"] = .number(Double(output)) }
        if let seed = settings.seed { body["seed"] = .number(Double(seed)) }
        if let effort = settings.reasoning_effort { body["chat_template_kwargs"] = .object(["reasoning_effort": .string(effort)]) }
        return .object(body)
    }

    private func stopGeneration(_ id: String, now: Double) {
        guard let generation = generations.removeValue(forKey: id), var chat = conversations[id] else { return }
        if let index = chat.messages.firstIndex(where: { $0.id == generation.requestID }) {
            chat.messages[index].status = "cancelled"
            if chat.messages[index].content.isEmpty { chat.messages[index].content = "Response stopped. You can retry this message whenever you’re ready." }
        }
        chat.activeRequest = nil
        chat.updatedAt = now
        conversations[id] = chat
        if let index = traces.firstIndex(where: { $0.id == generation.requestID }) {
            traces[index].status = "cancelled"
            traces[index].completedAt = now
            traces[index].updatedAt = now
            traces[index].finishReason = "cancelled"
        }
        updateCounters(now)
    }

    private func startDownload(_ payload: [String: JSONValue], now: Double) throws -> DeckDownload {
        try requireOnline()
        guard let repository = Self.repositories.first(where: { $0.repo == payload["repo"]?.string }),
              repository.revision == payload["revision"]?.string,
              let option = repository.options.first(where: { $0.id == payload["option"]?.string }) else {
            throw conflict("Choose a model file from the current Hugging Face inventory.")
        }
        guard let destination = payload["destination"]?.string,
              destination == "both" || deck.disks.contains(where: { $0.id == destination }) else {
            throw conflict("Choose a machine that stores models, or both Sparks.")
        }
        let targets = destination == "both" ? ["head", "worker"] : [destination]
        if let existing = deck.downloads.first(where: { $0.repo == repository.repo && $0.option == option.id && $0.destinations == targets && !["failed", "cancelled"].contains($0.status) }) { return existing }
        guard targets.allSatisfy({ target in deck.disks.contains { $0.id == target && $0.online } }) else {
            throw conflict("The selected machine is offline.")
        }
        let download = DeckDownload(id: makeID(), repo: repository.repo, revision: repository.revision,
                                   name: option.label, format: option.format, files: repository.files.filter { option.files.contains($0.name) },
                                   total: option.size, destinations: targets, option: option.id, bytes: 0, speed: 150_000_000,
                                   file: option.files.first ?? "", status: "downloading", currentTarget: targets.first, createdAt: now,
                                   targets: Dictionary(uniqueKeysWithValues: targets.map { ($0, DownloadTarget(bytes: 0, status: "downloading", total: option.size)) }))
        deck.downloads.insert(download, at: 0)
        return download
    }

    private func startControl(_ kind: String, payload: [String: JSONValue], now: Double) throws -> DeckOperation {
        try requireOnline()
        let modelID = payload["model"]?.string ?? ""
        var lane: String?
        var host: String?
        if kind == "unload" && modelID.isEmpty {
            lane = ""
        } else if ["load", "unload", "remove-profile"].contains(kind) {
            let model = try requireModel(modelID)
            if kind == "remove-profile", !model.managed { throw conflict("Only profiles this server created can be removed here.") }
            lane = modelLane(model)
        }
        if kind == "configure" {
            if let parallel = payload["parallel"]?.number, !(1...16).contains(parallel) || parallel.rounded() != parallel {
                throw conflict("Choose from 1 to 16 parallel requests.")
            }
            if let images = payload["maxImages"]?.number, !(1...64).contains(images) || images.rounded() != images {
                throw conflict("Choose an image limit from 1 to 64 images in one prompt.")
            }
            if let loader = payload["loadFormat"]?.string, !["auto", "runai_streamer"].contains(loader) {
                throw conflict("Choose the default loader or the Run:ai streamer for a vLLM profile.")
            }
            if !modelID.isEmpty {
                let model = try requireModel(modelID)
                if model.engine == "ninfer" { try validateNInfer(payload, artifact: deck.artifacts.first { $0.id == model.artifactId }) }
                guard model.capabilities?.contextEditable == true else { throw conflict("This model has a fixed context window.") }
                guard let context = payload["context"]?.number, context.rounded() == context,
                      (512...Double(model.capabilities?.contextMax ?? model.context)).contains(context) else { throw conflict("Choose a context within this model’s supported window.") }
                if payload["parallel"] != nil, model.capabilities?.parallelEditable != true {
                    throw conflict("This qualified profile runs one request at a time.")
                }
                if payload["maxImages"] != nil, model.capabilities?.imagesEditable != true {
                    throw conflict("This profile’s image limit is set by its runtime.")
                }
                lane = modelLane(model)
            } else {
                let engine = payload["engine"]?.string ?? "llama.cpp"
                guard let artifact = deck.artifacts.first(where: { $0.id == payload["artifactId"]?.string }) else {
                    throw conflict("Downloaded model not found.")
                }
                guard ["llama.cpp", "vllm", "mlx", "ninfer"].contains(engine), libraryEngine(for: artifact.format) == engine else {
                    throw conflict("Choose llama.cpp for GGUF, vLLM for a safetensors snapshot, MLX for an MLX snapshot, or NInfer for a native artifact.")
                }
                if engine == "ninfer" { try validateNInfer(payload, artifact: artifact) }
                let machine = try profileHost(artifact, engine: engine, requested: payload["machine"]?.string)
                host = machine
                lane = laneID(of: machine)
                let context = payload["context"]?.number ?? 8192
                guard context.rounded() == context, (512...262_144).contains(context) else { throw conflict("Context must be between 512 and 262,144 tokens.") }
                let name = payload["name"]?.string ?? artifact.name
                guard (1...100).contains(name.trimmingCharacters(in: .whitespacesAndNewlines).count) else { throw conflict("Use a profile name of 1 to 100 characters.") }
            }
        }
        if kind == "delete-artifact" {
            let id = payload["artifactId"]?.string ?? ""
            guard deck.artifacts.contains(where: { $0.id == id }) else { throw conflict("Downloaded model not found.") }
            guard !deck.models.contains(where: { $0.artifactId == id }) else { throw conflict("Remove this model’s runtime profiles before deleting its files.") }
        }
        if kind == "delete-download" {
            guard let row = deck.downloads.first(where: { $0.id == payload["artifactId"]?.string }), ["paused", "cancelled", "failed"].contains(row.status) else {
                throw conflict("Stop the download before deleting its partial files.")
            }
        }
        if kind == "delete-storage" {
            let preview = try validatedDeletion(payload["token"]?.string, now: now)
            lane = preview.profiles.isEmpty ? nil : laneID(of: preview.destination)
        }
        // Controls still run one at a time across the fleet; each needs only its own machine free of requests.
        guard pendingControls.isEmpty else { throw conflict("Another model operation is already running. Wait for it to finish.") }
        if let lane, !(lane.isEmpty ? liveRequests : liveRequests(on: lane)).isEmpty {
            throw conflict(lane.isEmpty ? "A request is running. This operation needs every machine to itself; wait for it to finish."
                : "A request is running on \(laneName(lane)). This operation needs that machine to itself; wait for it to finish.")
        }
        if kind == "load" { try requireMemory(for: try requireModel(modelID), choice: payload["unloadChoice"], now: now) }
        let operation = DeckOperation(id: makeID(), kind: kind, model: modelID, status: "running", startedAt: now)
        deck.operations.insert(operation, at: 0)
        let loadDuration = scenario == "loading" ? 20.0 : 3.0
        pendingControls.append(Control(operationID: operation.id, completes: now + (kind == "load" ? loadDuration : 0.7), kind: kind, data: payload,
                                       lane: lane, host: host))
        deck.activeRequests = 1
        if kind == "load" { deck.loading = LoadProgress(model: modelID, fraction: 0, elapsedSeconds: 0, typicalSeconds: loadDuration, source: "demo") }
        return operation
    }

    /// A resident model holds its memory until the owner chooses to unload it, so a
    /// load that does not fit asks which models may go.
    private func requireMemory(for model: DeckModel, choice: JSONValue?, now: Double) throws {
        guard deck.residentModels, !deck.running.contains(model.id) else { return }
        let need = model.nodes == 2 ? model.memoryGiB / 2 : model.memoryGiB
        unloadTickets = unloadTickets.filter { $0.value == model.id || !$0.key.isEmpty }
        if let chosen = choice?.object, let token = chosen["token"]?.string, unloadTickets[token] == model.id {
            let unloading = Set(chosen["models"]?.array?.compactMap(\.string) ?? [])
            guard !unloading.isEmpty, unloading.isSubset(of: Set(deck.running)) else {
                throw conflict("The loaded models changed. Choose models to unload again.")
            }
            unloadTickets.removeValue(forKey: token)
            return
        }
        let machine = model.machine ?? "head"
        let available = availableGiB(on: machine)
        guard available < need else { return }
        // Only models resident on the same machine can make room there.
        let candidates = deck.running.compactMap { id in deck.models.first { $0.id == id && ($0.machine ?? "head") == machine } }
        guard !candidates.isEmpty else {
            throw conflict("This profile needs \(need.formatted(.number.precision(.fractionLength(1)))) GiB per machine, and no loaded model can be unloaded to make room. Choose a smaller profile.")
        }
        let token = String(repeating: "a", count: 24) + makeID()
        unloadTickets[token] = model.id
        let names = machine == "m3-ultra" ? ["M3 Ultra"] : machine == "dual-5090" ? ["Dual 5090"] : (0..<model.nodes).map { "Spark \($0 + 1)" }
        let machines = names.map { MemoryChoice.MachineNeed(name: $0, availableGiB: available, neededGiB: max(0, need - available)) }
        let plan = MemoryChoice(token: token, model: model.id, name: model.name, requiredGiB: need,
            machines: machines,
            models: candidates.map { MemoryChoice.Candidate(id: $0.id, name: $0.name, nodes: $0.nodes, machine: $0.machine, estimatedGiB: $0.memoryGiB) })
        throw DeckAPIError("Choose which loaded models to unload, then try again.", statusCode: 409, memoryChoice: plan)
    }

    private func advance(_ now: Double) {
        let elapsed = max(0, min(5, now - lastAdvance))
        lastAdvance = now
        deck.serverTime = now
        studio.advance(now)
        admitQueued(now)
        advanceLANRequests(now)
        for (id, generation) in generations {
            guard let trace = traces.first(where: { $0.id == generation.requestID }), trace.status != "queued" else { continue }
            guard var chat = conversations[id], let message = chat.messages.firstIndex(where: { $0.id == generation.requestID }) else { continue }
            let fraction = min(1, max(0, (now - generation.began) / generation.duration))
            let finished = fraction >= 1
            let outputFraction = max(0, (fraction - 0.12) / 0.88)
            chat.messages[message].content = String(generation.answer.prefix(Int(Double(generation.answer.count) * outputFraction)))
            chat.messages[message].reasoning = fraction > 0.08 ? "I’ll explain the app’s workflow clearly and keep the demo separate from live model activity." : ""
            chat.messages[message].status = finished ? (generation.shouldFail ? "failed" : "completed") : "running"
            if generation.shouldFail && finished {
                chat.messages[message].error = "This demo response was interrupted. Retry to generate a complete answer."
                chat.messages[message].content = "The demo connection was interrupted after this partial response."
            }
            chat.activeRequest = finished ? nil : generation.requestID
            chat.updatedAt = now
            conversations[id] = chat
            if let index = traces.firstIndex(where: { $0.id == generation.requestID }) {
                traces[index].status = finished ? (generation.shouldFail ? "failed" : "completed") : fraction < 0.12 ? "processing" : "generating"
                traces[index].updatedAt = now
                traces[index].completionTokens = Int(136 * outputFraction)
                traces[index].promptProgress = PromptProgress(total: 384, processed: min(384, Int(384 * fraction / 0.12)), cache: 128, time_ms: min(840, 840 * fraction / 0.12))
                if fraction >= 0.12 {
                    traces[index].ttftMs = 840
                    traces[index].decodeTps = Self.sampledRate(22.4, request: generation.requestID, at: now)
                    traces[index].promptTps = 457
                }
                if finished {
                    traces[index].completedAt = now
                    traces[index].finishReason = generation.shouldFail ? "error" : "stop"
                    traces[index].error = chat.messages[message].error
                }
            }
            if let index = traces.firstIndex(where: { $0.id == generation.requestID }) {
                traces[index].contextUsed = 384 + (traces[index].completionTokens ?? 0)
                traces[index].totalPromptTokens = traces[index].promptTokens
                traces[index].totalCompletionTokens = traces[index].completionTokens
                updateDetails(traces[index], reply: chat.messages[message].content, now: now)
            }
            if finished { generations.removeValue(forKey: id) }
        }
        for control in pendingControls where control.completes <= now { completeControl(control, now: now) }
        pendingControls.removeAll { $0.completes <= now }
        if let control = pendingControls.first(where: { $0.kind == "load" }),
           let operation = deck.operations.first(where: { $0.id == control.operationID }), var loading = deck.loading {
            // Compute outside deck's modify access: optional-chain writes otherwise
            // conflict with simultaneous reads of another property of this struct.
            loading.elapsedSeconds = now - operation.startedAt
            loading.fraction = min(0.98, loading.elapsedSeconds / loading.typicalSeconds)
            deck.loading = loading
        }
        if !deck.locked && deck.online {
            for index in deck.downloads.indices where deck.downloads[index].status == "downloading" {
                var row = deck.downloads[index]
                row.bytes = min(row.total, row.bytes + Int(elapsed * row.speed))
                let complete = row.bytes == row.total
                if complete {
                    row.status = "completed"
                    row.speed = 0
                    row.completedAt = now
                    if !deck.artifacts.contains(where: { $0.id == row.id }) {
                        deck.artifacts.insert(Artifact(id: row.id, repo: row.repo, revision: row.revision, name: row.name, format: row.format,
                            files: row.files, total: row.total, destinations: row.destinations, completedAt: now), at: 0)
                    }
                }
                let targetProgress = DownloadTarget(bytes: row.bytes, status: row.status, total: row.total)
                for target in row.destinations { row.targets[target] = targetProgress }
                deck.downloads[index] = row
            }
        }
        settlePower(now)
        updateCounters(now)
        for index in deck.disks.indices {
            let target = deck.disks[index].id
            let reserved = deck.downloads.filter { $0.destinations.contains(target) && !["completed", "failed", "cancelled"].contains($0.status) }.reduce(0) { $0 + max(0, $1.total - $1.bytes) }
            deck.disks[index].reserved = reserved
        }
        updateModelStatuses()
    }

    /// A queued request starts as soon as its model has a free sequence, in the
    /// order the requests arrived.
    private func admitQueued(_ now: Double) {
        let waiting = traces.enumerated()
            .filter { $0.element.status == "queued" }
            .sorted { $0.element.startedAt < $1.element.startedAt }
            .map(\.offset)
        for index in waiting {
            let trace = traces[index]
            guard let model = deck.models.first(where: { $0.id == trace.model }) else { continue }
            let busy = traces.filter { $0.model == trace.model && $0.completedAt == nil && $0.status != "queued" }.count
            guard busy < max(1, model.concurrency) else { continue }
            traces[index].status = deck.running.contains(trace.model) ? "processing" : "loading"
            traces[index].admittedAt = now
            traces[index].phaseStartedAt = now
            traces[index].queuedMs = (now - trace.startedAt) * 1000
            traces[index].updatedAt = now
            if let chatID = trace.chatId, generations[chatID]?.requestID == trace.id {
                generations[chatID]?.began = now
            }
            if let position = lanRequests.firstIndex(where: { $0.requestID == trace.id }) {
                lanRequests[position].admitted = now
            }
        }
    }

    private func advanceLANRequests(_ now: Double) {
        for request in lanRequests {
            guard let index = traces.firstIndex(where: { $0.id == request.requestID }),
                  traces[index].status != "queued", traces[index].completedAt == nil else { continue }
            let fraction = min(1, max(0, (now - request.admitted) / request.duration))
            let promptDone = min(1, fraction / 0.2)
            if request.measured {
                traces[index].promptProgress = PromptProgress(total: request.promptTokens,
                    processed: Int(Double(request.promptTokens) * promptDone), cache: 0,
                    time_ms: min(request.duration * 200, request.duration * 1000 * promptDone * 0.2))
            }
            traces[index].updatedAt = now
            if promptDone >= 1 {
                let outputFraction = max(0, (fraction - 0.2) / 0.8)
                traces[index].status = fraction >= 1 ? "completed" : "generating"
                traces[index].ttftMs = request.duration * 200
                traces[index].promptTps = Double(request.promptTokens) / (request.duration * 0.2)
                traces[index].decodeTps = Self.sampledRate(41.6, request: request.requestID, at: now)
                traces[index].completionTokens = Int(Double(request.outputTokens) * outputFraction)
                traces[index].totalCompletionTokens = traces[index].completionTokens
                traces[index].totalPromptTokens = request.promptTokens
                traces[index].contextUsed = request.promptTokens + (traces[index].completionTokens ?? 0)
                if fraction >= 1 {
                    traces[index].completedAt = now
                    traces[index].finishReason = "stop"
                }
            } else {
                traces[index].status = "processing"
                traces[index].promptTps = Double(request.promptTokens) / (request.duration * 0.2)
            }
            updateDetails(traces[index], reply: String(Self.lanReply.prefix(max(0, (traces[index].completionTokens ?? 0) * 4))), now: now)
        }
    }

    /// A decoder's measured rate wanders from one sample to the next, so the demo
    /// moves each request's fixed rate by up to 8% around it on every poll.
    private static func sampledRate(_ rate: Double, request: String, at now: Double) -> Double {
        let phase = Double(request.unicodeScalars.reduce(0) { $0 + $1.value } % 97)
        return rate * (1 + 0.05 * sin(now * 1.7 + phase) + 0.03 * sin(now * 4.3 + phase / 2))
    }

    /// Keeps the stored payload preview in step with what the request has produced.
    private func updateDetails(_ trace: RequestTrace, reply: String, now: Double) {
        guard var stored = details[trace.id], var round = stored.rounds.last else {
            if details[trace.id] == nil, let model = deck.models.first(where: { $0.id == trace.model }) {
                details[trace.id] = RequestDetails(previewBytes: 4_096, rounds: [RequestRound(number: 1,
                    endpoint: trace.endpoint ?? "/v1/chat/completions", method: "POST", engine: model.engine, stream: true,
                    httpStatus: 200, startedAt: trace.startedAt, completedAt: nil,
                    request: .object(["model": .string(model.id), "stream": .bool(true),
                                      "messages": .array([.object(["role": .string("user"), "content": .string("A request from a connected app on your network.")])])]),
                    response: nil, requestTruncated: false, responseTruncated: false, eventCount: 0, events: [])])
            }
            return
        }
        round.response = .object([
            "id": .string(trace.id),
            "object": .string("chat.completion"),
            "model": .string(trace.model),
            "choices": .array([.object(["index": .number(0),
                                        "message": .object(["role": .string("assistant"), "content": .string(reply)]),
                                        "finish_reason": trace.finishReason.map { JSONValue.string($0) } ?? .null])]),
            "usage": .object(["prompt_tokens": .number(Double(trace.promptTokens ?? 0)),
                              "completion_tokens": .number(Double(trace.completionTokens ?? 0))])
        ])
        round.completedAt = trace.completedAt
        round.eventCount = max(round.eventCount, (trace.completionTokens ?? 0) / 8)
        let tail = String(reply.suffix(48))
        round.events = tail.isEmpty ? [] : [RequestEvent(at: now, data: .object([
            "choices": .array([.object(["delta": .object(["content": .string(tail)])])])
        ]))]
        stored.rounds[stored.rounds.count - 1] = round
        details[trace.id] = stored
    }

    /// Admitted requests, waiting requests and the runtime counters the monitor reads.
    private func updateCounters(_ now: Double) {
        let live = liveRequests
        deck.activeRequests = live.filter { $0.status != "queued" }.count + pendingControls.count
        deck.queuedRequests = live.filter { $0.status == "queued" }.count
        deck.lanes = laneIDs.map { id in
            let rows = liveRequests(on: id)
            let control = controlHolding(id)
            return Lane(id: id, machines: id == "head" ? ["head", "worker"] : [id],
                        activeRequests: rows.filter { $0.status != "queued" }.count,
                        queuedRequests: rows.filter { $0.status == "queued" }.count,
                        held: control != nil, operation: control?.kind,
                        model: control?.data["model"]?.string.flatMap { $0.isEmpty ? nil : $0 })
        }
        deck.runtime = deck.running.compactMap { id -> RuntimeCounters? in
            guard let model = deck.models.first(where: { $0.id == id }) else { return nil }
            let rows = live.filter { $0.model == id }
            let processing = rows.filter { $0.status != "queued" }.count
            let generating = rows.filter { $0.status == "generating" }
            return RuntimeCounters(model: id, engine: model.engine, at: now, slotsTotal: max(1, model.concurrency),
                requestsProcessing: processing, requestsDeferred: rows.count - processing,
                busySlots: Double(processing),
                kvCacheUsage: min(1, 0.06 + Double(processing) * 0.14),
                kvCacheTokens: Double(rows.reduce(0) { $0 + ($1.contextUsed ?? 0) }),
                promptTps: rows.compactMap(\.promptTps).max(),
                decodeTps: generating.isEmpty ? nil : generating.compactMap(\.decodeTps).reduce(0, +))
        }
    }

    /// A finished request's stored preview, as the guard would have sealed it.
    private static func seededDetails(model: String, engine: String, started: Double, completed: Double, round: Int,
                                      prompt: String, reply: String, promptTokens: Int, completionTokens: Int) -> RequestDetails {
        let rounds = (1...round).map { number in
            RequestRound(number: number, endpoint: "/v1/chat/completions", method: "POST", engine: engine, stream: true,
                httpStatus: 200, startedAt: started, completedAt: completed,
                request: .object([
                    "model": .string(model), "stream": .bool(true), "temperature": .number(0.7), "top_p": .number(0.95),
                    "messages": .array([
                        .object(["role": .string("system"), "content": .string("")]),
                        .object(["role": .string("user"), "content": .string(prompt)])
                    ])
                ]),
                response: .object([
                    "id": .string("chatcmpl-demo"), "object": .string("chat.completion"), "model": .string(model),
                    "choices": .array([.object([
                        "index": .number(0),
                        "message": .object(["role": .string("assistant"), "content": .string(reply)]),
                        "finish_reason": .string("stop")
                    ])]),
                    "usage": .object(["prompt_tokens": .number(Double(promptTokens)),
                                      "completion_tokens": .number(Double(completionTokens))])
                ]),
                requestTruncated: false, responseTruncated: false, eventCount: completionTokens / 8,
                events: [RequestEvent(at: completed, data: .object([
                    "choices": .array([.object(["delta": .object(["content": .string(String(reply.suffix(40)))])])])
                ]))])
        }
        return RequestDetails(previewBytes: 4_096, rounds: rounds)
    }

    private static let lanReply = "The connected app is streaming a reply through the same server the phone uses. Nothing here reaches a real model: the offline demo produces this text locally so the monitor has something to measure. Each request keeps its own sequence, its own token counts and its own share of the context window, which is what the parallel setting on a profile controls."

    private func completeControl(_ control: Control, now: Double) {
        let payload = control.data
        let modelID = payload["model"]?.string ?? ""
        switch control.kind {
        case "load":
            for id in payload["unloadChoice"]?.object?["models"]?.array?.compactMap(\.string) ?? [] {
                deck.running.removeAll { $0 == id }
            }
            if !deck.running.contains(modelID) { deck.running.append(modelID) }
            deck.loading = nil
        case "unload":
            if modelID.isEmpty { deck.running = [] } else { deck.running.removeAll { $0 == modelID } }
        case "remove-profile":
            deck.running.removeAll { $0 == modelID }
            deck.models.removeAll { $0.id == modelID }
        case "delete-artifact":
            let id = payload["artifactId"]?.string ?? ""
            if let artifact = deck.artifacts.first(where: { $0.id == id }) {
                for index in deck.disks.indices where artifact.destinations.contains(deck.disks[index].id) {
                    let disk = deck.disks[index]
                    deck.disks[index].free = min(disk.total, disk.free + artifact.total)
                }
            }
            deck.artifacts.removeAll { $0.id == id }
            deck.downloads.removeAll { $0.id == id }
        case "delete-download": deck.downloads.removeAll { $0.id == payload["artifactId"]?.string }
        case "delete-storage":
            if let token = payload["token"]?.string, let snapshot = deletionPreviews.removeValue(forKey: token) {
                let preview = snapshot.preview
                if let artifactID = preview.artifactId {
                    deck.models.removeAll { preview.profiles.contains($0.id) }
                    if let index = deck.artifacts.firstIndex(where: { $0.id == artifactID }) {
                        deck.artifacts[index].destinations.removeAll { $0 == preview.destination }
                        if deck.artifacts[index].destinations.isEmpty { deck.artifacts.remove(at: index) }
                    }
                    if let index = deck.downloads.firstIndex(where: { $0.id == artifactID }) {
                        deck.downloads[index].destinations.removeAll { $0 == preview.destination }
                        deck.downloads[index].targets.removeValue(forKey: preview.destination)
                        if deck.downloads[index].destinations.isEmpty { deck.downloads.remove(at: index) }
                    }
                } else { removedExistingStorage.insert(preview.id) }
                if let index = deck.disks.firstIndex(where: { $0.id == preview.destination }) {
                    let disk = deck.disks[index]
                    deck.disks[index].free = min(disk.total, disk.free + preview.reclaimBytes)
                }
            }
        case "configure":
            // The guard unloads the models on the lane it changes; the other machines keep serving.
            let released = Set(deck.running.filter { id in
                control.lane == "" || deck.models.first { $0.id == id }.map { modelLane($0) } == control.lane
            })
            deck.running.removeAll { released.contains($0) }
            if let index = deck.models.firstIndex(where: { $0.id == modelID }) {
                if deck.models[index].managed {
                    deck.models[index].context = Int(payload["context"]?.number ?? Double(deck.models[index].context))
                    if let parallel = payload["parallel"]?.number { deck.models[index].concurrency = Int(parallel) }
                    if let settings = payload["ninfer"], let ninfer = try? JSONDecoder().decode(NInferSettings.self, from: JSONEncoder().encode(settings)) {
                        deck.models[index].runtimeSettings?.ninfer = ninfer
                    }
                    if let images = payload["maxImages"]?.number {
                        deck.models[index].capabilities?.maxImages = Int(images)
                        deck.models[index].runtimeSettings?.maxImages = Int(images)
                    }
                } else {
                    var profile = deck.models[index]
                    profile.id = "demo-personal-\(makeID())"
                    profile.name += ", personal context"
                    profile.context = Int(payload["context"]?.number ?? Double(profile.context))
                    profile.concurrency = Int(payload["parallel"]?.number ?? 4)
                    profile.managed = true
                    profile.capabilities?.contextMode = "update"
                    profile.capabilities?.parallelEditable = true
                    deck.models.append(profile)
                }
            } else if let artifact = deck.artifacts.first(where: { $0.id == payload["artifactId"]?.string }), let host = control.host {
                let engine = payload["engine"]?.string ?? "llama.cpp"
                let images = payload["maxImages"]?.number.map { Int($0) }
                let size = Double(artifact.total) / 1_073_741_824
                let ninfer = payload["ninfer"].flatMap { try? JSONDecoder().decode(NInferSettings.self, from: JSONEncoder().encode($0)) }
                deck.models.append(DeckModel(id: "demo-personal-\(makeID())", name: payload["name"]?.string ?? artifact.name,
                    context: Int(payload["context"]?.number ?? 8192), nodes: 1, machine: host,
                    concurrency: Int(payload["parallel"]?.number ?? 4), format: engine == "ninfer" ? "NInfer" : artifact.format.uppercased(), ttl: 0,
                    // A PC's llama.cpp maps the weights across its GPUs and system RAM.
                    memoryGiB: host != "head" && engine != "mlx" ? size * 1.05 + 4 : size + 2, diagnostic: true, status: "unloaded",
                    engine: engine, managed: true, artifactId: artifact.id,
                    defaults: GenerationSettings(temperature: 0.7, max_tokens: 2048, top_p: 1),
                    capabilities: ModelCapabilities(contextEditable: true, contextMax: 262_144,
                        contextNote: "Changing context unloads the model and keeps its model ID.", contextMode: "update",
                        parallelEditable: true, parallelMax: engine == "ninfer" ? 8 : nil,
                        speculationModes: engine == "ninfer" ? NInferSettings.modes(fileName: artifact.files.first?.name ?? "") : nil,
                        imagesEditable: images != nil, maxImages: images),
                    runtimeSettings: RuntimeSettings(cpu: payload["cpu"]?.bool ?? false,
                        memoryFraction: payload["memoryFraction"]?.number ?? 0.8, eager: payload["eager"]?.bool ?? false,
                        maxImages: images, loadFormat: payload["loadFormat"]?.string ?? "auto", ninfer: ninfer)))
            }
        default: break
        }
        if let index = deck.operations.firstIndex(where: { $0.id == control.operationID }) {
            deck.operations[index].status = "completed"
            deck.operations[index].completedAt = now
        }
    }

    private func updateModelStatuses() {
        let loadingID = deck.loading?.model
        let running = Set(deck.running)
        for index in deck.models.indices {
            let id = deck.models[index].id
            deck.models[index].status = loadingID == id ? "loading" : running.contains(id) ? "ready" : "unloaded"
        }
    }

    private func validatedDeletion(_ token: String?, now: Double) throws -> StorageDeletePreview {
        guard let token, let snapshot = deletionPreviews[token], snapshot.preview.expiresAt > now else {
            throw conflict("This deletion preview expired. Review the model again.")
        }
        let preview = snapshot.preview
        guard let current = storageItems().first(where: { $0.id == preview.id }), !current.protected else {
            throw conflict("This model is now protected or unavailable. Refresh storage.")
        }
        guard current == preview.item,
              deck.artifacts.first(where: { $0.id == preview.artifactId }) == snapshot.artifact else {
            throw conflict("The files or their profiles changed. Review deletion again.")
        }
        return preview
    }

    private func validateImages(_ value: JSONValue?) throws -> [JSONValue] {
        guard let value, value != .null else { return [] }
        guard case .array(let values) = value, values.count <= 4 else { throw conflict("Attach up to four images.") }
        for image in values {
            guard let fields = image.object, Set(fields.keys).isSubset(of: ["name", "dataUrl"]),
                  let name = fields["name"]?.string, (1...160).contains(name.count),
                  let dataURL = fields["dataUrl"]?.string, dataURL.utf8.count <= 1_024 * 1_024 * 4 / 3 + 100,
                  let comma = dataURL.firstIndex(of: ",") else { throw conflict("Each image must be at most 1 MB.") }
            let prefix = String(dataURL[..<comma])
            let types = ["data:image/jpeg;base64": "image/jpeg", "data:image/png;base64": "image/png", "data:image/webp;base64": "image/webp"]
            guard let expectedType = types[prefix], let data = Data(base64Encoded: String(dataURL[dataURL.index(after: comma)...])),
                  data.count <= 1_024 * 1_024,
                  let source = CGImageSourceCreateWithData(data as CFData, [kCGImageSourceShouldCache: false] as CFDictionary),
                  CGImageSourceGetCount(source) == 1,
                  let sourceType = CGImageSourceGetType(source), UTType(sourceType as String)?.preferredMIMEType == expectedType,
                  let properties = CGImageSourceCopyPropertiesAtIndex(source, 0, nil) as? [CFString: Any],
                  let width = properties[kCGImagePropertyPixelWidth] as? Int,
                  let height = properties[kCGImagePropertyPixelHeight] as? Int,
                  width > 0, height > 0, Double(width) * Double(height) <= 16_000_000,
                  CGImageSourceCreateImageAtIndex(source, 0, [kCGImageSourceShouldCache: false] as CFDictionary) != nil else {
                throw conflict("This image could not be read. Use a still image up to 16 megapixels and 1 MB.")
            }
        }
        return values
    }

    private func storageItems() -> [StorageItem] {
        let gib = 1_073_741_824
        var items = [
            StorageItem(id: "disk-dddd00000000000000000051", name: "Unused research model, demo copy", origin: "existing", destination: "head",
                bytes: 17 * gib, reclaimBytes: 17 * gib, profiles: [], protected: false, reason: ""),
            StorageItem(id: "disk-dddd00000000000000000052", name: "MiniMax protected runtime files", origin: "existing", destination: "head",
                bytes: 181 * gib, reclaimBytes: 181 * gib, profiles: ["demo-minimax-dual"], protected: true,
                reason: "Used by an existing runtime profile. Its files are protected.")
        ].filter { !removedExistingStorage.contains($0.id) }
        for artifact in deck.artifacts {
            for destination in artifact.destinations {
                let profiles = deck.models.filter { $0.artifactId == artifact.id && ($0.machine ?? "head") == destination }.map(\.id).sorted()
                items.append(StorageItem(id: "managed-\(artifact.id)-\(destination)", name: artifact.name, origin: "ownlight", destination: destination,
                    bytes: artifact.total, reclaimBytes: artifact.total, profiles: profiles, protected: false, reason: "", artifactId: artifact.id))
            }
        }
        return items.sorted { $0.reclaimBytes == $1.reclaimBytes ? $0.name < $1.name : $0.reclaimBytes > $1.reclaimBytes }
    }

    /// One page of the request monitor, ordered and filtered the way the guard's
    /// own page is: newest first, only rows written after `since`.
    private func requestPage(since: Double, session: String?, before: String?, now: Double) -> RequestsResponse {
        var rows = traces.filter { $0.updatedAt > since }
        if let session, !session.isEmpty { rows = rows.filter { $0.sessionId == session } }
        if let before, let separator = before.lastIndex(of: ":"),
           let stamp = Double(before[before.startIndex..<separator]) {
            let ident = String(before[before.index(after: separator)...])
            rows = rows.filter { $0.startedAt < stamp || ($0.startedAt == stamp && $0.id < ident) }
        }
        rows.sort { $0.startedAt == $1.startedAt ? $0.id > $1.id : $0.startedAt > $1.startedAt }
        var nextBefore: String?
        if since == 0, rows.count > 500 {
            rows = Array(rows.prefix(500))
            if let last = rows.last { nextBefore = "\(last.startedAt):\(last.id)" }
        }
        return RequestsResponse(requests: rows, retentionHours: 72, serverTime: now,
                                currentSessionId: currentSessionID, nextBefore: nextBefore)
    }

    private func sessionSummaries(now: Double) -> SessionsResponse {
        let summaries = sessions.map { session -> RequestSession in
            let rows = traces.filter { $0.sessionId == session.id }
            func mean(_ values: [Double]) -> Double? { values.isEmpty ? nil : values.reduce(0, +) / Double(values.count) }
            return RequestSession(
                id: session.id, name: session.name, startedAt: session.started, endedAt: session.ended,
                requestCount: rows.count,
                outputTokens: rows.reduce(0) { $0 + ($1.totalCompletionTokens ?? $1.completionTokens ?? 0) },
                inputTokens: rows.reduce(0) { $0 + ($1.totalPromptTokens ?? $1.promptTokens ?? 0) },
                missingOutputCounts: rows.filter { $0.completionTokens == nil }.count,
                errors: rows.filter { ["failed", "rejected"].contains($0.status) }.count,
                activeRequests: rows.filter { $0.completedAt == nil }.count,
                averageDurationMs: mean(rows.compactMap { row in row.completedAt.map { ($0 - row.startedAt) * 1000 } }),
                averageTtftMs: mean(rows.compactMap(\.ttftMs)),
                averageQueuedMs: mean(rows.compactMap(\.queuedMs)),
                averageDecodeTps: mean(rows.filter { $0.decodeTpsEstimated != true }.compactMap(\.decodeTps)),
                averagePromptTps: mean(rows.compactMap(\.promptTps)))
        }
        return SessionsResponse(sessions: summaries.sorted { $0.startedAt > $1.startedAt }, serverTime: now)
    }

    /// Maximum settings for a downloaded checkpoint, computed from the same
    /// arithmetic the guard uses: a runtime budget minus weights, divided by the
    /// cache one token costs.
    private func tuning(artifactID: String) throws -> Tuning {
        guard let artifact = deck.artifacts.first(where: { $0.id == artifactID }) else {
            throw conflict("Download this model to Spark 1 before measuring its maximum settings.")
        }
        if artifact.format == "mlx" {
            throw conflict("Automatic settings are not available for MLX profiles yet. Choose context and parallel requests by hand.")
        }
        guard artifact.destinations.contains("head") else {
            throw conflict("Automatic settings are computed for the Sparks, and this model is not on Spark 1. Choose context and parallel requests by hand.")
        }
        let gib = 1_073_741_824.0
        let engine = libraryEngine(for: artifact.format)
        let machines = Double(artifact.total) / gib > 105 ? 2 : 1
        let weights = Double(artifact.total) / gib / Double(machines)
        let machineGiB = 121.0
        let runtimeGiB = (machineGiB * 0.86).rounded() 
        let perToken = 163_840.0 / gib
        let budget = max(0, runtimeGiB - weights - 6)
        var parallel = 4
        var context = min(262_144, Int(budget / perToken / Double(parallel)) / 1024 * 1024)
        while context < 16_384 && parallel > 1 {
            parallel /= 2
            context = min(262_144, Int(budget / perToken / Double(parallel)) / 1024 * 1024)
        }
        context = max(4_096, context)
        let vision = engine == "vllm" && (artifact.name.localizedCaseInsensitiveContains("vision")
            || deck.models.contains { $0.artifactId == artifact.id && $0.capabilities?.vision == true })
        var settings = TunedSettings(context: context, parallel: parallel)
        var limits: [String: [Double]] = ["context": [4_096, 262_144], "parallel": [1, 16]]
        if engine == "vllm" {
            settings.memoryFraction = 0.86
            settings.loadFormat = weights >= 40 ? "runai_streamer" : "auto"
            limits["memoryFraction"] = [0.10, 0.90]
            if vision {
                settings.maxImages = 16
                limits["maxImages"] = [1, 64]
            }
        }
        let facts = TuningFacts(weightsGiBPerMachine: (weights * 10).rounded() / 10, machineGiB: machineGiB,
            runtimeGiB: runtimeGiB, freeGiBNow: availableGiB, kvBytesPerToken: 163_840,
            kvCacheGiB: ((Double(context * parallel) * perToken) * 10).rounded() / 10, contextCeiling: 262_144,
            machines: machines, architecture: engine == "vllm" ? "qwen3" : "llama", quantization: engine == "vllm" ? "nvfp4" : "GGUF",
            attentionLayers: 64, kvHeads: 8, headDim: 128)
        let reviewed = tunedArtifacts.contains(artifactID)
        tunedArtifacts.insert(artifactID)
        return Tuning(engine: engine, machines: machines, facts: facts, limits: limits, computed: settings,
            settings: settings, reviewed: reviewed, reviewing: !reviewed,
            note: reviewed ? "Reviewed for this demo fixture. On your own fleet the review reads the checkpoint’s own attention shape." : nil)
    }

    /// Memory the head Spark still has once the resident models are counted.
    private var availableGiB: Double { availableGiB(on: "head") }

    /// The same for any machine: the M3 Ultra has 256 GiB, each Spark 121, and the
    /// PC 127.6, its GPU memory and system RAM together, which the guard admits against.
    private func availableGiB(on machine: String) -> Double {
        let resident = deck.running.compactMap { id in deck.models.first { $0.id == id && ($0.machine ?? "head") == machine }?.memoryGiB }
        let capacity: Double = machine == "m3-ultra" ? 256 : machine == "dual-5090" ? 127.6 : 121
        return max(0, capacity - resident.reduce(0, +))
    }

    /// The guard's NInfer checks (deck_ninfer.py and the profile's parallel ceiling), with its texts.
    private func validateNInfer(_ payload: [String: JSONValue], artifact: Artifact?) throws {
        if let parallel = payload["parallel"]?.number, parallel > 8 { throw conflict("NInfer supports 1 to 8 parallel requests.") }
        guard let value = payload["ninfer"], value != .null else { return }
        let draft = NInferSettings.draft(fileName: artifact?.files.first?.name ?? "")
        let defaults = try JSONValue.encoded(NInferSettings.defaults(fileName: artifact?.files.first?.name ?? "")).object ?? [:]
        guard let fields = value.object, Set(fields.keys).isSubset(of: Set(defaults.keys)) else {
            throw conflict("Use the supported NInfer runtime settings.")
        }
        let settings = defaults.merging(fields) { _, new in new }
        for (key, low, high) in [("device", 0.0, 31.0), ("draftTokens", 1, 15), ("prefillChunk", 128, 8192),
                                 ("hostKvMiB", 0, 32_768), ("deviceStateSlots", 0, 8), ("hostStateSlots", 0, 32)] {
            guard let number = settings[key]?.number, number.rounded() == number, (low...high).contains(number) else {
                throw conflict("NInfer \(key) must be a whole number from \(Int(low)) to \(Int(high)).")
            }
        }
        for key in ["vision", "preserveThinking", "cudaGraphs", "prefixReuse", "draftHead"] where settings[key]?.bool == nil {
            throw conflict("NInfer \(key) must be on or off.")
        }
        guard let speculation = settings["speculation"]?.string, (["none", "mtp"] + (draft == "mtp" ? [] : [draft])).contains(speculation) else {
            throw conflict("This artifact does not include the selected speculative decoder.")
        }
        if speculation == "mtp", (settings["draftTokens"]?.number ?? 0) > 5 { throw conflict("MTP supports 1 to 5 draft tokens.") }
        guard let format = settings["kvDtype"]?.string, NInferSettings.kvFormats.contains(format) else {
            throw conflict("Choose BF16, INT8, FP8, NVFP4 or K8V4 for the KV cache.")
        }
        let capacity = settings["kvCapacity"]
        guard capacity == "auto" || capacity?.number.map({ $0.rounded() == $0 && (512...262_144).contains($0) }) == true else {
            throw conflict("KV capacity must be automatic or 512 to 262,144 tokens.")
        }
    }

    /// The guard builds an MLX profile on a Mac that holds the copy, an NInfer
    /// profile on a Windows PC that holds it, a llama.cpp profile on Spark 1 or else
    /// on a Windows PC that holds it, and a vLLM profile on Spark 1.
    private func profileHost(_ artifact: Artifact, engine: String, requested: String?) throws -> String {
        func kind(_ id: String) -> String? { deck.machines.first { $0.id == id }?.kind }
        if engine == "ninfer" {
            let holders = artifact.destinations.filter { kind($0) == "windows-pc" }
            guard let machine = requested ?? holders.first, holders.contains(machine) else {
                throw conflict("Download this NInfer artifact to a Windows PC with the NInfer adapter installed.")
            }
            return machine
        }
        if engine == "mlx" {
            guard let mac = artifact.destinations.first(where: { kind($0) == "mac-studio" }) else {
                let labels = deck.machines.filter { $0.standalone == true }.compactMap(\.label).map { "the " + $0 }
                throw conflict("Download this model to " + labels.joined(separator: " or ") + " before creating an MLX profile.")
            }
            return mac
        }
        if artifact.destinations.contains("head") { return "head" }
        if engine == "llama.cpp", let host = artifact.destinations.first(where: { ["mac-studio", "windows-pc"].contains(kind($0)) }) { return host }
        let others = engine == "llama.cpp" && deck.machines.contains { ["mac-studio", "windows-pc"].contains($0.kind) }
        throw conflict("Download this model to the head Spark" + (others ? " or a Mac Studio or Windows PC" : "") + " before creating a profile.")
    }

    private static func lanTrace(_ request: LANRequest, model: DeckModel, session: String,
                                 now: Double, admitted: Bool) -> RequestTrace {
        RequestTrace(id: request.requestID, model: request.model, source: "personal",
            status: admitted ? "processing" : "queued",
            startedAt: request.began, updatedAt: now, cold: false, promptTokens: request.promptTokens,
            completionTokens: 0,
            promptProgress: request.measured ? PromptProgress(total: request.promptTokens, processed: 0, cache: 0, time_ms: 0) : nil,
            sessionId: session, promptProgressSource: request.measured ? "stream" : "calibrating",
            endpoint: "/v1/chat/completions",
            method: "POST", api: "Chat completions", engine: model.engine, stream: true,
            httpStatus: 200, round: 1, phaseStartedAt: request.began, detailsAvailable: true,
            queuedAt: request.began, admittedAt: admitted ? request.admitted : nil, queuedMs: admitted ? 0 : nil,
            contextTotal: model.context, contextUsed: request.promptTokens, cacheTokens: 0)
    }

    private func makeID() -> String { defer { nextID += 1 }; return String(format: "dddd%020x", nextID) }
    private func encode<T: Encodable>(_ value: T) throws -> Data { try JSONEncoder().encode(value) }
    private func conflict(_ message: String) -> DeckAPIError { DeckAPIError(message, statusCode: 409) }

    private static var repositories: [HubRepository] {
        let revision = String(repeating: "d", count: 40)
        let definitions: [(String, String, String, Int)] = [
            ("demo-lab/Qwen-3.5-4B-GGUF", "Qwen-3.5-4B-Q4_K_M.gguf", "gguf", 2_684_354_560),
            ("demo-lab/Llama-3.2-3B-Instruct-GGUF", "Llama-3.2-3B-Instruct-Q4_K_M.gguf", "gguf", 2_147_483_648),
            ("demo-lab/MiniMax-Reasoning-Safetensors", "model-00001-of-00002.safetensors", "safetensors", 8_589_934_592),
            ("demo-lab/Qwen-Vision-MLX-4bit", "model-00001-of-00002.safetensors", "mlx", 6_442_450_944),
            ("demo-lab/Qwen3.6-27B-NInfer", "qwen3_6_27b.ninfer", "ninfer", 17_179_869_184)
        ]
        return definitions.enumerated().map { index, item in
            let file = ModelFile(name: item.1, size: item.3, sha256: String(repeating: "d", count: 64))
            let summary = HubModel(id: item.0, downloads: 184_230 - index * 51_000, likes: 624 - index * 123,
                                   gated: false, private: false, pipeline: "text-generation", formats: [item.2], license: "apache-2.0")
            let single = item.2 == "gguf" || item.2 == "ninfer"
            let options = [DownloadOption(id: single ? item.1 : "snapshot",
                                          label: single ? item.1 : item.2 == "mlx" ? "MLX weights, tokenizer and configuration" : "Safetensors with tokenizer and configuration",
                                          format: item.2, size: file.size, fileCount: 1, files: [file.name])]
            guard index == 0 else { return HubRepository(repo: item.0, revision: revision, summary: summary, options: options, files: [file]) }
            // The first repository also ships a vision projector, offered paired with the weights.
            let projector = ModelFile(name: "mmproj-Qwen-3.5-4B-f16.gguf", size: 671_088_640, sha256: String(repeating: "e", count: 64))
            let paired = DownloadOption(id: item.1 + "::vision:" + projector.name, label: item.1 + " + " + projector.name, format: "gguf",
                                        size: file.size + projector.size, fileCount: 2, files: [file.name, projector.name])
            return HubRepository(repo: item.0, revision: revision, summary: summary, options: options + [paired], files: [file, projector])
        }
    }

    private static func fixtures(scenario: String) -> (DeckState, [String: DeckChat], [RequestTrace], [DemoSession]) {
        let now = Date().timeIntervalSince1970
        let gib = 1_073_741_824
        let long = scenario == "long-text"
        let offline = scenario == "offline"
        let asleep = offline || scenario == "asleep"
        let capabilities = ModelCapabilities(effortLevels: ["low", "medium", "high"], thinking: true, contextEditable: true,
            contextMax: 262_144, contextNote: "Creates a separate personal profile. The qualified profile keeps its original window.",
            contextMode: "clone", reasoningFormat: "template", thinkingKey: "enable_thinking", vision: true, tools: true,
            maxImages: 4)
        let models = [
            DeckModel(id: "demo-qwen-32b", name: long ? "Qwen 3.5 32B, vision and reasoning, experimental personal profile with an intentionally very long descriptive name" : "Qwen 3.5 32B",
                context: 131_072, nodes: 1, concurrency: 4, format: "GGUF Q4_K_M", ttl: 0, memoryGiB: 23.8, status: "ready", engine: "llama.cpp", managed: false,
                defaults: GenerationSettings(temperature: 0.7, max_tokens: 4096, top_p: 0.95, reasoning_effort: "medium", thinking: true), capabilities: capabilities),
            DeckModel(id: "demo-minimax-dual", name: "MiniMax M2.5, Spark pair", context: 196_608, nodes: 2, concurrency: 1, format: "GGUF Q6_K", ttl: 0, memoryGiB: 90.7,
                status: "unloaded", engine: "llama.cpp", managed: false, defaults: GenerationSettings(temperature: 0.7, max_tokens: 4096, top_p: 1),
                capabilities: ModelCapabilities(contextEditable: false, contextMax: 196_608,
                    contextNote: "This profile uses a qualified custom launcher with a fixed context window.", tools: true)),
            DeckModel(id: "demo-deepseek-reasoning", name: "DeepSeek, long context reasoning", context: 1_048_576, nodes: 2, concurrency: 1, format: "NVFP4", ttl: 0, memoryGiB: 101,
                status: "unloaded", engine: "vllm", managed: false, defaults: GenerationSettings(temperature: 0.7, max_tokens: 8192, top_p: 1, reasoning_effort: "high", thinking: true),
                capabilities: ModelCapabilities(effortLevels: ["low", "high", "max"], thinking: true, contextMax: 1_048_576,
                    contextNote: "This qualified one-million-token profile permits one request at a time.", reasoningFormat: "top-level", thinkingKey: "enable_thinking")),
            DeckModel(id: "demo-personal-vision", name: "Qwen Vision, personal 32K", context: 32_768, nodes: 1, concurrency: 4, format: "GGUF", ttl: 0, memoryGiB: 7.2, diagnostic: true,
                status: "unloaded", engine: "llama.cpp", managed: true, artifactId: "dddd00000000000000000001",
                defaults: GenerationSettings(temperature: 0.6, max_tokens: 2048, top_p: 0.9),
                capabilities: ModelCapabilities(thinking: true, contextEditable: true, contextMax: 131_072,
                    contextNote: "Changing context unloads the model and keeps its model ID.", contextMode: "update", vision: true, tools: true,
                    parallelEditable: true, maxImages: 4),
                runtimeSettings: RuntimeSettings(cpu: false, memoryFraction: 0.8, eager: false, maxImages: 4, loadFormat: "auto")),
            DeckModel(id: "demo-personal-coder", name: "Qwen3 VL 32B, personal", context: 131_072, nodes: 1, concurrency: 4, format: "Safetensors", ttl: 0, memoryGiB: 105, diagnostic: true,
                status: "unloaded", engine: "vllm", managed: true, artifactId: "dddd00000000000000000003",
                defaults: GenerationSettings(temperature: 0.7, max_tokens: 8192, top_p: 1),
                capabilities: ModelCapabilities(effortLevels: ["low", "medium", "high"], contextEditable: true, contextMax: 131_072,
                    contextNote: "Changing context reloads the model and keeps its model ID.", contextMode: "update", vision: true, tools: true,
                    parallelEditable: true, imagesEditable: true, maxImages: 4),
                runtimeSettings: RuntimeSettings(cpu: false, memoryFraction: 0.8, eager: false, maxImages: 4, loadFormat: "runai_streamer")),
            DeckModel(id: "demo-cpu-diagnostic", name: "Tiny CPU diagnostic", context: 4096, nodes: 1, concurrency: 1, format: "GGUF", ttl: 120, memoryGiB: 0.4, diagnostic: true,
                status: "unloaded", engine: "llama.cpp", managed: false, defaults: GenerationSettings(temperature: 0.7, max_tokens: 512, top_p: 1),
                capabilities: ModelCapabilities(contextEditable: true, contextMax: 4096, contextNote: "An explicitly labeled diagnostic fixture.", contextMode: "clone")),
            DeckModel(id: "demo-mlx-qwen", name: "Qwen3.8 Flash Next MLX (M3 Ultra)", context: 262_144, nodes: 1, machine: "m3-ultra", concurrency: 4, format: "MLX", ttl: 0,
                memoryGiB: 178.2, diagnostic: true, status: "unloaded", engine: "mlx", managed: true, artifactId: "dddd00000000000000000004",
                defaults: GenerationSettings(temperature: 0.7, max_tokens: 8192, top_p: 0.95),
                capabilities: ModelCapabilities(effortLevels: ["low", "medium", "xhigh"], thinking: true, contextEditable: true, contextMax: 262_144,
                    contextNote: "Changing context unloads the model and keeps its model ID.", contextMode: "update", reasoningFormat: "top-level",
                    thinkingKey: "enable_thinking", vision: true, tools: true, parallelEditable: true, maxImages: 4),
                runtimeSettings: RuntimeSettings(cpu: false, memoryFraction: 0.8, eager: false, maxImages: 4, loadFormat: "auto")),
            DeckModel(id: "demo-pc-coder", name: "Qwen Coder 30B, Q4_K_M", context: 65_536, nodes: 1, machine: "dual-5090", concurrency: 2, format: "GGUF", ttl: 0,
                memoryGiB: 22.9, diagnostic: true, status: "unloaded", engine: "llama.cpp", managed: true, artifactId: "dddd00000000000000000005",
                defaults: GenerationSettings(temperature: 0.7, max_tokens: 4096, top_p: 0.95),
                capabilities: ModelCapabilities(contextEditable: true, contextMax: 262_144,
                    contextNote: "Changing context unloads the model and keeps its model ID.", contextMode: "update", tools: true,
                    parallelEditable: true),
                runtimeSettings: RuntimeSettings(cpu: false, eager: false, loadFormat: "auto")),
            DeckModel(id: "demo-pc-ninfer", name: "Qwen3.8 27B NVFP4, NInfer", context: 131_072, nodes: 1, machine: "dual-5090", concurrency: 2,
                format: "NInfer", ttl: 0, memoryGiB: 27.4, diagnostic: true, status: "unloaded", engine: "ninfer", managed: true,
                artifactId: "dddd00000000000000000006", defaults: GenerationSettings(temperature: 0.7, max_tokens: 8192, top_p: 0.95),
                capabilities: ModelCapabilities(effortLevels: ["low", "medium", "high", "xhigh"], thinking: true, contextEditable: true,
                    contextMax: 262_144, contextNote: "Changing context unloads the model and keeps its model ID.", contextMode: "update",
                    vision: true, tools: true, toolParser: "ninfer", parallelEditable: true, parallelMax: 8,
                    speculationModes: ["none", "mtp", "dflash2"], maxImages: 4),
                runtimeSettings: RuntimeSettings(cpu: false, eager: false, loadFormat: "auto",
                    ninfer: .defaults(fileName: "qwen3_8_27b_nvfp4.ninfer", device: 1)))
        ]
        let files = [ModelFile(name: "Qwen-Vision-4B-Q4_K_M.gguf", size: 3 * gib, sha256: String(repeating: "d", count: 64)),
                     ModelFile(name: "mmproj-Qwen-Vision-f16.gguf", size: gib / 2, sha256: String(repeating: "e", count: 64))]
        let artifacts = [
            Artifact(id: "dddd00000000000000000001", repo: "demo-lab/Qwen-Vision-4B-GGUF", revision: String(repeating: "d", count: 40),
                     name: long ? "Qwen-Vision-4B-Instruct-Q4_K_M-00001-of-00003.gguf with mmproj-Qwen-Vision-4B-High-Resolution-f16.gguf for vision" : "Qwen Vision 4B, Q4_K_M with projector",
                     format: "gguf", files: files, total: files.reduce(0) { $0 + $1.size }, destinations: ["head", "worker"], completedAt: now - 86_400),
            Artifact(id: "dddd00000000000000000002", repo: "demo-lab/Unused-Tiny-Model-GGUF", revision: String(repeating: "e", count: 40),
                     name: "Tiny model, unused demo files", format: "gguf", files: [ModelFile(name: "tiny-demo-q4.gguf", size: gib / 3)],
                     total: gib / 3, destinations: ["head"], completedAt: now - 7_200),
            Artifact(id: "dddd00000000000000000003", repo: "demo-lab/Qwen3-VL-32B-Safetensors", revision: String(repeating: "c", count: 40),
                     name: "Qwen3 VL 32B, safetensors snapshot", format: "safetensors",
                     files: [ModelFile(name: "model-00001-of-00005.safetensors", size: 13 * gib)], total: 64 * gib,
                     destinations: ["head"], completedAt: now - 172_800),
            Artifact(id: "dddd00000000000000000004", repo: "demo-lab/Qwen3.8-Flash-Next-MLX", revision: String(repeating: "b", count: 40),
                     name: "MLX weights, tokenizer and configuration", format: "mlx",
                     files: [ModelFile(name: "model-00001-of-00035.safetensors", size: 5 * gib)], total: 162 * gib,
                     destinations: ["m3-ultra"], completedAt: now - 3_600),
            Artifact(id: "dddd00000000000000000005", repo: "demo-lab/Qwen-Coder-30B-GGUF", revision: String(repeating: "a", count: 40),
                     name: "Qwen Coder 30B, Q4_K_M", format: "gguf",
                     files: [ModelFile(name: "Qwen-Coder-30B-Q4_K_M.gguf", size: 18 * gib, sha256: String(repeating: "d", count: 64))],
                     total: 18 * gib, destinations: ["dual-5090"], completedAt: now - 1_800),
            Artifact(id: "dddd00000000000000000006", repo: "demo-lab/Qwen3.8-27B-NVFP4-NInfer", revision: String(repeating: "9", count: 40),
                     name: "qwen3_8_27b_nvfp4.ninfer", format: "ninfer",
                     files: [ModelFile(name: "qwen3_8_27b_nvfp4.ninfer", size: 21 * gib, sha256: String(repeating: "d", count: 64))],
                     total: 21 * gib, destinations: ["dual-5090"], completedAt: now - 900),
            Artifact(id: "dddd00000000000000000007", repo: "demo-lab/Gemma-3-27B-GGUF", revision: String(repeating: "8", count: 40),
                     name: "Gemma 3 27B, Q6_K", format: "gguf",
                     files: [ModelFile(name: "gemma-3-27b-Q6_K.gguf", size: 22 * gib, sha256: String(repeating: "d", count: 64))],
                     total: 22 * gib, destinations: ["m3-ultra"], completedAt: now - 600)
        ]
        let downloads: [DeckDownload] = [
            DeckDownload(id: "dddd00000000000000000021", repo: "demo-lab/Llama-3.3-70B-GGUF", revision: String(repeating: "f", count: 40),
                name: long ? "Llama-3.3-70B-Instruct-Research-Edition-Q4_K_M-00001-of-00005.gguf — deliberately long download file label" : "Llama 3.3 70B, Q4_K_M",
                format: "gguf", files: [ModelFile(name: "Llama-3.3-70B-Q4_K_M.gguf", size: 42 * gib)], total: 42 * gib, destinations: ["head", "worker"],
                option: "Llama-3.3-70B-Q4_K_M.gguf", bytes: 17 * gib, speed: 145_000_000, file: "Llama-3.3-70B-Q4_K_M.gguf", status: "downloading",
                currentTarget: "head", createdAt: now - 400, targets: ["head": DownloadTarget(bytes: 17 * gib, status: "downloading", total: 42 * gib), "worker": DownloadTarget(bytes: 0, status: "queued", total: 42 * gib)]),
            DeckDownload(id: "dddd00000000000000000022", repo: "demo-lab/Qwen-Coder-7B-GGUF", revision: String(repeating: "a", count: 40), name: "Qwen Coder 7B, Q8_0",
                format: "gguf", files: [ModelFile(name: "Qwen-Coder-7B-Q8_0.gguf", size: 8 * gib)], total: 8 * gib, destinations: ["head"], option: "Qwen-Coder-7B-Q8_0.gguf",
                bytes: 3 * gib, speed: 0, file: "Qwen-Coder-7B-Q8_0.gguf", status: "paused", intent: "pause", currentTarget: "head", createdAt: now - 800,
                targets: ["head": DownloadTarget(bytes: 3 * gib, status: "paused", total: 8 * gib)]),
            DeckDownload(id: "dddd00000000000000000023", repo: "demo-lab/Research-Model-Safetensors", revision: String(repeating: "b", count: 40), name: "Research model, safetensors",
                format: "safetensors", files: [ModelFile(name: "model-00001-of-00003.safetensors", size: 12 * gib)], total: 12 * gib, destinations: ["worker"], option: "snapshot",
                bytes: gib, speed: 0, file: "model-00001-of-00003.safetensors", status: "failed", error: "The demo download connection ended. Resume to retry from the verified files.",
                currentTarget: "worker", createdAt: now - 1200, targets: ["worker": DownloadTarget(bytes: gib, status: "failed", total: 12 * gib)])
        ]
        let chat = DeckChat(id: "dddd00000000000000000011", title: long ? "A long conversation title about planning a thoughtful local AI development workflow across two DGX Spark systems" : "A workspace that goes with you",
            model: "demo-qwen-32b", createdAt: now - 3_600, updatedAt: now - 3_500,
            messages: [ChatMessage(id: "demo-message-1", role: "user", content: "How can I use \(Brand.name) from my iPhone?", createdAt: now - 3_600),
                ChatMessage(id: "demo-message-2", role: "assistant", content: "Your models stay on your own machines. \(Brand.name) gives you a native workspace to chat, explore models and manage downloads from your iPhone.\n\nStart with a model from your library, then send a message. Open Activity to see timing and token metrics, or Discover to browse model files.\n\nYou’re exploring an offline demo. Nothing here contacts your machines.",
                    reasoning: "Keep the explanation focused on the phone workflow and make the demo boundary clear.", status: "completed", createdAt: now - 3_599, requestId: "dddd00000000000000000031", model: "demo-qwen-32b")],
            parameters: GenerationSettings(temperature: 0.7, max_tokens: 4096, top_p: 0.95, system: ""))
        let earlier = DemoSession(id: "dddd00000000000000000061", name: "Imported history", started: now - 7_400, ended: now - 7_000)
        let open = DemoSession(id: "dddd00000000000000000062", name: "Session 2", started: now - 7_000, ended: nil)
        let traces = [
            RequestTrace(id: "dddd00000000000000000031", model: "demo-qwen-32b", source: "ownlight", status: "completed", startedAt: now - 3_600,
                updatedAt: now - 3_592, completedAt: now - 3_592, cold: false, promptTokens: 384, completionTokens: 158,
                ttftMs: 840, decodeTps: 22.4, promptTps: 457, promptProgress: PromptProgress(total: 384, processed: 384, cache: 128, time_ms: 840),
                finishReason: "stop", chatId: chat.id, sessionId: open.id, promptProgressSource: "stream",
                endpoint: "/v1/chat/completions", method: "POST", api: "Chat completions", engine: "llama.cpp", stream: true, httpStatus: 200,
                round: 1, generatedChunks: 158, responseBytes: 4_318, detailsAvailable: true, queuedMs: 0,
                contextTotal: 131_072, contextUsed: 542, cacheTokens: 128),
            RequestTrace(id: "dddd00000000000000000033", model: "demo-qwen-32b", source: "personal", status: "completed", startedAt: now - 2_400,
                updatedAt: now - 2_361, completedAt: now - 2_361, cold: false, promptTokens: 12_480, completionTokens: 1_902,
                ttftMs: 2_960, decodeTps: 48.8, promptTps: 4_216, promptProgress: PromptProgress(total: 12_480, processed: 12_480, cache: 3_072, time_ms: 2_960),
                finishReason: "stop", sessionId: open.id, totalPromptTokens: 24_960, totalCompletionTokens: 2_310,
                promptProgressSource: "counters", endpoint: "/v1/chat/completions", method: "POST", api: "Chat completions",
                engine: "llama.cpp", stream: true, httpStatus: 200, round: 2, generatedChunks: 1_902, responseBytes: 51_204,
                detailsAvailable: true, queuedMs: 1_180, contextTotal: 131_072, contextUsed: 14_382, cacheTokens: 3_072,
                decodeTpsEstimated: true),
            RequestTrace(id: "dddd00000000000000000032", model: "demo-minimax-dual", source: "gateway", status: "failed", startedAt: now - 7_200,
                updatedAt: now - 7_180, completedAt: now - 7_180, cold: true,
                error: long ? "The diagnostic request exceeded this fixture’s configured context window. Shorten the prompt, lower the requested output or choose a profile with a larger context window before retrying." : "The demo request exceeded its context window. Shorten the prompt before retrying.",
                sessionId: earlier.id, endpoint: "/v1/chat/completions", method: "POST", api: "Chat completions",
                engine: "llama.cpp", stream: true, httpStatus: 409, round: 1, contextTotal: 196_608)
        ]
        let state = DeckState(online: !offline, serverTime: now, locked: scenario == "locked",
            lockReason: scenario == "locked" ? "Cleanup needs attention. Model changes remain locked until recovery succeeds." : "",
            maintenance: scenario == "locked",
            machines: [Machine(id: "spark-1", name: "DGX Spark 1", role: "Head", online: !offline, memoryTotalGiB: 128, memoryUsedGiB: 34.6, memoryAvailableGiB: 93.4, gpuUtilization: 12, temperature: 51, powerWatts: 138, fabricMbps: 200_000),
                       Machine(id: "spark-2", name: "DGX Spark 2", role: "Worker", online: !offline, memoryTotalGiB: 128, memoryUsedGiB: 9.7, memoryAvailableGiB: 118.3, gpuUtilization: 0, temperature: 43, powerWatts: 61, fabricMbps: 200_000),
                       Machine(id: "m3-ultra", name: "Mac Studio M3 Ultra", role: "Standalone", online: !offline, label: "M3 Ultra", kind: "mac-studio", standalone: true, engines: ["mlx", "llama.cpp"], memoryTotalGiB: 256, memoryAvailableGiB: 231.4),
                       Machine(id: "dual-5090", name: "Dual RTX 5090 desktop", role: "Standalone", online: !asleep, label: "Dual 5090",
                               kind: "windows-pc", standalone: true, engines: ["llama.cpp", "ninfer"],
                               power: MachinePower(control: true, state: asleep ? "asleep" : "awake", since: now),
                               // A sleeping machine sends its identity only, as the guard reports it.
                               memoryTotalGiB: asleep ? nil : 127.6, memoryAvailableGiB: asleep ? nil : 103.8,
                               systemMemoryTotalGiB: asleep ? nil : 64, systemMemoryAvailableGiB: asleep ? nil : 50,
                               gpuMemoryTotalGiB: asleep ? nil : 63.6, gpuMemoryUsedGiB: asleep ? nil : 9.8,
                               gpus: asleep ? nil : [
                                   MachineGPU(index: 0, name: "NVIDIA GeForce RTX 5090", memoryTotalGiB: 31.8, memoryUsedGiB: 7.1,
                                              utilization: 52, temperature: 50, powerWatts: 38.4),
                                   MachineGPU(index: 1, name: "NVIDIA GeForce RTX 5090", memoryTotalGiB: 31.8, memoryUsedGiB: 2.7,
                                              utilization: 3, temperature: 41, powerWatts: 22.6)],
                               gpuUtilization: asleep ? nil : 52, temperature: asleep ? nil : 50, powerWatts: asleep ? nil : 61)],
            machineRegistry: "file",
            running: offline ? [] : ["demo-qwen-32b"], activeRequests: 0, queuedRequests: 0,
            lanes: ["head", "m3-ultra", "dual-5090"].map { Lane(id: $0, machines: $0 == "head" ? ["head", "worker"] : [$0],
                                                               activeRequests: 0, queuedRequests: 0, held: false) },
            residentModels: true,
            runtime: offline ? [] : [RuntimeCounters(model: "demo-qwen-32b", engine: "llama.cpp", at: now, slotsTotal: 4,
                requestsProcessing: 0, requestsDeferred: 0, busySlots: 0, kvCacheUsage: 0.18, kvCacheTokens: 23_400,
                promptTps: nil, decodeTps: nil)],
            models: models,
            disks: [Disk(id: "head", name: "DGX Spark 1", online: !offline, total: 3_600 * gib, free: 1_428 * gib, reserved: 30 * gib),
                    Disk(id: "worker", name: "DGX Spark 2", online: !offline, total: 3_600 * gib, free: 1_908 * gib, reserved: 42 * gib),
                    Disk(id: "m3-ultra", name: "Mac Studio M3 Ultra", online: !offline, total: 1_800 * gib, free: 1_530 * gib, reserved: 0),
                    Disk(id: "dual-5090", name: "Dual RTX 5090 desktop", online: !asleep, total: 2_000_000_000_000, free: 1_000_000_000_000, reserved: 0)],
            downloads: downloads, artifacts: artifacts,
            operations: [DeckOperation(id: "dddd00000000000000000041", kind: "load", model: "demo-qwen-32b", status: "completed", startedAt: now - 3_800, completedAt: now - 3_760)],
            hasHubToken: false, hasBraveKey: false, apiBase: "https://demo.invalid/v1",
            engines: [DeckEngine(id: "llama.cpp", available: true, promptProgress: true), DeckEngine(id: "vllm", available: true, promptProgress: false),
                      DeckEngine(id: "mlx", available: true, promptProgress: false), DeckEngine(id: "ninfer", available: true, promptProgress: false)])
        return (state, [chat.id: chat], traces, [open, earlier])
    }
}

private extension JSONValue { init(_ dictionary: [String: JSONValue]) { self = .object(dictionary) } }
