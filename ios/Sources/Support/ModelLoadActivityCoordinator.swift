import ActivityKit
import UIKit

/// Owns one local Live Activity for the fleet's one model load. Updates are
/// serialized, and workspace resets end old activities before updating a new one.
@MainActor
final class ModelLoadActivityCoordinator {
    private var activity: Activity<ModelLoadActivityAttributes>?
    private var workspace: UUID?
    private var dismissedLoadID: String?
    private var lastContent: ModelLoadActivityAttributes.ContentState?
    private var mutations: Task<Void, Never>?
    private var backgroundPolling: Task<Void, Never>?
    private var backgroundExecution: BackgroundExecution?
    private var inBackground = false
    private let enabled: Bool

    init() {
        let process = ProcessInfo.processInfo
        let testing = process.environment["XCTestConfigurationFilePath"] != nil || process.arguments.contains("--ui-testing")
        enabled = !testing || process.arguments.contains("--test-live-activities")
    }

    var isTrackingLoad: Bool { activity != nil }

    func update(snapshot: DeckState, workspace: UUID, isDemo: Bool, now: Date = Date()) {
        guard enabled else { return }
        if self.workspace != workspace {
            reset()
            self.workspace = workspace
        }
        guard snapshot.online else { markUnavailable(now: now); return }
        let loading = ModelLoadActivityProjection.loading(in: snapshot, isDemo: isDemo, now: now)
        if let activity, activity.attributes.loadID != loading?.attributes.loadID {
            finish(phase: ModelLoadActivityProjection.terminalPhase(for: activity.attributes, in: snapshot), now: now)
        }
        guard let loading else { dismissedLoadID = nil; return }
        if let activity {
            guard activity.activityState != .dismissed, activity.activityState != .ended else {
                // Respect the owner's dismissal for this load, including later polls.
                dismissedLoadID = activity.attributes.loadID
                self.activity = nil
                endBackgroundPolling()
                return
            }
            lastContent = loading.content
            enqueue { await activity.update(.init(state: loading.content, staleDate: now.addingTimeInterval(15))) }
        } else {
            guard dismissedLoadID != loading.attributes.loadID,
                  UIApplication.shared.applicationState == .active,
                  ActivityAuthorizationInfo().areActivitiesEnabled else { return }
            do {
                activity = try Activity.request(attributes: loading.attributes,
                    content: .init(state: loading.content, staleDate: now.addingTimeInterval(15)), pushType: nil)
                lastContent = loading.content
            } catch {
                // Activities may be disabled or the system may be at its limit.
                // Loading still proceeds and remains visible inside the app.
            }
        }
    }

    func markUnavailable(now: Date = Date()) {
        guard let activity, var content = lastContent else { return }
        content.phase = .unavailable
        content.updatedAt = now
        lastContent = content
        enqueue { await activity.update(.init(state: content, staleDate: now)) }
    }

    /// A disconnect or workspace switch removes every old loading card, including
    /// one restored by ActivityKit after the app process was terminated.
    func reset() {
        endBackgroundPolling()
        let oldActivities = enabled ? Activity<ModelLoadActivityAttributes>.activities : []
        activity = nil
        lastContent = nil
        dismissedLoadID = nil
        workspace = nil
        enqueue {
            for old in oldActivities { await old.end(nil, dismissalPolicy: .immediate) }
        }
    }

    /// iOS grants a finite task-completion window. Poll only during that window;
    /// after suspension the system marks the last reading stale. Indefinite
    /// background updates require guard support for ActivityKit push notifications.
    func setAppInBackground(_ background: Bool, refresh: @escaping @MainActor () async -> Void) {
        inBackground = background
        if !background { endBackgroundPolling(); return }
        guard enabled, activity != nil, backgroundExecution == nil else { return }
        let execution = BackgroundExecution()
        backgroundExecution = execution
        execution.identifier = UIApplication.shared.beginBackgroundTask(withName: "Model loading progress") { [weak self, weak execution] in
            // iOS calls this on the main thread and suspends the app once it returns,
            // so the task has to end here rather than in a later Task.
            MainActor.assumeIsolated {
                guard let execution else { return }
                // This assertion may now belong to a final ActivityKit update.
                // Expiration must still release it, without cancelling a new run.
                execution.end()
                self?.endBackgroundPolling(runID: execution.id)
            }
        }
        guard execution.identifier != .invalid else { backgroundExecution = nil; return }
        backgroundPolling = Task { [weak self] in
            while let self, !Task.isCancelled, self.inBackground, self.activity != nil {
                await refresh()
                guard !Task.isCancelled else { break }
                do { try await Task.sleep(for: .seconds(2)) }
                catch { break }
            }
            self?.endBackgroundPolling(runID: execution.id)
        }
    }

    private func finish(phase: ModelLoadActivityAttributes.ContentState.Phase, now: Date) {
        guard let activity, var content = lastContent else { return }
        content.phase = phase
        content.fraction = phase == .ready ? 1 : content.fraction
        content.updatedAt = now
        self.activity = nil
        lastContent = nil
        // Stop polling, but hold this run's background time until ActivityKit has
        // received the final content. A newer run owns a different assertion.
        let finishingExecution = detachBackgroundPolling()
        enqueue {
            await activity.end(.init(state: content, staleDate: nil),
                               dismissalPolicy: .after(now.addingTimeInterval(phase == .ready ? 60 : 120)))
            finishingExecution?.end()
        }
    }

    private func enqueue(_ operation: @escaping @MainActor () async -> Void) {
        let previous = mutations
        mutations = Task {
            await previous?.value
            await operation()
        }
    }

    private func endBackgroundPolling(runID: UUID? = nil) {
        // An old cancelled task may finish after foreground/background transitions
        // have already created a new poll. Only its own run can clean up here.
        if let runID, backgroundExecution?.id != runID { return }
        detachBackgroundPolling()?.end()
    }

    private func detachBackgroundPolling() -> BackgroundExecution? {
        backgroundPolling?.cancel()
        backgroundPolling = nil
        let execution = backgroundExecution
        backgroundExecution = nil
        return execution
    }

    @MainActor private final class BackgroundExecution {
        let id = UUID()
        var identifier: UIBackgroundTaskIdentifier = .invalid

        func end() {
            guard identifier != .invalid else { return }
            UIApplication.shared.endBackgroundTask(identifier)
            identifier = .invalid
        }
    }
}
