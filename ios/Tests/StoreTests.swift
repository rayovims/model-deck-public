import XCTest
@testable import ModelDeck

final class StoreTests: XCTestCase {
    @MainActor
    func testAnAddressSavedByAnEarlierReleaseIsStillRead() {
        let defaults = UserDefaults.standard
        let keys = [DeckStore.serverURLKey, "ownlight.serverURL", "modelDeck.serverURL"]
        let previous = keys.map { defaults.string(forKey: $0) }
        defer { for (key, value) in zip(keys, previous) { defaults.set(value, forKey: key) } }
        for key in keys { defaults.removeObject(forKey: key) }
        XCTAssertEqual(DeckStore().connectionURL, "")
        defaults.set("https://oldest.invalid", forKey: "modelDeck.serverURL")
        defaults.set("https://earlier.invalid/bridge/ownlight", forKey: "ownlight.serverURL")
        XCTAssertEqual(DeckStore().connectionURL, "https://earlier.invalid/bridge/ownlight")
        defaults.set("https://current.invalid/bridge/model-deck", forKey: DeckStore.serverURLKey)
        XCTAssertEqual(DeckStore().connectionURL, "https://current.invalid/bridge/model-deck")
    }

    @MainActor
    func testMaterializingADraftKeepsItsContextUntilTheOwnerChangesConversation() async throws {
        let store = DeckStore()
        await store.exploreDemo()
        let draft = store.draftContextID
        await store.setWebTools(true)
        let saved = try XCTUnwrap(store.chat?.id)
        XCTAssertEqual(store.draftContextID, draft, "Saving draft settings must preserve photo attachments")
        _ = await store.sendMessage("UI test stop generation")
        XCTAssertEqual(store.draftContextID, draft)
        await store.stopResponse()
        store.newConversation(modelID: store.selectedModelID)
        let freshDraft = store.draftContextID
        XCTAssertNotEqual(freshDraft, draft)
        await store.openChat(saved)
        let reopened = store.draftContextID
        XCTAssertNotEqual(reopened, freshDraft)
        await store.openChat(saved)
        XCTAssertEqual(store.draftContextID, reopened, "Reopening the same chat keeps its unsent draft")
        _ = await store.deleteChat(saved)
        XCTAssertNotEqual(store.draftContextID, reopened)
    }

    @MainActor
    func testConnectingWithoutAServerAddressAsksForOne() async {
        let store = DeckStore()
        await store.connect(url: " ", token: "fixture-key-never-sent", save: false)
        XCTAssertFalse(store.isConnected, "The app ships no server address, so an empty one never connects")
        XCTAssertEqual(store.errorMessage, "Enter an HTTPS \(Brand.name) server address and your owner access key.")
    }

    @MainActor
    func testConnectionSelectsRunningModelBeforeFirstCatalogModel() async throws {
        let fixture = try await makeFixture()
        StoreURLProtocol.fixture = fixture
        let defaults = UserDefaults.standard
        let previousURL = defaults.object(forKey: DeckStore.serverURLKey)
        defer {
            StoreURLProtocol.fixture = nil
            if let previousURL { defaults.set(previousURL, forKey: DeckStore.serverURLKey) }
            else { defaults.removeObject(forKey: DeckStore.serverURLKey) }
        }
        var snapshot = fixture.oldState
        snapshot.running = [snapshot.models[1].id]
        try fixture.updateState(snapshot)
        let store = DeckStore(makeAPI: makeAPI)
        await store.connect(url: "https://new-fixture.invalid/bridge/model-deck", token: "fixture-selection-key", save: false)
        XCTAssertTrue(store.isConnected)
        XCTAssertEqual(store.selectedModelID, snapshot.models[1].id)
    }

    @MainActor
    func testLoadedModelSelectionPreservesManualChoicesAndRecoversAfterOffline() async throws {
        let fixture = try await makeFixture()
        StoreURLProtocol.fixture = fixture
        defer { StoreURLProtocol.fixture = nil }
        var snapshot = fixture.oldState
        let first = snapshot.models[0].id
        let second = snapshot.models[1].id
        let third = snapshot.models[2].id
        try fixture.updateState(snapshot)
        let store = DeckStore()
        store.api = makeAPI(URL(string: "https://new-fixture.invalid/bridge/model-deck")!, "fixture-selection-key")
        store.isConnected = true
        await store.refresh()
        XCTAssertEqual(store.selectedModelID, first)

        snapshot.loading = LoadProgress(model: second, fraction: 0.2, elapsedSeconds: 1, typicalSeconds: 5, source: "fixture")
        try fixture.updateState(snapshot)
        await store.refresh()
        XCTAssertEqual(store.selectedModelID, first, "A pending load is not ready for selection")
        snapshot.loading = nil
        snapshot.operations = [DeckOperation(id: "failed-load", kind: "load", model: second, status: "failed", startedAt: 0, error: "Fixture load failed")]
        try fixture.updateState(snapshot)
        await store.refresh()
        XCTAssertEqual(store.selectedModelID, first, "A failed load preserves selection")

        snapshot.running = [second]
        try fixture.updateState(snapshot)
        await store.refresh()
        XCTAssertEqual(store.selectedModelID, second)
        store.selectedModelID = first
        await store.refresh()
        XCTAssertEqual(store.selectedModelID, first, "Polling must preserve a manual choice")

        fixture.offline = true
        snapshot.running = [third]
        try fixture.updateState(snapshot)
        await store.refresh()
        XCTAssertFalse(store.isReachable)
        XCTAssertEqual(store.selectedModelID, first)
        fixture.offline = false
        await store.refresh()
        XCTAssertTrue(store.isReachable)
        XCTAssertEqual(store.selectedModelID, third, "A load completed offline is selected on reconnect")

        snapshot.running = []
        try fixture.updateState(snapshot)
        await store.refresh()
        XCTAssertEqual(store.selectedModelID, third, "Unloading does not discard the chat selection")
        snapshot.running = [second]
        try fixture.updateState(snapshot)
        await store.refresh()
        store.selectedModelID = third
        snapshot.models.removeAll { $0.id == third }
        try fixture.updateState(snapshot)
        await store.refresh()
        XCTAssertEqual(store.selectedModelID, second, "Removing the selected model falls back to a running model")
    }

