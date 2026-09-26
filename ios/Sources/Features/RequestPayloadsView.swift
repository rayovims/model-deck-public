import SwiftUI

/// What one request actually sent and received: the calls it made, the body of each,
/// the reply assembled from them, and the stream events behind that reply.
struct RequestPayloadsView: View {
    enum Tab: String, CaseIterable {
        case reply, request, response, events

        var title: String {
            switch self {
            case .reply: return "Reply"
            case .request: return "Request"
            case .response: return "Response"
            case .events: return "Stream events"
            }
        }
    }

    @Environment(\.dynamicTypeSize) private var typeSize
    @State private var tab: Tab
    @State private var selectedCall = "live"
    private let detail: RequestDetail

    init(detail: RequestDetail, defaultTab: Tab = .response) {
        self.detail = detail
        _tab = State(initialValue: defaultTab)
    }

    private var rounds: [RequestRound] { detail.details?.rounds ?? [] }

    private var shownRound: RequestRound? {
        selectedCall == "live" ? rounds.last : rounds.first { String($0.number) == selectedCall }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            if let round = shownRound {
                if rounds.count > 1 { callPicker }
                route(round)
                sectionPicker
                section(round)
            } else {
                helper(detail.source == "customer"
                       ? "Customer requests retain timing and token counts only."
                       : "Payload capture is available for personal requests made after this update.")
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private var callPicker: some View {
        HStack(spacing: 12) {
            Text("Model call").font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
            Spacer(minLength: 8)
            Picker("Model call", selection: $selectedCall) {
                Text("Follow latest call").tag("live")
                ForEach(rounds) { round in
                    Text(round.number > 1 ? "Call \(round.number) with tool results" : "Call \(round.number)")
                        .tag(String(round.number))
                }
            }
            .labelsHidden().pickerStyle(.menu).accessibilityIdentifier("payload-call")
        }
        .frame(minHeight: 44)
    }

    /// Method, path and status of the HTTP call behind the selected round.
    @ViewBuilder private func route(_ round: RequestRound) -> some View {
        let method = Text(round.method).font(.deckMono(.caption)).foregroundStyle(DeckTheme.text)
        let endpoint = Text(round.endpoint).font(.deckMono(.caption)).foregroundStyle(DeckTheme.muted)
        let status = Text(round.httpStatus.map { "HTTP \($0)" } ?? "Awaiting headers")
            .font(.deckMono(.caption)).foregroundStyle(DeckTheme.muted)
        if typeSize.isAccessibilitySize {
            VStack(alignment: .leading, spacing: 4) {
                HStack(spacing: 8) {
                    method
                    endpoint
                }
                status
            }
            .fixedSize(horizontal: false, vertical: true)
        } else {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                method
                endpoint.lineLimit(1).truncationMode(.middle)
                Spacer(minLength: 8)
                status
            }
        }
    }

    @ViewBuilder private var sectionPicker: some View {
        let picker = Picker("Payload section", selection: $tab) {
            ForEach(Tab.allCases, id: \.self) { item in Text(item.title).tag(item) }
        }
        .accessibilityIdentifier("payload-section")
        if typeSize.isAccessibilitySize {
            HStack(spacing: 12) {
                Text("Payload section").font(.deck(.subheadline)).foregroundStyle(DeckTheme.muted)
                Spacer(minLength: 8)
                picker.labelsHidden().pickerStyle(.menu)
            }
            .frame(minHeight: 44)
        } else {
            picker.pickerStyle(.segmented)
        }
    }

    @ViewBuilder private func section(_ round: RequestRound) -> some View {
        switch tab {
        case .reply: reply(round)
        case .request: request(round)
        case .response: response(round)
        case .events: events(round)
        }
    }

    @ViewBuilder private func reply(_ round: RequestRound) -> some View {
        PayloadBlock(label: "Reply text",
                     text: replyText(round.response),
                     placeholder: round.stream ? "Waiting for the first token…" : "Waiting for the response…",
                     identifier: "copy-reply",
                     code: false)
        helper(round.stream
               ? "Text joined from the stream as it arrives. Reasoning and tool calls are in Response."
               : "Text returned by the runtime.")
    }

    @ViewBuilder private func request(_ round: RequestRound) -> some View {
        let payload = payloadJSON(round.request)
        PayloadBlock(label: "Request body",
                     text: payload.text,
                     placeholder: "Waiting for the request body…",
                     identifier: "copy-request",
                     truncated: round.requestTruncated,
                     shortened: payload.shortened)
        helper("Effective JSON sent to the model, including saved defaults and tool results. Inline images are omitted from this preview.")
    }

    @ViewBuilder private func response(_ round: RequestRound) -> some View {
        let payload = payloadJSON(round.response)
        PayloadBlock(label: round.stream ? "Assembled response" : "Response body",
                     text: payload.text,
                     placeholder: "Waiting for the first response event…",
                     identifier: "copy-response",
                     truncated: round.responseTruncated,
                     shortened: payload.shortened)
        helper(round.stream
               ? "Streaming deltas are joined as they arrive. Chunk count is not a token count."
               : "JSON returned by the runtime.")
    }

    @ViewBuilder private func events(_ round: RequestRound) -> some View {
        helper("\(round.eventCount) \(round.eventCount == 1 ? "event" : "events") received. The latest four bounded event previews appear below.")
        ForEach(Array(round.events.enumerated()), id: \.offset) { index, event in
            let payload = payloadJSON(event.data)
            PayloadBlock(label: "Event \(round.eventCount - round.events.count + index + 1) at \(eventTime(event.at))",
                         text: payload.text,
                         placeholder: "Waiting for the first response event…",
                         identifier: "copy-event-\(index)",
                         shortened: payload.shortened)
        }
        if round.events.isEmpty { helper("No response events yet.") }
    }

    private func helper(_ text: String) -> some View {
        Text(text).font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
            .fixedSize(horizontal: false, vertical: true)
            .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func eventTime(_ at: Double) -> String {
        Date(timeIntervalSince1970: at).formatted(date: .omitted, time: .standard)
    }
}

/// One labelled body: the text itself, a copy action, and the notes that say why it
/// may be shorter than what the runtime saw.
private struct PayloadBlock: View {
    let label: String
    let text: String
    let placeholder: String
    let identifier: String
    var truncated = false
    var shortened = false
    var code = true

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .firstTextBaseline, spacing: 12) {
                Text(label).font(.deck(.subheadline, .semibold))
                    .fixedSize(horizontal: false, vertical: true)
                Spacer(minLength: 8)
                if !text.isEmpty { copyButton }
            }
            if truncated {
                note("Large payload preview truncated. Inference uses the full payload.")
            }
            preview
            if shortened { note("Preview shortened after 20,000 characters.") }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    /// The page itself scrolls, so a long body is cut to a readable height rather
    /// than put inside a second scrolling region.
    private static let shownLines = 24

    @ViewBuilder private var preview: some View {
        let lines = (text.isEmpty ? placeholder : text).components(separatedBy: "\n")
        let clipped = lines.count > Self.shownLines
        let shown = clipped ? lines.prefix(Self.shownLines).joined(separator: "\n") : lines.joined(separator: "\n")
        VStack(alignment: .leading, spacing: 6) {
            Text(shown)
                .font(code ? Font.deckMono(.footnote) : Font.deck(.callout))
                .foregroundStyle(text.isEmpty ? DeckTheme.muted : (code ? DeckTheme.text2 : DeckTheme.text))
                .textSelection(.enabled)
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(12)
                .background(DeckTheme.background,
                            in: RoundedRectangle(cornerRadius: 12, style: .continuous))
            if clipped {
                note("Showing the first \(Self.shownLines) lines of \(lines.count). Copy to take the whole body.")
            }
        }
    }

    private var copyButton: some View {
        Button {
            UIPasteboard.general.setItems([[UIPasteboard.typeAutomatic: text]],
                                          options: [.localOnly: true, .expirationDate: Date().addingTimeInterval(120)])
        } label: {
            Label("Copy", systemImage: "doc.on.doc").font(.deck(.subheadline, .medium)).frame(minHeight: 44)
        }
        .tint(DeckTheme.accent)
        .accessibilityLabel(copyTitle)
        .accessibilityIdentifier(identifier)
    }

    private var copyTitle: String {
        guard let first = label.first else { return "Copy" }
        return "Copy " + first.lowercased() + label.dropFirst()
    }

    private func note(_ text: String) -> some View {
        Text(text).font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
            .fixedSize(horizontal: false, vertical: true)
            .frame(maxWidth: .infinity, alignment: .leading)
    }
}

/// The assembled text of a reply, wherever the runtime put it.
private func replyText(_ response: JSONValue?) -> String {
    guard let body = response?.object else { return "" }
    if case .array(let choices)? = body["choices"], let choice = choices.first?.object {
        if let content = choice["message"]?.object?["content"]?.string { return content }
        if let text = choice["text"]?.string { return text }
    }
    if case .array(let blocks)? = body["content"] {
        return blocks.map { $0.object?["text"]?.string ?? "" }.joined()
    }
    if let text = body["response"]?.string { return text }
    return body["message"]?.object?["content"]?.string ?? ""
}

private let payloadPreviewLimit = 20_000

private struct PayloadJSON {
    let text: String
    let shortened: Bool
}

/// Collects JSON text up to the preview limit, then stops taking more.
private struct JSONWriter {
    private(set) var text = ""
    private(set) var shortened = false
    private var length = 0

