import SwiftUI

/// Elapsed time for one request. The clock only ticks while the request is still
/// moving, so a settled row draws once and stays put.
struct LiveElapsed: View {
    let trace: RequestTrace
    let phase: Bool

    init(trace: RequestTrace, phase: Bool = false) {
        self.trace = trace
        self.phase = phase
    }

    var body: some View {
        if LiveMetrics.activeStatus(trace.status) {
            TimelineView(.periodic(from: .now, by: 1)) { timeline in
                label(now: timeline.date.timeIntervalSince1970)
            }
        } else {
            label(now: Date().timeIntervalSince1970)
        }
    }

    private func label(now: Double) -> some View {
        Text(DeckFormat.duration(milliseconds(now: now))).monospacedDigit()
    }

    private func milliseconds(now: Double) -> Double {
        let end: Double
        if let completed = trace.completedAt, completed > 0 { end = completed } else { end = now }
        return max(0, end - start) * 1000
    }

    private var start: Double {
        guard phase, let phaseStart = trace.phaseStartedAt, phaseStart > 0 else { return trace.startedAt }
        return phaseStart
    }
}

/// The one line that says what a request is doing right now, for places that have
/// room for a sentence rather than the staged panel.
struct ProgressSummary: View {
    let trace: RequestTrace

    init(trace: RequestTrace) { self.trace = trace }

    var body: some View {
        ViewThatFits(in: .horizontal) {
            HStack(alignment: .firstTextBaseline, spacing: 10) { headline; timing }
            VStack(alignment: .leading, spacing: 4) { headline; timing }
        }
    }

    private var headline: some View {
        Text(summary).monospacedDigit().fixedSize(horizontal: false, vertical: true)
    }

    private var timing: some View {
        HStack(spacing: 4) {
            LiveElapsed(trace: trace, phase: true)
            Text("elapsed")
        }
        .foregroundStyle(DeckTheme.muted)
    }

    private var summary: String {
        if trace.status == "processing", let percent = promptPercent(trace.promptProgress) {
            return "Prompt \(percent)%"
        }
        if trace.status == "generating", let decode = trace.decodeTps {
            var text = DeckFormat.rate(decode)
            if trace.decodeTpsEstimated == true { text += " estimated" }
            if let output = LiveMetrics.outputTokens(trace) { text += ", \(DeckFormat.tokens(output)) tokens" }
            return text
        }
        return DeckFormat.status(trace.status)
    }
}

/// Model loading, prompt processing and generation for a single request: which
/// stage the runtime is in, how far the prompt has been read, and what it cost.
struct RequestProgressView: View {
    let trace: RequestTrace
    /// Whether the prefill says where its counts come from. Chat leaves that to Activity.
    let explainsCounts: Bool

    init(trace: RequestTrace, explainsCounts: Bool = true) {
        self.trace = trace
        self.explainsCounts = explainsCounts
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            StageTrack(status: trace.status)
            caption
            stageDetail
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Request progress")
    }

    private var caption: some View {
        ViewThatFits(in: .horizontal) {
            HStack(alignment: .firstTextBaseline, spacing: 12) {
                captionValue
                Spacer(minLength: 8)
                captionTiming
            }
            VStack(alignment: .leading, spacing: 4) {
                captionValue
                captionTiming
            }
        }
    }

    private var captionValue: some View {
        Text(captionText).font(.deck(.callout, .semibold))
            .foregroundStyle(DeckTheme.text)
            .fixedSize(horizontal: false, vertical: true)
    }

    private var captionText: String {
        if trace.status == "processing", let percent = promptPercent(trace.promptProgress) {
            return "Prompt \(percent)%"
        }
        return DeckFormat.status(trace.status)
    }

    private var captionTiming: some View {
        HStack(alignment: .firstTextBaseline, spacing: 4) {
            LiveElapsed(trace: trace, phase: LiveMetrics.activeStatus(trace.status))
                .font(.deckMono(.caption))
                .foregroundStyle(DeckTheme.text)
            Text(timingTail).font(.deck(.caption)).fixedSize(horizontal: false, vertical: true)
        }
        .foregroundStyle(DeckTheme.muted)
    }