    @MainActor
    func testSavedConnectionCanRetryAfterOfflineLaunchWithoutReenteringKey() async throws {
        #if targetEnvironment(simulator)
        let previousKey = try KeychainStore.load()
        let defaults = UserDefaults.standard
        let previousURL = defaults.object(forKey: DeckStore.serverURLKey)
        defer {
            if let previousKey { try? KeychainStore.save(previousKey) }
            else { try? KeychainStore.delete() }
            if let previousURL { defaults.set(previousURL, forKey: DeckStore.serverURLKey) }
            else { defaults.removeObject(forKey: DeckStore.serverURLKey) }
            StoreURLProtocol.fixture = nil
        }
        let fixture = try await makeFixture()
        StoreURLProtocol.fixture = fixture
        fixture.offline = true
        let url = "https://new-fixture.invalid/bridge/model-deck"
        defaults.set(url, forKey: DeckStore.serverURLKey)
        try KeychainStore.save("fixture-saved-retry-key-never-live")
        let store = DeckStore(makeAPI: makeAPI)

        await store.retrySavedConnection()
        XCTAssertTrue(store.hasSavedConnection)
        XCTAssertFalse(store.isConnected)
        XCTAssertNil(store.api)
        XCTAssertNotNil(store.errorMessage)
        XCTAssertEqual(fixture.newStateRequests, 1, "A failed connection must wait for an explicit retry")

        await store.exploreDemo()
        store.disconnect()
        XCTAssertTrue(store.hasSavedConnection, "Leaving demo must preserve the saved real connection")
        XCTAssertEqual(try KeychainStore.load(), "fixture-saved-retry-key-never-live")
        fixture.offline = false
        await store.retrySavedConnection()
        XCTAssertTrue(store.isConnected)
        XCTAssertFalse(store.isDemo)
        XCTAssertTrue(store.hasSavedConnection)
        XCTAssertEqual(store.state?.models.first?.id, "demo-new-server")
        XCTAssertEqual(store.connectionURL, url)

        store.disconnect()
        XCTAssertFalse(store.hasSavedConnection)
        XCTAssertNil(try KeychainStore.load())
        let requestsBefore = fixture.newStateRequests
        await store.retrySavedConnection()
        XCTAssertEqual(fixture.newStateRequests, requestsBefore)
        XCTAssertFalse(store.isConnected)
        #else
        throw XCTSkip("Saved-connection tests use only the isolated simulator Keychain.")
        #endif
    }

    @MainActor
    func testUnreachableOrDisconnectedStoreNeverRunsAction() async {
        let store = DeckStore()
        var called = false
        store.isConnected = true
        store.isReachable = false
        store.errorMessage = "An older failure"
        await store.perform { called = true }
        XCTAssertFalse(called)
        XCTAssertEqual(store.errorMessage, "\(Brand.name) is not answering. Check your connection, then refresh and try again.",
                       "A skipped action replaces an older error instead of leaving it for the screen to show")
        store.isConnected = false
        store.isReachable = true
        await store.perform { called = true }
        XCTAssertFalse(called)
        XCTAssertEqual(store.errorMessage, "Connect to \(Brand.name) to continue.")
        XCTAssertFalse(store.isBusy)
        store.isConnected = true
        store.isBusy = true
        await store.perform { called = true }
        XCTAssertFalse(called)
        XCTAssertEqual(store.errorMessage, "\(Brand.name) is busy with another change. Try again when it finishes.")
    }

    @MainActor
    func testLateOldServerRefreshCannotOverwriteVerifiedReplacementConnection() async throws {
        let fixture = try await makeFixture()
        StoreURLProtocol.fixture = fixture
        defer { StoreURLProtocol.fixture = nil }
        let defaults = UserDefaults.standard
        let savedURL = defaults.object(forKey: DeckStore.serverURLKey)
        defer {
            if let savedURL { defaults.set(savedURL, forKey: DeckStore.serverURLKey) }
            else { defaults.removeObject(forKey: DeckStore.serverURLKey) }
        }
        let store = DeckStore(makeAPI: makeAPI)
        store.api = makeAPI(URL(string: "https://old-fixture.invalid/bridge/model-deck")!, "fixture-old-key")
        store.state = fixture.oldState
        store.selectedModelID = fixture.oldState.models[0].id
        store.isConnected = true
        store.isReachable = true

        let oldRefresh = Task { await store.refresh() }
        try await waitForOldRequest(fixture)
        XCTAssertTrue(store.isRefreshing)
        await store.connect(url: "https://new-fixture.invalid/bridge/model-deck", token: "fixture-new-key", save: false)
        XCTAssertEqual(store.state?.models.first?.id, "demo-new-server")
        XCTAssertFalse(store.isRefreshing, "The previous API's refresh flag must not block the new API")
        await oldRefresh.value

        XCTAssertEqual(store.state?.models.first?.id, "demo-new-server", "An older API response must never replace the new workspace")
        XCTAssertEqual(store.selectedModelID, "demo-new-server")
        XCTAssertEqual(store.connectionURL, "https://new-fixture.invalid/bridge/model-deck")
        XCTAssertTrue(store.isReachable)
        XCTAssertFalse(store.isBusy)
        XCTAssertFalse(store.isRefreshing)
        XCTAssertGreaterThanOrEqual(fixture.newStateRequests, 2, "The verified replacement should immediately refresh its own workspace")
    }

