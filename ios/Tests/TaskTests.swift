import XCTest
@testable import ModelDeck

final class TaskTests: XCTestCase {
    private let assistantProject = "dddd00000000000000000071"
    private let codingProject = "dddd00000000000000000072"

    // MARK: Words and helpers

    func testTaskWordsMatchTheWebClient() {
        XCTAssertEqual(TaskWords.status("running"), "Working")
        XCTAssertEqual(TaskWords.status("completed"), "Ready for review")
        XCTAssertEqual(TaskWords.status("blocked"), "Needs attention")
        XCTAssertEqual(TaskWords.status("cancelled"), "Stopped")
        XCTAssertEqual(TaskWords.status("ready"), "Ready to chat")
        XCTAssertEqual(TaskWords.status("importing"), "Connecting")
        XCTAssertEqual(TaskWords.status("previewing"), "Starting preview")
        XCTAssertEqual(TaskWords.status("responding"), "Responding")
        XCTAssertEqual(TaskWords.status("waking"), "Waking machines")
        XCTAssertEqual(TaskWords.status("loading-model"), "Loading model")
        XCTAssertEqual(TaskWords.status("paused"), "Paused", "An unknown status is capitalised, as on the web")
        XCTAssertEqual(TaskWords.stepStatus("completed"), "Completed")
        XCTAssertEqual(TaskWords.stepStatus("pending"), "Waiting")
        for status in ["queued", "running", "stopping"] { XCTAssertTrue(TaskWords.isActive(status), status) }
        for status in ["completed", "failed", "cancelled", "blocked", "interrupted"] { XCTAssertFalse(TaskWords.isActive(status), status) }
        XCTAssertEqual(TaskWords.mark("running"), .answering)
        XCTAssertEqual(TaskWords.mark("stopping"), .changing)
        XCTAssertEqual(TaskWords.mark("queued"), .changing)
        XCTAssertEqual(TaskWords.mark("failed"), .unavailable)
        XCTAssertEqual(TaskWords.mark("blocked"), .unavailable)
        XCTAssertEqual(TaskWords.mark("completed"), .idle)
    }

