import Foundation
import Observation

enum DeckTab: String, CaseIterable {
    case chat, tasks, library, machines, discover, activity, studio, images
}

/// A message written while its conversation's reply was still running.
struct QueuedMessage: Identifiable, Equatable, Sendable {
    let id: UUID
    /// The conversation's model when the message was queued, so a load elsewhere
    /// that moves the selection cannot redirect it.
    var model: String
    var content: String
    var images: [JSONValue]
}

/// A conversation's queued messages. A stopped or failed reply holds the queue
/// until the owner sends a queued message or a new one.
struct MessageQueue: Equatable, Sendable {
    var messages: [QueuedMessage] = []
    var held = false
}

@Observable @MainActor
final class DeckStore {
    var state: DeckState?
    var chats: [ChatSummary] = []
    var chat: DeckChat?
    /// Changes only when the owner moves to another conversation. Materializing
    /// the current draft on the server (settings or first send) keeps this identity.
    private(set) var draftContextID = UUID()
    /// Live requests, polled incrementally: after the first page only rows written
    /// since the last poll travel.
    let feed = RequestFeed()
    /// Shared by Chat and Library so one unload choice answers whichever asked.
    let memory = ModelMemoryChooser()
    @ObservationIgnored let loadingActivity = ModelLoadActivityCoordinator()
    /// Duet Studio's projects, jobs and machines, read while the Studio screen is open.
    let studio = StudioMonitor()
    /// Queued messages by conversation id, so switching conversations keeps them.
    private(set) var queues: [String: MessageQueue] = [:]
    var traces: [RequestTrace] { feed.traces }
    var selectedModelID = ""
    var selectedTab: DeckTab = .chat
    /// The menu sheet that holds the conversations and the other destinations.
    var menuPresented = false
    var open = OpenDetails()
    /// Counts the downloads started from a repository, so Discover shows them.
    var downloadStarted = 0
    /// The orchestration service's projects and tasks, polled beside the state: nil
    /// until it answers, with `taskIndexError` while it cannot.
    var taskIndex: TaskIndex?
    var taskIndexError: String?
    var isBusy = false
    /// Machines whose wake or sleep request is on its way to the guard, so the control cannot fire twice.
    private(set) var powerRequests: Set<String> = []
    var isRefreshing = false
    var isDemo = false
    var isComposing = false
    var isConnected = false
    var isReachable = false
    var hasSavedConnection = false
    var errorMessage: String?
    var notice: String?
    var connectionProblem: String?
    var api: DeckAPI?
    static let serverURLKey = "serverURL"
    /// The address under its current key, or under the ones earlier releases saved it with.
    var connectionURL = [serverURLKey, "ownlight.serverURL", "modelDeck.serverURL"]
        .lazy.compactMap { UserDefaults.standard.string(forKey: $0) }.first ?? ""
    var lastRefresh: Date?
    private var generation = UUID()
    private var started = false
    private var refreshRequested = false
    /// Callers waiting for a read that starts after they asked, released when the
    /// refresh loop that owes them one finishes.
    private var refreshWaiters: [CheckedContinuation<Void, Never>] = []
    /// Orders task index reads, so an older answer never lands over a newer one.
    private var taskIndexRead = 0
    /// When the open conversation was last read. While no reply runs it is read at
    /// the idle cadence even when other requests make the state poll fast.
    private var chatReadAt: Date?
    private static let idleChatInterval: TimeInterval = 5
    /// A poll started before deletion can still contain the old summary. Keep it
    /// out of this workspace until its next connection, including failed polls.
    private var deletedChatIDs: Set<String> = []
    /// Every profile this workspace has reported, so an open conversation can still
    /// name the machine its model runs on after the guard leaves that profile out.
    @ObservationIgnored private(set) var lastKnownModels: [String: DeckModel] = [:]
    private let makeAPI: (URL, String) -> DeckAPI

    init(makeAPI: @escaping (URL, String) -> DeckAPI = { DeckAPI(baseURL: $0, token: $1) }) {
        self.makeAPI = makeAPI
    }

