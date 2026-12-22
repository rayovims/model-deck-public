import XCTest
@testable import ModelDeck

/// The Developer monitor, durable sessions, parallel admission and the maximum
/// settings measurement, checked against the offline fixture backend.
final class MonitorTests: XCTestCase {
    private func api(_ scenario: String = "standard") -> DeckAPI { DeckAPI(demo: DemoBackend(scenario: scenario)) }

    // MARK: live metrics

    func testGenerationRateSumsLiveRequestsAndFallsBackToCounters() {
        var first = trace(id: "a", status: "generating")
        first.decodeTps = 18.5
        var second = trace(id: "b", status: "generating")
        second.decodeTps = 21.5
        second.decodeTpsEstimated = true
        let idle = trace(id: "c", status: "completed")

        let measured = LiveMetrics.generationRate([first, second, idle], counters: [])
        XCTAssertEqual(measured.value ?? 0, 40, accuracy: 0.001)
        XCTAssertTrue(measured.estimated, "An estimated contributor marks the whole reading estimated")
        XCTAssertEqual(measured.requests, 2)

        var unmeasured = trace(id: "d", status: "generating")
        unmeasured.model = "counted"
        let counters = [RuntimeCounters(model: "counted", engine: "llama.cpp", at: 0, slotsTotal: 4,
                                        requestsProcessing: 1, requestsDeferred: 0, busySlots: 1,
                                        kvCacheUsage: 0.2, kvCacheTokens: 100, promptTps: 900, decodeTps: 33)]
        let fallback = LiveMetrics.generationRate([unmeasured], counters: counters)
        XCTAssertEqual(fallback.value, 33)
        XCTAssertFalse(fallback.estimated)

        XCTAssertNil(LiveMetrics.generationRate([idle], counters: counters).value)
        XCTAssertEqual(LiveMetrics.generationRate([idle], counters: counters).requests, 0)
    }

    func testContextUseAndPercentMatchTheWebReadings() throws {
        var full = trace(id: "a", status: "generating")
        full.contextUsed = 140_000
        full.contextTotal = 131_072
        let use = try XCTUnwrap(LiveMetrics.contextUse(full))
        XCTAssertEqual(use.used, 131_072, "A reading never exceeds the window it is measured against")
        XCTAssertEqual(use.percent, 100, accuracy: 0.001)

        var partial = trace(id: "b", status: "generating")
        partial.contextUsed = 6_554
        partial.contextTotal = 131_072
        XCTAssertEqual(LiveMetrics.contextUse(partial)?.percent ?? 0, 5.0003, accuracy: 0.001)
        XCTAssertEqual(LiveMetrics.percent(LiveMetrics.contextUse(partial)?.percent), "5.0%")
        XCTAssertEqual(LiveMetrics.percent(42.4), "42%")
        XCTAssertEqual(LiveMetrics.percent(nil), "—")
        XCTAssertNil(LiveMetrics.contextUse(nil))

        var missing = trace(id: "c", status: "generating")
        missing.contextUsed = 400
        missing.contextTotal = 0
        XCTAssertNil(LiveMetrics.contextUse(missing), "A zero window is not a measurement")
        var unreported = trace(id: "d", status: "generating")
        unreported.contextTotal = 131_072
        XCTAssertNil(LiveMetrics.contextUse(unreported), "A window with no reading is not a measurement")
    }

    func testOutputTokensPrefersCountedTokensOverChunks() {
        var counted = trace(id: "a", status: "generating")
        counted.completionTokens = 12
        counted.generatedChunks = 40
        XCTAssertEqual(LiveMetrics.outputTokens(counted), 12)
        counted.completionTokens = nil
        XCTAssertEqual(LiveMetrics.outputTokens(counted), 40)
        counted.generatedChunks = nil
        XCTAssertNil(LiveMetrics.outputTokens(counted))
    }

    func testRequestLogNamesEachStageInOrder() {
        var row = trace(id: "abc", status: "completed")
        row.method = "POST"
        row.endpoint = "/v1/chat/completions"
        row.source = "personal"
        row.startedAt = 1_000
        row.admittedAt = 1_002
        row.queuedMs = 2_000
        row.promptTokens = 2_048
        row.promptTps = 1_024
        row.ttftMs = 500
        row.decodeTps = 30
        row.completionTokens = 90
        row.completedAt = 1_010
        row.finishReason = "stop"
        row.promptProgress = PromptProgress(total: 2_048, processed: 2_048, cache: 512, time_ms: 2_000)

        let lines = LiveMetrics.requestLog([row], name: { _ in "Qwen" })
        XCTAssertEqual(lines.map(\.kind), [.request, .queue, .prompt, .first, .done])
        XCTAssertEqual(lines[0].text, "POST /v1/chat/completions from Personal API for Qwen")
        XCTAssertEqual(lines[1].text, "waited 2.0 s for a free sequence")
        XCTAssertTrue(lines[2].text.contains("512 cached"), lines[2].text)
        XCTAssertEqual(lines[3].text, "first token after 500 ms")
        XCTAssertTrue(lines[4].text.contains("stop reason stop"), lines[4].text)
        XCTAssertEqual(Set(lines.map(\.id)).count, lines.count, "Every log line needs its own identity")

        var waiting = trace(id: "def", status: "queued")
        waiting.startedAt = 2_000
        let queuedOnly = LiveMetrics.requestLog([waiting], name: { $0 })
        XCTAssertEqual(queuedOnly.map(\.kind), [.request, .queue])
        XCTAssertEqual(queuedOnly[1].text, "waiting for a free sequence")

        // Per-call counters reset each round; the total covers every call.
        row.round = 2
        row.totalCompletionTokens = 250
        let tools = LiveMetrics.requestLog([row], name: { _ in "Qwen" })
        XCTAssertEqual(tools.last?.text, "finished 250 tokens in 8.0 s over 2 model calls, the last at 30.0 tok/s, stop reason stop")
        row.round = nil
        row.decodeTps = nil
        XCTAssertEqual(LiveMetrics.requestLog([row], name: { _ in "Qwen" }).last?.text, "finished 250 tokens in 8.0 s, stop reason stop")
    }

