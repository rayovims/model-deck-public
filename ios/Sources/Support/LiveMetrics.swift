import Foundation

/// Mirrors the web client's Developer readings (model-deck/lib/live-metrics.ts) so
/// both clients derive the same rate, context use and request log from the same traces.
enum LiveMetrics {
    static func sourceLabel(_ source: String) -> String { DeckFormat.source(source) }

    static func percent(_ value: Double?) -> String {
        guard let value, value.isFinite, abs(value) < 1e15 else { return "—" }
        return (value < 10 ? String(format: "%.1f", value) : String(Int(value.rounded()))) + "%"
    }

    struct ContextUse: Equatable {
        let used: Int
        let total: Int
        let percent: Double
    }

    static func contextUse(_ trace: RequestTrace?) -> ContextUse? {
        guard let trace, let used = trace.contextUsed, let total = trace.contextTotal, total != 0 else { return nil }
        let capped = min(used, total)
        return ContextUse(used: capped, total: total, percent: Double(capped) / Double(total) * 100)
    }

    static func outputTokens(_ trace: RequestTrace) -> Int? {
        trace.completionTokens ?? trace.generatedChunks
    }

    struct GenerationRate: Equatable {
        let value: Double?
        let estimated: Bool
        let requests: Int
    }

    /// Per-request decode rates when the traces carry them, otherwise the engine
    /// counters for the models those requests are generating on.
    static func generationRate(_ traces: [RequestTrace], counters: [RuntimeCounters]) -> GenerationRate {
        let generating = traces.filter { $0.status == "generating" }
        guard !generating.isEmpty else { return GenerationRate(value: nil, estimated: false, requests: 0) }
        let known = generating.compactMap { trace in
            trace.decodeTps.map { (rate: $0, estimated: trace.decodeTpsEstimated == true) }
        }
        if !known.isEmpty {
            return GenerationRate(value: known.reduce(0) { $0 + $1.rate },
                                  estimated: known.contains { $0.estimated },
                                  requests: generating.count)
        }
        let models = Set(generating.map(\.model))
        let measured = counters.compactMap { counter -> Double? in
            guard models.contains(counter.model), let rate = counter.decodeTps, rate > 0 else { return nil }
            return rate
        }
        guard !measured.isEmpty else { return GenerationRate(value: nil, estimated: false, requests: generating.count) }
        return GenerationRate(value: measured.reduce(0, +), estimated: false, requests: generating.count)
    }

    enum LogKind: String {
        case request, queue, prompt, first, done, failed
    }

    struct LogLine: Identifiable, Equatable {
        let id: String
        let at: Double
        let requestID: String
        let kind: LogKind
        let text: String
    }

    static func requestLog(_ traces: [RequestTrace], name: (String) -> String, limit: Int = 160) -> [LogLine] {
        var lines: [LogLine] = []
        func add(_ trace: RequestTrace, _ kind: LogKind, at: Double, _ text: String) {
            lines.append(LogLine(id: "\(trace.id)-\(kind.rawValue)-\(lines.count)",
                                 at: at, requestID: trace.id, kind: kind, text: text))
        }
        for trace in traces {
            let admitted = trace.admittedAt.map { $0 == 0 ? trace.startedAt : $0 } ?? trace.startedAt
            let method = trace.method.flatMap { $0.isEmpty ? nil : $0 } ?? "POST"
            let endpoint = trace.endpoint.flatMap { $0.isEmpty ? nil : $0 } ?? "/v1/chat/completions"
            add(trace, .request, at: trace.startedAt,
                "\(method) \(endpoint) from \(sourceLabel(trace.source)) for \(name(trace.model))")
            if let queued = trace.queuedMs, let admittedAt = trace.admittedAt, admittedAt != 0 {
                add(trace, .queue, at: admittedAt, "waited \(DeckFormat.duration(queued)) for a free sequence")
            } else if trace.status == "queued" {
                add(trace, .queue, at: trace.startedAt, "waiting for a free sequence")
            }
            let promptDone = trace.ttftMs != nil || !activeStatus(trace.status)
                || (trace.promptProgress.map { $0.processed >= $0.total } ?? false)
            if let promptTokens = trace.promptTokens, promptDone {
                var cache = trace.promptProgress?.cache ?? 0
                if cache == 0 { cache = trace.cacheTokens ?? 0 }
                var text = "prompt \(DeckFormat.tokens(promptTokens)) tokens"
                if cache != 0 { text += ", \(DeckFormat.tokens(cache)) cached" }
                if let promptTps = trace.promptTps { text += " at \(DeckFormat.rate(promptTps))" }
                add(trace, .prompt, at: admitted + (trace.ttftMs ?? 0) / 1000, text)
            }
            if let ttftMs = trace.ttftMs {
                add(trace, .first, at: admitted + ttftMs / 1000, "first token after \(DeckFormat.duration(ttftMs))")
            }
            if let completedAt = trace.completedAt, completedAt != 0 {
                if trace.status == "completed" {
                    // Per-call counters reset each round; the total covers every call.
                    let calls = trace.round ?? 1
                    let took = DeckFormat.duration((completedAt - admitted) * 1000)
                    let finished = "finished \(DeckFormat.tokens(trace.totalCompletionTokens ?? trace.completionTokens)) tokens"
                    var text: String
                    if calls > 1 {
                        text = "\(finished) in \(took) over \(calls) model calls"
                        if let rate = trace.decodeTps { text += ", the last at \(DeckFormat.rate(rate))" }
                    } else {
                        text = finished
                        if let rate = trace.decodeTps { text += " at \(DeckFormat.rate(rate))" }
                        text += " in \(took)"
                    }
                    if let reason = trace.finishReason, !reason.isEmpty { text += ", stop reason \(reason)" }
                    add(trace, .done, at: completedAt, text)
                } else {
                    var text = DeckFormat.status(trace.status).lowercased()
                    if let error = trace.error, !error.isEmpty { text += ": \(error)" }
                    add(trace, .failed, at: completedAt, text)
                }
            }
        }
        let ordered = lines.enumerated()
            .sorted { $0.element.at == $1.element.at ? $0.offset < $1.offset : $0.element.at < $1.element.at }
            .map(\.element)
        return Array(ordered.suffix(limit))
    }

    static func activeStatus(_ value: String) -> Bool {
        ["loading", "processing", "generating", "tools", "running",
         "queued", "downloading", "verifying", "pausing", "cancelling"].contains(value)
    }
}