    mutating func write(_ piece: String) {
        guard !shortened else { return }
        let count = piece.count
        if length + count > payloadPreviewLimit {
            text += String(piece.prefix(payloadPreviewLimit - length))
            shortened = true
            return
        }
        text += piece
        length += count
    }
}

private func payloadJSON(_ value: JSONValue?) -> PayloadJSON {
    guard let value = value else { return PayloadJSON(text: "", shortened: false) }
    if case .null = value { return PayloadJSON(text: "", shortened: false) }
    var writer = JSONWriter()
    writeJSON(value, indent: 0, into: &writer)
    return PayloadJSON(text: writer.text, shortened: writer.shortened)
}

/// Keys are sorted so the same body reads the same way on every refresh.
private func writeJSON(_ value: JSONValue, indent: Int, into writer: inout JSONWriter) {
    switch value {
    case .object(let object):
        if object.isEmpty { writer.write("{}"); return }
        let pairs = object.sorted { $0.key < $1.key }
        writer.write("{\n")
        for (offset, pair) in pairs.enumerated() {
            if writer.shortened { return }
            writer.write(jsonIndent(indent + 1) + jsonString(pair.key) + ": ")
            writeJSON(pair.value, indent: indent + 1, into: &writer)
            writer.write(offset == pairs.count - 1 ? "\n" : ",\n")
        }
        writer.write(jsonIndent(indent) + "}")
    case .array(let array):
        if array.isEmpty { writer.write("[]"); return }
        writer.write("[\n")
        for (offset, item) in array.enumerated() {
            if writer.shortened { return }
            writer.write(jsonIndent(indent + 1))
            writeJSON(item, indent: indent + 1, into: &writer)
            writer.write(offset == array.count - 1 ? "\n" : ",\n")
        }
        writer.write(jsonIndent(indent) + "]")
    case .string(let string): writer.write(jsonString(string))
    case .number(let number): writer.write(jsonNumber(number))
    case .bool(let flag): writer.write(flag ? "true" : "false")
    case .null: writer.write("null")
    }
}

private func jsonIndent(_ depth: Int) -> String { String(repeating: " ", count: depth * 2) }

private func jsonNumber(_ value: Double) -> String {
    if value.isFinite, value == value.rounded(), abs(value) < 1e15 { return String(Int64(value)) }
    return String(value)
}

private func jsonString(_ value: String) -> String {
    var out = "\""
    for scalar in value.unicodeScalars {
        switch scalar {
        case "\"": out += "\\\""
        case "\\": out += "\\\\"
        case "\n": out += "\\n"
        case "\r": out += "\\r"
        case "\t": out += "\\t"
        default:
            if scalar.value < 0x20 {
                out += String(format: "\\u%04x", scalar.value)
            } else {
                out.unicodeScalars.append(scalar)
            }
        }
    }
    return out + "\""
}