    func testTheRequestLogOrdersSeveralRequestsAndNamesAFailure() {
        var first = trace(id: "aaa", status: "completed")
        first.startedAt = 100
        first.admittedAt = 100
        first.promptTokens = 512
        first.ttftMs = 200
        first.decodeTps = 30
        first.completionTokens = 40
        first.completedAt = 105
        first.finishReason = "stop"

        var failed = trace(id: "bbb", status: "failed")
        failed.source = "gateway"
        failed.startedAt = 102
        failed.completedAt = 103
        failed.error = "The request exceeded its context window."

        let lines = LiveMetrics.requestLog([first, failed], name: { $0 == "demo-qwen-32b" ? "Qwen" : $0 })
        XCTAssertEqual(lines.map(\.at), lines.map(\.at).sorted(), "Lines read in the order the machine produced them")
        XCTAssertEqual(lines.map(\.requestID), ["aaa", "aaa", "aaa", "bbb", "bbb", "aaa"])
        XCTAssertEqual(lines.first { $0.kind == .failed }?.text, "failed: The request exceeded its context window.")
        XCTAssertTrue(lines[3].text.contains("from Gateway for"), lines[3].text)
        XCTAssertEqual(LiveMetrics.requestLog([first, failed], name: { $0 }, limit: 2).count, 2,
                       "The log keeps the most recent lines within its limit")
    }

    // MARK: durable sessions

    func testSessionsCountTokensAndANewSessionStartsEmpty() async throws {
        let client = api()
        let listed: SessionsResponse = try await client.request("sessions")
        XCTAssertEqual(listed.sessions.count, 2)
        let open = try XCTUnwrap(listed.sessions.first { $0.endedAt == nil })
        XCTAssertEqual(open.requestCount, 2)
        XCTAssertEqual(open.outputTokens, 2_468, "Totals prefer the whole request over its last model call")
        XCTAssertEqual(open.inputTokens, 25_344)
        XCTAssertEqual(open.errors, 0)
        let imported = try XCTUnwrap(listed.sessions.first { $0.name == "Imported history" })
        XCTAssertEqual(imported.errors, 1)
        XCTAssertNotNil(imported.endedAt)

        let created: CreatedSession = try await client.request("sessions", method: "POST", body: .object([:]))
        let after: SessionsResponse = try await client.request("sessions")
        XCTAssertEqual(after.sessions.count, 3)
        XCTAssertEqual(after.sessions.first(where: { $0.endedAt == nil })?.id, created.id)
        XCTAssertEqual(after.sessions.first(where: { $0.id == created.id })?.requestCount, 0)
        XCTAssertNotNil(after.sessions.first(where: { $0.id == open.id })?.endedAt,
                        "Starting a session closes the one that was open")
    }

    func testIncrementalPagesOnlyCarryRowsWrittenSinceTheLastPoll() async throws {
        let client = api()
        let first: RequestsResponse = try await client.request("requests")
        XCTAssertEqual(first.requests.count, 3)
        let serverTime = try XCTUnwrap(first.serverTime)
        XCTAssertNotNil(first.currentSessionId)

        let quiet: RequestsResponse = try await client.request("requests?since=\(serverTime)")
        XCTAssertTrue(quiet.requests.isEmpty, "Nothing changed, so nothing travels")

        let session = try XCTUnwrap(first.currentSessionId)
        let scoped: RequestsResponse = try await client.request("requests?session=\(session)")
        XCTAssertEqual(scoped.requests.count, 2)
        XCTAssertTrue(scoped.requests.allSatisfy { $0.sessionId == session })

        let newest = try XCTUnwrap(first.requests.first)
        let older: RequestsResponse = try await client.request("requests?before=\(newest.startedAt):\(newest.id)")
        XCTAssertFalse(older.requests.contains { $0.id == newest.id })
        XCTAssertEqual(older.requests.count, 2)
    }

    func testDeletingSessionDataClearsEveryRecordAndStartsOneSession() async throws {
        let client = api()
        try await client.send("sessions", method: "DELETE")
        let sessions: SessionsResponse = try await client.request("sessions")
        XCTAssertEqual(sessions.sessions.count, 1)
        XCTAssertEqual(sessions.sessions.first?.name, "Session 1")
        XCTAssertEqual(sessions.sessions.first?.requestCount, 0)
        let page: RequestsResponse = try await client.request("requests")
        XCTAssertTrue(page.requests.isEmpty)
        await assertFailure(status: 404) { let _: RequestDetail = try await client.request("requests/dddd00000000000000000031") }
    }

