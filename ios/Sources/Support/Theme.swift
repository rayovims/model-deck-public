import SwiftUI

/// Model Deck as a bench instrument in the hand: a slate body, panels one step
/// lighter, and one off-white signal for live readings, the round key, actions and
/// selection. The logo's coral stays in the logo, where it cannot read as an error. Type is Space Grotesk; figures, readings and
/// timestamps are Space Mono. Semantic colours mark real states and nothing else.
/// The name this build shows: APP_DISPLAY_NAME in Config, through the bundle's
/// display name, so every screen and the Live Activity say the same thing.
enum Brand {
    static let name = Bundle.main.object(forInfoDictionaryKey: "CFBundleDisplayName") as? String ?? "Model Deck"
}

enum DeckTheme {
    static let background = Color(deck: 0x0E1114)
    static let surface = Color(deck: 0x14171B)
    static let raised = Color(deck: 0x20252B)
    /// A selected row or segment, and a pressed row.
    static let selection = Color(deck: 0x2E353C)
    static let hover = selection
    /// The menu sheet's ground, and the tiles and groups that sit on it.
    static let sheet = surface
    static let sheetPanel = raised
    /// An unlit grille cell and an empty meter track.
    static let hole = Color(deck: 0x0A0C0E)
    static let holeShade = hole
    /// Hairlines between rows and around the instrument strip.
    static let border = Color(deck: 0x2E353C)
    /// Scale ticks and the track hairline.
    static let borderStrong = Color(deck: 0x6B747D)
    static let text = Color(deck: 0xF2F4F5)
    static let litCell = Color(deck: 0xCFD4D9)
    static let text2 = Color(deck: 0xCFD4D9)
    static let muted = Color(deck: 0xA1A9B1)
    /// Tertiary text on the canvas only.
    static let faint = Color(deck: 0x858E97)
    /// The same value as `text`, so a chosen or live state also needs a mark, a ground or a fill.
    static let accent = Color(deck: 0xF2F4F5)
    static let accentEdge = accent
    static let onAccent = Color(deck: 0x14171B)
    static let ready = Color(deck: 0xA9CEB4)
    static let warn = Color(deck: 0xDFC17A)
    static let error = Color(deck: 0xF39898)
    /// The loaded card in the logo. Never a control or a state.
    static let brand = Color(deck: 0xFF705E)
    /// The glass chrome: a neutral tint over the system blur, a hairline and a highlight.
    static let glass = Color(deck: 0x6B747D).opacity(0.26)
    static let glassBorder = Color.white.opacity(0.10)
    static let glassHighlight = Color.white.opacity(0.12)
    static let highlight = Color.white.opacity(0.04)

    /// The measure an instrument and its readings keep, however wide the panel.
    static let measure: CGFloat = 560

    static let panelRadius: CGFloat = 18
    static let groupRadius: CGFloat = 18
    static let radius = groupRadius
    /// The instrument strip under the chat's chrome.
    static let stripRadius: CGFloat = 16
    static let composerRadius: CGFloat = 26
    static let sheetRadius: CGFloat = 38
    static let bubbleRadius: CGFloat = 20
    static let bubbleTailRadius: CGFloat = 6

    /// Colours and types the UIKit chrome SwiftUI does not reach: the navigation bars
    /// of pushed screens and the system segmented control.
    static func applyChrome() {
        let navigation = UINavigationBar.appearance()
        var title: [NSAttributedString.Key: Any] = [.foregroundColor: UIColor(text)]
        if let font = UIFont(name: DeckType.grotesk(.semibold), size: 17) { title[.font] = font }
        navigation.titleTextAttributes = title
        var large: [NSAttributedString.Key: Any] = [.foregroundColor: UIColor(text)]
        if let font = UIFont(name: DeckType.grotesk(.semibold), size: 28) { large[.font] = font }
        navigation.largeTitleTextAttributes = large
        let segments = UISegmentedControl.appearance()
        segments.selectedSegmentTintColor = UIColor(selection)
        var normal: [NSAttributedString.Key: Any] = [.foregroundColor: UIColor(muted)]
        var selected: [NSAttributedString.Key: Any] = [.foregroundColor: UIColor(text)]
        if let font = UIFont(name: DeckType.grotesk(.medium), size: 14) {
            normal[.font] = font
            selected[.font] = font
        }
        segments.setTitleTextAttributes(normal, for: .normal)
        segments.setTitleTextAttributes(selected, for: .selected)
    }
}

