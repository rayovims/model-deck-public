import XCTest
import UIKit
@testable import ModelDeck

final class CoreTests: XCTestCase {
    func testJSONValuePreservesTypesAndUnicode() throws {
        let value: JSONValue = ["model": "demo-only", "count": 4096, "temperature": 0.7,
                                "enabled": true, "unset": nil, "values": ["你好 👋", false, 12]]
        let result = try JSONDecoder().decode(JSONValue.self, from: JSONEncoder().encode(value))
        XCTAssertEqual(result, value)
        XCTAssertEqual(result.object?["enabled"], .bool(true))
        XCTAssertEqual(result.object?["count"], .number(4096))
    }

    func testLegacyCapabilitiesAndNullableRuntimeDecode() throws {
        let capabilities = try decode(ModelCapabilities.self, #"{"effortLevels":["low","high"],"thinking":true,"contextEditable":false,"contextMax":1048576,"contextNote":"Fixed context.","futureFeature":{"enabled":true}}"#)
        XCTAssertFalse(capabilities.vision)
        XCTAssertFalse(capabilities.tools)
        XCTAssertNil(capabilities.thinkingKey)
        XCTAssertEqual(capabilities.contextMax, 1_048_576)
        let runtime = try decode(RuntimeSettings.self, #"{"cpu":null,"memoryFraction":null,"eager":null}"#)
        XCTAssertNil(runtime.cpu)
        XCTAssertNil(runtime.memoryFraction)
        XCTAssertNil(runtime.eager)
    }

    func testConversationTranscriptAndDayHeadingsMatchTheWebClient() throws {
        let now = Date(timeIntervalSince1970: 1_789_000_000)
        let messages = [ChatMessage(id: "1", role: "user", content: "How warm is Spark 1?", createdAt: 1),
                        ChatMessage(id: "2", role: "assistant", content: "", status: "failed", createdAt: 2),
                        ChatMessage(id: "3", role: "assistant", content: "51 °C.\n\nIt is idle.", createdAt: 3)]
        let chat = DeckChat(id: "c", title: "Heat", model: "m", createdAt: 0, updatedAt: now.timeIntervalSince1970,
                            messages: messages, parameters: GenerationSettings())
        XCTAssertEqual(chat.transcript(modelName: "Qwen 3.5 32B"), "You:\nHow warm is Spark 1?\n\nQwen 3.5 32B:\n51 °C.\n\nIt is idle.",
                       "A message without content is left out")
        var summary = chat.summary
        XCTAssertEqual(summary.day(now: now), "Today")
        summary.updatedAt = now.timeIntervalSince1970 - 86_400
        XCTAssertEqual(summary.day(now: now), "Yesterday")
        summary.updatedAt = now.timeIntervalSince1970 - 3 * 86_400
        XCTAssertEqual(summary.day(now: now), "Earlier")
    }

    func testNInferSettingsAndCapabilitiesRoundTripTheGuardShape() throws {
        let capabilities = try decode(ModelCapabilities.self, #"{"parallelEditable":true,"parallelMax":8,"speculationModes":["none","mtp","dflash2"]}"#)
        XCTAssertEqual(capabilities.parallelMax, 8)
        XCTAssertEqual(capabilities.speculationModes, ["none", "mtp", "dflash2"])
        XCTAssertNil(try decode(ModelCapabilities.self, "{}").parallelMax, "Other runtimes send no parallel ceiling")
        let settings = #"{"device":1,"speculation":"dflash2","draftTokens":7,"kvDtype":"fp8","kvCapacity":"auto","prefillChunk":1024,"hostKvMiB":8192,"deviceStateSlots":1,"hostStateSlots":8,"vision":true,"preserveThinking":true,"cudaGraphs":true,"prefixReuse":true,"draftHead":true}"#
        let runtime = try decode(RuntimeSettings.self, #"{"cpu":false,"ninfer":"# + settings + "}")
        XCTAssertEqual(runtime.ninfer?.device, 1)
        XCTAssertEqual(runtime.ninfer?.kvCapacity, .auto)
        var fixed = try XCTUnwrap(runtime.ninfer)
        fixed.kvCapacity = .tokens(131_072)
        let encoded = try JSONValue.encoded(fixed)
        XCTAssertEqual(encoded.object?["kvCapacity"], .number(131_072))
        XCTAssertEqual(encoded.object?["speculation"], "dflash2")
        XCTAssertEqual(try JSONValue.encoded(runtime.ninfer).object?["kvCapacity"], "auto")
        XCTAssertThrowsError(try decode(NInferSettings.KVCapacity.self, #""large""#))
        XCTAssertEqual(libraryEngine(for: "ninfer"), "ninfer")
        XCTAssertEqual(libraryEngineName("ninfer"), "NInfer")
        XCTAssertEqual(libraryEngineName("ds4"), "DS4")
        XCTAssertEqual(formatLabel("ninfer"), "NInfer")
    }

    func testUnfinishedGuardDownloadDoesNotRequireCompletionTime() throws {
        let download = try decode(DeckDownload.self, #"{"id":"dddd00000000000000000021","repo":"demo-lab/model","revision":"demo-revision","name":"fixture.gguf","format":"gguf","files":[{"name":"fixture.gguf","size":5368709120,"sha256":null,"oid":null}],"total":5368709120,"destinations":["head"],"option":"fixture.gguf","bytes":0,"speed":0,"file":"","status":"queued","intent":null,"createdAt":1789000000.125,"error":null,"targets":{},"generation":0}"#)
        XCTAssertNil(download.completedAt)
        XCTAssertEqual(download.total, 5_368_709_120)
        XCTAssertEqual(download.createdAt, 1_789_000_000.125)
        XCTAssertNil(download.files.first?.sha256)
    }

    func testStatePreservesOptionalFutureCompatibility() async throws {
        let data = try await DemoBackend().respond("state")
        var raw = try XCTUnwrap(try JSONDecoder().decode(JSONValue.self, from: data).object)
        raw.removeValue(forKey: "hasBraveKey")
        raw["futureField"] = ["unknown": true]
        let state = try JSONDecoder().decode(DeckState.self, from: JSONEncoder().encode(JSONValue.object(raw)))
        XCTAssertFalse(state.hasBraveKey)
        XCTAssertEqual(state.models.count, 9)
        XCTAssertEqual(state.models.first { $0.engine == "mlx" }?.machine, "m3-ultra")
        XCTAssertEqual(state.machines.map(\.id), ["spark-1", "spark-2", "m3-ultra", "dual-5090"])
        XCTAssertEqual(state.machines.first { $0.id == "m3-ultra" }?.kind, "mac-studio")
        XCTAssertEqual(state.machines.last?.kind, "windows-pc")
        XCTAssertEqual(state.lanes?.map(\.id), ["head", "m3-ultra", "dual-5090"])
        XCTAssertEqual(state.machineRegistry, "file")
        XCTAssertNil(state.groups, "A guard without groups leaves the pair to the client")
        XCTAssertTrue(state.models.allSatisfy { $0.id.hasPrefix("demo-") })
        XCTAssertTrue(state.downloads.allSatisfy { $0.completedAt == nil })

        raw.removeValue(forKey: "lanes")
        let older = try JSONDecoder().decode(DeckState.self, from: JSONEncoder().encode(JSONValue.object(raw)))
        XCTAssertNil(older.lanes, "A guard that reports no lanes still decodes")
        let lane = try decode(Lane.self, #"{"id":"future","machines":["x"]}"#)
        XCTAssertFalse(lane.held)
        XCTAssertEqual(lane.activeRequests, 0)
        XCTAssertEqual(lane.queuedRequests, 0)
        XCTAssertNil(lane.operation)
        let hibernating = try decode(Machine.self, #"{"id":"dual-5090","name":"Dual RTX 5090 desktop","role":"standalone","online":false,"power":{"state":"hibernating"}}"#)
        XCTAssertEqual(hibernating.power?.state, "hibernating")
        XCTAssertEqual(hibernating.power?.isChanging, false)
    }

    func testAWindowsPCReadingFromTheGuardDecodesWithItsPowerNote() throws {
        let awake = try decode(Machine.self, #"{"online":true,"memoryTotalGiB":127.6,"memoryAvailableGiB":103.8,"gpuUtilization":52.0,"temperature":50.0,"powerWatts":60.9,"systemMemoryTotalGiB":64.0,"systemMemoryAvailableGiB":50.0,"gpuMemoryTotalGiB":63.6,"gpuMemoryUsedGiB":9.8,"gpus":[{"index":0,"name":"NVIDIA GeForce RTX 5090","memoryTotalGiB":31.8,"memoryUsedGiB":4.9,"utilization":52.0,"temperature":50.0,"powerWatts":31.2},{"index":1,"name":"NVIDIA GeForce RTX 5090","memoryTotalGiB":31.8,"memoryUsedGiB":4.9,"utilization":null,"temperature":44.0,"powerWatts":29.7}],"id":"dual-5090","name":"Dual RTX 5090 desktop","label":"Dual 5090","kind":"windows-pc","role":"standalone","group":null,"standalone":true,"engines":["llama.cpp"],"power":{"control":true,"state":"awake","since":1789000000.5,"note":"The machine did not go to sleep. A program may have refused, or it woke again."}}"#)
        XCTAssertEqual(awake.kind, "windows-pc")
        XCTAssertEqual(awake.gpuMemoryTotalGiB, 63.6)
        XCTAssertEqual(awake.gpuMemoryUsedGiB, 9.8)
        XCTAssertEqual(awake.gpus?.map(\.index), [0, 1])
        XCTAssertEqual(awake.gpus?.first?.memoryTotalGiB, 31.8)
        XCTAssertNil(awake.gpus?.last?.utilization, "A reading nvidia-smi lacks arrives as null")
        XCTAssertEqual(awake.systemMemoryTotalGiB, 64)
        XCTAssertEqual(awake.systemMemoryAvailableGiB, 50)
        XCTAssertNil(awake.fabricMbps, "A PC reports no network link")
        XCTAssertEqual(awake.power?.control, true)
        XCTAssertEqual(awake.power?.since, 1_789_000_000.5)
        XCTAssertEqual(awake.power?.note, "The machine did not go to sleep. A program may have refused, or it woke again.")
        let asleep = try decode(Machine.self, #"{"online":false,"id":"dual-5090","name":"Dual RTX 5090 desktop","label":"Dual 5090","kind":"windows-pc","role":"standalone","group":null,"standalone":true,"engines":["llama.cpp"],"power":{"control":true,"state":"asleep","since":1789000000}}"#)
        XCTAssertEqual(asleep.power?.isAsleep, true)
        XCTAssertNil(asleep.memoryTotalGiB, "A sleeping machine sends its identity only")
        let rack = try decode(Machine.self, #"{"online":true,"id":"rack-1","name":"Rack node","role":"standalone","kind":"rack-server"}"#)
        XCTAssertEqual(rack.kind, "rack-server", "An unknown kind still decodes")
        XCTAssertNil(rack.power)
    }

    func testConnectionRejectsCredentialAndOriginConfusion() throws {
        let example = "https://deck.example.com/bridge/model-deck"
        XCTAssertEqual(try DeckAPI.validatedBaseURL(example), URL(string: example))
        XCTAssertNoThrow(try DeckAPI.validatedBaseURL("https://deck.example:8443/bridge/model-deck/"))
        for bad in ["", "http://deck.example/bridge/model-deck", "https://owner:secret@deck.example/bridge/model-deck",
                    "https://owner@deck.example/bridge/model-deck", "https://deck.example/bridge/model-deck?token=secret",
                    "https://deck.example/bridge/model-deck#token", "https://deck.example/bridge/../admin",
                    "https://deck.example/bridge/%2e%2e/admin", "https://deck.example/bridge%2fadmin",
                    "https://deck.example//bridge/model-deck", "https://deck.example:0/bridge/model-deck",
                    " https://deck.example/bridge/model-deck", "https://deck.example/bridge/model-deck\n"] {
            XCTAssertThrowsError(try DeckAPI.validatedBaseURL(bad), "Accepted invalid address")
        }
        for bad in ["", "Bearer fixture-key", "fixture\nkey", "fixture\r\nAuthorization: bad", " fixture", "fixture key", "🔑", String(repeating: "a", count: 4097)] {
            XCTAssertThrowsError(try DeckAPI.validateToken(bad), "Accepted invalid credential")
        }
        XCTAssertNoThrow(try DeckAPI.validateToken("unit-test-fixture-key-never-live"))
    }

    func testScopedRoutesAndQueriesRejectTraversalAndForeignOperations() throws {
        XCTAssertNoThrow(try DeckAPI.validatePath("hub/search?q=Qwen%20Coder&format=gguf", method: "GET"))
        XCTAssertNoThrow(try DeckAPI.validatePath("hub/repository?repo=demo-lab%2FQwen-3.5-4B-GGUF", method: "GET"))
        XCTAssertNoThrow(try DeckAPI.validatePath("chats/dddd00000000000000000011/messages", method: "POST"))
        XCTAssertNoThrow(try DeckAPI.validatePath("chats/dddd00000000000000000011", method: "DELETE"))
        XCTAssertNoThrow(try DeckAPI.validatePath("artifacts/dddd00000000000000000002", method: "DELETE"))
        for path in ["/state", "//foreign.example/state", "https://foreign.example/state", "../state", "models/../state", "models/%2e%2e/state", "models%2fload", "state?key=fixture", "state#fragment", "state\r\nX-Key: fixture", "hub/search?q=one&q=two", "hub/search?token=fixture", "hub/search?q=%0D%0A", "hub/repository?repo=demo&redirect=foreign", "bridge/status", "settings/credentials", "chats/../../admin"] {
            XCTAssertThrowsError(try DeckAPI.validatePath(path, method: "GET"), "Accepted a path outside the Model Deck contract")
        }
        XCTAssertThrowsError(try DeckAPI.validatePath("models/load", method: "GET"))
        XCTAssertThrowsError(try DeckAPI.validatePath("state", method: "PATCH"))
        XCTAssertThrowsError(try DeckAPI.validatePath("chats/not-a-discovered-id", method: "DELETE"))
        XCTAssertNoThrow(try DeckAPI.validatePath("machines/dual-5090/wake", method: "POST"))
        XCTAssertNoThrow(try DeckAPI.validatePath("machines/m3-ultra/sleep", method: "POST"))
        XCTAssertNoThrow(try DeckAPI.validatePath("recovery/resume", method: "POST"))
        XCTAssertThrowsError(try DeckAPI.validatePath("recovery/resume", method: "GET"))
        XCTAssertThrowsError(try DeckAPI.validatePath("machines/dual-5090/wake", method: "GET"))
        for path in ["machines/Dual 5090/wake", "machines/dual-5090/restart", "machines/x/wake", "machines/-pc/wake", "machines/dual-5090/wake?now=1"] {
            XCTAssertThrowsError(try DeckAPI.validatePath(path, method: "POST"), path)
        }
    }

    func testAuthenticatedRequestUsesScopedURLAndNoCache() async throws {
        let capture = NetworkCapture()
        capture.handler = { request in
            let data = Data(#"{"chats":[]}"#.utf8)
            return (HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: nil, headerFields: ["Cache-Control": "max-age=3600"])!, data)
        }
        let api = mockAPI(capture)
        let result: ChatsResponse = try await api.request("chats")
        XCTAssertTrue(result.chats.isEmpty)
        let request = try XCTUnwrap(capture.requests.first)
        XCTAssertEqual(request.url?.absoluteString, "https://fixture.example/bridge/model-deck/chats")
        XCTAssertEqual(request.value(forHTTPHeaderField: "Authorization"), "Bearer unit-test-fixture-key-never-live")
        XCTAssertEqual(request.value(forHTTPHeaderField: "Cache-Control"), "no-store, no-cache")
        XCTAssertFalse(request.httpShouldHandleCookies)
        XCTAssertEqual(request.cachePolicy, .reloadIgnoringLocalAndRemoteCacheData)
        let _: ChatsResponse = try await api.request("chats")
        XCTAssertEqual(capture.requests.count, 2, "A cached response bypassed the transport")
    }

    func testInvalidCredentialsNeverReachTransport() async throws {
        let capture = NetworkCapture()
        let api = mockAPI(capture, token: "fixture\r\nInjected: value")
        do {
            let _: DeckState = try await api.request("state")
            XCTFail("Expected credential validation failure")
        } catch { XCTAssertTrue(error is DeckAPIError) }
        XCTAssertTrue(capture.requests.isEmpty)
    }

    func testMutationConflictIsNotRetriedAndServerEchoIsRedacted() async throws {
        let capture = NetworkCapture()
        capture.handler = { request in
            let data = Data(#"{"error":{"message":"Model busy. unit-test-fixture-key-never-live\nRefresh first."}}"#.utf8)
            return (HTTPURLResponse(url: request.url!, statusCode: 409, httpVersion: nil, headerFields: nil)!, data)
        }
        let api = mockAPI(capture)
        do {
            try await api.send("models/load", body: ["model": "demo-qwen-32b"])
            XCTFail("Expected conflict")
        } catch let error as DeckAPIError {
            XCTAssertEqual(error.statusCode, 409)
            XCTAssertTrue(error.message.contains("Model busy"))
            XCTAssertFalse(error.message.contains("unit-test-fixture-key-never-live"))
            XCTAssertFalse(error.message.contains("\n"))
        }
        XCTAssertEqual(capture.requests.count, 1, "Administrative operations must never be automatically replayed")
    }

    func testUnauthorizedResponseProvidesConnectionRecovery() async throws {
        let capture = NetworkCapture()
        capture.handler = { request in (HTTPURLResponse(url: request.url!, statusCode: 401, httpVersion: nil, headerFields: nil)!, Data()) }
        do {
            let _: DeckState = try await mockAPI(capture).request("state")
            XCTFail("Expected authorization failure")
        } catch let error as DeckAPIError {
            XCTAssertEqual(error.statusCode, 401)
            XCTAssertTrue(error.message.contains("Connection"))
        }
    }

    func testRedirectDelegateRejectsBothForeignAndSameOriginDestinations() throws {
        let session = URLSession(configuration: .ephemeral)
        defer { session.invalidateAndCancel() }
        let origin = URL(string: "https://fixture.example/bridge/model-deck/state")!
        let task = session.dataTask(with: origin)
        let blocker = DeckRedirectBlocker()
        for destination in ["https://foreign.example/stolen", "https://fixture.example/admin"] {
            var callbackRan = false
            blocker.urlSession(session, task: task,
                willPerformHTTPRedirection: HTTPURLResponse(url: origin, statusCode: 302, httpVersion: nil, headerFields: ["Location": destination])!,
                newRequest: URLRequest(url: URL(string: destination)!)) { request in
                    callbackRan = true
                    XCTAssertNil(request)
                }
            XCTAssertTrue(callbackRan)
        }
    }

    func testMalformedResponseIsFriendlyAndDoesNotRetry() async throws {
        let capture = NetworkCapture()
        capture.handler = { request in (HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: nil, headerFields: nil)!, Data("not JSON".utf8)) }
        do {
            let _: DeckState = try await mockAPI(capture).request("state")
            XCTFail("Expected decoding failure")
        } catch let error as DeckAPIError { XCTAssertTrue(error.message.contains("could not read")) }
        XCTAssertEqual(capture.requests.count, 1)
    }

    func testOfflineAndLockedScenariosRejectOperations() async throws {
        let offline = DeckAPI(demo: DemoBackend(scenario: "offline"))
        let offlineState: DeckState = try await offline.request("state")
        XCTAssertFalse(offlineState.online)
        XCTAssertTrue(offlineState.machines.allSatisfy { !$0.online })
        await assertFailure { try await offline.send("models/load", body: ["model": "demo-qwen-32b"]) }
        let locked = DeckAPI(demo: DemoBackend(scenario: "locked"))
        let state: DeckState = try await locked.request("state")
        XCTAssertTrue(state.locked)
        await assertFailure(status: 409) { try await locked.send("models/load", body: ["model": "demo-qwen-32b"]) }
        let after: DeckState = try await locked.request("state")
        XCTAssertEqual(after.running, state.running)
        XCTAssertEqual(after.models, state.models)
    }

    func testLoadingPollsSafelyThroughNonterminalProgressAndCompletes() async throws {
        let api = DeckAPI(demo: DemoBackend())
        try await api.send("models/load", body: ["model": "demo-minimax-dual"])
        let initial: DeckState = try await api.request("state")
        let progress = try XCTUnwrap(initial.loading)
        XCTAssertEqual(progress.model, "demo-minimax-dual")
        XCTAssertEqual(initial.activeRequests, 1)
        XCTAssertLessThan(progress.fraction, 1)
        try await Task.sleep(for: .milliseconds(150))
        let advancing: DeckState = try await api.request("state")
        let updated = try XCTUnwrap(advancing.loading)
        XCTAssertGreaterThan(updated.elapsedSeconds, progress.elapsedSeconds)
        XCTAssertGreaterThan(updated.fraction, progress.fraction)
        XCTAssertEqual(advancing.models.first(where: { $0.id == "demo-minimax-dual" })?.status, "loading")
        await assertFailure(status: 409) { try await api.send("models/load", body: ["model": "demo-qwen-32b"]) }
        let complete = try await waitForIdle(api)
        XCTAssertNil(complete.loading)
        // Resident models stay loaded when the new one fits alongside them.
        XCTAssertEqual(Set(complete.running), ["demo-qwen-32b", "demo-minimax-dual"])
        XCTAssertEqual(complete.models.first(where: { $0.id == "demo-minimax-dual" })?.status, "ready")
        XCTAssertEqual(complete.operations.first?.status, "completed")
    }

    func testTracePhasesMatchGuardProcessingAndGenerating() async throws {
        let api = DeckAPI(demo: DemoBackend())
        let chat: DeckChat = try await api.request("chats", method: "POST", body: ["model": "demo-qwen-32b"])
        let sent: DeckChat = try await api.request("chats/\(chat.id)/messages", method: "POST", body: ["content": "Explain the demo"])
        let initial: RequestsResponse = try await api.request("requests")
        XCTAssertEqual(initial.requests.first(where: { $0.id == sent.activeRequest })?.status, "processing")
        try await Task.sleep(for: .milliseconds(1100))
        let advancing: RequestsResponse = try await api.request("requests")
        XCTAssertEqual(advancing.requests.first(where: { $0.id == sent.activeRequest })?.status, "generating")
        try await api.send("chats/\(chat.id)/stop")
    }

    func testChatStopRetryAndHistorySurviveRefresh() async throws {
        let api = DeckAPI(demo: DemoBackend())
        let chat: DeckChat = try await api.request("chats", method: "POST", body: ["model": "demo-qwen-32b"])
        let sent: DeckChat = try await api.request("chats/\(chat.id)/messages", method: "POST", body: ["content": "UI test stop generation"])
        XCTAssertNotNil(sent.activeRequest)
        XCTAssertEqual(sent.messages.map(\.role), ["user", "assistant"])
        await assertFailure(status: 409) { try await api.send("models/unload", body: ["model": "demo-qwen-32b"]) }
        let stopped: DeckChat = try await api.request("chats/\(chat.id)/stop", method: "POST")
        XCTAssertNil(stopped.activeRequest)
        XCTAssertEqual(stopped.messages.last?.status, "cancelled")
        XCTAssertFalse(stopped.messages.last?.content.isEmpty ?? true)
        let reopened: DeckChat = try await api.request("chats/\(chat.id)")
        XCTAssertEqual(reopened.messages, stopped.messages)
        let list: ChatsResponse = try await api.request("chats")
        XCTAssertTrue(list.chats.contains { $0.id == chat.id && $0.title == "UI test stop generation" })
        let traceList: RequestsResponse = try await api.request("requests")
        XCTAssertEqual(traceList.requests.first(where: { $0.id == sent.activeRequest })?.status, "cancelled")
        let encoded = try JSONEncoder().encode(traceList)
        XCTAssertFalse(String(decoding: encoded, as: UTF8.self).contains("UI test stop generation"), "Request metadata must not contain prompt bodies")
    }

    func testFailedChatRetryReplacesAttemptWithoutDuplicatingUserMessage() async throws {
        let api = DeckAPI(demo: DemoBackend())
        let chat: DeckChat = try await api.request("chats", method: "POST", body: ["model": "demo-qwen-32b"])
        try await api.send("chats/\(chat.id)/messages", body: ["content": "UI test retry response"])
        let failed = try await waitForChat(api, id: chat.id)
        XCTAssertEqual(failed.messages.last?.status, "failed")
        XCTAssertNotNil(failed.messages.last?.error)
        let retried: DeckChat = try await api.request("chats/\(chat.id)/messages", method: "POST", body: ["retry": true])
        XCTAssertNotEqual(retried.activeRequest, failed.messages.last?.requestId)
        XCTAssertEqual(retried.messages.filter { $0.role == "user" }.count, 1)
        let complete = try await waitForChat(api, id: chat.id)
        XCTAssertEqual(complete.messages.last?.status, "completed")
        XCTAssertNil(complete.messages.last?.error)
        XCTAssertTrue(complete.messages.last?.content.contains("offline demo") ?? false)
        let traces: RequestsResponse = try await api.request("requests")
        XCTAssertEqual(traces.requests.filter { $0.chatId == chat.id }.count, 2)
        XCTAssertTrue(traces.requests.contains { $0.chatId == chat.id && $0.status == "completed" && $0.decodeTps != nil })
    }

    func testChatDeletionStopsOnlyItsReplyAndRemovesSavedMessages() async throws {
        let api = DeckAPI(demo: DemoBackend())
        let target: DeckChat = try await api.request("chats", method: "POST", body: ["model": "demo-qwen-32b"])
        let other: DeckChat = try await api.request("chats", method: "POST", body: ["model": "demo-qwen-32b"])
        let targetReply: DeckChat = try await api.request("chats/\(target.id)/messages", method: "POST", body: ["content": "UI test stop generation"])
        let otherReply: DeckChat = try await api.request("chats/\(other.id)/messages", method: "POST", body: ["content": "UI test stop generation"])

        try await api.send("chats/\(target.id)", method: "DELETE")
        let history: ChatsResponse = try await api.request("chats")
        XCTAssertFalse(history.chats.contains { $0.id == target.id })
        XCTAssertTrue(history.chats.contains { $0.id == other.id })
        await assertFailure(status: 409) {
            let _: DeckChat = try await api.request("chats/\(target.id)")
        }
        let kept: DeckChat = try await api.request("chats/\(other.id)")
        XCTAssertEqual(kept.activeRequest, otherReply.activeRequest)
        XCTAssertEqual(kept.messages.first?.content, "UI test stop generation")
        let traces: RequestsResponse = try await api.request("requests")
        XCTAssertEqual(traces.requests.first { $0.id == targetReply.activeRequest }?.status, "cancelled")
        XCTAssertNil(traces.requests.first { $0.id == otherReply.activeRequest }?.completedAt)
        let state: DeckState = try await api.request("state")
        XCTAssertEqual(state.activeRequests, 1)
    }

    func testDiscoveredDownloadsPauseResumeCancelAndDeleteOnlyTarget() async throws {
        let api = DeckAPI(demo: DemoBackend())
        let search: SearchResponse = try await api.request("hub/search?q=Qwen&format=gguf")
        let found = try XCTUnwrap(search.models.first)
        XCTAssertEqual(found.id, "demo-lab/Qwen-3.5-4B-GGUF")
        let repo: HubRepository = try await api.request("hub/repository?repo=demo-lab%2FQwen-3.5-4B-GGUF")
        let option = try XCTUnwrap(repo.options.first)
        await assertFailure(status: 409) {
            try await api.send("downloads", body: ["repo": .string(repo.repo), "revision": "invented", "option": .string(option.id), "destination": "head"])
        }
        let download: DeckDownload = try await api.request("downloads", method: "POST", body: ["repo": .string(repo.repo), "revision": .string(repo.revision), "option": .string(option.id), "destination": "head"])
        let paused: DeckDownload = try await api.request("downloads/\(download.id)/pause", method: "POST")
        XCTAssertEqual(paused.status, "paused")
        try await Task.sleep(for: .milliseconds(100))
        let state: DeckState = try await api.request("state")
        XCTAssertEqual(state.downloads.first(where: { $0.id == download.id })?.bytes, paused.bytes)
        let resumed: DeckDownload = try await api.request("downloads/\(download.id)/resume", method: "POST")
        XCTAssertEqual(resumed.status, "downloading")
        let cancelled: DeckDownload = try await api.request("downloads/\(download.id)/cancel", method: "POST")
        XCTAssertEqual(cancelled.status, "cancelled")
        try await api.send("downloads/\(download.id)", method: "DELETE")
        let final = try await waitForIdle(api)
        XCTAssertFalse(final.downloads.contains { $0.id == download.id })
        XCTAssertTrue(final.downloads.contains { $0.id == "dddd00000000000000000022" })
    }

    func testManagedProfileMustBeRemovedBeforeDeletingFiles() async throws {
        let api = DeckAPI(demo: DemoBackend())
        await assertFailure(status: 409) { try await api.send("artifacts/dddd00000000000000000001", method: "DELETE") }
        try await api.send("models/remove-profile", body: ["model": "demo-personal-vision"])
        _ = try await waitForIdle(api)
        try await api.send("artifacts/dddd00000000000000000001", method: "DELETE")
        let state = try await waitForIdle(api)
        XCTAssertFalse(state.models.contains { $0.id == "demo-personal-vision" })
        XCTAssertFalse(state.artifacts.contains { $0.id == "dddd00000000000000000001" })
        XCTAssertTrue(state.artifacts.contains { $0.id == "dddd00000000000000000002" })
        XCTAssertTrue(state.models.contains { $0.id == "demo-qwen-32b" })
    }

    func testSettingsAndContextCopyPreserveQualifiedProfile() async throws {
        let api = DeckAPI(demo: DemoBackend())
        try await api.send("models/settings", method: "PUT", body: ["model": "demo-qwen-32b", "parameters": ["temperature": 0.3, "max_tokens": 2048, "top_p": 0.8]])
        let state: DeckState = try await api.request("state")
        XCTAssertEqual(state.models.first(where: { $0.id == "demo-qwen-32b" })?.defaults?.temperature, 0.3)
        try await api.send("models/configure", body: ["model": "demo-qwen-32b", "context": 8192])
        let changed = try await waitForIdle(api)
        XCTAssertEqual(changed.models.first(where: { $0.id == "demo-qwen-32b" })?.context, 131_072)
        XCTAssertTrue(changed.models.contains { $0.managed && $0.context == 8192 && $0.id.hasPrefix("demo-personal-") })
    }

    func testStorageDeletionRequiresReviewedDiscoveredCopyAndPreservesOtherMachine() async throws {
        let api = DeckAPI(demo: DemoBackend())
        let before: StorageResponse = try await api.request("storage")
        let headID = "managed-dddd00000000000000000001-head"
        let workerID = "managed-dddd00000000000000000001-worker"
        XCTAssertTrue(before.items.contains { $0.id == headID && $0.profiles == ["demo-personal-vision"] })
        await assertFailure(status: 409) { try await api.send("storage/preview-delete", body: ["id": "invented-path-or-model-id"]) }
        await assertFailure(status: 409) { try await api.send("storage/delete", body: ["token": "not-a-reviewed-preview"]) }
        let preview: StorageDeletePreview = try await api.request("storage/preview-delete", method: "POST", body: ["id": .string(headID)])
        XCTAssertEqual(preview.destination, "head")
        XCTAssertEqual(preview.profiles, ["demo-personal-vision"])
        XCTAssertGreaterThan(preview.expiresAt, Date().timeIntervalSince1970)
        let unchanged: StorageResponse = try await api.request("storage")
        XCTAssertEqual(unchanged.items, before.items, "Previewing deletion must not mutate storage")
        try await api.send("storage/delete", body: ["token": .string(preview.token)])
        let state = try await waitForIdle(api)
        let after: StorageResponse = try await api.request("storage")
        XCTAssertFalse(after.items.contains { $0.id == headID })
        XCTAssertTrue(after.items.contains { $0.id == workerID })
        XCTAssertFalse(state.models.contains { $0.id == "demo-personal-vision" })
        XCTAssertEqual(state.artifacts.first(where: { $0.id == "dddd00000000000000000001" })?.destinations, ["worker"])
        await assertFailure(status: 409) { try await api.send("storage/delete", body: ["token": .string(preview.token)]) }
    }

    func testStorageProtectsRuntimeFilesAndRejectsStalePreview() async throws {
        let api = DeckAPI(demo: DemoBackend())
        let response: StorageResponse = try await api.request("storage")
        XCTAssertTrue(response.items.contains { $0.id == "disk-dddd00000000000000000052" && $0.protected })
        await assertFailure(status: 409) { try await api.send("storage/preview-delete", body: ["id": "disk-dddd00000000000000000052"]) }
        let preview: StorageDeletePreview = try await api.request("storage/preview-delete", method: "POST", body: ["id": "managed-dddd00000000000000000001-head"])
        try await api.send("models/remove-profile", body: ["model": "demo-personal-vision"])
        _ = try await waitForIdle(api)
        await assertFailure(status: 409) { try await api.send("storage/delete", body: ["token": .string(preview.token)]) }
        let after: StorageResponse = try await api.request("storage")
        XCTAssertTrue(after.items.contains { $0.id == preview.id }, "A stale preview must leave files intact")
    }

    func testVisionChatPersistsImageOnlyMessageAndRetryKeepsAttachment() async throws {
        let api = DeckAPI(demo: DemoBackend())
        let chat: DeckChat = try await api.request("chats", method: "POST", body: ["model": "demo-qwen-32b"])
        let image = try imageFixture()
        let sent: DeckChat = try await api.request("chats/\(chat.id)/messages", method: "POST", body: ["content": "", "images": .array([image])])
        XCTAssertEqual(sent.messages.first?.content, "Describe this image.")
        XCTAssertEqual(sent.messages.first?.images, [image])
        try await api.send("chats/\(chat.id)/stop")
        let reopened: DeckChat = try await api.request("chats/\(chat.id)")
        XCTAssertEqual(reopened.messages.first?.images, [image])
        let retry: DeckChat = try await api.request("chats/\(chat.id)/messages", method: "POST", body: ["retry": true])
        XCTAssertEqual(retry.messages.filter { $0.role == "user" }.count, 1)
        XCTAssertEqual(retry.messages.first?.images, [image])
        try await api.send("chats/\(chat.id)/stop")
        let requests: RequestsResponse = try await api.request("requests")
        let serialized = String(decoding: try JSONEncoder().encode(requests), as: UTF8.self)
        XCTAssertFalse(serialized.contains("data:image"), "Request metadata must not retain inline image bodies")
        XCTAssertFalse(serialized.contains("Fixture photo.jpg"), "Request metadata must not retain attachment names")
    }

    func testImagesRejectUnsupportedModelExternalURLInvalidDataAndTooManyAttachments() async throws {
        let api = DeckAPI(demo: DemoBackend())
        let textOnly: DeckChat = try await api.request("chats", method: "POST", body: ["model": "demo-minimax-dual"])
        let image = try imageFixture()
        await assertFailure(status: 409) {
            try await api.send("chats/\(textOnly.id)/messages", body: ["content": "Describe this", "images": .array([image])])
        }
        let vision: DeckChat = try await api.request("chats", method: "POST", body: ["model": "demo-qwen-32b"])
        let invalidImages: [JSONValue] = [
            .array([["name": "remote.jpg", "dataUrl": "https://demo.invalid/image.jpg"]]),
            .array([["name": "broken.jpg", "dataUrl": "data:image/jpeg;base64,bm90IGFuIGltYWdl"]]),
            .array(Array(repeating: image, count: 5)),
            .array([["name": "private.jpg", "dataUrl": "data:image/jpeg;base64,YQ==", "sourcePath": "/private/fixture"]])
        ]
        for images in invalidImages {
            await assertFailure(status: 409) { try await api.send("chats/\(vision.id)/messages", body: ["images": images]) }
        }
        let after: DeckChat = try await api.request("chats/\(vision.id)")
        XCTAssertTrue(after.messages.isEmpty, "Rejected attachments must not change the conversation")
        let state: DeckState = try await api.request("state")
        XCTAssertEqual(state.activeRequests, 0)
    }

    func testImageHistoryCannotBeSentToTextOnlyModel() async throws {
        let api = DeckAPI(demo: DemoBackend())
        let chat: DeckChat = try await api.request("chats", method: "POST", body: ["model": "demo-qwen-32b"])
        try await api.send("chats/\(chat.id)/messages", body: ["images": .array([try imageFixture()])])
        try await api.send("chats/\(chat.id)/stop")
        await assertFailure(status: 409) {
            try await api.send("chats/\(chat.id)/messages", body: ["content": "Continue with the image above", "model": "demo-minimax-dual"])
        }
        let unchanged: DeckChat = try await api.request("chats/\(chat.id)")
        XCTAssertEqual(unchanged.model, "demo-qwen-32b")
        XCTAssertEqual(unchanged.messages.filter { $0.role == "user" }.count, 1)
    }

    func testWebSettingPersistsAndUnsupportedModelRejectsIt() async throws {
        let api = DeckAPI(demo: DemoBackend())
        let chat: DeckChat = try await api.request("chats", method: "POST", body: ["model": "demo-qwen-32b"])
        let saved: DeckChat = try await api.request("chats/\(chat.id)/settings", method: "PUT", body: ["web": true, "system": "Use concise citations."])
        XCTAssertEqual(saved.parameters.web, true)
        let reopened: DeckChat = try await api.request("chats/\(chat.id)")
        XCTAssertEqual(reopened.parameters.web, true)
        let sent: DeckChat = try await api.request("chats/\(chat.id)/messages", method: "POST", body: ["content": "Look this up in the demo"])
        XCTAssertEqual(sent.parameters.web, true)
        try await api.send("chats/\(chat.id)/stop")
        let disabled: DeckChat = try await api.request("chats/\(chat.id)/settings", method: "PUT", body: ["web": false])
        XCTAssertNotEqual(disabled.parameters.web, true)
        let noTools: DeckChat = try await api.request("chats", method: "POST", body: ["model": "demo-deepseek-reasoning"])
        await assertFailure(status: 409) { try await api.send("chats/\(noTools.id)/settings", method: "PUT", body: ["web": true]) }
        let unchanged: DeckChat = try await api.request("chats/\(noTools.id)")
        XCTAssertNotEqual(unchanged.parameters.web, true)
    }

    func testKeychainCanSaveReplaceAndRemoveFixtureKey() throws {
        #if targetEnvironment(simulator)
        let previous = try KeychainStore.load()
        defer {
            if let previous { try? KeychainStore.save(previous) }
            else { try? KeychainStore.delete() }
        }
        try KeychainStore.save("unit-test-fixture-key-never-live")
        XCTAssertEqual(try KeychainStore.load(), "unit-test-fixture-key-never-live")
        try KeychainStore.save("unit-test-replacement-key-never-live")
        XCTAssertEqual(try KeychainStore.load(), "unit-test-replacement-key-never-live")
        try KeychainStore.delete()
        XCTAssertNil(try KeychainStore.load())
        #else
        throw XCTSkip("Keychain mutation tests are restricted to the simulator.")
        #endif
    }

    func testOpenCodeConfigurationMatchesWebExport() throws {
        var model = DeckModel(id: "gpt-oss-120b", name: "GPT-OSS", context: 131_072, nodes: 1, concurrency: 1, format: "GGUF", ttl: 900, memoryGiB: 60,
            status: "unloaded", engine: "llama.cpp", managed: false,
            defaults: GenerationSettings(temperature: 0.3, max_tokens: 8192, top_p: 0.9, seed: 7, reasoning_effort: "high"),
            capabilities: ModelCapabilities(effortLevels: ["low", "medium", "high"], contextEditable: true, contextMax: 131_072))
        let config = try XCTUnwrap(OpenCodeConfig.configuration(baseURL: "http://192.0.2.10:9292/v1", model: model).object)
        XCTAssertEqual(config["model"], .string("model-deck/gpt-oss-120b"))
        XCTAssertEqual(config["small_model"], config["model"])
        let provider = try XCTUnwrap(config["provider"]?.object?["model-deck"]?.object)
        XCTAssertEqual(provider["name"], .string("\(Brand.name) LAN"))
        XCTAssertEqual(provider["options"], .object(["baseURL": "http://192.0.2.10:9292/v1"]))
        let profile = try XCTUnwrap(provider["models"]?.object?[model.id]?.object)
        XCTAssertEqual(profile["limit"], .object(["context": 131_072, "output": 8192]))
        XCTAssertEqual(profile["reasoning"], .bool(true))
        XCTAssertEqual(profile["options"], .object(["temperature": 0.3, "top_p": 0.9, "seed": 7, "chat_template_kwargs": ["reasoning_effort": "high"]]))
        XCTAssertEqual(profile["variants"]?.object?["low"], .object(["chat_template_kwargs": ["reasoning_effort": "low"]]))
        XCTAssertFalse(OpenCodeConfig.json(baseURL: "http://fixture/v1", model: model).contains("apiKey"))

        let entry = OpenCodeConfig.modelEntry(baseURL: "http://fixture/v1", model: model)
        XCTAssertTrue(entry.hasPrefix(#""gpt-oss-120b" : {"#), "The entry starts with the model's key, got \(entry.prefix(40))")
        XCTAssertTrue(entry.hasSuffix("}"))
        XCTAssertFalse(entry.contains("baseURL"), "The provider stays the owner's own")
        let wrapped = try JSONDecoder().decode(JSONValue.self, from: Data(("{" + entry + "}").utf8))
        XCTAssertEqual(wrapped.object?[model.id], .object(profile), "Pasted into a models object, the entry is the same profile")

        model.capabilities?.reasoningFormat = "top-level"
        model.capabilities?.thinking = true
        model.capabilities?.effortLevels = ["low", "high", "max"]
        XCTAssertEqual(OpenCodeConfig.reasoningBody(model, effort: "max", thinking: false), ["reasoningEffort": "max", "enable_thinking": false])
        model.capabilities?.reasoningFormat = "template"
        model.capabilities?.thinkingKey = "thinking"
        XCTAssertEqual(OpenCodeConfig.reasoningBody(model, effort: "max", thinking: false), ["chat_template_kwargs": ["reasoning_effort": "max", "thinking": false]])

        model.context = 2048
        model.defaults = nil
        model.capabilities = nil
        XCTAssertEqual(OpenCodeConfig.defaults(for: model).max_tokens, 512)
        let unknown = try XCTUnwrap(OpenCodeConfig.configuration(baseURL: "http://fixture/v1", model: model).object)
        XCTAssertNil(unknown["provider"]?.object?["model-deck"]?.object?["models"]?.object?[model.id]?.object?["variants"])
    }

    func testLaunchCommandInstallsTheCLIFromTheGatewayAndRunsEachApp() {
        XCTAssertEqual(LaunchCommand.origin(apiBase: "http://192.0.2.10:9292/v1"), "http://192.0.2.10:9292")
        XCTAssertEqual(LaunchCommand.origin(apiBase: "http://192.0.2.10:9292"), "http://192.0.2.10:9292")
        XCTAssertEqual(LaunchCommand.origin(apiBase: "http://192.0.2.10:9292/v1/models"), "http://192.0.2.10:9292/v1/models",
                       "Only a trailing /v1 is the API path")
        XCTAssertNil(LaunchCommand.origin(apiBase: ""), "No API base leaves nothing to copy")

        XCTAssertEqual(LaunchCommand.App.allCases.map(\.label), ["ChatGPT app", "Claude Code", "Codex CLI", "OpenCode"])
        let install = "curl -fsS --create-dirs -o ~/.local/bin/model-deck http://192.0.2.10:9292/model-deck/cli && chmod +x ~/.local/bin/model-deck && "
        for (app, name) in [(LaunchCommand.App.chatgpt, "chatgpt"), (.claude, "claude"), (.codex, "codex"), (.opencode, "opencode")] {
            XCTAssertEqual(LaunchCommand.command(origin: "http://192.0.2.10:9292", app: app, modelID: "glm-5.3-flash_mia.tp2", system: .unix),
                           install + "~/.local/bin/model-deck launch \(name) --model glm-5.3-flash_mia.tp2")
            XCTAssertEqual(LaunchCommand.launch(app: app, modelID: "qwen3.8-27b-nvfp4", system: .unix), "model-deck launch \(name) --model qwen3.8-27b-nvfp4")
        }

        XCTAssertEqual(LaunchCommand.launch(app: .claude, modelID: "org/model:latest", system: .unix), "model-deck launch claude --model 'org/model:latest'")
        XCTAssertEqual(LaunchCommand.launch(app: .codex, modelID: "it's $HOME", system: .unix), #"model-deck launch codex --model 'it'\''s $HOME'"#)
        XCTAssertEqual(LaunchCommand.launch(app: .opencode, modelID: "", system: .unix), "model-deck launch opencode --model ''")
        XCTAssertEqual(LaunchCommand.launch(app: .claude, modelID: "qwen-é", system: .unix), "model-deck launch claude --model 'qwen-é'",
                       "Letters outside ASCII are quoted too")
    }

    func testWindowsLaunchCommandDownloadsTheCLIInPowerShellAndRunsItWithPython() {
        XCTAssertEqual(LaunchCommand.System.allCases.map(\.label), ["Mac or Linux", "Windows"])
        let install = #"New-Item -ItemType Directory -Force $HOME\.model-deck | Out-Null; Invoke-WebRequest -UseBasicParsing http://192.0.2.10:9292/model-deck/cli -OutFile $HOME\.model-deck\model-deck.py; "#
        for (app, name) in [(LaunchCommand.App.claude, "claude"), (.codex, "codex"), (.opencode, "opencode")] {
            XCTAssertEqual(LaunchCommand.command(origin: "http://192.0.2.10:9292", app: app, modelID: "glm-5.3-flash_mia.tp2", system: .windows),
                           install + #"python $HOME\.model-deck\model-deck.py launch \#(name) --model glm-5.3-flash_mia.tp2"#)
            XCTAssertEqual(LaunchCommand.launch(app: app, modelID: "qwen3.8-27b-nvfp4", system: .windows),
                           #"python $HOME\.model-deck\model-deck.py launch \#(name) --model qwen3.8-27b-nvfp4"#,
                           "The rerun line is the command's own last step")
        }

        XCTAssertNil(LaunchCommand.command(origin: "http://192.0.2.10:9292", app: .chatgpt, modelID: "qwen3.8-27b-nvfp4", system: .windows),
                     "The ChatGPT app setup needs a Mac, so Windows has no command for it")
        XCTAssertFalse(LaunchCommand.App.chatgpt.canLaunch(from: .windows))
        XCTAssertTrue(LaunchCommand.App.chatgpt.canLaunch(from: .unix))
        XCTAssertTrue(LaunchCommand.App.allCases.filter { $0 != .chatgpt }.allSatisfy { $0.canLaunch(from: .windows) })

        XCTAssertEqual(LaunchCommand.launch(app: .claude, modelID: "org/model:latest", system: .windows),
                       #"python $HOME\.model-deck\model-deck.py launch claude --model 'org/model:latest'"#)
        XCTAssertEqual(LaunchCommand.command(origin: "http://192.0.2.10:9292", app: .codex, modelID: "it's $HOME", system: .windows),
                       install + #"python $HOME\.model-deck\model-deck.py launch codex --model 'it''s $HOME'"#,
                       "PowerShell doubles a single quote inside single quotes, which also keep $HOME literal")
        XCTAssertEqual(LaunchCommand.launch(app: .opencode, modelID: "a''b", system: .windows),
                       #"python $HOME\.model-deck\model-deck.py launch opencode --model 'a''''b'"#)
        XCTAssertEqual(LaunchCommand.launch(app: .opencode, modelID: "", system: .windows),
                       #"python $HOME\.model-deck\model-deck.py launch opencode --model ''"#)
        XCTAssertEqual(LaunchCommand.launch(app: .claude, modelID: "qwen-é", system: .windows),
                       #"python $HOME\.model-deck\model-deck.py launch claude --model 'qwen-é'"#,
                       "Letters outside ASCII are quoted too")
    }

    private func decode<T: Decodable>(_ type: T.Type, _ string: String) throws -> T { try JSONDecoder().decode(type, from: Data(string.utf8)) }

    private func imageFixture() throws -> JSONValue {
        let renderer = UIGraphicsImageRenderer(size: CGSize(width: 8, height: 8))
        let image = renderer.image { context in UIColor.systemOrange.setFill(); context.fill(CGRect(x: 0, y: 0, width: 8, height: 8)) }
        let data = try XCTUnwrap(image.jpegData(compressionQuality: 0.8))
        return ["name": "Fixture photo.jpg", "dataUrl": .string("data:image/jpeg;base64," + data.base64EncodedString())]
    }

    private func assertFailure(status: Int? = nil, _ operation: () async throws -> Void, file: StaticString = #filePath, line: UInt = #line) async {
        do { try await operation(); XCTFail("Expected operation to fail", file: file, line: line) }
        catch let error as DeckAPIError { if let status { XCTAssertEqual(error.statusCode, status, file: file, line: line) } }
        catch { XCTFail("Expected a friendly DeckAPIError", file: file, line: line) }
    }

    private func waitForIdle(_ api: DeckAPI) async throws -> DeckState {
        for _ in 0..<80 {
            let state: DeckState = try await api.request("state")
            if state.activeRequests == 0 && state.loading == nil { return state }
            try await Task.sleep(for: .milliseconds(100))
        }
        throw DeckAPIError("Demo operation did not settle within the test deadline.")
    }

    private func waitForChat(_ api: DeckAPI, id: String) async throws -> DeckChat {
        for _ in 0..<100 {
            let chat: DeckChat = try await api.request("chats/\(id)")
            if chat.activeRequest == nil { return chat }
            try await Task.sleep(for: .milliseconds(100))
        }
        throw DeckAPIError("Demo chat did not finish within the test deadline.")
    }

    private func mockAPI(_ capture: NetworkCapture, token: String = "unit-test-fixture-key-never-live") -> DeckAPI {
        StubURLProtocol.capture = capture
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [StubURLProtocol.self]
        let session = URLSession(configuration: configuration)
        let api = DeckAPI(baseURL: URL(string: "https://fixture.example/bridge/model-deck")!, token: token, session: session)
        session.invalidateAndCancel()
        return api
    }
}

private final class NetworkCapture: @unchecked Sendable {
    private let lock = NSLock()
    private var stored: [URLRequest] = []
    var handler: ((URLRequest) throws -> (HTTPURLResponse, Data))?
    var requests: [URLRequest] { lock.withLock { stored } }

    func respond(_ request: URLRequest) throws -> (HTTPURLResponse, Data) {
        lock.withLock { stored.append(request) }
        guard let handler else { throw URLError(.notConnectedToInternet) }
        return try handler(request)
    }
}

private final class StubURLProtocol: URLProtocol, @unchecked Sendable {
    static var capture: NetworkCapture?
    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func startLoading() {
        do {
            guard let capture = Self.capture else { throw URLError(.notConnectedToInternet) }
            let (response, data) = try capture.respond(request)
            client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
            client?.urlProtocol(self, didLoad: data)
            client?.urlProtocolDidFinishLoading(self)
        } catch { client?.urlProtocol(self, didFailWithError: error) }
    }
    override func stopLoading() {}
}