    func testRequestDetailCarriesTheBodyAndTheAssembledReply() async throws {
        let client = api()
        let chat: DeckChat = try await client.request("chats", method: "POST", body: .object(["model": .string("demo-qwen-32b")]))
        _ = try await client.request("chats/\(chat.id)/messages", method: "POST",
                                     body: .object(["content": .string("Explain the monitor"), "model": .string("demo-qwen-32b")])) as DeckChat
        let finished = try await waitForChat(client, id: chat.id)
        let requestID = try XCTUnwrap(finished.messages.last?.requestId)
        let detail: RequestDetail = try await client.request("requests/\(requestID)")
        let round = try XCTUnwrap(detail.details?.rounds.first)
        XCTAssertEqual(round.number, 1)
        XCTAssertEqual(round.method, "POST")
        XCTAssertEqual(round.endpoint, "/v1/chat/completions")
        XCTAssertEqual(round.request?.object?["model"]?.string, "demo-qwen-32b")
        let reply = round.response?.object?["choices"]?.array?.first?.object?["message"]?.object?["content"]?.string
        XCTAssertTrue(reply?.contains("offline demo response") == true, "The reply text is assembled from the stream")
        XCTAssertFalse(round.requestTruncated)
    }

    // MARK: parallel admission

    func testAReadyModelServesRequestsSideBySideAndQueuesTheRest() async throws {
        let client = api()
        var chats: [DeckChat] = []
        for _ in 0..<5 {
            let chat: DeckChat = try await client.request("chats", method: "POST", body: .object(["model": .string("demo-qwen-32b")]))
            chats.append(try await client.request("chats/\(chat.id)/messages", method: "POST",
                body: .object(["content": .string("UI test stop generation"), "model": .string("demo-qwen-32b")])))
        }
        let state: DeckState = try await client.request("state")
        XCTAssertEqual(state.activeRequests, 4, "The profile admits four requests at once")
        XCTAssertEqual(state.queuedRequests, 1, "The fifth waits for a free sequence")
        let counters = try XCTUnwrap(state.runtime.first { $0.model == "demo-qwen-32b" })
        XCTAssertEqual(counters.slotsTotal, 4)
        XCTAssertEqual(counters.requestsProcessing, 4)
        XCTAssertEqual(counters.requestsDeferred, 1)

        let page: RequestsResponse = try await client.request("requests")
        XCTAssertEqual(page.requests.filter { $0.status == "queued" }.count, 1)
        for chat in chats { _ = try await client.request("chats/\(chat.id)/stop", method: "POST", body: .object([:])) as DeckChat }
    }

    func testAControlOperationStillNeedsTheMachineToItself() async throws {
        let client = api()
        let chat: DeckChat = try await client.request("chats", method: "POST", body: .object(["model": .string("demo-qwen-32b")]))
        _ = try await client.request("chats/\(chat.id)/messages", method: "POST",
            body: .object(["content": .string("UI test stop generation"), "model": .string("demo-qwen-32b")])) as DeckChat
        await assertFailure(status: 409) {
            try await client.send("models/load", body: .object(["model": .string("demo-cpu-diagnostic")]))
        }
        _ = try await client.request("chats/\(chat.id)/stop", method: "POST", body: .object([:])) as DeckChat
    }

    func testALoadOnAnotherMachineRunsWhileSpark1Serves() async throws {
        let client = api()
        func conversation(_ model: String) async throws -> DeckChat {
            try await client.request("chats", method: "POST", body: .object(["model": .string(model)]))
        }
        func send(_ chat: DeckChat, _ content: String) async throws {
            try await client.send("chats/\(chat.id)/messages", body: .object(["content": .string(content), "model": .string(chat.model)]))
        }
        let first = try await conversation("demo-qwen-32b")
        try await send(first, "UI test stop generation")
        try await client.send("models/load", body: .object(["model": .string("demo-mlx-qwen")]))

        let state: DeckState = try await client.request("state")
        let head = try XCTUnwrap(state.lane(for: ["head", "worker"]))
        XCTAssertEqual(head.activeRequests, 1)
        XCTAssertFalse(head.held, "Requests never hold a lane")
        let mac = try XCTUnwrap(state.lane(for: ["m3-ultra"]))
        XCTAssertTrue(mac.held)
        XCTAssertEqual(mac.operation, "load")
        XCTAssertEqual(mac.model, "demo-mlx-qwen")

        let second = try await conversation("demo-qwen-32b")
        try await send(second, "UI test stop generation")
        let onTheMac = try await conversation("demo-mlx-qwen")
        do {
            try await send(onTheMac, "Hello")
            XCTFail("A request waits while a load holds its machine")
        } catch let failure as DeckAPIError {
            XCTAssertEqual(failure.statusCode, 409)
            XCTAssertTrue(failure.message.contains("Mac Studio M3 Ultra"), failure.message)
        }
        await assertFailure(status: 409) {
            try await client.send("models/load", body: .object(["model": .string("demo-cpu-diagnostic")]))
        }
        for chat in [first, second] { try await client.send("chats/\(chat.id)/stop") }
    }