extension View {
    /// The navigation bar of a pushed screen takes the canvas colour rather than a
    /// material, so a scrolled row never reads through the title.
    func deckNavigationBar() -> some View {
        toolbarBackground(DeckTheme.background, for: .navigationBar)
            .toolbarBackground(.visible, for: .navigationBar)
    }

    /// A sheet on the sheet ground with the menu's corner radius and grabber.
    func deckSheet() -> some View {
        presentationBackground(DeckTheme.sheet)
            .presentationCornerRadius(DeckTheme.sheetRadius)
            .presentationDragIndicator(.visible)
    }
}

extension Color {
    init(deck hex: UInt32) {
        self.init(red: Double((hex >> 16) & 0xFF) / 255,
                  green: Double((hex >> 8) & 0xFF) / 255,
                  blue: Double(hex & 0xFF) / 255)
    }
}

/// The two faces the app ships: Space Grotesk at three weights for everything that
/// reads, Space Mono for everything that is measured. Both scale with the text style.
enum DeckType {
    /// The point size of each text style at the Large content size; the custom fonts
    /// scale from it with Dynamic Type.
    static func points(_ style: Font.TextStyle) -> CGFloat {
        switch style {
        case .largeTitle: return 34
        case .title: return 28
        case .title2: return 22
        case .title3: return 20
        case .headline, .body: return 17
        case .callout: return 16
        case .subheadline: return 15
        case .footnote: return 13
        case .caption: return 12
        case .caption2: return 11
        @unknown default: return 17
        }
    }

    static func grotesk(_ weight: Font.Weight) -> String {
        switch weight {
        case .ultraLight, .thin, .light, .regular: return "SpaceGrotesk-Regular"
        case .medium: return "SpaceGrotesk-Medium"
        default: return "SpaceGrotesk-SemiBold"
        }
    }

    static func mono(_ weight: Font.Weight) -> String {
        switch weight {
        case .ultraLight, .thin, .light, .regular, .medium: return "SpaceMono-Regular"
        default: return "SpaceMono-Bold"
        }
    }

    /// The metrics of the figure face at a size, for optical alignment.
    static func figureFont(size: CGFloat) -> UIFont {
        UIFont(name: mono(.bold), size: size) ?? .monospacedSystemFont(ofSize: size, weight: .bold)
    }
}

extension Font {
    /// Space Grotesk through the text styles, so Dynamic Type follows the system
    /// sizes. Hierarchy comes from weight more than size; headline is semibold.
    static func deck(_ style: Font.TextStyle, _ weight: Font.Weight = .regular) -> Font {
        let weight = style == .headline && weight == .regular ? .semibold : weight
        return .custom(DeckType.grotesk(weight), size: DeckType.points(style), relativeTo: style)
    }

    /// Space Mono: readings, timestamps, identifiers and code.
    static func deckMono(_ style: Font.TextStyle, _ weight: Font.Weight = .regular) -> Font {
        .custom(DeckType.mono(weight), size: DeckType.points(style), relativeTo: style)
    }

    /// Space Mono at a point size the style scales, for the printed labels smaller than
    /// any text style.
    static func deckMono(size: CGFloat, relativeTo style: Font.TextStyle, _ weight: Font.Weight = .regular) -> Font {
        .custom(DeckType.mono(weight), size: size, relativeTo: style)
    }

    /// Every tokens-per-second figure: Space Mono, bold at the display sizes.
    static func deckFigure(_ style: Font.TextStyle, weight: Font.Weight = .bold) -> Font {
        deckMono(style, weight)
    }

    /// The figure at a point size the caller has already scaled with `@ScaledMetric`.
    static func deckFigure(size: CGFloat, weight: Font.Weight = .bold) -> Font {
        .custom(DeckType.mono(weight), fixedSize: size)
    }
}

extension Font.TextStyle {
    var uiKit: UIFont.TextStyle {
        switch self {
        case .largeTitle: return .largeTitle
        case .title: return .title1
        case .title2: return .title2
        case .title3: return .title3
        case .headline: return .headline
        case .subheadline: return .subheadline
        case .body: return .body
        case .callout: return .callout
        case .footnote: return .footnote
        case .caption: return .caption1
        case .caption2: return .caption2
        @unknown default: return .body
        }
    }
}