    var models: [DeckModel] { state?.models ?? [] }
    var selectedModel: DeckModel? { models.first { $0.id == selectedModelID } }
    /// The selected model, or the open conversation's model while the machine it
    /// runs on is not answering and the guard leaves its profile out.
    var conversationModel: DeckModel? {
        selectedModel ?? (waitsForItsMachine(selectedModelID) ? lastKnownModels[selectedModelID] : nil)
    }
    /// The machines the guard reports, joined the way the web client joins them.
    var fleet: Fleet { state.map(Fleet.init) ?? .empty }
    /// state.locked is raised only while the guard waits for recovery; requests and
    /// loads never lock the deck. A guard that reports no lanes runs one operation
    /// at a time for the whole fleet, so its controls still wait for it.
    var canManage: Bool {
        isConnected && isReachable && state?.online == true && state?.locked == false && !isBusy &&
        (state?.lanes != nil || (state?.loading == nil &&
            !(state?.operations.contains { ["queued", "running"].contains($0.status) } ?? false)))
    }
    /// A load or control operation holds only its own lane, so only that machine's controls wait.
    func canManage(on machines: [String]) -> Bool {
        canManage && state?.laneHeld(machines) != true
    }
    /// A loaded model takes every personal request, and state.locked locks model
    /// controls, not chat, so only this conversation's own pending response blocks
    /// the next message.
    var canSend: Bool {
        isConnected && isReachable && state?.online == true &&
        chat?.activeRequest == nil && selectedModel != nil && selectedModel?.available != false && !isBusy
    }
    var requestsInFlight: Bool {
        (state?.activeRequests ?? 0) > 0 || (state?.queuedRequests ?? 0) > 0 || chat?.activeRequest != nil
    }
    var queuedMessages: [QueuedMessage] { chat.flatMap { queues[$0.id]?.messages } ?? [] }
    /// Images this conversation has sent, and images its queue will send.
    var sentImageCount: Int { chat?.messages.reduce(0) { $0 + ($1.images?.count ?? 0) } ?? 0 }
    var queuedImageCount: Int { queuedMessages.reduce(0) { $0 + $1.images.count } }
    var queueHeld: Bool { chat.flatMap { queues[$0.id]?.held } ?? false }
    /// A message can wait for this conversation's running reply.
    var canQueue: Bool {
        isConnected && isReachable && state?.online == true &&
        chat?.activeRequest != nil && selectedModel != nil && selectedModel?.available != false
    }

    func bootstrap() async {
        guard !started else { return }
        started = true
        let arguments = ProcessInfo.processInfo.arguments
        #if DEBUG
        if arguments.contains("--demo") {
            let scenario = argument("--scenario") ?? "standard"
            await exploreDemo(scenario: scenario)
            if let raw = argument("--tab"), let tab = DeckTab(rawValue: raw) { selectedTab = tab }
            // Screenshot helpers: open a fixture conversation, send a message into it,
            // or start on the menu.
            if let id = argument("--chat") { await openChat(id) }
            if let text = argument("--send") { _ = await sendMessage(text) }
            if arguments.contains("--menu") { menuPresented = true }
            return
        }
        if arguments.contains("--ui-testing") { return }
        if ProcessInfo.processInfo.environment["XCTestConfigurationFilePath"] != nil { return }
        #endif
        await retrySavedConnection()
    }

    /// Explicitly retry a saved connection without exposing its key to a form or
    /// keeping another copy in observable state. Network failures retain the key.
    func retrySavedConnection() async {
        guard !isBusy, !Task.isCancelled else { return }
        do {
            guard let token = try KeychainStore.load() else {
                hasSavedConnection = false
                return
            }
            hasSavedConnection = true
            await connect(url: connectionURL, token: token, save: false)
        } catch {
            errorMessage = "The saved owner key could not be read. Unlock your phone and reconnect."
        }
    }

    private func argument(_ name: String) -> String? {
        let args = ProcessInfo.processInfo.arguments
        guard let index = args.firstIndex(of: name), index + 1 < args.count else { return nil }
        return args[index + 1]
    }