    @MainActor
    func testPendingConnectionCannotCommitAfterSwitchToDemo() async throws {
        let fixture = try await makeFixture()
        StoreURLProtocol.fixture = fixture
        defer { StoreURLProtocol.fixture = nil }
        let store = DeckStore(makeAPI: makeAPI)
        let priorURL = store.connectionURL
        let connecting = Task {
            await store.connect(url: "https://old-fixture.invalid/bridge/model-deck", token: "fixture-never-committed-key", save: false)
        }
        try await waitForOldRequest(fixture)
        await store.exploreDemo()
        await connecting.value
        XCTAssertTrue(store.isDemo)
        XCTAssertTrue(store.isConnected)
        XCTAssertEqual(store.state?.models.first?.id, "demo-qwen-32b")
        XCTAssertEqual(store.connectionURL, priorURL)
        XCTAssertFalse(store.isBusy)
    }

    @MainActor
    func testAConversationOnlyWaitsForItsOwnResponseWhileTheFleetIsBusy() async throws {
        let store = DeckStore()
        store.api = DeckAPI(demo: DemoBackend())
        store.isConnected = true
        await store.refresh()
        XCTAssertTrue(store.canSend)

        // Another request is admitted on the same model. A profile that serves
        // requests side by side does not block the next message.
        let other: DeckChat = try await XCTUnwrap(store.api).request("chats", method: "POST", body: .object(["model": .string("demo-qwen-32b")]))
        _ = try await XCTUnwrap(store.api).request("chats/\(other.id)/messages", method: "POST",
            body: .object(["content": .string("UI test stop generation"), "model": .string("demo-qwen-32b")])) as DeckChat
        await store.refresh()
        XCTAssertGreaterThan(store.state?.activeRequests ?? 0, 0)
        XCTAssertTrue(store.canSend, "A busy fleet no longer blocks a new message")
        XCTAssertTrue(store.canManage, "Controls stay available; the guard refuses a load only on the busy machine")
        XCTAssertTrue(store.requestsInFlight)

        let sent = await store.sendMessage("Explain the monitor")
        XCTAssertTrue(sent)
        XCTAssertNotNil(store.chat?.activeRequest)
        XCTAssertFalse(store.canSend, "This conversation waits for its own response")
    }

    @MainActor
    func testAHeldMachineDisablesOnlyItsOwnControls() async throws {
        let store = DeckStore()
        store.api = DeckAPI(demo: DemoBackend())
        store.isConnected = true
        await store.refresh()
        try await XCTUnwrap(store.api).send("models/load", body: ["model": "demo-mlx-qwen"])
        await store.refresh()
        XCTAssertEqual(store.state?.lane(for: ["m3-ultra"])?.operation, "load")
        XCTAssertFalse(store.canManage(on: ["m3-ultra"]), "The loading machine's controls wait")
        XCTAssertTrue(store.canManage(on: ["head", "worker"]), "The Sparks keep their controls")
        XCTAssertTrue(store.canManage, "A load elsewhere never locks the deck")
        XCTAssertTrue(store.canSend)
    }

    @MainActor
    func testALockedDeckStillLetsAConversationSend() async {
        let store = DeckStore()
        store.api = DeckAPI(demo: DemoBackend(scenario: "locked"))
        store.isConnected = true
        await store.refresh()
        XCTAssertTrue(store.canSend, "state.locked locks model controls, not chat")
        XCTAssertFalse(store.canManage)
        XCTAssertFalse(store.canManage(on: ["head"]))
    }

    @MainActor
    func testResumingRecoveryUnlocksModelControlsAfterUnloadingEverything() async throws {
        let store = DeckStore()
        store.api = DeckAPI(demo: DemoBackend(scenario: "locked"))
        store.isConnected = true
        store.isReachable = true
        await store.refresh()
        XCTAssertEqual(store.state?.maintenance, true)
        XCTAssertFalse(store.state?.running.isEmpty ?? true)
        await store.resumeRecovery()
        XCTAssertNil(store.errorMessage)
        let state = try XCTUnwrap(store.state)
        XCTAssertFalse(state.locked)
        XCTAssertFalse(state.maintenance)
        XCTAssertEqual(state.lockReason, "")
        XCTAssertTrue(state.running.isEmpty, "The guard unloads every machine before admission reopens")
        XCTAssertTrue(store.canManage)
        XCTAssertEqual(store.notice, "Recovery finished. Model changes are available again.")
    }