/// The committing action on a screen: a full signal capsule with dark text.
struct DeckProminentButtonStyle: ButtonStyle {
    var color: Color = DeckTheme.accent
    @Environment(\.isEnabled) private var isEnabled

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(.deck(.body, .semibold))
            .foregroundStyle(isEnabled ? DeckTheme.onAccent : DeckTheme.muted)
            .padding(.horizontal, 20)
            .padding(.vertical, 8)
            .frame(minHeight: 52)
            .background(isEnabled ? color : DeckTheme.raised, in: Capsule())
            .opacity(configuration.isPressed ? 0.8 : 1)
    }
}

extension ButtonStyle where Self == DeckProminentButtonStyle {
    static var deckProminent: DeckProminentButtonStyle { DeckProminentButtonStyle() }
    static func deckProminent(_ color: Color) -> DeckProminentButtonStyle { DeckProminentButtonStyle(color: color) }
}

/// The switch, with a dark knob: the system's white one vanishes on the off-white track.
struct DeckToggleStyle: ToggleStyle {
    @Environment(\.isEnabled) private var isEnabled
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    func makeBody(configuration: Configuration) -> some View {
        Button { configuration.isOn.toggle() } label: {
            HStack(alignment: .center, spacing: 12) {
                configuration.label.frame(maxWidth: .infinity, alignment: .leading)
                Capsule().fill(configuration.isOn ? DeckTheme.accent : DeckTheme.raised)
                    .overlay { Capsule().strokeBorder(configuration.isOn ? Color.clear : DeckTheme.borderStrong, lineWidth: 1) }
                    .overlay(alignment: configuration.isOn ? .trailing : .leading) {
                        Circle().fill(configuration.isOn ? DeckTheme.onAccent : DeckTheme.muted)
                            .frame(width: 22, height: 22).padding(4)
                    }
                    .frame(width: 52, height: 30)
                    .animation(reduceMotion ? nil : .easeOut(duration: 0.15), value: configuration.isOn)
            }
            .contentShape(Rectangle())
            .opacity(isEnabled ? 1 : 0.5)
        }
        .buttonStyle(.plain)
        .accessibilityRepresentation {
            Toggle(isOn: configuration.$isOn) { configuration.label }.toggleStyle(.switch)
        }
    }
}

private struct DeckSurface: ViewModifier {
    func body(content: Content) -> some View {
        content.background(DeckTheme.surface, in: RoundedRectangle(cornerRadius: DeckTheme.groupRadius, style: .continuous))
    }
}

struct DeckCard<Content: View>: View {
    @ViewBuilder var content: Content
    var body: some View {
        VStack(alignment: .leading, spacing: 12) { content }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(16)
            .modifier(DeckSurface())
    }
}

/// One grouped surface holding rows separated by hairlines: the native shape of a
/// table on iOS. Lists of things use this; a single panel of facts uses DeckCard.
struct DeckGroup<Content: View>: View {
    @ViewBuilder var content: Content
    var body: some View {
        VStack(alignment: .leading, spacing: 0) { content }
            .modifier(DeckGroupSurface())
    }
}

/// The grouped surface, clipped to its corners so a pressed or selected row's ground
/// stays inside them. `DeckGroup` wears it; a stack that lays out its own rows can too.
struct DeckGroupSurface: ViewModifier {
    var color: Color = DeckTheme.surface
    func body(content: Content) -> some View {
        content
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(color)
            .clipShape(RoundedRectangle(cornerRadius: DeckTheme.groupRadius, style: .continuous))
    }
}

/// A tappable row inside a grouped surface: the selection ground while pressed, as a
/// native list row highlights.
struct DeckPressedRowStyle: ButtonStyle {
    func makeBody(configuration: Configuration) -> some View {
        configuration.label.background(configuration.isPressed ? DeckTheme.selection : Color.clear)
    }
}

extension ButtonStyle where Self == DeckPressedRowStyle {
    static var deckPressedRow: DeckPressedRowStyle { DeckPressedRowStyle() }
}

/// The hairline between rows, inset so it starts under the text.
struct DeckRule: View {
    var inset: CGFloat = 16
    var body: some View {
        Rectangle().fill(DeckTheme.border).frame(height: 1).padding(.leading, inset).accessibilityHidden(true)
    }
}

