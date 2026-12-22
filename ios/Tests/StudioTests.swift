import XCTest
@testable import ModelDeck

final class StudioTests: XCTestCase {
    private func decode<T: Decodable>(_ type: T.Type, _ string: String) throws -> T { try JSONDecoder().decode(type, from: Data(string.utf8)) }

    // MARK: Decoding

    func testTheContractsProjectListAndDetailDecode() throws {
        let list = try decode(StudioProjectsResponse.self, #"""
        {"projects":[{"name":"fixture-duet","edited":1790210000,"seconds":187.4,"shots":26,
          "steps":{"stems":true,"split":true,"voices":true,"keyframes":true,"render":false,"upscale":false,"assemble":false},
          "rendered":12,"upscaled":0,"status":"Rendered 12 of 26 shots",
          "thumb":"studio/thumb/fixture-duet/keyframes/shot01.png?w=480","final":null,"added_later":1}],
         "job":null}
        """#)
        XCTAssertEqual(list.projects.first?.shots, 26)
        XCTAssertEqual(list.projects.first?.steps?["keyframes"], true)
        XCTAssertNil(list.job)
        XCTAssertNil(list.projects.first?.final)

        let detail = try decode(StudioProjectDetail.self, #"""
        {"name":"fixture-duet",
         "project":{"song":"song.wav",
           "characters":{"left":{"photo":"chars/left.png","describe":"A singer","voice":"","semitones":0},
                         "right":{"photo":"chars/right.jpg","describe":"Another","voice":"chars/voice_right.wav","semitones":-2}},
           "split":{"mode":"voice","low_voice":"left"},
           "scene":"A stage","motion_prompt":"They sing","video_size":[1280,720],"keyframe_size":[1792,1008],
           "keyframe_steps":40,"keyframe_cfg":4.0,"render_steps":8,"audio_cfg":2.0,
           "shots":[{"start":0,"end":7.2,"camera":"Medium two-shot","action":"Turn","motion_prompt":"Sway"}]},
         "steps":{"stems":true},
         "keyframes":[{"shot":1,"url":"studio/file/fixture-duet/keyframes/shot01.png","seed":1234}],
         "shots":[{"shot":1,"start":0,"end":7.2,"preview":"studio/file/fixture-duet/shots/shot01.mp4","rendered":true,"upscaled":false}],
         "final":"studio/file/fixture-duet/fixture-duet_final.mp4","final_preview":"studio/poster/fixture-duet",
         "edited":1790210000,
         "job":{"id":"20260923-101500","project":"fixture-duet","label":"render shots 1,2","state":"running","current":"render",
                "started":1790219700.0,"ended":null,"exit_code":null,"note":"","steps":["keyframes","render"],"groups":["5090s"]}}
        """#)
        XCTAssertEqual(detail.project.characters?["right"]?.semitones, -2)
        XCTAssertEqual(detail.project.shots?.first?.motionPrompt, "Sway")
        XCTAssertEqual(detail.project.videoSize, [1280, 720])
        XCTAssertEqual(detail.keyframes?.first?.seed, 1234)
        XCTAssertEqual(detail.finalPreview, "studio/poster/fixture-duet")
        XCTAssertEqual(detail.job?.isRunning, true)
        XCTAssertNil(detail.job?.exitCode)
    }

    func testMachineRowsJobLogAndStateStudioDecode() throws {
        let machines = try decode(StudioMachinesResponse.self, #"""
        {"rows":[{"name":"5090 GPU0","where":"PC, RTX 5090","online":true,"load":99,"mem_used":25.4,"mem_total":31.8,
                  "activity":["ComfyUI :8188: 1 running, 0 queued"],"problem":"","machine":"gpu-pc"},
                 {"name":"Spark","where":"DGX Spark","online":false,"problem":"did not answer over ssh","machine":null}],
         "deepseek":{"state":"stopped","can_start":true,"can_stop":false,"blocked":"",
                     "action":{"what":"stop","ok":true,"message":"DeepSeek stopped on both Sparks at 10:02.","at":1790219000.0}},
         "updated":1790220020.0,"now":1790220026.1}
        """#)
        XCTAssertEqual(machines.rows.first?.memTotal, 31.8)
        XCTAssertNil(machines.rows.last?.load, "An offline row carries no readings")
        XCTAssertNil(machines.rows.last?.machine)
        XCTAssertEqual(machines.deepseek?.canStart, true)
        XCTAssertEqual(machines.deepseek?.action?.message, "DeepSeek stopped on both Sparks at 10:02.")

        let empty = try decode(StudioMachinesResponse.self, #"{"rows":[],"deepseek":null,"updated":null,"now":1}"#)
        XCTAssertTrue(empty.rows.isEmpty)
        XCTAssertNil(empty.deepseek)

        let log = try decode(StudioJobResponse.self, #"""
        {"job":{"id":"20260923-101500","project":"fixture-duet","label":"render","state":"done","current":null,"started":1,"ended":2,
                "exit_code":0,"note":"","steps":["render"],"groups":["5090s"]},
         "running":[],"log":"line\n","offset":5,"upscale":[{"name":"shot03.log","tail":["a","b","c"]}],"now":3}
        """#)
        XCTAssertEqual(log.job?.exitCode, 0)
        XCTAssertEqual(log.offset, 5)
        XCTAssertEqual(log.upscale?.first?.tail.count, 3)
        XCTAssertNil(try decode(StudioJobResponse.self, #"{"job":null,"running":[],"now":1}"#).job)

        let state = DemoBackend().initialState()
        var object = try XCTUnwrap(try JSONValue.encoded(state).object)
        object["studio"] = try decode(JSONValue.self, #"""
        {"online":true,"problem":"","updated":1790220026.1,"machine":"gpu-pc",
         "jobs":[{"id":"20260923-101500","project":"fixture-duet","label":"render shots 1,2","step":"render",
                  "steps":["keyframes","render"],"groups":["5090s"],"started":1790219700.0,"machines":["gpu-pc"]}],
         "deepseek":{"state":"stopped","can_start":true,"can_stop":false,"blocked":"","action":null}}
        """#)
        var machine = try XCTUnwrap(object["machines"]?.array?.first?.object)
        machine["activity"] = ["5090 GPU0: ComfyUI :8188: 1 running, 0 queued"]
        object["machines"] = .array([.object(machine)] + (object["machines"]?.array?.dropFirst() ?? []))
        object["lanes"] = [["id": "gpu-pc", "machines": ["gpu-pc"], "held": true, "operation": "render", "model": nil,
                            "label": "render shots 1,2", "project": "fixture-duet", "activeRequests": 0, "queuedRequests": 0]]
        let decoded = try JSONDecoder().decode(DeckState.self, from: JSONEncoder().encode(JSONValue.object(object)))
        XCTAssertEqual(decoded.studio?.jobs?.first?.machines, ["gpu-pc"])
        XCTAssertEqual(decoded.machines.first?.activity?.first, "5090 GPU0: ComfyUI :8188: 1 running, 0 queued")
        XCTAssertEqual(decoded.lanes?.first?.project, "fixture-duet")
        XCTAssertEqual(decoded.lanes?.first?.operation, "render")

        object["studio"] = nil
        object.removeValue(forKey: "studio")
        XCTAssertNil(try JSONDecoder().decode(DeckState.self, from: JSONEncoder().encode(JSONValue.object(object))).studio,
                     "A server without a studio leaves it out")
    }

    // MARK: Allowlist and links

    func testTheClientAllowsOnlyTheStudioRoutesInTheContract() {
        let allowed: [(String, String)] = [
            ("studio/projects", "GET"), ("studio/projects/fixture-duet", "GET"), ("studio/projects/fixture-duet/run", "POST"),
            ("studio/job", "GET"), ("studio/job?job=20260923-101500&project=fixture-duet&offset=4821", "GET"),
            ("studio/job/stop", "POST"), ("studio/machines", "GET"), ("studio/deepseek/start", "POST"), ("studio/deepseek/stop", "POST"),
            ("studio/file/fixture-duet/keyframes/shot01.png", "GET"), ("studio/file/fixture-duet/fixture-duet_final.mp4", "GET"),
            ("studio/thumb/fixture-duet/chars/left.png?w=480", "GET"), ("studio/poster/fixture-duet", "GET")
        ]
        for (path, method) in allowed {
            XCTAssertNoThrow(try DeckAPI.validatePath(path, method: method), "\(method) \(path)")
        }
        let refused: [(String, String)] = [
            ("studio/projects/fixture-duet/run", "GET"), ("studio/projects", "POST"), ("studio/job/stop", "GET"),
            ("studio/projects/-bad", "GET"), ("studio/projects/bad name", "GET"), ("studio/projects/fixture-duet/delete", "POST"),
            ("studio/file/fixture-duet/../secret.png", "GET"), ("studio/file/fixture-duet/%2e%2e/secret.png", "GET"),
            ("studio/file/fixture-duet//keyframes/shot01.png", "GET"), ("studio/file/fixture-duet", "GET"),
            ("studio/file/fixture-duet/keyframes/shot01.png?download=1", "GET"), ("studio/thumb/fixture-duet/chars/left.png?w=big", "GET"),
            ("studio/thumb/fixture-duet/chars/left.png?w=480&h=10", "GET"), ("studio/job?job=../x", "GET"),
            ("studio/job?offset=-1", "GET"), ("studio/job?note=hello", "GET"), ("studio/restart", "POST"),
            ("studio/deepseek/restart", "POST"), ("studio/poster/fixture-duet/extra", "GET"), ("studio/f/fixture-duet/a.png", "GET")
        ]
        for (path, method) in refused {
            XCTAssertThrowsError(try DeckAPI.validatePath(path, method: method), "\(method) \(path)")
        }
        let long = "studio/file/fixture-duet/" + String(repeating: "a/", count: 160) + "b.png"
        XCTAssertThrowsError(try DeckAPI.validatePath(long, method: "GET"), "A file path past the contract's length is refused")
    }

    func testMediaLinksStayOnTheScopedStudioRoutes() {
        XCTAssertEqual(StudioPath.media("studio/file/fixture-duet/keyframes/shot01.png"), "studio/file/fixture-duet/keyframes/shot01.png")
        XCTAssertEqual(StudioPath.media("/bridge/model-deck/studio/poster/fixture-duet"), "studio/poster/fixture-duet")
        XCTAssertEqual(StudioPath.thumbnail(project: "fixture-duet", file: "chars/left.png"), "studio/thumb/fixture-duet/chars/left.png?w=480")
        for link in [nil, "", "https://foreign.example/studio/file/x/a.png", "//foreign.example/a.png", "state", "chats",
                     "studio/projects", "studio/file/fixture-duet/../../state", "studio/job/stop"] {
            XCTAssertNil(StudioPath.media(link), "\(link ?? "nil") must not be read as studio media")
        }
        XCTAssertNil(StudioPath.thumbnail(project: "../x", file: "a.png"))
        XCTAssertNil(StudioPath.thumbnail(project: "fixture-duet", file: nil))
    }

    func testTheWordsForAJob() {
        XCTAssertEqual(StudioWords.reading(step: "render", project: "fixture-duet", label: "render shots 3"), "Rendering fixture-duet shot 3")
        XCTAssertEqual(StudioWords.reading(step: "upscale", project: "p", label: "upscale shots 3,4 on the Sparks"), "Upscaling p shots 3,4")
        XCTAssertEqual(StudioWords.reading(step: nil, project: "p", label: "remaining steps: stems"), "Running p")
        XCTAssertEqual(StudioWords.clock(64.2), "1:04.2")
        XCTAssertEqual(StudioWords.length(187.4), "3 min 07 s")
        XCTAssertEqual(StudioWords.length(nil), "—")
        XCTAssertEqual(StudioWords.elapsed(3_840), "1 h 04 min")
    }

    // MARK: Transport

    func testMediaSendsTheKeyAndARangeAndAStudioRefusalCarriesItsCode() async throws {
        let capture = StudioCapture()
        capture.handler = { request in
            if request.url?.path.hasSuffix("/run") == true {
                let body = #"{"error":{"message":"duet.py is already running outside Duet Studio (x). Wait for it to finish, or start anyway.","code":"studio_refused","outside":true}}"#
                return (HTTPURLResponse(url: request.url!, statusCode: 409, httpVersion: nil, headerFields: nil)!, Data(body.utf8))
            }
            return (HTTPURLResponse(url: request.url!, statusCode: 206, httpVersion: nil,
                                    headerFields: ["Content-Range": "bytes 10-13/4096", "Content-Type": "video/mp4"])!, Data([1, 2, 3, 4]))
        }
        let api = studioAPI(capture)
        let media = try await api.media("studio/file/fixture-duet/shots/shot01.mp4", range: 10...13)
        XCTAssertEqual(media.data, Data([1, 2, 3, 4]))
        XCTAssertEqual(media.totalLength, 4096)
        XCTAssertEqual(media.contentType, "video/mp4")
        let request = try XCTUnwrap(capture.requests.first)
        XCTAssertEqual(request.url?.absoluteString, "https://fixture.example/bridge/model-deck/studio/file/fixture-duet/shots/shot01.mp4")
        XCTAssertEqual(request.value(forHTTPHeaderField: "Range"), "bytes=10-13")
        XCTAssertEqual(request.value(forHTTPHeaderField: "Authorization"), "Bearer studio-fixture-key-never-live")

        do {
            _ = try await api.media("state")
            XCTFail("Media reads only studio files")
        } catch let error as DeckAPIError { XCTAssertEqual(error.statusCode, nil) }
        XCTAssertEqual(capture.requests.count, 1, "A refused media path never reaches the network")

        do {
            try await StudioMonitor().run(api, project: "fixture-duet", steps: ["render"], shots: [], force: false, place: nil)
            XCTFail("The refusal is thrown")
        } catch let error as DeckAPIError {
            XCTAssertEqual(error.statusCode, 409)
            XCTAssertEqual(error.code, "studio_refused")
            XCTAssertTrue(error.outside, "A run outside the studio can be forced")
            XCTAssertTrue(error.message.hasPrefix("duet.py is already running"))
        }
    }

    func testMediaCutsARangeFromAServerThatSendsTheWholeFile() async throws {
        let capture = StudioCapture()
        capture.handler = { request in
            (HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: nil, headerFields: ["Content-Type": "video/mp4"])!, Data(0..<100))
        }
        let media = try await studioAPI(capture).media("studio/file/fixture-duet/shots/shot01.mp4", range: 10...19)
        XCTAssertEqual(media.data, Data(10..<20))
        XCTAssertEqual(media.totalLength, 100)
    }

    private func studioAPI(_ capture: StudioCapture) -> DeckAPI {
        StudioStubProtocol.capture = capture
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [StudioStubProtocol.self]
        let session = URLSession(configuration: configuration)
        let api = DeckAPI(baseURL: URL(string: "https://fixture.example/bridge/model-deck")!, token: "studio-fixture-key-never-live", session: session)
        session.invalidateAndCancel()
        return api
    }

    // MARK: Demo and store

    @MainActor
    func testTheDemoStudioRefusesASharedGroupRunsStopsAndBlocksDeepSeek() async throws {
        let api = DeckAPI(demo: DemoBackend())
        let listed: StudioProjectsResponse = try await api.request("studio/projects")
        XCTAssertEqual(listed.projects.map(\.name), ["harbour-lights", "paper-boats"])
        let running = try XCTUnwrap(listed.job)
        XCTAssertTrue(running.isRunning)
        XCTAssertEqual(running.groups, ["sparks"])

        let machines: StudioMachinesResponse = try await api.request("studio/machines")
        XCTAssertEqual(machines.deepseek?.canStart, false)
        XCTAssertTrue(machines.deepseek?.blocked?.contains("harbour-lights") == true, "DeepSeek says why it cannot start")
        await assertRefused(409) { try await api.send("studio/deepseek/start", body: .object([:])) }
        await assertRefused(409) {
            try await api.send("studio/projects/paper-boats/run", body: ["steps": ["upscale"], "where": "sparks"])
        }

        let monitor = StudioMonitor()
        try await monitor.run(api, project: "paper-boats", steps: ["render"], shots: [2], force: false, place: nil)
        let state: DeckState = try await api.request("state")
        XCTAssertEqual(state.studio?.jobs?.count, 2, "The 5090s and the Sparks each run one job")
        let pc = try XCTUnwrap(state.machines.first { $0.id == DemoStudio.pcID })
        XCTAssertTrue(pc.activity?.contains { $0.hasPrefix("5090 GPU0: Duet Studio job: render shots 2") } == true, "\(pc.activity ?? [])")
        await assertRefused(409) { try await api.send("studio/projects/harbour-lights/run", body: ["steps": ["keyframes"]]) }
        await assertRefused(409) { try await api.send("studio/projects/paper-boats/run", body: ["steps": ["render"], "shots": [9]]) }

        try await monitor.stop(api, job: running.id)
        await assertRefused(409) { try await api.send("studio/job/stop", body: ["job": .string(running.id)]) }
        let stopped: StudioJobResponse = try await api.request("studio/job?job=\(running.id)")
        XCTAssertEqual(stopped.job?.state, "stopped")
        XCTAssertTrue(stopped.job?.note?.hasPrefix("Stopped from Duet Studio.") == true)
        let said = try await monitor.deepSeek(api, start: true)
        XCTAssertEqual(said, "DeepSeek is starting on both Sparks.")
    }

    @MainActor
    func testTheStorePollsTheStudioFollowsTheOpenProjectsLogAndResets() async throws {
        let store = DeckStore()
        await store.exploreDemo()
        XCTAssertNotNil(store.state?.studio, "The demo server reports a studio")
        XCTAssertNil(store.studio.projects, "The studio is not read until its screen asks")
        await store.refreshStudio()
        XCTAssertEqual(store.studio.projects?.count, 2)
        XCTAssertEqual(store.studio.machines?.rows.count, 4)
        XCTAssertTrue(store.studio.jobRunning)
        XCTAssertEqual(store.studio.pollInterval, .seconds(2), "A running job is followed every 2 seconds")

        store.studio.focusedProject = "harbour-lights"
        await store.refreshStudio()
        let detail = try XCTUnwrap(store.studio.details["harbour-lights"])
        XCTAssertEqual(detail.shots?.count, 6)
        let job = try XCTUnwrap(detail.job)
        XCTAssertEqual(store.studio.log.jobID, job.id)
        let first = store.studio.log.text
        XCTAssertTrue(first.hasPrefix("$ spark_upscale.py harbour-lights"), first)
        let offset = try XCTUnwrap(store.studio.log.offset)
        XCTAssertEqual(offset, first.utf8.count, "The next read asks only for what follows")
        await store.refreshStudio()
        XCTAssertTrue(store.studio.log.text.hasPrefix(first), "New log text is appended, never repeated")

        let media = try await XCTUnwrap(store.api).media("studio/thumb/harbour-lights/chars/left.png?w=480")
        XCTAssertNotNil(UIImage(data: media.data), "The demo draws its pictures")

        try await store.studio.stop(XCTUnwrap(store.api), job: job.id)
        await store.refresh()
        XCTAssertEqual(store.state?.studio?.jobs?.count, 0)
        XCTAssertEqual(store.studio.pollInterval, .seconds(10), "An idle studio is read every 10 seconds")

        await store.exploreDemo()
        XCTAssertNil(store.studio.projects, "A new workspace starts without the old studio")
        XCTAssertNil(store.studio.focusedProject)
    }

    @MainActor
    func testTheDemoServesAPlayableClipInRanges() async throws {
        let api = DeckAPI(demo: DemoBackend())
        let head = try await api.media("studio/file/paper-boats/shots/shot01.mp4", range: 0...1)
        let total = try XCTUnwrap(head.totalLength)
        XCTAssertEqual(head.data.count, 2)
        XCTAssertEqual(head.contentType, "video/mp4")
        let rest = try await api.media("studio/file/paper-boats/shots/shot01.mp4", range: 2...(total - 1))
        let whole = try await api.media("studio/file/paper-boats/shots/shot01.mp4")
        XCTAssertEqual(head.data + rest.data, whole.data, "Ranges join into the whole file")
        XCTAssertEqual(String(decoding: whole.data[4..<8], as: UTF8.self), "ftyp", "The clip is an MP4")
        await assertRefused(404) { _ = try await api.media("studio/file/no-such-project/shots/shot01.mp4") }
    }

    private func assertRefused(_ status: Int, _ operation: () async throws -> Void, file: StaticString = #filePath, line: UInt = #line) async {
        do { try await operation(); XCTFail("Expected a refusal", file: file, line: line) }
        catch let error as DeckAPIError { XCTAssertEqual(error.statusCode, status, error.message, file: file, line: line) }
        catch { XCTFail("Expected a DeckAPIError, got \(error)", file: file, line: line) }
    }
}

private final class StudioCapture: @unchecked Sendable {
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

private final class StudioStubProtocol: URLProtocol, @unchecked Sendable {
    static var capture: StudioCapture?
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