    // MARK: machine power

    func testThePCSleepsWakesAndSaysWhyItCannot() async throws {
        let client = api()
        func power(_ machine: String, _ action: String) async throws {
            try await client.send("machines/\(machine)/\(action)", body: .object([:]))
        }
        func refusal(_ operation: () async throws -> Void) async -> String? {
            do { try await operation(); return nil }
            catch let failure as DeckAPIError { XCTAssertEqual(failure.statusCode, 409, failure.message); return failure.message }
            catch { return error.localizedDescription }
        }
        func pc(_ state: DeckState) -> Machine? { state.machines.first { $0.id == "dual-5090" } }

        let noPower = await refusal { try await power("m3-ultra", "wake") }
        XCTAssertEqual(noPower, "This machine has no power control in the machine registry.")

        let chat: DeckChat = try await client.request("chats", method: "POST", body: .object(["model": .string("demo-pc-coder")]))
        try await client.send("chats/\(chat.id)/messages", body: .object(["content": .string("UI test stop generation")]))
        let serving = await refusal { try await power("dual-5090", "sleep") }
        XCTAssertEqual(serving, "Dual RTX 5090 desktop is serving a request or a model operation. Wait for it to finish before putting it to sleep.")
        try await client.send("chats/\(chat.id)/stop")

        try await power("dual-5090", "sleep")
        let sleeping: DeckState = try await client.request("state")
        XCTAssertEqual(pc(sleeping)?.power?.state, "sleeping")
        XCTAssertEqual(pc(sleeping)?.online, true, "The machine still answers until its next probe")

        try await Task.sleep(for: .milliseconds(4_200))
        let asleep: DeckState = try await client.request("state")
        XCTAssertEqual(pc(asleep)?.online, false)
        XCTAssertEqual(pc(asleep)?.power?.state, "asleep")
        XCTAssertEqual(asleep.disks.first { $0.id == "dual-5090" }?.online, false)
        XCTAssertFalse(asleep.models.contains { $0.id == "demo-pc-coder" }, "A sleeping machine's profiles leave the catalog")
        XCTAssertFalse(asleep.running.contains("demo-pc-coder"))
        XCTAssertEqual(asleep.lanes?.contains { $0.id == "dual-5090" }, true, "Its lane stays listed")
        let hidden = await refusal {
            let _: DeckChat = try await client.request("chats", method: "POST", body: .object(["model": .string("demo-pc-coder")]))
        }
        XCTAssertEqual(hidden, "This model is not in the qualified live catalog.")
        let repository: HubRepository = try await client.request("hub/repository?repo=demo-lab%2FQwen-3.5-4B-GGUF")
        let option = try XCTUnwrap(repository.options.first)
        let download: JSONValue = ["repo": .string(repository.repo), "revision": .string(repository.revision),
                                   "option": .string(option.id), "destination": "dual-5090"]
        let offlineDisk = await refusal { try await client.send("downloads", body: download) }
        XCTAssertEqual(offlineDisk, "The selected machine is offline.")
        let already = await refusal { try await power("dual-5090", "sleep") }
        XCTAssertEqual(already, "Dual RTX 5090 desktop is not answering. It may already be asleep.")

        try await power("dual-5090", "wake")
        let waking: DeckState = try await client.request("state")
        XCTAssertEqual(pc(waking)?.power?.state, "waking")
        XCTAssertEqual(pc(waking)?.online, false, "A waking machine answers only once it is up")
        try await Task.sleep(for: .milliseconds(4_200))
        let awake: DeckState = try await client.request("state")
        XCTAssertEqual(pc(awake)?.power?.state, "awake")
        XCTAssertEqual(pc(awake)?.online, true)
        XCTAssertEqual(awake.disks.first { $0.id == "dual-5090" }?.online, true)
        XCTAssertTrue(awake.models.contains { $0.id == "demo-pc-coder" })

        try await client.send("downloads", body: download)
        let downloading = await refusal { try await power("dual-5090", "sleep") }
        XCTAssertEqual(downloading, "A download to Dual RTX 5090 desktop is running. Pause it before putting the machine to sleep.")
    }

    func testAProfileForACopyOnlyThePCHoldsRunsThere() async throws {
        let client = api()
        await assertFailure(status: 409) {
            try await client.send("models/configure", body: .object([
                "artifactId": .string("dddd00000000000000000005"), "engine": .string("vllm"), "context": .number(32_768)
            ]))
        }
        try await client.send("models/configure", body: .object([
            "artifactId": .string("dddd00000000000000000005"), "engine": .string("llama.cpp"),
            "context": .number(32_768), "parallel": .number(2), "name": .string("Coder on the PC")
        ]))
        let state = try await waitForIdle(client)
        let profile = try XCTUnwrap(state.models.first { $0.name == "Coder on the PC" })
        XCTAssertEqual(profile.machine, "dual-5090")
        XCTAssertEqual(profile.memoryGiB, 18 * 1.05 + 4, accuracy: 0.001, "A PC's llama.cpp maps the weights across its GPUs and RAM")
        XCTAssertEqual(state.running, ["demo-qwen-32b"], "Changing the PC's runtime leaves Spark 1's model loaded")
    }

