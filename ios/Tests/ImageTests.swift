import XCTest
@testable import ModelDeck

final class ImageTests: XCTestCase {
    func testScopedRoutes() throws {
        for path in ["images", "images/jobs/aaaaaaaaaaaaaaaaaaaaaaaa/files/0"] {
            XCTAssertNoThrow(try DeckAPI.validatePath(path, method: "GET"))
        }
        for path in ["images/jobs", "images/instances/fixture-comfy/start", "images/instances/fixture-comfy/stop", "images/instances/fixture-comfy/free"] {
            XCTAssertNoThrow(try DeckAPI.validatePath(path, method: "POST"))
            XCTAssertThrowsError(try DeckAPI.validatePath(path, method: "DELETE"))
        }
        for path in ["images/instances/fixture-comfy/prompt", "images/jobs/aaaaaaaaaaaaaaaaaaaaaaaa/files/../0", "images?url=http://example.com", "images/jobs/aaaaaaaaaaaaaaaaaaaaaaaa/files/0?filename=secret", "images/jobs/aaaaaaaaaaaaaaaaaaaaaaaa/files/100"] {
            XCTAssertThrowsError(try DeckAPI.validatePath(path, method: "GET"))
        }
    }
    func testDemoGenerateReconnectAndControls() async throws {
        let api = DeckAPI(demo: DemoBackend())
        let initial: ImageIndex = try await api.request("images")
        XCTAssertEqual(initial.instances.first?.devices.first?.torch_vram_total, 8 * 1024 * 1024 * 1024)
        let job: ImageJob = try await api.request("images/jobs", method: "POST", body: ["instance": "fixture-comfy", "workflow": "checkpoint", "checkpoint": "fixture-sdxl.safetensors", "prompt": "Fixture image", "seed": 9])
        XCTAssertEqual(job.status, "queued")
        do { try await api.send("images/instances/fixture-comfy/stop", body: [:]); XCTFail("Busy instance must refuse stop") }
        catch { XCTAssertEqual((error as? DeckAPIError)?.statusCode, 409) }
        try await Task.sleep(for: .milliseconds(1100))
        let done: ImageIndex = try await api.request("images")
        XCTAssertEqual(done.jobs.first?.status, "completed")
        let file = try XCTUnwrap(done.jobs.first?.images.first)
        let media = try await api.media(file)
        XCTAssertEqual(media.contentType, "image/png")
        try await api.send("images/instances/fixture-comfy/free", body: [:])
        let freed: ImageIndex = try await api.request("images")
        XCTAssertEqual(freed.instances.first?.devices.first?.torch_vram_total, 0)
        try await api.send("images/instances/fixture-comfy/stop", body: [:])
        let stopped: ImageIndex = try await api.request("images")
        XCTAssertEqual(stopped.instances.first?.online, false)
        try await api.send("images/instances/fixture-comfy/start", body: [:])
        let started: ImageIndex = try await api.request("images")
        XCTAssertEqual(started.instances.first?.online, true)
    }
    func testVideoCatalogAndAuthenticatedRanges() async throws {
        let api = DeckAPI(demo: DemoBackend())
        let initial: ImageIndex = try await api.request("images")
        XCTAssertEqual(initial.instances.first?.models?.map(\.kind), ["image", "video"])
        XCTAssertEqual(initial.storage?.first?.groups.first?.files, 3)
        let job: ImageJob = try await api.request("images/jobs", method: "POST", body: ["instance": "fixture-comfy", "model": "fixture-ltx", "prompt": "Fixture motion", "frames": 49])
        XCTAssertEqual(job.kind, "video")
        try await Task.sleep(for: .milliseconds(1100))
        let done: ImageIndex = try await api.request("images")
        let path = try XCTUnwrap(done.jobs.first?.media?.first?.path)
        XCTAssertEqual(done.jobs.first?.images, [])
        let range = try await api.media(path, range: 0...15)
        XCTAssertEqual(range.data.count, 16)
        XCTAssertEqual(range.contentType, "video/mp4")
        XCTAssertGreaterThan(range.totalLength ?? 0, 16)
    }

    func testOfflineAndLocked() async throws {
        for scenario in ["offline", "locked"] {
            let api = DeckAPI(demo: DemoBackend(scenario: scenario))
            do { try await api.send("images/instances/fixture-comfy/start", body: [:]); XCTFail("Must refuse") }
            catch { XCTAssertTrue(error is DeckAPIError) }
        }
    }
}