    func connect(url: String, token: String, save: Bool = true) async {
        guard !isBusy else { return }
        let trimmedURL = url.trimmingCharacters(in: .whitespacesAndNewlines)
        let trimmedToken = token.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let components = URLComponents(string: trimmedURL),
              components.scheme?.lowercased() == "https", components.host != nil,
              components.user == nil, components.password == nil,
              components.query == nil, components.fragment == nil,
              let baseURL = components.url, !trimmedToken.isEmpty,
              !trimmedToken.contains("\n"), !trimmedToken.contains("\r") else {
            errorMessage = "Enter an HTTPS \(Brand.name) server address and your owner access key."
            return
        }
        isBusy = true
        errorMessage = nil
        var current = generation
        defer { if generation == current { isBusy = false } }
        let candidate = makeAPI(baseURL, trimmedToken)
        do {
            let snapshot: DeckState = try await candidate.request("state")
            guard generation == current, !Task.isCancelled else { return }
            if save {
                try KeychainStore.save(trimmedToken)
                hasSavedConnection = true
            }
            // The verified candidate starts a new workspace generation. An older
            // API's pending poll must neither replace this state nor keep its
            // refresh flag set after a live-to-live connection change.
            memory.cancelPending()
            loadingActivity.reset()
            generation = UUID()
            current = generation
            isRefreshing = false
            powerRequests = []
            api = candidate
            state = nil
            studio.reset()
            taskIndex = nil
            taskIndexError = nil
            isDemo = false
            lastKnownModels = [:]
            selectedModelID = ""
            applySnapshot(snapshot)
            chat = nil
            draftContextID = UUID()
            chats = []
            queues = [:]
            deletedChatIDs = []
            open = OpenDetails()
            feed.reset()
            connectionURL = trimmedURL
            UserDefaults.standard.set(trimmedURL, forKey: Self.serverURLKey)
            isDemo = false
            isConnected = true
            isReachable = true
            connectionProblem = nil
            lastRefresh = Date()
            notice = nil
            await refresh()
        } catch {
            if generation == current { errorMessage = error.localizedDescription }
        }
    }

    func exploreDemo(scenario: String = "standard") async {
        memory.cancelPending()
        loadingActivity.reset()
        generation = UUID()
        api = DeckAPI(demo: DemoBackend(scenario: scenario))
        state = nil
        studio.reset()
        taskIndex = nil
        taskIndexError = nil
        lastKnownModels = [:]
        chat = nil
        draftContextID = UUID()
        chats = []
        queues = [:]
        deletedChatIDs = []
        open = OpenDetails()
        feed.reset()
        selectedModelID = ""
        isDemo = true
        isConnected = true
        isReachable = true
        connectionProblem = nil
        isRefreshing = false
        isBusy = false
        powerRequests = []
        errorMessage = nil
        notice = nil
        await refresh()
    }

    func disconnect() {
        memory.cancelPending()
        loadingActivity.reset()
        generation = UUID()
        api = nil
        state = nil
        studio.reset()
        taskIndex = nil
        taskIndexError = nil
        lastKnownModels = [:]
        chat = nil
        draftContextID = UUID()
        chats = []
        queues = [:]
        deletedChatIDs = []
        open = OpenDetails()
        feed.reset()
        selectedModelID = ""
        isConnected = false
        isReachable = false
        connectionProblem = nil
        isBusy = false
        powerRequests = []
        isRefreshing = false
        errorMessage = nil
        notice = nil
        lastRefresh = nil
        if !isDemo {
            do {
                try KeychainStore.delete()
                hasSavedConnection = false
            }
            catch { errorMessage = "The saved owner key could not be removed. Unlock your phone and try again." }
        }
        isDemo = false
    }

    /// A refresh requested while one is in flight runs as soon as it finishes, so
    /// the follow-up read after an action is never dropped by the regular poll.
    func refresh() async {
        await refresh(waiting: false)
    }