    // MARK: resident models

    func testALoadThatNeedsMemoryAsksWhichModelsToUnload() async throws {
        let client = api()
        let state: DeckState = try await client.request("state")
        XCTAssertTrue(state.residentModels)
        XCTAssertEqual(state.running, ["demo-qwen-32b"])

        var plan: MemoryChoice?
        do {
            try await client.send("models/load", body: .object(["model": .string("demo-personal-coder")]))
            XCTFail("A load that does not fit must ask before unloading anything")
        } catch let failure as DeckAPIError {
            XCTAssertEqual(failure.statusCode, 409)
            plan = failure.memoryChoice
        }
        let choice = try XCTUnwrap(plan)
        XCTAssertEqual(choice.model, "demo-personal-coder")
        XCTAssertEqual(choice.models.map(\.id), ["demo-qwen-32b"])
        XCTAssertGreaterThan(choice.machines.first?.neededGiB ?? 0, 0)
        XCTAssertNotNil(MemoryChoice.validated(try JSONValue.encoded(choice)), "The plan passes the shape check the client applies")

        try await client.send("models/load", body: .object([
            "model": .string("demo-personal-coder"),
            "unloadChoice": .object(["token": .string(choice.token), "models": .array([.string("demo-qwen-32b")])])
        ]))
        let loaded = try await waitForIdle(client)
        XCTAssertEqual(loaded.running, ["demo-personal-coder"], "Only the chosen model was unloaded")
    }

    func testAModelThatFitsLoadsWithoutAskingAndBothStayResident() async throws {
        let client = api()
        try await client.send("models/load", body: .object(["model": .string("demo-personal-vision")]))
        let state = try await waitForIdle(client)
        XCTAssertEqual(Set(state.running), ["demo-qwen-32b", "demo-personal-vision"],
                       "Resident models stay loaded when the new one fits")
    }

    func testUnloadRemovesOnlyTheNamedModel() async throws {
        let client = api()
        try await client.send("models/load", body: .object(["model": .string("demo-personal-vision")]))
        _ = try await waitForIdle(client)
        try await client.send("models/unload", body: .object(["model": .string("demo-qwen-32b")]))
        let state = try await waitForIdle(client)
        XCTAssertEqual(state.running, ["demo-personal-vision"])
    }

    // MARK: maximum settings

    func testMaximumSettingsStayInsideTheLimitsTheRuntimeAccepts() async throws {
        let client = api()
        let tuning: Tuning = try await client.request("models/tune", method: "POST",
            body: .object(["artifactId": .string("dddd00000000000000000003")]))
        XCTAssertEqual(tuning.engine, "vllm")
        // The bounds the guard itself enforces, not the ones this reply reported.
        XCTAssertTrue((512...262_144).contains(tuning.settings.context), "\(tuning.settings.context)")
        XCTAssertTrue((1...16).contains(tuning.settings.parallel), "\(tuning.settings.parallel)")
        XCTAssertTrue((0.10...0.90).contains(tuning.settings.memoryFraction ?? 0))
        XCTAssertEqual(tuning.limits["context"]?.first, 4_096)
        XCTAssertEqual(tuning.limits["parallel"], [1, 16])
        XCTAssertGreaterThan(tuning.facts.weightsGiBPerMachine, 0)
        XCTAssertLessThanOrEqual(tuning.facts.kvCacheGiB + tuning.facts.weightsGiBPerMachine, tuning.facts.runtimeGiB,
                                 "Weights and cache have to fit the runtime budget they were computed from")
        XCTAssertEqual(tuning.machines, 1, "A checkpoint this size runs on one Spark")
        XCTAssertTrue(tuning.reviewing, "The first measurement is still under review")
        let reviewed: Tuning = try await client.request("models/tune", method: "POST",
            body: .object(["artifactId": .string("dddd00000000000000000003")]))
        XCTAssertFalse(reviewed.reviewing)
        XCTAssertNotNil(reviewed.note)
        await assertFailure(status: 409) {
            let _: Tuning = try await client.request("models/tune", method: "POST", body: .object(["artifactId": .string("missing")]))
        }
    }

    func testMaximumSettingsRefuseACopyOffSpark1() async throws {
        let client = api()
        do {
            let _: Tuning = try await client.request("models/tune", method: "POST",
                body: .object(["artifactId": .string("dddd00000000000000000005")]))
            XCTFail("Maximum settings are computed for the Sparks only")
        } catch let failure as DeckAPIError {
            XCTAssertEqual(failure.statusCode, 409)
            XCTAssertEqual(failure.message, "Automatic settings are computed for the Sparks, and this model is not on Spark 1. Choose context and parallel requests by hand.")
        }
    }