    func testTaskDefaultsWithoutConfiguredModelsDecodeEmpty() throws {
        let defaults = try JSONDecoder().decode(TaskDefaults.self, from: Data(#"{"project":"dddd00000000000000000072"}"#.utf8))
        XCTAssertEqual(defaults.coordinator, "")
        XCTAssertEqual(defaults.workers, [])
        XCTAssertEqual(defaults.project, "dddd00000000000000000072")
    }

    func testInputLimitsMatchTheWebForms() {
        XCTAssertEqual([TaskLimit.prompt, TaskLimit.message, TaskLimit.guidance, TaskLimit.projectName, TaskLimit.testCommand],
                       [12_000, 12_000, 4_000, 100, 1_000])
        XCTAssertNil(TaskLimit.problem(String(repeating: "a", count: 100), limit: TaskLimit.projectName))
        XCTAssertEqual(TaskLimit.problem(String(repeating: "a", count: 101), limit: TaskLimit.projectName),
                       "101 characters. Shorten this to 100 or fewer to continue.")
        XCTAssertEqual(TaskLimit.problem(String(repeating: "é", count: 4_001), limit: TaskLimit.guidance),
                       "4,001 characters. Shorten this to 4,000 or fewer to continue.")
    }

    func testRequestIDsAre24LowercaseHexCharactersAndUnique() {
        let ids = (0..<50).map { _ in TaskRequestID.make() }
        for id in ids {
            XCTAssertNotNil(id.range(of: "^[0-9a-f]{24}$", options: .regularExpression), id)
        }
        XCTAssertEqual(Set(ids).count, ids.count)
    }

    func testModelTitlesAndQualificationFollowTheFleet() async throws {
        let state: DeckState = try await DeckAPI(demo: DemoBackend()).request("state")
        let fleet = Fleet(state)
        XCTAssertEqual(TaskWords.modelTitle("demo-qwen-32b", models: state.models, fleet: fleet), "Qwen 3.5 32B on Spark 1")
        XCTAssertEqual(TaskWords.modelTitle("demo-mlx-qwen", models: state.models, fleet: fleet), "Qwen3.8 Flash Next MLX on M3 Ultra",
                       "The machine suffix in the profile name is not repeated beside the machine")
        XCTAssertEqual(TaskWords.modelTitle("gone", models: state.models, fleet: fleet), "Model unavailable")
        func model(_ id: String) throws -> DeckModel { try XCTUnwrap(state.models.first { $0.id == id }) }
        XCTAssertTrue(TaskWords.qualifies(try model("demo-qwen-32b")))
        XCTAssertTrue(TaskWords.qualifies(try model("demo-pc-coder")), "65,536 tokens is enough")
        XCTAssertFalse(TaskWords.qualifies(try model("demo-personal-vision")), "32K of context is not")
        XCTAssertFalse(TaskWords.qualifies(try model("demo-deepseek-reasoning")), "No tool support")
    }

    func testWakeOptionNamesTheSleepingComputers() async throws {
        let api = DeckAPI(demo: DemoBackend(scenario: "asleep"))
        let state: DeckState = try await api.request("state")
        let index: TaskIndex = try await api.request("orchestration")
        XCTAssertEqual(index.sleepingModels?.map(\.id), ["demo-pc-coder", "demo-pc-ninfer"], "The service keeps the profiles the sleeping PC hides")
        let models = state.models + (index.sleepingModels ?? [])
        let fleet = Fleet(state)
        let sleeping = TaskWake.sleepingMachines(hosting: ["demo-qwen-32b", "demo-pc-coder"], models: models, fleet: fleet)
        XCTAssertEqual(sleeping.map(\.label), ["Dual 5090"])
        XCTAssertTrue(TaskWake.helper(sleeping: sleeping).hasPrefix("Dual 5090 is asleep or waking. Only computers used by the selected models will wake."))
        XCTAssertTrue(TaskWake.sleepingMachines(hosting: ["demo-qwen-32b"], models: models, fleet: fleet).isEmpty)
        XCTAssertTrue(TaskWake.helper(sleeping: []).hasPrefix("Only computers used by the selected models will wake."))
    }

    // MARK: Demo routes

    func testIndexListsTheFixturesAndTheRunningReplyCompletes() async throws {
        let api = DeckAPI(demo: DemoBackend())
        let index: TaskIndex = try await api.request("orchestration")
        XCTAssertTrue(index.runtime.ready)
        XCTAssertEqual(index.runtime.computer?.machine, "head")
        XCTAssertEqual(index.projects.map(\.name), ["General assistant", "model-deck-ios"])
        XCTAssertEqual(index.projects.map(\.status), ["ready", "ready"])
        XCTAssertEqual(index.tasks.map(\.status), ["running", "failed", "completed"], "Newest first")
        XCTAssertEqual(index.tasks.map(\.kind), ["assistant", "coding", "coding"])
        XCTAssertEqual(index.defaults.project, assistantProject)
        XCTAssertEqual(index.defaults.coordinator, "demo-qwen-32b")
        XCTAssertEqual(index.defaults.workers, ["demo-minimax-dual", "demo-personal-coder"], "Only qualifying models are default workers")
        XCTAssertNil(index.sleepingModels)

        let running = try XCTUnwrap(index.tasks.first)
        let detail: TaskDetail = try await api.request("orchestration/tasks/\(running.id)")
        XCTAssertEqual(detail.task.kind, "assistant")
        XCTAssertEqual(detail.task.computer?.user, "owner")
        XCTAssertEqual(detail.task.messages?.map(\.role), ["user", "assistant"])
        XCTAssertEqual(detail.task.messages?.last?.status, "running")
        XCTAssertEqual(detail.events.filter { $0.kind == "command" }.count, 1)
        XCTAssertEqual(detail.events.filter { $0.kind == "command-result" }.count, 1)
        XCTAssertTrue(detail.diff.isEmpty)

        let finished = try await waitForTask(api, id: running.id)
        XCTAssertEqual(finished.task.status, "completed")
        XCTAssertEqual(finished.task.messages?.last?.status, "completed")
        XCTAssertTrue(finished.task.messages?.last?.content.contains("healthy") ?? false)
        XCTAssertEqual(finished.events.last?.message, "Reply completed")
        let after: TaskIndex = try await api.request("orchestration")
        XCTAssertEqual(after.tasks.first?.status, "completed")

        let review: TaskDetail = try await api.request("orchestration/tasks/dddd00000000000000000082")
        XCTAssertEqual(review.task.status, "completed")
        XCTAssertEqual(review.task.steps.map(\.status), ["completed", "completed"])
        XCTAssertEqual(review.task.steps.compactMap(\.model), index.defaults.workers)
        XCTAssertEqual(review.task.review?.approved, true)
        XCTAssertEqual(review.task.test?.exitCode, 0)
        XCTAssertTrue(review.diff.hasPrefix("diff --git"))
        XCTAssertEqual(review.events.count, 7)

        let failed: TaskDetail = try await api.request("orchestration/tasks/dddd00000000000000000083")
        XCTAssertEqual(failed.task.status, "failed")
        XCTAssertNotNil(failed.task.error)
        XCTAssertEqual(failed.task.steps.map(\.status), ["failed", "cancelled"])
        await assertFailure(status: 404) { let _: TaskDetail = try await api.request("orchestration/tasks/dddd00000000000000000099") }
    }

    func testStartingAConversationStreamsAReplyAndTakesAFollowUp() async throws {
        let api = DeckAPI(demo: DemoBackend())
        let id = TaskRequestID.make()
        let body = conversationBody(id: id, prompt: "What computer am I on?")
        let created: CreatedTask = try await api.request("orchestration/tasks", method: "POST", body: body)
        XCTAssertEqual(created.id, id, "The request id becomes the conversation id")
        let repeated: CreatedTask = try await api.request("orchestration/tasks", method: "POST", body: body)
        XCTAssertEqual(repeated.id, id, "A retried request is not a second conversation")
        let index: TaskIndex = try await api.request("orchestration")
        XCTAssertEqual(index.tasks.filter { $0.id == id }.count, 1)
        XCTAssertEqual(index.tasks.first?.id, id, "The newest task is listed first")

        let initial: TaskDetail = try await api.request("orchestration/tasks/\(id)")
        XCTAssertEqual(initial.task.status, "running")
        XCTAssertEqual(initial.task.title, "What computer am I on?")
        XCTAssertEqual(initial.task.projectId, assistantProject)
        XCTAssertEqual(initial.task.messages?.map(\.role), ["user", "assistant"])
        XCTAssertEqual(initial.task.messages?.first?.content, "What computer am I on?")
        XCTAssertNil(initial.task.preparation, "No computer needs waking")

        let done = try await waitForTask(api, id: id)
        XCTAssertEqual(done.task.status, "completed")
        XCTAssertFalse(done.task.messages?.last?.content.isEmpty ?? true)
        XCTAssertTrue(done.events.contains { $0.kind == "command" })
        XCTAssertTrue(done.events.contains { $0.kind == "command-result" })

        let follow = TaskRequestID.make()
        let sent: CreatedTask = try await api.request("orchestration/tasks", method: "POST", body: .object([
            "id": .string(follow), "conversationId": .string(id), "prompt": .string("List my home folder"), "wakeSleeping": .bool(true)]))
        XCTAssertEqual(sent.id, id)
        let continued: TaskDetail = try await api.request("orchestration/tasks/\(id)")
        XCTAssertEqual(continued.task.status, "running")
        XCTAssertEqual(continued.task.messages?.count, 4)
        XCTAssertEqual(continued.task.messages?[2].id, follow, "The request id names the message, so the composer knows it arrived")
        XCTAssertEqual(continued.task.wakeSleeping, true, "The saved choice belongs to the conversation")
        await assertFailure(status: 409) {
            try await api.send("orchestration/tasks", body: .object([
                "id": .string(TaskRequestID.make()), "conversationId": .string(id), "prompt": .string("Another"), "wakeSleeping": .bool(false)]))
        }
        let finished = try await waitForTask(api, id: id)
        XCTAssertEqual(finished.task.messages?.last?.status, "completed")
        XCTAssertEqual(finished.events.filter { $0.kind == "command" }.count, 2)
    }

    func testStoppingAReplyKeepsItsPartialTextAndAllowsANewMessage() async throws {
        let api = DeckAPI(demo: DemoBackend())
        let id = TaskRequestID.make()
        try await api.send("orchestration/tasks", body: conversationBody(id: id, prompt: "Tell me about this machine."))
        try await Task.sleep(for: .milliseconds(1200))
        let stopped: JSONValue = try await api.request("orchestration/tasks/\(id)/stop", method: "POST", body: .object([:]))
        XCTAssertEqual(stopped.object?["id"]?.string, id)
        let detail: TaskDetail = try await api.request("orchestration/tasks/\(id)")
        XCTAssertEqual(detail.task.status, "cancelled")
        XCTAssertEqual(detail.task.messages?.last?.status, "cancelled")
        XCTAssertFalse(detail.task.messages?.last?.content.isEmpty ?? true, "The partial reply stays")
        XCTAssertEqual(detail.events.last?.message, "Reply stopped by the owner")
        await assertFailure(status: 409) { try await api.send("orchestration/tasks/\(id)/stop", body: .object([:])) }
        let follow = TaskRequestID.make()
        try await api.send("orchestration/tasks", body: .object([
            "id": .string(follow), "conversationId": .string(id), "prompt": .string("Try again"), "wakeSleeping": .bool(false)]))
        let continued: TaskDetail = try await api.request("orchestration/tasks/\(id)")
        XCTAssertEqual(continued.task.status, "running")
        XCTAssertEqual(continued.task.messages?.count, 4)
        XCTAssertEqual(continued.task.messages?[1].status, "cancelled", "The stopped reply stays cancelled")
    }

    func testACodingTaskRunsThroughItsPhasesAndStopsWhenAsked() async throws {
        let api = DeckAPI(demo: DemoBackend())
        let id = TaskRequestID.make()
        let created: CreatedTask = try await api.request("orchestration/tasks", method: "POST", body: codingBody(id: id))
        XCTAssertEqual(created.id, id)
        let planning: TaskDetail = try await api.request("orchestration/tasks/\(id)")
        XCTAssertEqual(planning.task.status, "running")
        XCTAssertEqual(planning.task.phase, "planning")
        XCTAssertTrue(planning.task.steps.isEmpty)
        XCTAssertEqual(planning.task.workers, ["demo-minimax-dual", "demo-personal-coder"])
        XCTAssertTrue(planning.task.branch?.hasPrefix("model-deck/task-") ?? false)

        try await api.send("orchestration/tasks/\(id)/guidance", body: .object(["message": .string("Keep the retry count at three.")]))
        let guided: TaskDetail = try await api.request("orchestration/tasks/\(id)")
        XCTAssertEqual(guided.events.last?.kind, "guidance")
        XCTAssertTrue(guided.events.last?.message.contains("Keep the retry count at three.") ?? false)
        await assertFailure(status: 409) { try await api.send("orchestration/tasks/\(id)/guidance", body: .object(["message": .string("  ")])) }

        let implementing = try await waitForTask(api, id: id) { $0.task.phase == "implementing" }
        XCTAssertEqual(implementing.task.steps.map(\.status), ["running", "pending"])
        XCTAssertEqual(implementing.task.steps.map(\.model), ["demo-minimax-dual", "demo-personal-coder"])

        try await api.send("orchestration/tasks/\(id)/stop", body: .object([:]))
        let cancelled: TaskDetail = try await api.request("orchestration/tasks/\(id)")
        XCTAssertEqual(cancelled.task.status, "cancelled")
        XCTAssertEqual(cancelled.task.steps.map(\.status), ["cancelled", "cancelled"])
        XCTAssertEqual(cancelled.events.last?.message, "Task stopped by the owner")
        await assertFailure(status: 409) { try await api.send("orchestration/tasks/\(id)/guidance", body: .object(["message": .string("Late")])) }
        try await Task.sleep(for: .milliseconds(2200))
        let later: TaskDetail = try await api.request("orchestration/tasks/\(id)")
        XCTAssertEqual(later.task.status, "cancelled", "A stopped task does not move on")
        XCTAssertTrue(later.task.steps.allSatisfy { $0.status == "cancelled" })
    }

    func testACodingTaskCompletesWithResultReviewTestsAndChanges() async throws {
        let api = DeckAPI(demo: DemoBackend())
        let id = TaskRequestID.make()
        try await api.send("orchestration/tasks", body: codingBody(id: id))
        let done = try await waitForTask(api, id: id)
        XCTAssertEqual(done.task.status, "completed")
        XCTAssertEqual(done.task.phase, "ready", "The orchestrator leaves a finished task in its ready phase")
        XCTAssertEqual(done.task.steps.map(\.status), ["completed", "completed"])
        XCTAssertTrue(done.task.steps.allSatisfy { !($0.summary ?? "").isEmpty })
        XCTAssertFalse(done.task.summary?.isEmpty ?? true)
        XCTAssertEqual(done.task.review?.approved, true)
        XCTAssertEqual(done.task.test?.command, "swift test")
        XCTAssertEqual(done.task.test?.exitCode, 0)
        XCTAssertTrue(done.diff.hasPrefix("diff --git"))
        XCTAssertNotNil(done.task.resultCommit)
        XCTAssertEqual(done.events.last?.message, "Task completed")
        XCTAssertEqual(done.events.map(\.message).filter { $0.hasPrefix("Step 1") }, ["Step 1 started", "Step 1 completed"])
        await assertFailure(status: 409) { try await api.send("orchestration/tasks/\(id)/retry", body: .object([:])) }
    }

    func testRetryStartsAFreshAttemptWithTheSamePrompt() async throws {
        let api = DeckAPI(demo: DemoBackend())
        let failedID = "dddd00000000000000000083"
        let failed: TaskDetail = try await api.request("orchestration/tasks/\(failedID)")
        let retried: CreatedTask = try await api.request("orchestration/tasks/\(failedID)/retry", method: "POST", body: .object([:]))
        XCTAssertNotEqual(retried.id, failedID)
        let attempt: TaskDetail = try await api.request("orchestration/tasks/\(retried.id)")
        XCTAssertEqual(attempt.task.prompt, failed.task.prompt)
        XCTAssertEqual(attempt.task.title, failed.task.title)
        XCTAssertEqual(attempt.task.parentId, failedID)
        XCTAssertEqual(attempt.task.workers, failed.task.workers)
        XCTAssertEqual(attempt.task.status, "running")
        XCTAssertEqual(attempt.task.phase, "planning")
        XCTAssertTrue(attempt.events.contains { $0.message.hasPrefix("Retrying after the previous attempt failed") })
        let index: TaskIndex = try await api.request("orchestration")
        XCTAssertEqual(index.tasks.first?.id, retried.id)
        XCTAssertEqual(index.tasks.count, 4)
        let unchanged: TaskDetail = try await api.request("orchestration/tasks/\(failedID)")
        XCTAssertEqual(unchanged.task.status, "failed", "The failed attempt keeps its record")
        await assertFailure(status: 409) { try await api.send("orchestration/tasks/\(retried.id)/retry", body: .object([:])) }
        await assertFailure(status: 409) { try await api.send("orchestration/tasks/dddd00000000000000000082/retry", body: .object([:])) }
        await assertFailure(status: 409) { try await api.send("orchestration/tasks/dddd00000000000000000081/retry", body: .object([:])) }
        await assertFailure(status: 404) { try await api.send("orchestration/tasks/dddd00000000000000000099/retry", body: .object([:])) }
    }

    func testUnknownProjectsModelsAndWorkersAreRefusedLikeTheGuard() async throws {
        let api = DeckAPI(demo: DemoBackend())
        func attempt(_ changes: [String: JSONValue], coding: Bool = false) async {
            var body = coding ? codingBody(id: TaskRequestID.make()).object! : conversationBody(id: TaskRequestID.make(), prompt: "Hello").object!
            for (key, value) in changes { body[key] = value }
            await assertFailure(status: 409) { try await api.send("orchestration/tasks", body: .object(body)) }
        }
        await attempt(["projectId": .string("dddd00000000000000000070")])
        await attempt(["coordinator": .string("demo-missing")])
        await attempt(["coordinator": .string("demo-deepseek-reasoning")])
        await attempt(["coordinator": .string("demo-personal-vision")])
        await attempt(["prompt": .string("   ")])
        await attempt(["id": .string("short")])
        await attempt(["workers": .array([])], coding: true)
        await attempt(["workers": .array([.string("demo-qwen-32b"), .string("demo-minimax-dual")])], coding: true)
        await attempt(["workers": .array(["demo-minimax-dual", "demo-personal-coder", "demo-mlx-qwen", "demo-pc-coder", "demo-minimax-dual"].map(JSONValue.string))], coding: true)
        await attempt(["prompt": .string("Too short")], coding: true)
        await assertFailure(status: 409) {
            try await api.send("orchestration/tasks", body: .object([
                "id": .string(TaskRequestID.make()), "conversationId": .string("dddd00000000000000000070"), "prompt": .string("Hi"), "wakeSleeping": .bool(false)]))
        }
        let index: TaskIndex = try await api.request("orchestration")
        XCTAssertEqual(index.tasks.count, 3, "A refused request starts nothing")

        let asleep = DeckAPI(demo: DemoBackend(scenario: "asleep"))
        var pc = conversationBody(id: TaskRequestID.make(), prompt: "Hello").object!
        pc["coordinator"] = .string("demo-pc-coder")
        await assertFailure(status: 409) { try await asleep.send("orchestration/tasks", body: .object(pc)) }
        pc["wakeSleeping"] = .bool(true)
        let woken: CreatedTask = try await asleep.request("orchestration/tasks", method: "POST", body: .object(pc))
        let waking: TaskDetail = try await asleep.request("orchestration/tasks/\(woken.id)")
        XCTAssertEqual(waking.task.preparation, "Waking Dual 5090")
        XCTAssertEqual(waking.task.messages?.last?.status, "running")
    }

    func testAddingProjectsConnectsRepositoriesAndValidatesThem() async throws {
        let api = DeckAPI(demo: DemoBackend())
        let assistant: CreatedTask = try await api.request("orchestration/projects", method: "POST", body: .object([
            "kind": .string("assistant"), "name": .string("Home lab"), "source": .string(""), "testCommand": .string("")]))
        var index: TaskIndex = try await api.request("orchestration")
        let created = try XCTUnwrap(index.projects.first { $0.id == assistant.id })
        XCTAssertEqual(created.status, "ready")
        XCTAssertEqual(created.kind, "assistant")
        XCTAssertEqual(created.computer?.machine, "head")
        XCTAssertEqual(created.source, "")

        let coding: CreatedTask = try await api.request("orchestration/projects", method: "POST", body: .object([
            "kind": .string("coding"), "name": .string("model-deck-web"), "source": .string("https://github.com/demo-lab/model-deck-web"),
            "testCommand": .string("npm test")]))
        index = try await api.request("orchestration")
        let connecting = try XCTUnwrap(index.projects.first { $0.id == coding.id })
        XCTAssertEqual(connecting.status, "importing")
        XCTAssertEqual(connecting.testCommand, "npm test")
        var early = codingBody(id: TaskRequestID.make()).object!
        early["projectId"] = .string(coding.id)
        await assertFailure(status: 409) { try await api.send("orchestration/tasks", body: .object(early)) }
        index = try await waitForIndex(api) { $0.projects.first { $0.id == coding.id }?.status == "ready" }
        XCTAssertEqual(index.projects.count, 4)

        func refused(_ body: [String: JSONValue]) async {
            await assertFailure(status: 409) { try await api.send("orchestration/projects", body: .object(body)) }
        }
        await refused(["kind": .string("assistant"), "name": .string("   ")])
        await refused(["kind": .string("other"), "name": .string("Odd")])
        await refused(["kind": .string("coding"), "name": .string("Repo"), "source": .string("http://example.com/repo"), "testCommand": .string("npm test")])
        await refused(["kind": .string("coding"), "name": .string("Repo"), "source": .string("https://user:secret@github.com/a/b"), "testCommand": .string("npm test")])
        await refused(["kind": .string("coding"), "name": .string("Repo"), "source": .string("https://github.com/a/b"), "testCommand": .string("")])
        index = try await api.request("orchestration")
        XCTAssertEqual(index.projects.count, 4, "A refused project is not added")

        var inNewProject = conversationBody(id: TaskRequestID.make(), prompt: "Hello from the lab").object!
        inNewProject["projectId"] = .string(assistant.id)
        let started: CreatedTask = try await api.request("orchestration/tasks", method: "POST", body: .object(inNewProject))
        let detail: TaskDetail = try await api.request("orchestration/tasks/\(started.id)")
        XCTAssertEqual(detail.task.projectId, assistant.id)
        XCTAssertEqual(detail.task.kind, "assistant")
    }

    // MARK: Helpers

    private func conversationBody(id: String, prompt: String) -> JSONValue {
        .object(["id": .string(id), "projectId": .string(assistantProject), "coordinator": .string("demo-qwen-32b"),
                 "workers": .array([]), "wakeSleeping": .bool(false), "prompt": .string(prompt)])
    }

    private func codingBody(id: String) -> JSONValue {
        .object(["id": .string(id), "projectId": .string(codingProject), "coordinator": .string("demo-qwen-32b"),
                 "workers": .array([.string("demo-minimax-dual"), .string("demo-personal-coder")]), "wakeSleeping": .bool(false),
                 "prompt": .string("Add a retry to the download queue and cover it with a unit test.")])
    }

    private func waitForTask(_ api: DeckAPI, id: String, until condition: (TaskDetail) -> Bool = { !TaskWords.isActive($0.task.status) }) async throws -> TaskDetail {
        for _ in 0..<70 {
            let detail: TaskDetail = try await api.request("orchestration/tasks/\(id)")
            if condition(detail) { return detail }
            try await Task.sleep(for: .milliseconds(200))
        }
        throw DeckAPIError("Demo task did not reach the expected state within the test deadline.")
    }

    private func waitForIndex(_ api: DeckAPI, until condition: (TaskIndex) -> Bool) async throws -> TaskIndex {
        for _ in 0..<40 {
            let index: TaskIndex = try await api.request("orchestration")
            if condition(index) { return index }
            try await Task.sleep(for: .milliseconds(100))
        }
        throw DeckAPIError("Demo index did not reach the expected state within the test deadline.")
    }

    private func assertFailure(status: Int? = nil, _ operation: () async throws -> Void, file: StaticString = #filePath, line: UInt = #line) async {
        do { try await operation(); XCTFail("Expected operation to fail", file: file, line: line) }
        catch let error as DeckAPIError { if let status { XCTAssertEqual(error.statusCode, status, error.message, file: file, line: line) } }
        catch { XCTFail("Expected a friendly DeckAPIError", file: file, line: line) }
    }
}
