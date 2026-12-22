import SwiftUI

/// Mirrors the web client's reply rendering (model-deck/components/markdown.tsx):
/// GitHub tables, task lists and fenced code with a copy action, raw HTML shown as
/// text, links only to public HTTP(S) addresses, and images as links.
enum Markdown {
    enum Block: Equatable {
        case paragraph(String)
        case heading(level: Int, text: String)
        case list([ListItem])
        case code(language: String?, source: String)
        case table(header: [String], rows: [[String]])
        case quote(String)
        case rule
    }

    struct ListItem: Equatable {
        var text: String
        var indent: Int
        var number: Int?
        /// A GitHub task item: nil for an ordinary item, otherwise whether it is checked.
        var task: Bool?
    }

    private static let listMarker = try! NSRegularExpression(pattern: #"^( *)([-*+]|\d{1,9}[.)])\s+(.*)$"#)
    private static let taskMarker = try! NSRegularExpression(pattern: #"^\[([ xX])\]\s+(.*)$"#)

    static func parse(_ text: String) -> [Block] {
        let lines = text.replacingOccurrences(of: "\r\n", with: "\n").components(separatedBy: "\n")
        var blocks: [Block] = []
        var paragraph: [String] = []
        var index = 0
        func flush() {
            guard !paragraph.isEmpty else { return }
            blocks.append(.paragraph(joined(paragraph)))
            paragraph = []
        }
        while index < lines.count {
            let line = lines[index]
            let trimmed = line.trimmingCharacters(in: .whitespaces)
            if trimmed.isEmpty {
                flush()
                index += 1
                continue
            }
            if let fence = fenceOpening(trimmed) {
                flush()
                var source: [String] = []
                index += 1
                while index < lines.count, !closesFence(lines[index], marker: fence.marker) {
                    source.append(lines[index])
                    index += 1
                }
                index += 1
                blocks.append(.code(language: fence.language, source: source.joined(separator: "\n")))
                continue
            }
            if let heading = heading(trimmed) {
                flush()
                blocks.append(.heading(level: heading.level, text: heading.text))
                index += 1
                continue
            }
            if isRule(trimmed) {
                flush()
                blocks.append(.rule)
                index += 1
                continue
            }
            if trimmed.hasPrefix(">") {
                flush()
                var quoted: [String] = []
                while index < lines.count, lines[index].trimmingCharacters(in: .whitespaces).hasPrefix(">") {
                    var inner = lines[index].trimmingCharacters(in: .whitespaces).dropFirst()
                    if inner.first == " " { inner = inner.dropFirst() }
                    quoted.append(String(inner))
                    index += 1
                }
                blocks.append(.quote(joined(quoted)))
                continue
            }
            if trimmed.contains("|"), index + 1 < lines.count, isDelimiterRow(lines[index + 1]) {
                flush()
                let header = tableCells(line)
                var rows: [[String]] = []
                index += 2
                while index < lines.count {
                    let candidate = lines[index].trimmingCharacters(in: .whitespaces)
                    guard !candidate.isEmpty, candidate.contains("|") else { break }
                    var cells = tableCells(lines[index])
                    if cells.count < header.count { cells += Array(repeating: "", count: header.count - cells.count) }
                    rows.append(Array(cells.prefix(header.count)))
                    index += 1
                }
                blocks.append(.table(header: header, rows: rows))
                continue
            }
            if let item = listItem(line) {
                flush()
                var items = [item]
                index += 1
                while index < lines.count {
                    let next = lines[index]
                    let nextTrimmed = next.trimmingCharacters(in: .whitespaces)
                    if nextTrimmed.isEmpty {
                        // A blank line ends the list unless another item follows it.
                        var lookahead = index + 1
                        while lookahead < lines.count, lines[lookahead].trimmingCharacters(in: .whitespaces).isEmpty { lookahead += 1 }
                        guard lookahead < lines.count, listItem(lines[lookahead]) != nil else { break }
                        index = lookahead
                        continue
                    }
                    if let another = listItem(next) {
                        items.append(another)
                    } else if fenceOpening(nextTrimmed) != nil || heading(nextTrimmed) != nil || isRule(nextTrimmed) {
                        break
                    } else {
                        // A continuation line belongs to the item above it.
                        items[items.count - 1].text += " " + nextTrimmed
                    }
                    index += 1
                }
                blocks.append(.list(items))
                continue
            }
            paragraph.append(trimmed)
            index += 1
        }
        flush()
        return blocks
    }

    /// Soft breaks become spaces; two trailing spaces or a backslash keep the break.
    private static func joined(_ lines: [String]) -> String {
        var text = ""
        for (offset, line) in lines.enumerated() {
            let hard = line.hasSuffix("  ") || line.hasSuffix("\\")
            var body = line.trimmingCharacters(in: .whitespaces)
            if body.hasSuffix("\\") { body.removeLast() }
            text += body
            if offset < lines.count - 1 { text += hard ? "\n" : " " }
        }
        return text
    }

    private static func fenceOpening(_ line: String) -> (marker: String, language: String?)? {
        for fence in ["```", "~~~"] where line.hasPrefix(fence) {
            var marker = fence
            var rest = Substring(line.dropFirst(3))
            while rest.first == fence.first { marker.append(rest.removeFirst()) }
            let info = rest.trimmingCharacters(in: .whitespaces)
            guard fence != "```" || !info.contains("`") else { return nil }
            let language = info.split(separator: " ").first.map(String.init)
            return (marker, language?.isEmpty == false ? language : nil)
        }
        return nil
    }

    private static func closesFence(_ line: String, marker: String) -> Bool {
        let trimmed = line.trimmingCharacters(in: .whitespaces)
        return trimmed.hasPrefix(marker) && trimmed.allSatisfy { $0 == marker.first }
    }

    private static func heading(_ line: String) -> (level: Int, text: String)? {
        let level = line.prefix { $0 == "#" }.count
        guard (1...6).contains(level), line.count > level, line[line.index(line.startIndex, offsetBy: level)] == " " else { return nil }
        var text = line.dropFirst(level + 1).trimmingCharacters(in: .whitespaces)
        while text.hasSuffix("#") { text.removeLast() }
        return (level, text.trimmingCharacters(in: .whitespaces))
    }

    private static func isRule(_ line: String) -> Bool {
        let compact = line.replacingOccurrences(of: " ", with: "")
        return compact.count >= 3 && ["-", "*", "_"].contains { character in compact.allSatisfy { String($0) == character } }
    }

    private static func listItem(_ line: String) -> ListItem? {
        guard let match = listMarker.firstMatch(in: line, range: NSRange(line.startIndex..., in: line)),
              let indentRange = Range(match.range(at: 1), in: line),
              let markerRange = Range(match.range(at: 2), in: line),
              let textRange = Range(match.range(at: 3), in: line) else { return nil }
        let marker = line[markerRange]
        var text = String(line[textRange])
        var task: Bool?
        if let check = taskMarker.firstMatch(in: text, range: NSRange(text.startIndex..., in: text)),
           let stateRange = Range(check.range(at: 1), in: text), let rest = Range(check.range(at: 2), in: text) {
            task = text[stateRange].lowercased() == "x"
            text = String(text[rest])
        }
        let number = marker.first?.isNumber == true ? Int(marker.dropLast()) : nil
        return ListItem(text: text, indent: line[indentRange].count / 2, number: number, task: task)
    }

    static func tableCells(_ line: String) -> [String] {
        var cells: [String] = []
        var current = ""
        var escaped = false
        var inCode = false
        let trimmed = line.trimmingCharacters(in: .whitespaces)
        for character in trimmed {
            if escaped {
                if character != "|" { current.append("\\") }
                current.append(character)
                escaped = false
            } else if character == "\\" {
                escaped = true
            } else if character == "`" {
                inCode.toggle()
                current.append(character)
            } else if character == "|", !inCode {
                cells.append(current)
                current = ""
            } else {
                current.append(character)
            }
        }
        if escaped { current.append("\\") }
        cells.append(current)
        var trimmedCells = cells.map { $0.trimmingCharacters(in: .whitespaces) }
        if trimmed.hasPrefix("|") { trimmedCells.removeFirst() }
        if trimmed.hasSuffix("|"), !trimmed.hasSuffix("\\|"), trimmedCells.count > 1 { trimmedCells.removeLast() }
        return trimmedCells
    }

    private static func isDelimiterRow(_ line: String) -> Bool {
        guard line.contains("-") else { return false }
        let cells = tableCells(line)
        return !cells.isEmpty && cells.allSatisfy { $0.range(of: #"^:?-+:?$"#, options: .regularExpression) != nil }
    }

    /// Inline emphasis, code and links, with links kept only for public HTTP(S)
    /// addresses and images turned into links on their own text.
    static func inline(_ text: String) -> AttributedString {
        var value = (try? AttributedString(markdown: text, options: .init(interpretedSyntax: .inlineOnlyPreservingWhitespace)))
            ?? AttributedString(text)
        for run in value.runs {
            if let image = run.imageURL {
                value[run.range].imageURL = nil
                value[run.range].link = publicURL(image)
            } else if let link = run.link, publicURL(link) == nil {
                value[run.range].link = nil
            }
        }
        return value
    }

    static func publicURL(_ url: URL) -> URL? {
        guard let scheme = url.scheme?.lowercased(), ["http", "https"].contains(scheme), url.host?.isEmpty == false,
              url.user == nil, url.password == nil else { return nil }
        return url
    }
}

/// A reply rendered from Markdown. Replies quote sizes such as "~40 GB", so only
/// a double tilde strikes text through, as the web client's parser is configured.
struct MarkdownView: View {
    let content: String

    var body: some View {
        let blocks = Markdown.parse(content)
        VStack(alignment: .leading, spacing: 10) {
            ForEach(Array(blocks.enumerated()), id: \.offset) { _, block in
                MarkdownBlockView(block: block)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

private struct MarkdownBlockView: View {
    let block: Markdown.Block

    var body: some View {
        switch block {
        case .paragraph(let text):
            Text(Markdown.inline(text)).font(.deck(.body)).lineSpacing(3).textSelection(.enabled)
                .fixedSize(horizontal: false, vertical: true)
        case .heading(let level, let text):
            Text(Markdown.inline(text)).font(.deck(level <= 2 ? .title3 : .headline, .semibold))
                .textSelection(.enabled).fixedSize(horizontal: false, vertical: true).padding(.top, 4)
        case .list(let items):
            VStack(alignment: .leading, spacing: 5) {
                ForEach(Array(items.enumerated()), id: \.offset) { _, item in
                    HStack(alignment: .firstTextBaseline, spacing: 8) {
                        marker(item).frame(minWidth: 18, alignment: .trailing)
                        Text(Markdown.inline(item.text)).font(.deck(.body)).lineSpacing(3).textSelection(.enabled)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    .padding(.leading, CGFloat(min(item.indent, 4)) * 18)
                }
            }
        case .code(let language, let source):
            CodeBlockView(language: language, source: source)
        case .table(let header, let rows):
            TableBlockView(header: header, rows: rows)
        case .quote(let text):
            HStack(alignment: .top, spacing: 12) {
                RoundedRectangle(cornerRadius: 1).fill(DeckTheme.borderStrong).frame(width: 2)
                Text(Markdown.inline(text)).font(.deck(.body)).foregroundStyle(DeckTheme.text2)
                    .textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
            }
        case .rule:
            Divider().overlay(DeckTheme.border)
        }
    }

    @ViewBuilder private func marker(_ item: Markdown.ListItem) -> some View {
        if let task = item.task {
            Image(systemName: task ? "checkmark.square" : "square")
                .font(.deck(.subheadline)).foregroundStyle(task ? DeckTheme.ready : DeckTheme.muted)
                .accessibilityLabel(task ? "Done" : "To do")
        } else if let number = item.number {
            Text("\(number).").font(.deck(.body).monospacedDigit()).foregroundStyle(DeckTheme.muted)
        } else {
            Text("•").font(.deck(.body)).foregroundStyle(DeckTheme.muted)
        }
    }
}

/// Fenced code with its language and a copy action. Code wraps inside the reply,
/// including unusually long identifiers and URLs, rather than scrolling sideways.
private struct CodeBlockView: View {
    let language: String?
    let source: String

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 8) {
                Text(language ?? "Code").font(.deckMono(.caption)).foregroundStyle(DeckTheme.muted)
                Spacer(minLength: 8)
                Button {
                    UIPasteboard.general.setItems([[UIPasteboard.typeAutomatic: source]],
                                                  options: [.localOnly: true, .expirationDate: Date().addingTimeInterval(120)])
                } label: {
                    Label("Copy code", systemImage: "doc.on.doc").font(.deck(.caption)).frame(minHeight: 44)
                }
                .accessibilityIdentifier("copy-code")
            }
            .padding(.horizontal, 12)
            Text(source).font(.deckMono(.footnote)).textSelection(.enabled)
                .fixedSize(horizontal: false, vertical: true)
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.horizontal, 12).padding(.bottom, 12)
        }
        // Replies sit on the canvas, so the code block is a panel: lighter, not outlined.
        .background(DeckTheme.surface, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
    }
}

/// A GitHub table. Wide tables scroll sideways inside the reply, the one place the
/// page may be wider than the screen.
private struct TableBlockView: View {
    let header: [String]
    let rows: [[String]]

    var body: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            Grid(alignment: .leading, horizontalSpacing: 0, verticalSpacing: 0) {
                GridRow {
                    ForEach(Array(header.enumerated()), id: \.offset) { _, cell in
                        Text(Markdown.inline(cell)).font(.deck(.footnote, .medium)).foregroundStyle(DeckTheme.text2)
                            .modifier(TableCell())
                    }
                }
                .background(DeckTheme.hover)
                ForEach(Array(rows.enumerated()), id: \.offset) { offset, row in
                    Divider().overlay(DeckTheme.border).gridCellUnsizedAxes(.horizontal)
                    GridRow {
                        ForEach(Array(row.enumerated()), id: \.offset) { _, cell in
                            Text(Markdown.inline(cell)).font(.deck(.footnote)).modifier(TableCell())
                        }
                    }
                    .accessibilityIdentifier("table-row-\(offset)")
                }
            }
            .overlay(RoundedRectangle(cornerRadius: 6, style: .continuous).strokeBorder(DeckTheme.border))
            .clipShape(RoundedRectangle(cornerRadius: 6, style: .continuous))
        }
    }

    private struct TableCell: ViewModifier {
        func body(content: Content) -> some View {
            content.textSelection(.enabled)
                .fixedSize(horizontal: false, vertical: true)
                .frame(maxWidth: 240, alignment: .leading)
                .padding(.horizontal, 10).padding(.vertical, 7)
        }
    }
}