    private var timingTail: String {
        var text = LiveMetrics.activeStatus(trace.status) ? "elapsed" : "total"
        if let round = trace.round, round > 1 { text += " in call \(round)" }
        return text
    }

    @ViewBuilder private var stageDetail: some View {
        switch stage {
        case .prefill(let progress): prefill(progress)
        case .waiting: helper(waitingHelp)
        case .loading: helper("Loading weights into memory. Prompt processing starts when the model is ready.")
        case .queued: helper("Waiting for a free sequence. Requests run in the order they arrived.")
        case .settled: settled
        }
    }

    private var stage: ProgressStage {
        if let progress = trace.promptProgress, progress.total > 0,
           trace.status == "processing" || trace.status == "loading" {
            return .prefill(progress)
        }
        if trace.status == "processing" { return .waiting }
        if trace.status == "loading" { return .loading }
        if trace.status == "queued" { return .queued }
        return .settled
    }

    private func prefill(_ progress: PromptProgress) -> some View {
        let fraction = min(1, max(0, Double(progress.processed) / Double(progress.total)))
        return VStack(alignment: .leading, spacing: 10) {
            DeckMeter(fraction: fraction, live: true)
                .padding(.vertical, 3)
                .accessibilityElement()
                .accessibilityLabel("Prompt processing progress")
                .accessibilityValue(LiveMetrics.percent(fraction * 100))
            ReadingsLine(parts: prefillParts(progress))
            if explainsCounts {
                helper(trace.promptProgressSource == "counters"
                   ? "Token counts read from the runtime’s scheduler counters. Remaining time is an estimate."
                       : "Token counts measured by llama.cpp. Remaining time is an estimate.")
            }
        }
    }

    private func prefillParts(_ progress: PromptProgress) -> [ReadingsLine.Part] {
        var readings: [[ReadingsLine.Part]] = [
            [.figure(DeckFormat.tokens(progress.processed)), .muted(" of \(DeckFormat.tokens(progress.total)) tokens")],
            [.figure(DeckFormat.tokens(progress.cache)), .muted(" cached")],
        ]
        if let promptTps = trace.promptTps {
            readings.append([.figure(DeckFormat.figure(promptTps)), .muted(" tok/s")])
        }
        if let remaining = remainingSeconds(progress), remaining > 0 {
            readings.append([.muted("about "), .figure(DeckFormat.duration(remaining * 1000)), .muted(" remaining")])
        }
        return ReadingsLine.joined(readings)
    }

    private func remainingSeconds(_ progress: PromptProgress) -> Double? {
        guard let promptTps = trace.promptTps, promptTps > 0 else { return nil }
        return Double(progress.total - progress.processed) / promptTps
    }

    private var waitingHelp: String {
        switch trace.promptProgressSource {
        case "calibrating":
            return "Processing \(DeckFormat.tokens(trace.promptTokens)) tokens. A percentage appears once this model has finished one prompt and the size of its cache is known."
        case "shared":
            return "Several requests are processing prompts on this model, so its token counters cannot be split between them. Elapsed time still updates."
        case "unmeasured":
            return "The runtime had already taken this prompt when measurement began, so no percentage is available for it. Elapsed time still updates."
        default:
            switch trace.engine {
            case "vllm": return "Waiting for the runtime to admit this prompt. A percentage appears once vLLM schedules it on its own."
            case "mlx": return "MLX does not report prompt progress, so no percentage is shown. Elapsed time still updates."
            default: return "Waiting for the runtime’s first token count. llama.cpp streams report progress when return_progress is enabled."
            }
        }
    }

    @ViewBuilder private var settled: some View {
        let parts = settledParts
        if !parts.isEmpty { ReadingsLine(parts: parts) }
    }

