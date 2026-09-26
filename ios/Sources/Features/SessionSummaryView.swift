import SwiftUI

/// One session's durable counts and timings as dense rows, led by the output
/// tokens it recorded.
struct SessionSummaryView: View {
    let session: RequestSession

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            ScreenSection(session.name, detail: range)
            DeckGroup {
                outputTokens
                facts
            }
            Text(helper)
                .font(.deck(.footnote)).foregroundStyle(DeckTheme.faint)
                .fixedSize(horizontal: false, vertical: true)
                .padding(.horizontal, 4)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Session statistics")
    }

    private var outputTokens: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(alignment: .firstTextBaseline, spacing: 16) {
                Text("Recorded output tokens").font(.deck(.subheadline)).foregroundStyle(DeckTheme.muted)
                    .fixedSize(horizontal: false, vertical: true)
                    .accessibilityHidden(true)
                Spacer(minLength: 8)
                Text(session.outputTokens.formatted())
                    .font(.deckMono(.callout)).foregroundStyle(DeckTheme.text)
                    .fixedSize(horizontal: false, vertical: true)
                    .accessibilityLabel("Session output tokens")
                    .accessibilityValue(session.outputTokens.formatted())
                    .accessibilityIdentifier("session-output-tokens")
            }
            .padding(.horizontal, 16).padding(.vertical, 11)
            .frame(minHeight: 44)
            DeckRule()
        }
    }

    @ViewBuilder private var facts: some View {
        DeckFactRow("Requests", value: session.requestCount.formatted())
        DeckFactRow("Input tokens", value: session.inputTokens.formatted())
        DeckFactRow("Average request time", value: DeckFormat.duration(session.averageDurationMs))
        DeckFactRow("Average generation", value: DeckFormat.rate(session.averageDecodeTps))
        DeckFactRow("Average prompt speed", value: DeckFormat.rate(session.averagePromptTps))
        DeckFactRow("Average first token", value: DeckFormat.duration(session.averageTtftMs))
        DeckFactRow("Average queue wait", value: DeckFormat.duration(session.averageQueuedMs))
        DeckFactRow("Errors", value: session.errors.formatted())
        DeckFactRow("In flight", value: session.activeRequests.formatted(), divider: false)
    }

    private var range: String {
        let end = session.endedAt.map { DeckFormat.recency($0) } ?? "now"
        let span = ((session.endedAt ?? Date().timeIntervalSince1970) - session.startedAt) * 1000
        return "\(DeckFormat.recency(session.startedAt)) to \(end) · \(DeckFormat.duration(span))"
    }

    private var helper: String {
        var sentences = [
            "Speed averages use the measurements each model call reported, leaving out chunk estimates.",
            "Request time includes queueing and loading."
        ]
        if session.missingOutputCounts > 0 {
            let missing = session.missingOutputCounts
            sentences.append("\(missing) \(missing == 1 ? "request has" : "requests have") incomplete output counts, so the total covers recorded tokens only.")
        }
        sentences.append("Requests already in flight stay in the session they started in.")
        if session.name == "Imported history" {
            sentences.append("Earlier history may already have expired.")
        }
        return sentences.joined(separator: " ")
    }
}

/// The menu naming the session whose requests are listed. It wears the Requests
/// heading's detail, so the choice sits where its count is read.
struct SessionPicker: View {
    let sessions: [RequestSession]
    let selected: String
    let detail: String
    let onSelect: (String) -> Void

    var body: some View {
        Menu {
            Picker("History session", selection: Binding(get: { selected }, set: onSelect)) {
                ForEach(sessions) { session in
                    Text(Self.name(session)).tag(session.id)
                }
            }
        } label: {
            HStack(alignment: .firstTextBaseline, spacing: 5) {
                Text(detail).font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                    .lineLimit(1)
                Image(systemName: "chevron.down").font(.system(size: 9, weight: .bold))
                    .foregroundStyle(DeckTheme.muted).accessibilityHidden(true)
            }
            .frame(minHeight: 44)
            .contentShape(Rectangle())
        }
        .tint(DeckTheme.muted)
        .accessibilityLabel("History session, " + (sessions.first { $0.id == selected }.map(Self.name) ?? "none"))
        .accessibilityIdentifier("session-picker")
    }

    static func name(_ session: RequestSession) -> String {
        session.endedAt == nil ? session.name + " (current)" : session.name
    }
}