/// One labelled reading in a grouped surface: the muted title on the left and the
/// value on the right, stacking when both do not fit on one line.
struct DeckFactRow: View {
    private let title: String
    private let value: String
    private let divider: Bool
    /// An identifier such as a revision hash stays wholly in the measuring face.
    private let identifier: Bool

    init(_ title: String, value: String, divider: Bool = true, identifier: Bool = false) {
        self.title = title
        self.value = value
        self.divider = divider
        self.identifier = identifier
    }

    private var valueText: Text {
        identifier ? Text(value).font(.deckMono(.footnote)).foregroundColor(DeckTheme.text)
                   : ReadingLine.text(value, .footnote, color: DeckTheme.text)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            ViewThatFits(in: .horizontal) {
                HStack(alignment: .firstTextBaseline, spacing: 16) {
                    Text(title).font(.deck(.subheadline)).foregroundStyle(DeckTheme.muted).fixedSize(horizontal: true, vertical: true)
                    Spacer(minLength: 8)
                    valueText.multilineTextAlignment(.trailing)
                        .fixedSize(horizontal: true, vertical: true)
                }
                VStack(alignment: .leading, spacing: 3) {
                    Text(title).font(.deck(.subheadline)).foregroundStyle(DeckTheme.muted)
                    valueText
                }
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .fixedSize(horizontal: false, vertical: true)
            .accessibilityElement(children: .combine)
            .padding(.horizontal, 16).padding(.vertical, 11)
            .frame(minHeight: 44)
            if divider { DeckRule() }
        }
    }
}

struct DeckRow<Leading: View, Trailing: View>: View {
    @Environment(\.dynamicTypeSize) private var typeSize
    private let title: String
    private let detail: String?
    private let mark: StateMark.Form?
    private let divider: Bool
    private let chevron: Bool
    private let leading: Leading
    private let trailing: Trailing

    /// `mark` draws that state mark before the title and wins over `status`, whose
    /// colour stands for a form as `StateMark.Form(_:)` maps it.
    init(_ title: String, detail: String? = nil, status: Color? = nil, mark: StateMark.Form? = nil, divider: Bool = true, chevron: Bool = true,
         @ViewBuilder leading: () -> Leading, @ViewBuilder trailing: () -> Trailing) {
        self.title = title
        self.detail = detail
        self.mark = mark ?? status.map(StateMark.Form.init)
        self.divider = divider
        self.chevron = chevron
        self.leading = leading()
        self.trailing = trailing()
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(alignment: .center, spacing: 12) {
                leading
                if typeSize.isAccessibilitySize {
                    VStack(alignment: .leading, spacing: 8) {
                        text
                        trailing
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                } else {
                    text.frame(maxWidth: .infinity, alignment: .leading)
                    trailing
                }
                if chevron {
                    Image(systemName: "chevron.right").font(.system(size: 13, weight: .medium))
                        .foregroundStyle(DeckTheme.muted).accessibilityHidden(true)
                }
            }
            .padding(.horizontal, 16).padding(.vertical, 12)
            .frame(minHeight: 44)
            if divider { DeckRule() }
        }
        .contentShape(Rectangle())
    }

    private var text: some View {
        VStack(alignment: .leading, spacing: 3) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                if let mark { StateMark(mark).centredOnCapitals(of: .callout) }
                Text(title).font(.deck(.callout, .semibold)).foregroundStyle(DeckTheme.text)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if let detail {
                Text(detail).font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }
}

extension DeckRow where Leading == EmptyView {
    init(_ title: String, detail: String? = nil, status: Color? = nil, mark: StateMark.Form? = nil, divider: Bool = true, chevron: Bool = true,
         @ViewBuilder trailing: () -> Trailing) {
        self.init(title, detail: detail, status: status, mark: mark, divider: divider, chevron: chevron, leading: { EmptyView() }, trailing: trailing)
    }
}

extension DeckRow where Trailing == EmptyView {
    init(_ title: String, detail: String? = nil, status: Color? = nil, mark: StateMark.Form? = nil, divider: Bool = true, chevron: Bool = true,
         @ViewBuilder leading: () -> Leading) {
        self.init(title, detail: detail, status: status, mark: mark, divider: divider, chevron: chevron, leading: leading, trailing: { EmptyView() })
    }
}

extension DeckRow where Leading == EmptyView, Trailing == EmptyView {
    init(_ title: String, detail: String? = nil, status: Color? = nil, mark: StateMark.Form? = nil, divider: Bool = true, chevron: Bool = true) {
        self.init(title, detail: detail, status: status, mark: mark, divider: divider, chevron: chevron, leading: { EmptyView() }, trailing: { EmptyView() })
    }
}

/// A state mark and its caption. The text keeps a semantic colour only for a real
/// ready, warning or error state; progress reads in the muted colour.
struct StatusBadge: View {
    var text: String
    var color: Color
    var mark: StateMark.Form