    func testParallelAndImageLimitsApplyOnlyToEditableProfiles() async throws {
        let client = api()
        try await client.send("models/configure", body: .object([
            "model": .string("demo-personal-coder"), "context": .number(131_072),
            "parallel": .number(8), "maxImages": .number(12)
        ]))
        let state = try await waitForIdle(client)
        let profile = try XCTUnwrap(state.models.first { $0.id == "demo-personal-coder" })
        XCTAssertEqual(profile.concurrency, 8)
        XCTAssertEqual(profile.capabilities?.maxImages, 12)

        await assertFailure(status: 409) {
            try await client.send("models/configure", body: .object([
                "model": .string("demo-personal-coder"), "context": .number(131_072), "parallel": .number(40)
            ]))
        }
        await assertFailure(status: 409) {
            // A llama.cpp profile takes its image limit from the runtime, not the profile.
            try await client.send("models/configure", body: .object([
                "model": .string("demo-personal-vision"), "context": .number(32_768), "maxImages": .number(12)
            ]))
        }
        await assertFailure(status: 409) {
            try await client.send("models/configure", body: .object([
                "model": .string("demo-cpu-diagnostic"), "context": .number(4_096), "parallel": .number(4)
            ]))
        }
    }

    func testAGGUFCopyOnlyTheMacHoldsGetsALlamaCppProfileThere() async throws {
        let client = api()
        let before: DeckState = try await client.request("state")
        let mac = try XCTUnwrap(before.machines.first { $0.id == "m3-ultra" })
        XCTAssertEqual(mac.engines, ["mlx", "llama.cpp"])
        let artifact = try XCTUnwrap(before.artifacts.first { $0.id == "dddd00000000000000000007" })
        XCTAssertEqual(Fleet(before).profileMachine(artifact), "m3-ultra")
        try await client.send("models/configure", body: .object([
            "artifactId": "dddd00000000000000000007", "name": "Gemma on the Mac", "engine": "llama.cpp",
            "context": .number(32_768), "cpu": false, "memoryFraction": 0.8, "eager": false
        ]))
        let state = try await waitForIdle(client)
        let profile = try XCTUnwrap(state.models.first { $0.name == "Gemma on the Mac" })
        XCTAssertEqual(profile.machine, "m3-ultra")
        XCTAssertEqual(profile.engine, "llama.cpp")
        XCTAssertEqual(profile.concurrency, 4)
    }

    func testNInferProfilesTakeTheGuardsSettingsAndAtMostEightRequests() async throws {
        let client = api()
        let settings = try JSONValue.encoded(NInferSettings.defaults(fileName: "qwen3_8_27b_nvfp4.ninfer"))
        try await client.send("models/configure", body: .object([
            "artifactId": "dddd00000000000000000006", "name": "Qwen3.8 NInfer", "engine": "ninfer", "context": .number(131_072),
            "cpu": false, "memoryFraction": 0.8, "eager": false, "ninfer": settings, "parallel": 2, "machine": "dual-5090"
        ]))
        var state = try await waitForIdle(client)
        let created = try XCTUnwrap(state.models.first { $0.name == "Qwen3.8 NInfer" })
        XCTAssertEqual(created.engine, "ninfer")
        XCTAssertEqual(created.machine, "dual-5090")
        XCTAssertEqual(created.concurrency, 2)
        XCTAssertEqual(created.capabilities?.parallelMax, 8)
        XCTAssertEqual(created.runtimeSettings?.ninfer?.speculation, "dflash2")

        var faster = try XCTUnwrap(state.models.first { $0.id == "demo-pc-ninfer" }?.runtimeSettings?.ninfer)
        faster.kvDtype = "nvfp4"
        faster.kvCapacity = .tokens(65_536)
        try await client.send("models/configure", body: .object([
            "model": "demo-pc-ninfer", "context": .number(131_072), "parallel": 8, "ninfer": try JSONValue.encoded(faster)
        ]))
        state = try await waitForIdle(client)
        let edited = try XCTUnwrap(state.models.first { $0.id == "demo-pc-ninfer" })
        XCTAssertEqual(edited.concurrency, 8)
        XCTAssertEqual(edited.runtimeSettings?.ninfer, faster)

        func refusal(_ body: JSONValue) async -> String? {
            do { try await client.send("models/configure", body: body); return nil }
            catch { return error.localizedDescription }
        }
        let tooMany = await refusal(["model": "demo-pc-ninfer", "context": .number(131_072), "parallel": 9])
        XCTAssertEqual(tooMany, "NInfer supports 1 to 8 parallel requests.")
        var foreign = faster
        foreign.speculation = "dflash"
        let decoder = await refusal(["model": "demo-pc-ninfer", "context": .number(131_072), "ninfer": try JSONValue.encoded(foreign)])
        XCTAssertEqual(decoder, "This artifact does not include the selected speculative decoder.")
        foreign = faster
        foreign.speculation = "mtp"
        foreign.draftTokens = 7
        let draft = await refusal(["model": "demo-pc-ninfer", "context": .number(131_072), "ninfer": try JSONValue.encoded(foreign)])
        XCTAssertEqual(draft, "MTP supports 1 to 5 draft tokens.")
        let wrongHost = await refusal(["artifactId": "dddd00000000000000000006", "name": "Elsewhere", "engine": "ninfer",
                                       "context": .number(8192), "machine": "head"])
        XCTAssertEqual(wrongHost, "Download this NInfer artifact to a Windows PC with the NInfer adapter installed.")
    }

    // MARK: the client's incremental feed

