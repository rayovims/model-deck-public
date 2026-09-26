import ActivityKit
import Foundation

/// Only display metadata crosses into the extension. The server address, owner
/// key, conversation, and prompts never enter a Live Activity payload.
struct ModelLoadActivityAttributes: ActivityAttributes {
    struct ContentState: Codable, Hashable {
        enum Phase: String, Codable {
            case loading, ready, failed, stopped, unavailable
        }

        var phase: Phase
        /// Guard load progress is based on previous load times, not bytes read.
        var fraction: Double?
        var elapsedSeconds: Double
        var updatedAt: Date

        var percentage: String {
            guard let fraction, fraction.isFinite else { return "—" }
            return "\(Int((min(1, max(0, fraction)) * 100).rounded(.down)))%"
        }

        func status(isStale: Bool) -> String {
            if phase == .loading && isStale { return "Open \(Brand.name) to update" }
            switch phase {
            case .loading: return "Loading model"
            case .ready: return "Model ready"
            case .failed: return "Load failed"
            case .stopped: return "Load stopped"
            case .unavailable: return "Open \(Brand.name) to update"
            }
        }
    }

    var loadID: String
    var modelID: String
    var modelName: String
    var machineName: String
    var isDemo: Bool
}