    /// The mark's form follows the colour as `StateMark.Form(_:)` maps it. Colour
    /// cannot say every state, so pass `mark:` wherever the state is known.
    init(_ text: String, color: Color = DeckTheme.muted) {
        self.init(text, mark: StateMark.Form(color), color: color)
    }

    init(_ text: String, mark: StateMark.Form, color: Color = DeckTheme.muted) {
        self.text = text
        self.mark = mark
        self.color = color
    }

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 6) {
            StateMark(mark).centredOnCapitals(of: .footnote)
            Text(text).font(.deck(.footnote))
                .foregroundStyle(color == DeckTheme.accent || color == DeckTheme.text ? DeckTheme.muted : color)
                .fixedSize(horizontal: false, vertical: true)
        }
    }
}

/// The older status dot, drawn as the state mark its colour stands for.
struct StatusDot: View {
    var color: Color
    var body: some View {
        StateMark(StateMark.Form(color))
    }
}

/// A share of a whole on a recessed track. A live meter carries a signal index
/// tick at the end of the fill.
struct DeckMeter: View {
    var fraction: Double
    var color: Color = DeckTheme.text
    var live: Bool = false
    var body: some View {
        GeometryReader { proxy in
            let share = proxy.size.width * min(1, max(0, fraction))
            ZStack(alignment: .leading) {
                Capsule().fill(DeckTheme.hole)
                Rectangle().fill(color).frame(width: share)
            }
            .clipShape(Capsule())
            .overlay(alignment: .leading) {
                if live {
                    Rectangle().fill(DeckTheme.accent).frame(width: 2, height: 10)
                        .offset(x: min(max(share - 1, 0), proxy.size.width - 2))
                }
            }
        }
        .frame(height: 4)
    }
}

struct EmptyState: View {
    let title: String
    let message: String
    let symbol: String
    var body: some View {
        ContentUnavailableView {
            Label {
                Text(title).foregroundStyle(DeckTheme.text)
            } icon: {
                Image(systemName: symbol).foregroundStyle(DeckTheme.muted)
            }
            .font(.deck(.title3, .semibold))
        } description: {
            Text(message).font(.deck(.subheadline)).foregroundStyle(DeckTheme.muted)
        }
        .frame(maxWidth: .infinity)
    }
}

struct MetricView: View {
    let title: String
    let value: String
    var body: some View {
        VStack(alignment: .leading, spacing: 5) {
            Text(value).font(.deckMono(.subheadline)).foregroundStyle(DeckTheme.text).fixedSize(horizontal: false, vertical: true)
            Text(title).font(.deck(.caption)).foregroundStyle(DeckTheme.muted).fixedSize(horizontal: false, vertical: true)
        }.frame(maxWidth: .infinity, alignment: .leading)
    }
}