    @MainActor
    func testAGuardWithoutLanesKeepsControlsWaitingForAnyOperation() {
        let store = DeckStore()
        store.isConnected = true
        store.isReachable = true
        var state = DemoBackend().initialState()
        state.lanes = nil
        state.loading = LoadProgress(model: "demo-mlx-qwen", fraction: 0.2, elapsedSeconds: 1, typicalSeconds: 3, source: "fixture")
        store.state = state
        XCTAssertFalse(store.canManage, "An older guard runs one operation at a time for the whole fleet")
        XCTAssertFalse(store.canManage(on: ["head"]))
        state.lanes = DemoBackend().initialState().lanes
        state.lanes?[1].held = true
        store.state = state
        XCTAssertTrue(store.canManage, "With lanes, a load holds only its own machine")
        XCTAssertFalse(store.canManage(on: ["m3-ultra"]))
        XCTAssertTrue(store.canManage(on: ["head", "worker"]))
    }

    @MainActor
    func testWakeAndSleepReachTheGuardWhileModelControlsAreLocked() async throws {
        let store = DeckStore()
        store.api = DeckAPI(demo: DemoBackend(scenario: "locked"))
        store.isConnected = true
        await store.refresh()
        XCTAssertFalse(store.canManage)
        let pc = try XCTUnwrap(store.fleet.machines.first { $0.kind == .windowsPC })
        XCTAssertEqual(pc.powerAction, .sleep)
        await store.sleep(machine: pc.id)
        XCTAssertNil(store.errorMessage)
        XCTAssertTrue(store.powerRequests.isEmpty)
        XCTAssertEqual(store.fleet.machine(pc.id)?.power?.state, "sleeping")
        XCTAssertNil(store.fleet.machine(pc.id)?.powerAction, "Nothing is offered while the change is under way")
        await store.wake(machine: "m3-ultra")
        XCTAssertEqual(store.errorMessage, "This machine has no power control in the machine registry.")
    }