    /// With `waiting`, a refresh already in flight is not enough: this returns only
    /// after a read that started after the call.
    private func refresh(waiting: Bool) async {
        guard isConnected else { return }
        if isRefreshing {
            refreshRequested = true
            if waiting { await withCheckedContinuation { refreshWaiters.append($0) } }
            return
        }
        repeat {
            refreshRequested = false
            await refreshOnce()
            await drainQueue()
        } while refreshRequested && isConnected
        let waiters = refreshWaiters
        refreshWaiters = []
        for waiter in waiters { waiter.resume() }
    }

    private func refreshOnce() async {
        guard let api, isConnected else { return }
        isRefreshing = true
        let current = generation
        defer { if generation == current { isRefreshing = false } }
        do {
            async let fetchedState: DeckState = api.request("state")
            async let fetchedChats: ChatsResponse = api.request("chats")
            async let polled: Void = feed.poll(api)
            async let tasks: Void = refreshTaskIndex(api, generation: current)
            let (snapshot, summaries) = try await (fetchedState, fetchedChats)
            await polled
            await tasks
            guard generation == current, !Task.isCancelled else { return }
            applySnapshot(snapshot)
            chats = summaries.chats.filter { !deletedChatIDs.contains($0.id) }.sorted { $0.updatedAt > $1.updatedAt }
            isReachable = true
            connectionProblem = nil
            lastRefresh = Date()
            if let polled = chat,
               polled.activeRequest != nil || chatReadAt.map({ Date().timeIntervalSince($0) >= Self.idleChatInterval }) ?? true {
                let id = polled.id
                let previousRequest = polled.activeRequest
                let previousModel = polled.model
                let updated: DeckChat
                do { updated = try await api.request("chats/\(id)") }
                catch {
                    // Deleting or leaving a conversation while its poll is in
                    // flight must not mark the whole workspace unreachable.
                    guard generation == current, chat?.id == id, !deletedChatIDs.contains(id) else { return }
                    throw error
                }
                // A send, stop or settings change that answered during this read holds a
                // newer conversation, and the refresh it asked for reads it again.
                guard generation == current, chat == polled, !Task.isCancelled else { return }
                chat = updated
                chatReadAt = Date()
                // The open conversation moved to another model on the server, so the composer follows it.
                if updated.model != previousModel { selectedModelID = updated.model }
                if previousRequest != nil && updated.activeRequest == nil {
                    // A response may finish between the parallel state read and chat read.
                    // Reconcile admission immediately so Retry/Send don't stay disabled,
                    // and read the finished trace so its final rate and tokens arrive now
                    // rather than at the slower idle poll.
                    async let finishedTrace: Void = feed.poll(api)
                    let reconciled: DeckState = try await api.request("state")
                    await finishedTrace
                    guard generation == current, !Task.isCancelled else { return }
                    applySnapshot(reconciled)
                }
            }
        } catch is CancellationError {
        } catch {
            guard generation == current, !Task.isCancelled else { return }
            isReachable = false
            loadingActivity.markUnavailable()
            let rejected = (error as? DeckAPIError)?.statusCode.map { [401, 403].contains($0) } == true
            connectionProblem = rejected ? error.localizedDescription : nil
            // Keep the last successful snapshot visible. A failed poll never authorizes a write.
            if state == nil { errorMessage = error.localizedDescription }
        }
    }

    /// A guard without the task service answers with an error, which the Tasks
    /// screen shows; it never marks the workspace unreachable.
    private func refreshTaskIndex(_ api: DeckAPI, generation current: UUID) async {
        taskIndexRead += 1
        let read = taskIndexRead
        do {
            let index: TaskIndex = try await api.request("orchestration")
            guard generation == current, read == taskIndexRead, !Task.isCancelled else { return }
            taskIndex = index
            taskIndexError = nil
        } catch is CancellationError {
        } catch {
            guard generation == current, read == taskIndexRead, !Task.isCancelled else { return }
            taskIndexError = error.localizedDescription
        }
    }