enum DeckFormat {
    /// Binary units the way the web client prints them: "512 B", "3 KiB", "1.5 GiB".
    static func bytes(_ value: Int?) -> String {
        guard let value else { return "—" }
        if value < 1024 { return "\(value) B" }
        let unit = min(4, Int(log(Double(value)) / log(1024)))
        let scaled = Double(value) / pow(1024, Double(unit))
        return String(format: unit < 2 ? "%.0f" : "%.1f", scaled) + " " + ["B", "KiB", "MiB", "GiB", "TiB"][unit]
    }
    /// Matches the web client's token formatting: exact below ten thousand, then
    /// compact with one decimal so a live counter still moves.
    static func tokens(_ value: Int?) -> String {
        guard let value else { return "—" }
        if value >= 10_000 {
            return value.formatted(.number.notation(.compactName).precision(.fractionLength(0...1)))
        }
        return value.formatted()
    }
    /// Server-provided milliseconds; a reading beyond any real duration shows as missing
    /// rather than overflowing the integer conversion.
    static func duration(_ value: Double?) -> String {
        guard let value, value.isFinite, abs(value) < 1e15 else { return "—" }
        if value < 1000 { return "\(Int(value.rounded())) ms" }
        if value < 60_000 { return String(format: "%.1f s", value / 1000) }
        return "\(Int(value) / 60_000)m \(Int(value) % 60_000 / 1000)s"
    }
    static func rate(_ value: Double?) -> String {
        guard let value, value.isFinite else { return "—" }
        return figure(value) + " tok/s"
    }
    /// A rate to one decimal with the locale's digit grouping, such as "4,216.0".
    static func figure(_ value: Double) -> String {
        value.formatted(.number.precision(.fractionLength(1)))
    }
    static func status(_ value: String) -> String {
        ["processing": "Processing prompt", "generating": "Generating", "loading": "Loading model", "completed": "Completed", "cancelled": "Stopped", "rejected": "Rejected", "downloading": "Downloading", "verifying": "Verifying", "unloaded": "Unloaded", "loaded": "Ready", "ready": "Ready", "tools": "Using the web", "pausing": "Pausing", "cancelling": "Cancelling", "queued": "Queued", "paused": "Paused", "failed": "Failed", "running": "Running"][value] ?? value.capitalized
    }
    /// Where a request came from, as lib/live-metrics.ts names it: anything the
    /// server does not name, including traces from before it dropped customers, is another client.
    static func source(_ value: String) -> String {
        ["ownlight": "\(Brand.name) chat", "model-deck": "\(Brand.name) chat", "gateway": "Gateway", "personal": "Personal API"][value] ?? "Other client"
    }
    static func time(_ value: Double) -> String {
        Date(timeIntervalSince1970: value).formatted(date: .omitted, time: .shortened)
    }
    /// A conversation's time the way a list prints it: the clock today, the weekday
    /// this week, and the date beyond it.
    static func recency(_ value: Double, now: Date = Date()) -> String {
        let date = Date(timeIntervalSince1970: value)
        let calendar = Calendar.current
        if calendar.isDate(date, inSameDayAs: now) { return date.formatted(date: .omitted, time: .shortened) }
        if let week = calendar.date(byAdding: .day, value: -6, to: now), date > week {
            return date.formatted(.dateTime.weekday(.abbreviated))
        }
        return date.formatted(.dateTime.month(.abbreviated).day())
    }
    /// A label that can sit mid-sentence ("both Sparks"), capitalised to stand alone.
    static func sentenceCase(_ value: String) -> String {
        value.prefix(1).uppercased() + value.dropFirst()
    }
    static func count(_ value: Int, _ one: String, _ many: String) -> String {
        "\(value) \(value == 1 ? one : many)"
    }
}

/// A line that mixes readings with words: figures and their units in Space Mono,
/// the words between them in Space Grotesk at the same text style, so a sentence
/// never runs in the wide measuring face. A number right after a capitalised name
/// ("Spark 1", "Session 2") belongs to the name and reads as a word.
enum ReadingLine {
    enum Face: Equatable { case figure, words }

    private static let units: Set<String> = ["B", "KB", "MB", "GB", "TB", "KiB", "MiB", "GiB", "TiB", "MB/s", "GB/s",
                                             "W", "°C", "%", "tok", "tok/s", "ms", "s", "min", "Gbps"]

    /// The runs of a line by face. A separator dot or a space stays with the run before it.
    static func runs(_ line: String) -> [(face: Face, text: String)] {
        var runs: [(face: Face, text: String)] = []
        var previous: (token: String, face: Face)?
        for (index, token) in line.split(separator: " ", omittingEmptySubsequences: false).map(String.init).enumerated() {
            let separator = token.isEmpty || token == "·"
            let face = separator ? (runs.last?.face ?? .words) : face(of: token, after: previous)
            let piece = (index == 0 ? "" : " ") + token
            if runs.last?.face == face { runs[runs.count - 1].text += piece } else { runs.append((face, piece)) }
            if !separator { previous = (token, face) }
        }
        return runs
    }

