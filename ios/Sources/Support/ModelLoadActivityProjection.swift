import Foundation

/// Pure projection of the authoritative guard snapshot, also used by unit tests.
enum ModelLoadActivityProjection {
    struct Loading {
        var attributes: ModelLoadActivityAttributes
        var content: ModelLoadActivityAttributes.ContentState
    }

    static func loading(in snapshot: DeckState, isDemo: Bool, now: Date) -> Loading? {
        guard snapshot.online else { return nil }
        let operation = snapshot.operations
            .filter { $0.kind == "load" && ["queued", "running"].contains($0.status) }
            .max { $0.startedAt < $1.startedAt }
        guard let modelID = snapshot.loading?.model ?? operation?.model ?? snapshot.models.first(where: { $0.status == "loading" })?.id else { return nil }
        let model = snapshot.models.first { $0.id == modelID }
        let fleet = Fleet(snapshot)
        let progress = snapshot.loading.flatMap { $0.model == modelID ? $0 : nil }
        let matchingOperation = operation.flatMap { $0.model == modelID ? $0 : nil }
        let fraction = progress.flatMap { $0.fraction.isFinite ? min(0.99, max(0, $0.fraction)) : nil }
        let elapsed = progress?.elapsedSeconds ?? matchingOperation.map { snapshot.serverTime - $0.startedAt } ?? 0
        return Loading(
            attributes: ModelLoadActivityAttributes(
                loadID: matchingOperation?.id ?? modelID,
                modelID: modelID,
                modelName: String((model.map(fleet.modelTitle) ?? "Model").prefix(120)),
                machineName: String((model.map(fleet.modelMachine) ?? "Machine").prefix(120)),
                isDemo: isDemo
            ),
            content: .init(phase: .loading, fraction: fraction,
                           elapsedSeconds: elapsed.isFinite ? max(0, elapsed) : 0, updatedAt: now)
        )
    }

    static func terminalPhase(for attributes: ModelLoadActivityAttributes, in snapshot: DeckState) -> ModelLoadActivityAttributes.ContentState.Phase {
        guard snapshot.online else { return .unavailable }
        if snapshot.running.contains(attributes.modelID) || snapshot.models.contains(where: { $0.id == attributes.modelID && ["loaded", "ready"].contains($0.status) }) {
            return .ready
        }
        // Never let a previous failed load of this profile fail the current one.
        let operation = snapshot.operations.first { $0.id == attributes.loadID && $0.kind == "load" }
        if operation?.status == "failed" { return .failed }
        if ["cancelled", "stopped"].contains(operation?.status ?? "") { return .stopped }
        // Disappearing from the loading list alone is not proof of success.
        return .unavailable
    }
}
