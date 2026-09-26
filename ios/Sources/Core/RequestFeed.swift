import Foundation
import Observation

/// Polls the request monitor incrementally: after the first page only rows written
/// since the last poll travel. The view or store drives `poll(_:)` from its own loop.
@Observable @MainActor
final class RequestFeed {
    private(set) var traces: [RequestTrace] = []
    private(set) var errorMessage: String?
    private(set) var nextBefore: String?
    private(set) var loadingMore = false
    private(set) var currentSessionID: String?

    /// Watching one session shows its whole history; watching everything keeps the
    /// newest rows only.
    var session: String? {
        get { selectedSession }
        set {
            guard newValue != selectedSession else { return }
            selectedSession = newValue
            reset()
        }
    }

    private var selectedSession: String?
    private var rows: [String: RequestTrace] = [:]
    private var since: Double = 0
    private var generation = UUID()
    private let retained = 500

    init(session: String? = nil) {
        selectedSession = session
    }

    func reset() {
        generation = UUID()
        since = 0
        rows = [:]
        traces = []
        nextBefore = nil
        loadingMore = false
        errorMessage = nil
    }

    func poll(_ api: DeckAPI) async {
        let current = generation
        var query: [URLQueryItem] = []
        if let selectedSession { query.append(URLQueryItem(name: "session", value: selectedSession)) }
        if since > 0 { query.append(URLQueryItem(name: "since", value: String(since))) }
        do {
            let page: RequestsResponse = try await api.request(path(query))
            guard generation == current, !Task.isCancelled else { return }
            if let known = currentSessionID, page.currentSessionId != known {
                // The server started a new session, so the rows we hold are from a run
                // that ended. Keep the new id and read it back from an empty feed.
                currentSessionID = page.currentSessionId
                reset()
                return
            }
            currentSessionID = page.currentSessionId
            if since == 0 { nextBefore = page.nextBefore }
            for row in page.requests { rows[row.id] = row }
            if let serverTime = page.serverTime { since = serverTime }
            publish(trimming: selectedSession == nil)
            errorMessage = nil
        } catch is CancellationError {
        } catch {
            // A failed poll leaves the rows already shown in place.
            guard generation == current, !Task.isCancelled else { return }
            errorMessage = error.localizedDescription
        }
    }

    func loadMore(_ api: DeckAPI) async {
        guard let before = nextBefore, !loadingMore else { return }
        let current = generation
        loadingMore = true
        defer { if generation == current { loadingMore = false } }
        var query: [URLQueryItem] = []
        if let selectedSession { query.append(URLQueryItem(name: "session", value: selectedSession)) }
        query.append(URLQueryItem(name: "before", value: before))
        do {
            let page: RequestsResponse = try await api.request(path(query))
            guard generation == current, !Task.isCancelled else { return }
            for row in page.requests {
                if let existing = rows[row.id], existing.updatedAt >= row.updatedAt { continue }
                rows[row.id] = row
            }
            nextBefore = page.nextBefore
            // Older rows were asked for, so they stay even past the retained count.
            publish(trimming: false)
            errorMessage = nil
        } catch is CancellationError {
        } catch {
            guard generation == current, !Task.isCancelled else { return }
            errorMessage = (error as? DeckAPIError)?.message ?? "Older requests could not be loaded. Try again."
        }
    }

    private func publish(trimming: Bool) {
        // Ties break on id so a row keeps its place between polls.
        var list = rows.values.sorted {
            $0.startedAt == $1.startedAt ? $0.id > $1.id : $0.startedAt > $1.startedAt
        }
        if trimming, list.count > retained {
            list.removeLast(list.count - retained)
            rows = Dictionary(uniqueKeysWithValues: list.map { ($0.id, $0) })
        }
        traces = list
    }

    private func path(_ query: [URLQueryItem]) -> String {
        var parts = URLComponents()
        parts.queryItems = query
        guard let encoded = parts.percentEncodedQuery, !encoded.isEmpty else { return "requests" }
        return "requests?" + encoded
    }
}