    @MainActor
    func testAPowerChangeWaitsForAReadThatStartsAfterIt() async throws {
        let backend = DemoBackend()
        let before = try await backend.respond("state")
        let pc = try XCTUnwrap(Fleet(try JSONDecoder().decode(DeckState.self, from: before)).machines.first { $0.kind == .windowsPC })
        _ = try await backend.respond("machines/\(pc.id)/sleep", method: "POST", body: .object([:]))
        let after = try await backend.respond("state")
        let fixture = try await makeFixture()
        let reads = OrderedReads()
        fixture.responseOverride = { request in
            switch request.url?.lastPathComponent {
            case "sleep": reads.mark("slept"); return (Data("{}".utf8), 0, 200)
            // The poll's read starts before the sleep request and answers after it.
            case "state":
                if reads.has("slept") { return (after, 0, 200) }
                return (before, reads.first("state") ? 0.3 : 0, 200)
            case "chats": return (Data(#"{"chats":[]}"#.utf8), 0, 200)
            default: return nil
            }
        }
        StoreURLProtocol.fixture = fixture
        defer { StoreURLProtocol.fixture = nil }
        let store = DeckStore()
        store.api = makeAPI(URL(string: "https://new-fixture.invalid/bridge/model-deck")!, "fixture-power-key")
        store.isConnected = true
        store.isReachable = true
        store.state = try JSONDecoder().decode(DeckState.self, from: before)
        let poll = Task { await store.refresh() }
        for _ in 0..<100 where !reads.has("state") { try await Task.sleep(for: .milliseconds(10)) }
        await store.sleep(machine: pc.id)
        XCTAssertTrue(store.powerRequests.isEmpty)
        XCTAssertEqual(store.fleet.machine(pc.id)?.power?.state, "sleeping",
                       "The control re-enables only once the state shows the change")
        await poll.value
    }

    @MainActor
    func testAnOlderTaskIndexReadNeverLandsOverANewerOne() async throws {
        let backend = DemoBackend()
        let older = try await backend.respond("orchestration")
        _ = try await backend.respond("orchestration/projects", method: "POST",
                                  body: ["kind": "assistant", "name": "Added lab", "source": "", "testCommand": ""])
        let newer = try await backend.respond("orchestration")
        let fixture = try await makeFixture()
        let reads = OrderedReads()
        fixture.responseOverride = { request in
            switch request.url?.lastPathComponent {
            // The poll's read starts first and answers last.
            case "orchestration": return reads.first("orchestration") ? (older, 0.3, 200) : (newer, 0, 200)
            case "chats": return (Data(#"{"chats":[]}"#.utf8), 0, 200)
            default: return nil
            }
        }
        StoreURLProtocol.fixture = fixture
        defer { StoreURLProtocol.fixture = nil }
        let store = DeckStore()
        store.api = makeAPI(URL(string: "https://new-fixture.invalid/bridge/model-deck")!, "fixture-tasks-key")
        store.isConnected = true
        store.isReachable = true
        let poll = Task { await store.refresh() }
        for _ in 0..<100 where !reads.has("orchestration") { try await Task.sleep(for: .milliseconds(10)) }
        await store.refreshTasks()
        await poll.value
        XCTAssertEqual(store.taskIndex?.projects.map(\.name).contains("Added lab"), true,
                       "The poll's older index did not replace the newer one")
    }

    @MainActor
    func testAVLLMProfileLimitsImagesAcrossTheConversation() throws {
        let store = DeckStore()
        store.state = DemoBackend().initialState()
        let vllm = try XCTUnwrap(store.models.first { $0.engine == "vllm" && $0.capabilities?.maxImages == 4 })
        let llama = try XCTUnwrap(store.models.first { $0.engine == "llama.cpp" && $0.capabilities?.vision == true })
        let image = JSONValue.string("data:image/jpeg;base64,AA==")
        store.chat = DeckChat(id: "dddd00000000000000000099", title: "Photos", model: vllm.id, createdAt: 1, updatedAt: 1,
                              messages: [ChatMessage(id: "m1", role: "user", content: "Look", createdAt: 1, images: [image, image, image])],
                              parameters: GenerationSettings(temperature: 0.7, max_tokens: 512, top_p: 1))
        XCTAssertEqual(store.sentImageCount, 3)
        XCTAssertNil(store.imageLimitError(model: vllm.id, carried: 3, adding: 1))
        XCTAssertEqual(store.imageLimitError(model: vllm.id, carried: 3, adding: 2),
                       "This conversation already has 3 images, and this model reads up to 4 images in one conversation. Start a new conversation to send more.")
        XCTAssertEqual(store.imageLimitError(model: vllm.id, carried: 0, adding: 5),
                       "This model reads up to 4 images in one conversation. Send fewer images.")
        XCTAssertNil(store.imageLimitError(model: llama.id, carried: 12, adding: 4), "llama.cpp takes four per message")
        XCTAssertNil(store.imageLimitError(model: vllm.id, carried: 9, adding: 0), "A message without images is never held")
    }

    @MainActor
    func testAnIdleConversationIsReadAtTheIdleCadenceAndARunningOneOnEveryPoll() async throws {
        let backend = DemoBackend()
        let chatData = try await backend.respond("chats/dddd00000000000000000011")
        let chat = try JSONDecoder().decode(DeckChat.self, from: chatData)
        XCTAssertNil(chat.activeRequest)
        let fixture = try await makeFixture()
        let reads = OrderedReads()
        fixture.responseOverride = { request in
            if request.url?.lastPathComponent == chat.id { reads.mark("chat"); return (chatData, 0, 200) }
            if request.url?.lastPathComponent == "chats" { return (Data(#"{"chats":[]}"#.utf8), 0, 200) }
            return nil
        }
        StoreURLProtocol.fixture = fixture
        defer { StoreURLProtocol.fixture = nil }
        let store = DeckStore()
        store.api = makeAPI(URL(string: "https://new-fixture.invalid/bridge/model-deck")!, "fixture-cadence-key")
        store.isConnected = true
        store.isReachable = true
        store.chat = chat
        await store.refresh()
        await store.refresh()
        XCTAssertEqual(reads.count("chat"), 1, "Polls a second apart read an idle conversation once")
        var running = chat
        running.activeRequest = "dddd00000000000000000077"
        store.chat = running
        await store.refresh()
        XCTAssertEqual(reads.count("chat"), 2, "A running reply is read on every poll")
    }

    @MainActor
    func testALoadElsewhereLeavesTheOpenConversationOnItsModel() async throws {
        let store = DeckStore()
        let api = DeckAPI(demo: DemoBackend())
        store.api = api
        store.isConnected = true
        await store.refresh()
        await store.openChat("dddd00000000000000000011")
        XCTAssertEqual(store.selectedModelID, "demo-qwen-32b")
        try await api.send("models/load", body: ["model": "demo-cpu-diagnostic"])
        try await Task.sleep(for: .milliseconds(3_200))
        await store.refresh()
        XCTAssertEqual(store.state?.running.contains("demo-cpu-diagnostic"), true)
        XCTAssertEqual(store.selectedModelID, "demo-qwen-32b", "A finished load does not take over the open conversation")
        let _: DeckChat = try await api.request("chats/dddd00000000000000000011/settings", method: "PUT", body: ["model": "demo-cpu-diagnostic"])
        // An idle conversation is read again at the idle cadence.
        try await Task.sleep(for: .seconds(5.1))
        await store.refresh()
        XCTAssertEqual(store.selectedModelID, "demo-cpu-diagnostic", "The composer follows the conversation's own model")
    }

    @MainActor
    func testAQueuedMessageSendsWhenTheReplyCompletes() async throws {
        let store = DeckStore()
        store.api = DeckAPI(demo: DemoBackend())
        store.isConnected = true
        await store.refresh()
        XCTAssertFalse(store.canQueue, "Nothing is running yet, so the message sends directly")
        let sent = await store.sendMessage("UI test quick reply")
        XCTAssertTrue(sent)
        XCTAssertTrue(store.canQueue)
        store.queueMessage("  Queued follow-up  ")
        XCTAssertEqual(store.queuedMessages.map(\.content), ["Queued follow-up"])
        XCTAssertFalse(store.queueHeld)
        // A model loaded elsewhere moves the selection while the reply runs.
        let original = try XCTUnwrap(store.chat?.model)
        let other = try XCTUnwrap(store.models.first { $0.id != original && $0.available != false }?.id)
        store.selectedModelID = other
        try await Task.sleep(for: .milliseconds(900))
        store.isBusy = true
        await store.refresh()
        XCTAssertEqual(store.chat?.messages[1].status, "completed")
        XCTAssertEqual(store.queuedMessages.count, 1, "A busy store waits for a later refresh")
        XCTAssertFalse(store.queueHeld, "Waiting is not a failure")
        store.isBusy = false
        await store.refresh()
        XCTAssertTrue(store.queuedMessages.isEmpty, "The queued message went out when the reply completed")
        XCTAssertEqual(store.chat?.messages.count, 4)
        XCTAssertEqual(store.chat?.messages[2].content, "Queued follow-up")
        XCTAssertEqual(store.chat?.model, original, "A queued message goes to the model it was written for")
        XCTAssertEqual(store.selectedModelID, other)
        XCTAssertNotNil(store.chat?.activeRequest)
    }

    @MainActor
    func testANewMessageResumesAHeldQueueAfterItsReplyCompletes() async throws {
        let store = DeckStore()
        store.api = DeckAPI(demo: DemoBackend())
        store.isConnected = true
        await store.refresh()
        let sent = await store.sendMessage("UI test stop generation")
        XCTAssertTrue(sent)
        store.queueMessage("Resumed follow-up")
        await store.stopResponse()
        XCTAssertTrue(store.queueHeld)
        let corrected = await store.sendMessage("UI test quick reply")
        XCTAssertTrue(corrected)
        XCTAssertFalse(store.queueHeld, "A new message resumes the queue")
        XCTAssertEqual(store.queuedMessages.count, 1, "The queued message waits for the new reply")
        try await Task.sleep(for: .milliseconds(900))
        await store.refresh()
        XCTAssertTrue(store.queuedMessages.isEmpty)
        XCTAssertEqual(store.chat?.messages.count, 6)
        XCTAssertEqual(store.chat?.messages[4].role, "user")
        XCTAssertEqual(store.chat?.messages[4].content, "Resumed follow-up")
        XCTAssertNotNil(store.chat?.activeRequest)
    }

    @MainActor
    func testAStoppedReplyHoldsTheQueueUntilItIsSent() async throws {
        let store = DeckStore()
        store.api = DeckAPI(demo: DemoBackend())
        store.isConnected = true
        await store.refresh()
        let sent = await store.sendMessage("UI test stop generation")
        XCTAssertTrue(sent)
        store.queueMessage("Held follow-up")
        await store.stopResponse()
        XCTAssertNil(store.chat?.activeRequest)
        XCTAssertEqual(store.chat?.messages[1].status, "cancelled")
        XCTAssertEqual(store.queuedMessages.map(\.content), ["Held follow-up"], "A stopped reply does not send the queue")
        XCTAssertTrue(store.queueHeld)
        await store.refresh()
        XCTAssertEqual(store.queuedMessages.count, 1, "Polling never sends a held message")
        await store.sendQueuedMessage()
        XCTAssertTrue(store.queuedMessages.isEmpty)
        XCTAssertEqual(store.chat?.messages.count, 4)
        XCTAssertEqual(store.chat?.messages[2].content, "Held follow-up")
        XCTAssertNotNil(store.chat?.activeRequest)
        store.queueMessage("Removed follow-up")
        XCTAssertEqual(store.queuedMessages.count, 1)
        store.removeQueuedMessage(store.queuedMessages[0].id)
        XCTAssertTrue(store.queuedMessages.isEmpty)
    }

    @MainActor
    func testDeletingTheOpenChatStopsItsReplyAndDropsItsQueue() async throws {
        let store = DeckStore()
        await store.exploreDemo()
        let sent = await store.sendMessage("UI test stop generation")
        XCTAssertTrue(sent)
        let id = try XCTUnwrap(store.chat?.id)
        let requestID = try XCTUnwrap(store.chat?.activeRequest)
        let model = store.selectedModelID
        XCTAssertTrue(store.queueMessage("Never send this deleted follow-up"))

        let deleted = await store.deleteChat(id)
        XCTAssertTrue(deleted)
        XCTAssertNil(store.chat)
        XCTAssertNil(store.queues[id])
        XCTAssertFalse(store.chats.contains { $0.id == id })
        XCTAssertEqual(store.selectedModelID, model, "Deleting a chat keeps its model available for a new conversation")
        XCTAssertEqual(store.traces.first { $0.id == requestID }?.status, "cancelled")
        XCTAssertTrue(store.canSend)
        await store.openChat(id)
        XCTAssertNil(store.chat, "A stale history row cannot reopen a deleted conversation")
        XCTAssertNil(store.errorMessage)
    }

    @MainActor
    func testDeletingAnotherChatPreservesTheOpenConversation() async throws {
        let store = DeckStore()
        await store.exploreDemo()
        let sent = await store.sendMessage("UI test stop generation")
        XCTAssertTrue(sent)
        let target = try XCTUnwrap(store.chat?.id)
        XCTAssertTrue(store.queueMessage("Queued only in the deleted chat"))
        await store.openChat("dddd00000000000000000011")
        let opened = try XCTUnwrap(store.chat)
        let model = store.selectedModelID

        let deleted = await store.deleteChat(target)
        XCTAssertTrue(deleted)
        XCTAssertEqual(store.chat, opened)
        XCTAssertEqual(store.selectedModelID, model)
        XCTAssertNil(store.queues[target])
        XCTAssertFalse(store.chats.contains { $0.id == target })
        XCTAssertTrue(store.chats.contains { $0.id == opened.id })
    }

    @MainActor
    func testFailedOrBusyDeletionKeepsTheChatAndQueue() async throws {
        let store = DeckStore()
        await store.exploreDemo()
        let sent = await store.sendMessage("UI test stop generation")
        XCTAssertTrue(sent)
        XCTAssertTrue(store.queueMessage("Keep this follow-up"))
        let chat = try XCTUnwrap(store.chat)
        let queue = store.queues[chat.id]
        store.isBusy = true
        let busy = await store.deleteChat(chat.id)
        XCTAssertFalse(busy, "A pending send or open action owns the store until it settles")
        XCTAssertEqual(store.chat, chat)
        XCTAssertEqual(store.queues[chat.id], queue)
        store.isBusy = false

        let fixture = try await makeFixture()
        fixture.responseOverride = { request in
            if request.httpMethod == "DELETE" {
                return (Data(#"{"error":{"message":"Fixture deletion refused. Try again."}}"#.utf8), 0, 409)
            }
            return nil
        }
        StoreURLProtocol.fixture = fixture
        defer { StoreURLProtocol.fixture = nil }
        store.api = makeAPI(URL(string: "https://new-fixture.invalid/bridge/model-deck")!, "fixture-deletion-key")
        let refused = await store.deleteChat(chat.id)
        XCTAssertFalse(refused)
        XCTAssertEqual(store.chat, chat)
        XCTAssertEqual(store.queues[chat.id], queue)
        XCTAssertEqual(store.errorMessage, "Fixture deletion refused. Try again.")
    }

    @MainActor
    func testDeletionIgnoresOldHistoryAndThePendingChatReadFailure() async throws {
        let backend = DemoBackend()
        let chatData = try await backend.respond("chats/dddd00000000000000000011")
        let chat = try JSONDecoder().decode(DeckChat.self, from: chatData)
        let summaries = try await backend.respond("chats")
        let fixture = try await makeFixture()
        let reads = DelayedChatRead()
        fixture.responseOverride = { request in
            if request.url?.lastPathComponent == "chats" { return (summaries, 0, 200) }
            if request.url?.lastPathComponent == chat.id {
                if request.httpMethod == "DELETE" { return (Data(#"{"deleted":true}"#.utf8), 0, 200) }
                reads.begin()
                return (Data(#"{"error":{"message":"Conversation not found."}}"#.utf8), 0.2, 409)
            }
            return nil
        }
        StoreURLProtocol.fixture = fixture
        defer { StoreURLProtocol.fixture = nil }
        let store = DeckStore()
        store.api = makeAPI(URL(string: "https://new-fixture.invalid/bridge/model-deck")!, "fixture-deletion-key")
        store.isConnected = true
        store.isReachable = true
        store.chat = chat
        let polling = Task { await store.refresh() }
        for _ in 0..<100 {
            if reads.started { break }
            try await Task.sleep(for: .milliseconds(10))
        }
        XCTAssertTrue(reads.started)
        let deleted = await store.deleteChat(chat.id)
        XCTAssertTrue(deleted)
        await polling.value

        XCTAssertNil(store.chat)
        XCTAssertFalse(store.chats.contains { $0.id == chat.id }, "A pre-deletion history snapshot must not restore its row")
        XCTAssertTrue(store.isReachable, "The deleted chat's late error is not a connection failure")
        XCTAssertNil(store.errorMessage)
    }

    @MainActor
    func testAPollStartedBeforeAStopCannotRestoreTheOlderConversation() async throws {
        let backend = DemoBackend()
        let before = try JSONDecoder().decode(DeckChat.self, from: try await backend.respond("chats/dddd00000000000000000011"))
        var after = before
        after.title = "Stopped fixture"
        let beforeData = try JSONEncoder().encode(before)
        let afterData = try JSONEncoder().encode(after)
        let summaries = try await backend.respond("chats")
        let fixture = try await makeFixture()
        let reads = DelayedChatRead()
        fixture.responseOverride = { request in
            if request.url?.lastPathComponent == "chats" { return (summaries, 0, 200) }
            if request.url?.lastPathComponent == "stop" { return (afterData, 0, 200) }
            if request.url?.lastPathComponent == before.id {
                if reads.started { return (afterData, 1.5, 200) }
                reads.begin()
                return (beforeData, 0.4, 200)
            }
            return nil
        }
        StoreURLProtocol.fixture = fixture
        defer { StoreURLProtocol.fixture = nil }
        let store = DeckStore()
        store.api = makeAPI(URL(string: "https://new-fixture.invalid/bridge/model-deck")!, "fixture-stale-chat-key")
        store.isConnected = true
        store.isReachable = true
        store.chat = before
        let polling = Task { await store.refresh() }
        for _ in 0..<100 {
            if reads.started { break }
            try await Task.sleep(for: .milliseconds(10))
        }
        XCTAssertTrue(reads.started)
        await store.stopResponse()
        XCTAssertEqual(store.chat?.title, after.title)
        try await Task.sleep(for: .milliseconds(700))
        XCTAssertEqual(store.chat?.title, after.title, "The read that began before the stop must not replace its answer")
        await polling.value
        XCTAssertEqual(store.chat?.title, after.title)
        XCTAssertNil(store.errorMessage)
    }

    @MainActor
    func testACancelledActionIsNotReportedAsAFailure() async {
        let store = DeckStore()
        await store.exploreDemo()
        await store.perform { throw CancellationError() }
        XCTAssertNil(store.errorMessage, "Leaving the app mid-send cancels the request; that is not an error to show")
        XCTAssertFalse(store.isBusy)
    }

    @MainActor
    func testStartingASessionEmptiesTheFeedAndRecordsFromNowOn() async throws {
        let store = DeckStore()
        store.api = DeckAPI(demo: DemoBackend())
        store.isConnected = true
        await store.refresh()
        XCTAssertEqual(store.traces.count, 3)

        let created = await store.startRequestSession()
        XCTAssertNotNil(created)
        XCTAssertTrue(store.traces.isEmpty, "The new session starts with nothing recorded")

        let sessions: SessionsResponse = try await XCTUnwrap(store.api).request("sessions")
        XCTAssertEqual(sessions.sessions.first(where: { $0.endedAt == nil })?.id, created)
        XCTAssertEqual(sessions.sessions.count, 3)

        await store.deleteSessionData()
        let cleared: SessionsResponse = try await XCTUnwrap(store.api).request("sessions")
        XCTAssertEqual(cleared.sessions.count, 1)
        XCTAssertEqual(store.notice, "Session data deleted. A new session is recording from now on.")
    }

    private func makeFixture() async throws -> StoreNetworkFixture {
        let bytes = try await DemoBackend().respond("state")
        var old = try JSONDecoder().decode(DeckState.self, from: bytes)
        old.models[0].id = "demo-old-server"
        old.models[0].name = "Old fixture server"
        old.running = []
        var new = old
        new.models[0].id = "demo-new-server"
        new.models[0].name = "New fixture server"
        return try StoreNetworkFixture(oldState: old, newState: new)
    }

    private func makeAPI(_ url: URL, _ token: String) -> DeckAPI {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [StoreURLProtocol.self]
        let injected = URLSession(configuration: configuration)
        let api = DeckAPI(baseURL: url, token: token, session: injected)
        injected.invalidateAndCancel()
        return api
    }

    private func waitForOldRequest(_ fixture: StoreNetworkFixture) async throws {
        for _ in 0..<100 {
            if fixture.oldRequestStarted { return }
            try await Task.sleep(for: .milliseconds(10))
        }
        throw DeckAPIError("The isolated old-server fixture request did not start.")
    }
}

private final class StoreNetworkFixture: @unchecked Sendable {
    let oldState: DeckState
    let oldData: Data
    private var newData: Data
    private let lock = NSLock()
    private var oldStarted = false
    private var newRequests = 0
    private var isOffline = false
    var responseOverride: ((URLRequest) throws -> (Data, TimeInterval, Int)?)?
    var oldRequestStarted: Bool { lock.withLock { oldStarted } }
    var newStateRequests: Int { lock.withLock { newRequests } }
    var offline: Bool {
        get { lock.withLock { isOffline } }
        set { lock.withLock { isOffline = newValue } }
    }

    init(oldState: DeckState, newState: DeckState) throws {
        self.oldState = oldState
        oldData = try JSONEncoder().encode(oldState)
        newData = try JSONEncoder().encode(newState)
    }

    func updateState(_ state: DeckState) throws {
        let data = try JSONEncoder().encode(state)
        lock.withLock { newData = data }
    }

    func response(for request: URLRequest) throws -> (Data, TimeInterval, Int) {
        if let response = try responseOverride?(request) { return response }
        if request.url?.lastPathComponent == "state" {
            if request.url?.host == "old-fixture.invalid" {
                lock.withLock { oldStarted = true }
                return (oldData, 0.6, 200)
            }
            lock.withLock { newRequests += 1 }
            if offline { throw URLError(.notConnectedToInternet) }
            return (lock.withLock { newData }, 0, 200)
        }
        if request.url?.lastPathComponent == "chats" { return (Data(#"{"chats":[]}"#.utf8), 0, 200) }
        return (Data(#"{"requests":[],"retentionHours":72}"#.utf8), 0, 200)
    }
}

/// Which fixture requests have started, for tests that order a slow read against a later one.
private final class OrderedReads: @unchecked Sendable {
    private let lock = NSLock()
    private var seen: [String: Int] = [:]
    /// Records a read and says whether it is the first of its kind.
    func first(_ name: String) -> Bool { lock.withLock { seen[name, default: 0] += 1; return seen[name] == 1 } }
    func mark(_ name: String) { lock.withLock { seen[name, default: 0] += 1 } }
    func has(_ name: String) -> Bool { lock.withLock { seen[name] != nil } }
    func count(_ name: String) -> Int { lock.withLock { seen[name] ?? 0 } }
}

private final class DelayedChatRead: @unchecked Sendable {
    private let lock = NSLock()
    private var didStart = false
    var started: Bool { lock.withLock { didStart } }
    func begin() { lock.withLock { didStart = true } }
}

private final class StoreURLProtocol: URLProtocol, @unchecked Sendable {
    static var fixture: StoreNetworkFixture?
    private let lock = NSLock()
    private var stopped = false
    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        guard let fixture = Self.fixture, let url = request.url else {
            client?.urlProtocol(self, didFailWithError: URLError(.notConnectedToInternet))
            return
        }
        let data: Data
        let delay: TimeInterval
        let status: Int
        do { (data, delay, status) = try fixture.response(for: request) }
        catch { client?.urlProtocol(self, didFailWithError: error); return }
        DispatchQueue.global().asyncAfter(deadline: .now() + delay) { [self] in
            guard !lock.withLock({ stopped }) else { return }
            let response = HTTPURLResponse(url: url, statusCode: status, httpVersion: nil, headerFields: nil)!
            client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
            client?.urlProtocol(self, didLoad: data)
            client?.urlProtocolDidFinishLoading(self)
        }
    }

    override func stopLoading() { lock.withLock { stopped = true } }
}