    @MainActor
    func testTheFeedMergesPagesKeepsNewestFirstAndResetsOnANewSession() async throws {
        let client = api()
        let feed = RequestFeed()
        await feed.poll(client)
        XCTAssertEqual(feed.traces.count, 3)
        XCTAssertEqual(feed.traces.map(\.startedAt), feed.traces.map(\.startedAt).sorted(by: >),
                       "Rows are published newest first")
        let sessionID = try XCTUnwrap(feed.currentSessionID)
        XCTAssertNil(feed.errorMessage)

        await feed.poll(client)
        XCTAssertEqual(feed.traces.count, 3, "A second poll carries no rows and drops none")

        let chat: DeckChat = try await client.request("chats", method: "POST", body: .object(["model": .string("demo-qwen-32b")]))
        _ = try await client.request("chats/\(chat.id)/messages", method: "POST",
            body: .object(["content": .string("UI test stop generation"), "model": .string("demo-qwen-32b")])) as DeckChat
        await feed.poll(client)
        XCTAssertEqual(feed.traces.count, 4, "A new request arrives on the next incremental page")
        XCTAssertEqual(feed.traces.first?.chatId, chat.id, "The newest row leads")

        _ = try await client.request("sessions", method: "POST", body: .object([:])) as CreatedSession
        await feed.poll(client)
        XCTAssertTrue(feed.traces.isEmpty, "A new session on the server empties the feed before it reads again")
        XCTAssertNotEqual(feed.currentSessionID, sessionID)
    }

    @MainActor
    func testTheFeedScopedToASessionIgnoresOtherSessions() async throws {
        let client = api()
        let sessions: SessionsResponse = try await client.request("sessions")
        let imported = try XCTUnwrap(sessions.sessions.first { $0.name == "Imported history" })
        let feed = RequestFeed(session: imported.id)
        await feed.poll(client)
        XCTAssertEqual(feed.traces.map(\.id), ["dddd00000000000000000032"])

        let open = try XCTUnwrap(sessions.sessions.first { $0.endedAt == nil })
        feed.session = open.id
        XCTAssertTrue(feed.traces.isEmpty, "Choosing another session starts from an empty feed")
        await feed.poll(client)
        XCTAssertEqual(feed.traces.count, 2)
        XCTAssertTrue(feed.traces.allSatisfy { $0.sessionId == open.id })
    }

    @MainActor
    func testAFailedPollKeepsTheRowsAlreadyShown() async throws {
        let client = api()
        let feed = RequestFeed()
        await feed.poll(client)
        XCTAssertEqual(feed.traces.count, 3)
        await feed.poll(DeckAPI(demo: DemoBackend(scenario: "offline")))
        XCTAssertEqual(feed.traces.count, 3, "A failed poll never empties the monitor")
    }

    // MARK: scoped routes

    func testMonitorRoutesAreScopedAndForeignQueriesStayOut() throws {
        for route in ["sessions", "requests", "requests?since=12.5", "requests?session=aaaaaaaaaaaaaaaaaaaaaaaa",
                      "requests?before=12.5:aaaaaaaaaaaaaaaaaaaaaaaa", "requests/aaaaaaaaaaaaaaaaaaaaaaaa"] {
            XCTAssertNoThrow(try DeckAPI.validatePath(route, method: "GET"), route)
        }
        XCTAssertNoThrow(try DeckAPI.validatePath("sessions", method: "POST"))
        XCTAssertNoThrow(try DeckAPI.validatePath("sessions", method: "DELETE"))
        XCTAssertNoThrow(try DeckAPI.validatePath("models/tune", method: "POST"))
        for route in ["requests?limit=5", "sessions/aaaaaaaaaaaaaaaaaaaaaaaa", "requests/../state",
                      "requests/not-an-identifier", "sessions?since=1"] {
            XCTAssertThrowsError(try DeckAPI.validatePath(route, method: "GET"), route)
        }
        XCTAssertThrowsError(try DeckAPI.validatePath("models/tune", method: "GET"))
    }

    /// The plan has to survive the wire, not just the shape check.
    func testTheUnloadPlanSurvivesTheGuardsErrorEnvelope() async throws {
        let token = String(repeating: "b", count: 48)
        let envelope = "{\"error\":{\"code\":\"unload_required\",\"message\":\"Choose which loaded models to unload, then try again.\","
            + "\"memoryChoice\":{\"token\":\"\(token)\",\"model\":\"deck-abc\",\"name\":\"Qwen3 VL 32B\",\"requiredGiB\":104.5,"
            + "\"machines\":[{\"name\":\"Spark 1\",\"availableGiB\":18.25,\"neededGiB\":86.25}],"
            + "\"models\":[{\"id\":\"deck-resident\",\"name\":\"Qwen 3.5 32B\",\"nodes\":1,\"estimatedGiB\":23.8}]}}}"
        let client = stubbedAPI { request in
            (HTTPURLResponse(url: request.url!, statusCode: 409, httpVersion: nil, headerFields: nil)!, Data(envelope.utf8))
        }
        do {
            try await client.send("models/load", body: .object(["model": .string("deck-abc")]))
            XCTFail("A 409 carrying a plan must not be treated as success")
        } catch let failure as DeckAPIError {
            let plan = try XCTUnwrap(failure.memoryChoice)
            XCTAssertEqual(plan.name, "Qwen3 VL 32B")
            XCTAssertEqual(plan.machines.first?.neededGiB, 86.25)
            XCTAssertEqual(plan.models.first?.id, "deck-resident")
            XCTAssertEqual(failure.message, "Choose which loaded models to unload, then try again.")
        }
    }