    /// Reads the index again now, after a task or project changes.
    func refreshTasks() async {
        guard let api, isConnected else { return }
        await refreshTaskIndex(api, generation: generation)
    }

    private func applySnapshot(_ snapshot: DeckState) {
        let previousRunning = state?.running ?? []
        let running = snapshot.running.filter { id in snapshot.models.contains { $0.id == id } }
        state = snapshot
        loadingActivity.update(snapshot: snapshot, workspace: generation, isDemo: isDemo)
        for model in snapshot.models { lastKnownModels[model.id] = model }
        // A model that finishes loading is selected only when no conversation is
        // open; an open conversation keeps its own model.
        if let loadedModel = running.first(where: { !previousRunning.contains($0) }), chat == nil {
            selectedModelID = loadedModel
        } else if !snapshot.models.contains(where: { $0.id == selectedModelID }), !waitsForItsMachine(selectedModelID) {
            selectedModelID = running.first ?? snapshot.models.first?.id ?? ""
        }
    }

    /// The guard leaves out the profiles of a machine that stopped answering, such as
    /// a PC that went to sleep. The open conversation keeps that model, so Chat can say
    /// which machine to wake instead of moving the conversation to another model.
    private func waitsForItsMachine(_ id: String) -> Bool {
        guard chat?.model == id, let model = lastKnownModels[id] else { return false }
        let fleet = self.fleet
        return fleet.modelMachineIDs(model).contains { fleet.machine($0)?.online == false }
    }

    func perform(_ action: () async throws -> Void) async {
        // A skipped action still says why, so a screen that reads errorMessage
        // afterwards never shows an older error or closes as if it had worked.
        guard isConnected, isReachable, !isBusy else {
            errorMessage = !isConnected ? "Connect to \(Brand.name) to continue."
                : !isReachable ? "\(Brand.name) is not answering. Check your connection, then refresh and try again."
                : "\(Brand.name) is busy with another change. Try again when it finishes."
            return
        }
        isBusy = true
        errorMessage = nil
        let current = generation
        do { try await action() }
        catch is MemoryChoiceCancelled {}
        catch is CancellationError {}
        catch { if generation == current { errorMessage = error.localizedDescription } }
        guard generation == current else { return }
        isBusy = false
        await refresh()
    }

    func modelAction(_ action: String, model: DeckModel) async {
        guard let api, canManage(on: fleet.modelMachineIDs(model)) else { return }
        let current = generation
        await perform {
            // A load may need memory that resident models hold, so it goes through
            // the chooser; an unload always has the room it is freeing.
            if action == "load" {
                try await memory.run(api, path: "models/load", body: ["model": .string(model.id)])
            } else {
                try await api.send("models/\(action)", body: .object(["model": .string(model.id)]))
            }
            guard generation == current else { return }
            notice = action == "load" ? "Loading \(fleet.modelTitle(model)). Follow progress in Activity." : "Model operation requested."
        }
    }

    /// Wake-on-LAN packets go out from the guard. Neither wake nor sleep waits for
    /// the recovery lock or a busy store; the guard refuses what it cannot do.
    func wake(machine id: String) async { await changePower("wake", machine: id) }

    func sleep(machine id: String) async { await changePower("sleep", machine: id) }

    private func changePower(_ action: String, machine id: String) async {
        guard let api, isConnected, isReachable, !powerRequests.contains(id) else { return }
        powerRequests.insert(id)
        errorMessage = nil
        let current = generation
        do { try await api.send("machines/\(id)/\(action)", body: .object([:])) }
        catch { if generation == current { errorMessage = error.localizedDescription } }
        guard generation == current else { return }
        // The control stays disabled until the guard's own state says the change
        // started, so a second tap cannot ask for the same change twice. A poll
        // already in flight may have read the state before the change.
        await refresh(waiting: true)
        guard generation == current else { return }
        powerRequests.remove(id)
    }

    /// Clears the guard's quarantine or maintenance flag. The guard unloads every
    /// machine first and refuses while requests or model operations run.
    func resumeRecovery() async {
        guard let api else { return }
        let current = generation
        await perform {
            try await api.send("recovery/resume", body: .object([:]))
            guard generation == current else { return }
            notice = "Recovery finished. Model changes are available again."
        }
    }

