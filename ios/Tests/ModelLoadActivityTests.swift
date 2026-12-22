import XCTest
@testable import ModelDeck

final class ModelLoadActivityTests: XCTestCase {
    private let now = Date(timeIntervalSince1970: 2_000)

    func testLoadingUsesFleetNamesAndNeverReportsEstimatedCompletion() async throws {
        var snapshot = try await fixture()
        let model = try XCTUnwrap(snapshot.models.first { $0.id == "demo-minimax-dual" })
        snapshot.loading = .init(model: model.id, fraction: 1.3, elapsedSeconds: 50, typicalSeconds: 40, source: "history")
        snapshot.operations = [.init(id: "load-current", kind: "load", model: model.id, status: "running", startedAt: 1_950)]
        let projected = try XCTUnwrap(ModelLoadActivityProjection.loading(in: snapshot, isDemo: true, now: now))
        XCTAssertEqual(projected.attributes.modelName, Fleet(snapshot).modelTitle(model))
        XCTAssertEqual(projected.attributes.machineName, Fleet(snapshot).modelMachine(model))
        XCTAssertTrue(projected.attributes.isDemo)
        XCTAssertEqual(projected.attributes.loadID, "load-current")
        XCTAssertEqual(projected.content.percentage, "99%")
        XCTAssertEqual(projected.content.phase, .loading)
        XCTAssertEqual(projected.content.status(isStale: true), "Open \(Brand.name) to update")
    }

    func testMissingAndNonfiniteReadingsRemainUnknown() async throws {
        var snapshot = try await fixture()
        snapshot.loading = .init(model: "demo-minimax-dual", fraction: .nan, elapsedSeconds: .infinity, typicalSeconds: 30, source: "history")
        let projected = try XCTUnwrap(ModelLoadActivityProjection.loading(in: snapshot, isDemo: false, now: now))
        XCTAssertNil(projected.content.fraction)
        XCTAssertEqual(projected.content.percentage, "—")
        XCTAssertEqual(projected.content.elapsedSeconds, 0)
        XCTAssertNoThrow(try JSONEncoder().encode(projected.content))
        snapshot.loading = nil
        snapshot.operations = [.init(id: "pending", kind: "load", model: "demo-minimax-dual", status: "queued", startedAt: snapshot.serverTime)]
        XCTAssertNil(ModelLoadActivityProjection.loading(in: snapshot, isDemo: false, now: now)?.content.fraction)
    }

    func testTerminalStatesRequireEvidenceForThisLoad() async throws {
        var snapshot = try await fixture()
        let attributes = ModelLoadActivityAttributes(loadID: "current", modelID: "demo-minimax-dual", modelName: "Fixture", machineName: "Fixture", isDemo: true)
        snapshot.loading = nil
        snapshot.operations = [.init(id: "previous", kind: "load", model: attributes.modelID, status: "failed", startedAt: 0)]
        XCTAssertEqual(ModelLoadActivityProjection.terminalPhase(for: attributes, in: snapshot), .unavailable)
        snapshot.operations = [.init(id: "current", kind: "load", model: attributes.modelID, status: "failed", startedAt: 1_000)]
        XCTAssertEqual(ModelLoadActivityProjection.terminalPhase(for: attributes, in: snapshot), .failed)
        snapshot.operations[0].status = "cancelled"
        XCTAssertEqual(ModelLoadActivityProjection.terminalPhase(for: attributes, in: snapshot), .stopped)
        snapshot.running.append(attributes.modelID)
        XCTAssertEqual(ModelLoadActivityProjection.terminalPhase(for: attributes, in: snapshot), .ready)
        snapshot.online = false
        XCTAssertEqual(ModelLoadActivityProjection.terminalPhase(for: attributes, in: snapshot), .unavailable)
        XCTAssertNil(ModelLoadActivityProjection.loading(in: snapshot, isDemo: false, now: now))
    }

    func testPayloadContainsDisplayMetadataOnlyAndFitsActivityKitLimit() throws {
        let attributes = ModelLoadActivityAttributes(loadID: "operation", modelID: "profile", modelName: String(repeating: "模型", count: 60), machineName: "Fixture machine", isDemo: false)
        let state = ModelLoadActivityAttributes.ContentState(phase: .loading, fraction: 0.37, elapsedSeconds: 30, updatedAt: now)
        let attributeData = try JSONEncoder().encode(attributes)
        let contentData = try JSONEncoder().encode(state)
        XCTAssertLessThan(attributeData.count + contentData.count, 4_096)
        let object = try XCTUnwrap(JSONSerialization.jsonObject(with: attributeData) as? [String: Any])
        XCTAssertEqual(Set(object.keys), ["loadID", "modelID", "modelName", "machineName", "isDemo"])
        XCTAssertEqual(state.percentage, "37%")
    }

    private func fixture() async throws -> DeckState {
        try await DeckAPI(demo: DemoBackend()).request("state")
    }
}