    func testOnlyAWellFormedUnloadPlanIsAccepted() throws {
        let valid: JSONValue = .object([
            "token": .string(String(repeating: "a", count: 48)),
            "model": .string("m"), "name": .string("Model"), "requiredGiB": .number(12),
            "machines": .array([.object(["name": .string("Spark 1"), "availableGiB": .number(4), "neededGiB": .number(8)])]),
            "models": .array([.object(["id": .string("x"), "name": .string("X"), "nodes": .number(1), "estimatedGiB": .number(9)])])
        ])
        XCTAssertNotNil(MemoryChoice.validated(valid))
        XCTAssertNil(MemoryChoice.validated(nil))
        for broken in ["token", "machines", "models"] {
            var fields = try XCTUnwrap(valid.object)
            fields[broken] = broken == "token" ? .string("short") : .array([])
            XCTAssertNil(MemoryChoice.validated(.object(fields)), broken)
        }
        var threeMachines = try XCTUnwrap(valid.object)
        threeMachines["machines"] = .array(Array(repeating: .object(["name": .string("M3 Ultra"), "availableGiB": .number(1), "neededGiB": .number(1)]), count: 3))
        threeMachines["models"] = .array([.object(["id": .string("x"), "name": .string("X"), "nodes": .number(1), "machine": .string("m3-ultra"), "estimatedGiB": .number(9)])])
        XCTAssertEqual(MemoryChoice.validated(.object(threeMachines))?.models.first?.machine, "m3-ultra")
        var tooManyMachines = try XCTUnwrap(valid.object)
        tooManyMachines["machines"] = .array(Array(repeating: .object(["name": .string("Spark 1"), "availableGiB": .number(1), "neededGiB": .number(1)]), count: 9))
        XCTAssertNil(MemoryChoice.validated(.object(tooManyMachines)))
        var tooManyNodes = try XCTUnwrap(valid.object)
        tooManyNodes["models"] = .array([.object(["id": .string("x"), "name": .string("X"), "nodes": .number(9), "estimatedGiB": .number(9)])])
        XCTAssertNil(MemoryChoice.validated(.object(tooManyNodes)))
    }

    // MARK: helpers

    private func trace(id: String, status: String) -> RequestTrace {
        RequestTrace(id: id, model: "demo-qwen-32b", source: "ownlight", status: status,
                     startedAt: 0, updatedAt: 0, cold: false)
    }

    private func assertFailure(status: Int? = nil, _ operation: () async throws -> Void,
                               file: StaticString = #filePath, line: UInt = #line) async {
        do { try await operation(); XCTFail("Expected the operation to fail", file: file, line: line) }
        catch let error as DeckAPIError { if let status { XCTAssertEqual(error.statusCode, status, file: file, line: line) } }
        catch { XCTFail("Expected a friendly DeckAPIError", file: file, line: line) }
    }

    /// An isolated transport for checking what the client makes of a server reply.
    private func stubbedAPI(_ handler: @escaping @Sendable (URLRequest) throws -> (HTTPURLResponse, Data)) -> DeckAPI {
        MonitorStubURLProtocol.handler = handler
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [MonitorStubURLProtocol.self]
        let session = URLSession(configuration: configuration)
        let client = DeckAPI(baseURL: URL(string: "https://fixture.example/bridge/model-deck")!,
                             token: "unit-test-fixture-key-never-live", session: session)
        session.invalidateAndCancel()
        return client
    }

    private func waitForIdle(_ client: DeckAPI) async throws -> DeckState {
        for _ in 0..<80 {
            let state: DeckState = try await client.request("state")
            if state.activeRequests == 0 && state.loading == nil { return state }
            try await Task.sleep(for: .milliseconds(100))
        }
        throw DeckAPIError("The demo operation did not settle within the test deadline.")
    }

    private func waitForChat(_ client: DeckAPI, id: String) async throws -> DeckChat {
        for _ in 0..<120 {
            let chat: DeckChat = try await client.request("chats/\(id)")
            if chat.activeRequest == nil { return chat }
            try await Task.sleep(for: .milliseconds(100))
        }
        throw DeckAPIError("The demo chat did not finish within the test deadline.")
    }
}

private final class MonitorStubURLProtocol: URLProtocol, @unchecked Sendable {
    nonisolated(unsafe) static var handler: (@Sendable (URLRequest) throws -> (HTTPURLResponse, Data))?
    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func startLoading() {
        do {
            guard let handler = Self.handler else { throw URLError(.notConnectedToInternet) }
            let (response, data) = try handler(request)
            client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
            client?.urlProtocol(self, didLoad: data)
            client?.urlProtocolDidFinishLoading(self)
        } catch { client?.urlProtocol(self, didFailWithError: error) }
    }
    override func stopLoading() {}
}