    private static func face(of token: String, after previous: (token: String, face: Face)?) -> Face {
        let bare = token.trimmingCharacters(in: CharacterSet(charactersIn: ",;:()"))
        if bare == "—" { return .figure }
        if units.contains(bare) { return previous?.face == .words ? .words : .figure }
        guard bare.first?.isNumber == true else { return .words }
        if let previous, previous.face == .words, previous.token.first?.isUppercase == true,
           previous.token.contains(where: \.isLowercase) { return .words }
        return .figure
    }

    static func text(_ line: String, _ style: Font.TextStyle, color: Color = DeckTheme.muted) -> Text {
        runs(line).reduce(Text(verbatim: "")) { joined, run in
            joined + Text(verbatim: run.text).font(run.face == .figure ? .deckMono(style) : .deck(style))
        }
        .foregroundColor(color)
    }
}

/// A section heading with an optional muted detail on the same baseline; the
/// detail drops under the heading when both do not fit on one line.
struct DeckSectionTitle: View {
    let title: String
    var detail: String? = nil
    /// The state the detail describes, drawn by form before it.
    var mark: StateMark.Form? = nil
    var detailIdentifier: String? = nil
    var body: some View {
        ViewThatFits(in: .horizontal) {
            HStack(alignment: .firstTextBaseline, spacing: 12) {
                heading
                Spacer(minLength: 0)
                detailText
            }
            VStack(alignment: .leading, spacing: 3) {
                heading
                detailText
            }
        }
    }

    private var heading: some View {
        Text(title).font(.deck(.subheadline, .semibold)).foregroundStyle(DeckTheme.text)
            .fixedSize(horizontal: false, vertical: true)
            .accessibilityAddTraits(.isHeader)
    }

    @ViewBuilder private var detailText: some View {
        if let detail {
            HStack(alignment: .firstTextBaseline, spacing: 6) {
                if let mark { StateMark(mark).centredOnCapitals(of: .footnote) }
                let text = Text(detail).font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                    .fixedSize(horizontal: false, vertical: true)
                if let detailIdentifier { text.accessibilityIdentifier(detailIdentifier) } else { text }
            }
        }
    }
}

/// A small heading between rows inside a group.
struct DeckGroupLabel: View {
    let title: String
    var body: some View {
        Text(title).font(.deck(.footnote, .medium)).foregroundStyle(DeckTheme.muted)
            .fixedSize(horizontal: false, vertical: true)
    }
}

struct FlexibleMetrics<Content: View>: View {
    @Environment(\.dynamicTypeSize) private var size
    @ViewBuilder var content: Content
    var body: some View {
        let layout = size.isAccessibilitySize ? AnyLayout(VStackLayout(alignment: .leading, spacing: 14)) : AnyLayout(HStackLayout(alignment: .top, spacing: 12))
        layout { content }
    }
}

/// The capsule segmented control: a panel-coloured track holding equal segments,
/// the chosen one on the selection ground. Under the accessibility sizes the
/// segments stack.
struct DeckSegments<Value: Hashable>: View {
    @Environment(\.dynamicTypeSize) private var typeSize
    @Binding var selection: Value
    let options: [(value: Value, label: String)]
    var identifier: String? = nil

    var body: some View {
        let layout = typeSize.isAccessibilitySize
            ? AnyLayout(VStackLayout(spacing: 2))
            : AnyLayout(HStackLayout(spacing: 2))
        layout {
            ForEach(Array(options.enumerated()), id: \.offset) { _, option in
                let chosen = option.value == selection
                Button { selection = option.value } label: {
                    Text(option.label)
                        .font(.deck(.subheadline, .medium))
                        .foregroundStyle(chosen ? DeckTheme.text : DeckTheme.muted)
                        .lineLimit(1).minimumScaleFactor(0.8)
                        .padding(.horizontal, 12).padding(.vertical, 7)
                        .frame(maxWidth: .infinity, minHeight: 32)
                        .background(chosen ? DeckTheme.selection : Color.clear, in: Capsule())
                        .contentShape(Capsule())
                }
                .buttonStyle(.plain)
                .accessibilityAddTraits(chosen ? [.isSelected] : [])
                .accessibilityIdentifier(identifier.map { "\($0)-\(option.label)" } ?? option.label)
            }
        }
        .padding(3)
        .frame(minHeight: 44)
        .background(DeckTheme.surface, in: Capsule())
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier(identifier ?? "")
    }
}