    private var settledParts: [ReadingsLine.Part] {
        var readings: [[ReadingsLine.Part]] = []
        if let promptTokens = trace.promptTokens {
            readings.append([.figure(DeckFormat.tokens(promptTokens)), .muted(" input tokens")])
        }
        if let progress = trace.promptProgress {
            readings.append([.figure(DeckFormat.tokens(progress.cache)), .muted(" cached")])
        }
        if let output = LiveMetrics.outputTokens(trace) {
            readings.append([.figure(DeckFormat.tokens(output)),
                             .muted(trace.completionTokens == nil ? " output chunks" : " output tokens")])
        }
        if let decode = trace.decodeTps {
            readings.append([.figure(DeckFormat.figure(decode)),
                             .muted(" tok/s" + (trace.decodeTpsEstimated == true ? " estimated" : ""))])
        }
        if let use = LiveMetrics.contextUse(trace) {
            readings.append([.figure(LiveMetrics.percent(use.percent)), .muted(" of context")])
        }
        if let queuedMs = trace.queuedMs, queuedMs > 0 {
            readings.append([.figure(DeckFormat.duration(queuedMs)), .muted(" queued")])
        }
        return ReadingsLine.joined(readings)
    }

    private func helper(_ text: String) -> some View {
        Text(text).font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
            .fixedSize(horizontal: false, vertical: true)
    }
}

private enum ProgressStage {
    case prefill(PromptProgress)
    case waiting
    case loading
    case queued
    case settled
}

private func promptPercent(_ progress: PromptProgress?) -> Int? {
    guard let progress, progress.total > 0 else { return nil }
    return Int((Double(progress.processed) / Double(progress.total) * 100).rounded())
}

/// The three stages a request passes through, marked by form as passed, current or
/// still to come. Stacks at accessibility text sizes rather than truncating.
private struct StageTrack: View {
    @Environment(\.dynamicTypeSize) private var typeSize
    let status: String

    private static let stages = [
        Stage(status: "loading", title: "Model loading"),
        Stage(status: "processing", title: "Prompt processing"),
        Stage(status: "generating", title: "Generation"),
    ]

    var body: some View {
        let layout = typeSize.isAccessibilitySize
            ? AnyLayout(VStackLayout(alignment: .leading, spacing: 8))
            : AnyLayout(HStackLayout(alignment: .firstTextBaseline, spacing: 16))
        layout {
            ForEach(Array(Self.stages.enumerated()), id: \.element.id) { index, stage in
                StageMark(title: stage.title, state: state(stage.status, index: index), live: stage.status == "generating")
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func state(_ stage: String, index: Int) -> StageState {
        if status == stage { return .current }
        let ready = ["generating", "tools", "completed"].contains(status)
        if ready || (status == "processing" && index == 0) { return .passed }
        return .upcoming
    }

    private struct Stage: Identifiable {
        let status: String
        let title: String
        var id: String { status }
    }
}

private enum StageState {
    case passed, current, upcoming

    var spoken: String {
        switch self {
        case .passed: return "done"
        case .current: return "in progress"
        case .upcoming: return "not started"
        }
    }
}

/// A passed stage carries a check, the current one the answering or changing mark,
/// and one still to come an open ring. Only the current stage reads in the text colour.
private struct StageMark: View {
    let title: String
    let state: StageState
    let live: Bool

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 6) {
            switch state {
            case .passed:
                Image(systemName: "checkmark").font(.deck(.caption2, .bold)).foregroundStyle(DeckTheme.muted)
            case .current:
                StateMark(live ? .answering : .changing).centredOnCapitals(of: .footnote)
            case .upcoming:
                StateMark(.idle).centredOnCapitals(of: .footnote)
            }
            Text(title)
                .font(.deck(.footnote, state == .current ? .semibold : .regular))
                .foregroundStyle(state == .current ? DeckTheme.text : DeckTheme.muted)
                .fixedSize(horizontal: false, vertical: true)
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("\(title), \(state.spoken)")
    }
}