    /// Starts a new Developer session; the open one keeps the requests already in flight.
    func startRequestSession() async -> String? {
        guard let api else { return nil }
        var created: String?
        let current = generation
        await perform {
            let session: CreatedSession = try await api.request("sessions", method: "POST", body: .object([:]))
            guard generation == current else { return }
            created = session.id
            feed.reset()
        }
        return created
    }

    func deleteSessionData() async {
        guard let api else { return }
        let current = generation
        await perform {
            try await api.send("sessions", method: "DELETE")
            guard generation == current else { return }
            feed.reset()
            notice = "Session data deleted. A new session is recording from now on."
        }
    }

    /// Compose with a model without creating a server conversation yet. The first
    /// message creates it, so an abandoned draft leaves no empty chat behind.
    func newConversation(modelID: String) {
        guard models.contains(where: { $0.id == modelID }) else { return }
        chat = nil
        draftContextID = UUID()
        selectedModelID = modelID
        selectedTab = .chat
    }

    func startChat(modelID: String) async {
        guard let api, models.contains(where: { $0.id == modelID }) else { return }
        let current = generation
        await perform {
            let created: DeckChat = try await api.request("chats", method: "POST", body: .object(["model": .string(modelID)]))
            guard generation == current else { return }
            if chat != nil { draftContextID = UUID() }
            chat = created
            selectedModelID = modelID
            selectedTab = .chat
        }
    }

    func openChat(_ id: String) async {
        guard let api, !deletedChatIDs.contains(id) else { return }
        let current = generation
        await perform {
            let opened: DeckChat = try await api.request("chats/\(id)")
            guard generation == current else { return }
            if chat?.id != opened.id { draftContextID = UUID() }
            chat = opened
            selectedModelID = opened.model
            selectedTab = .chat
        }
    }

    /// Each request resends every image in the conversation. Only vLLM limits the
    /// images in one request, through the profile's maxImages; llama.cpp and MLX
    /// take four per message. The web client's chat.tsx says the same.
    func imageLimitError(model id: String, carried: Int, adding: Int) -> String? {
        guard let model = models.first(where: { $0.id == id }), model.engine == "vllm",
              let limit = model.capabilities?.maxImages, adding > 0, carried + adding > limit else { return nil }
        return carried > 0
            ? "This conversation already has \(Self.imageCount(carried)), and this model reads up to \(Self.imageCount(limit)) in one conversation. Start a new conversation to send more."
            : "This model reads up to \(Self.imageCount(limit)) in one conversation. Send fewer images."
    }

    private static func imageCount(_ count: Int) -> String { count == 1 ? "one image" : "\(count) images" }

    func sendMessage(_ content: String, retry: Bool = false, images: [JSONValue] = [], model: String? = nil) async -> Bool {
        guard let api, canSend else { return false }
        if !retry, let tooMany = imageLimitError(model: model ?? selectedModelID, carried: sentImageCount, adding: images.count) {
            errorMessage = tooMany
            return false
        }
        let current = generation
        var succeeded = false
        // A retry resends the last user message, as the web client does; images stay
        // out of the retry body so the server keeps the originals.
        let previous = retry ? chat?.messages.last(where: { $0.role == "user" }) : nil
        var body: [String: JSONValue] = ["content": .string(previous?.content ?? content), "model": .string(model ?? selectedModelID), "retry": .bool(retry)]
        if !retry, !images.isEmpty { body["images"] = .array(images) }
        await perform {
            if chat == nil {
                let created: DeckChat = try await api.request("chats", method: "POST", body: .object(["model": .string(selectedModelID)]))
                guard generation == current else { return }
                chat = created
            }
            guard let id = chat?.id else { return }
            let updated: DeckChat = try await memory.run(api, path: "chats/\(id)/messages", body: body)
            guard generation == current else { return }
            chat = updated
            // A new message resumes a held queue once its reply completes.
            queues[id]?.held = false
            succeeded = true
        }
        return succeeded
    }

    /// Returns false when nothing was queued, so the caller keeps its draft.
    @discardableResult
    func queueMessage(_ content: String, images: [JSONValue] = []) -> Bool {
        guard let chat, canQueue else { return false }
        let text = content.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty || !images.isEmpty else { return false }
        if let tooMany = imageLimitError(model: chat.model, carried: sentImageCount + queuedImageCount, adding: images.count) {
            errorMessage = tooMany
            return false
        }
        queues[chat.id, default: MessageQueue()].messages.append(
            QueuedMessage(id: UUID(), model: chat.model, content: text, images: images))
        return true
    }

    func removeQueuedMessage(_ messageID: UUID) {
        guard let id = chat?.id else { return }
        dropQueued(messageID, from: id)
    }

    /// Sends the first queued message now. A failure holds the queue so the
    /// same message is not retried on every poll.
    func sendQueuedMessage() async {
        guard let id = chat?.id, let next = queues[id]?.messages.first, canSend else { return }
        queues[id]?.held = false
        if await sendMessage(next.content, images: next.images, model: next.model) {
            dropQueued(next.id, from: id)
        } else {
            queues[id]?.held = true
        }
    }

    private func dropQueued(_ messageID: UUID, from id: String) {
        queues[id]?.messages.removeAll { $0.id == messageID }
        if queues[id]?.messages.isEmpty == true { queues[id] = nil }
    }

    /// The queue moves only after a completed reply. A stopped or failed reply
    /// holds it until the owner sends a queued message or a new one.
    private func drainQueue() async {
        guard let chat, chat.activeRequest == nil, let queue = queues[chat.id], !queue.held, !queue.messages.isEmpty else { return }
        guard chat.messages.last?.status == "completed" else { queues[chat.id]?.held = true; return }
        // A busy store waits for a later refresh; it is not a failure.
        guard canSend else { return }
        await sendQueuedMessage()
    }

    /// Turns web tools on or off for the open conversation, creating it first when
    /// there is none. The guard replaces a conversation's options with the keys a save
    /// sends, so every current option travels with the change, as Chat settings sends them.
    func setWebTools(_ enabled: Bool) async {
        guard let api, let model = selectedModel, model.capabilities?.tools == true, chat?.activeRequest == nil else { return }
        if chat == nil { await startChat(modelID: model.id) }
        guard self.api === api, let id = chat?.id else { return }
        var values = chat.flatMap { $0.model == model.id ? $0.parameters : nil } ?? OpenCodeConfig.defaults(for: model)
        values.system = chat?.parameters.system ?? ""
        values.web = enabled
        let settings = values
        let current = generation
        await perform {
            guard var body = try JSONValue.encoded(settings).object else { return }
            body["model"] = .string(model.id)
            let updated: DeckChat = try await api.request("chats/\(id)/settings", method: "PUT", body: .object(body))
            guard generation == current, chat?.id == id else { return }
            chat = updated
        }
    }

    func stopResponse() async {
        guard let api, let id = chat?.id else { return }
        let current = generation
        await perform {
            let updated: DeckChat = try await api.request("chats/\(id)/stop", method: "POST", body: .object([:]))
            guard generation == current else { return }
            chat = updated
        }
    }

    /// The guard deletes saved messages and stops this conversation's response
    /// in one call. A failed deletion keeps the conversation and its queue.
    @discardableResult
    func deleteChat(_ id: String) async -> Bool {
        guard let api, !deletedChatIDs.contains(id) else { return false }
        let current = generation
        var deleted = false
        await perform {
            try await api.send("chats/\(id)", method: "DELETE")
            guard generation == current else { return }
            deletedChatIDs.insert(id)
            chats.removeAll { $0.id == id }
            queues[id] = nil
            if chat?.id == id { chat = nil; draftContextID = UUID() }
            notice = "Chat deleted."
            deleted = true
        }
        return deleted
    }

    func clearError() { errorMessage = nil }
}
