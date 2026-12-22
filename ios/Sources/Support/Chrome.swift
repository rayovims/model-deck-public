import SwiftUI

// MARK: - Glass

/// The chrome's ground: the system's Liquid Glass under the slate tint from iOS 26,
/// and before it the system blur under that tint with a hairline and a light falling
/// on the top-left edge. Only the floating controls and the composer wear it.
struct GlassSurface<S: InsettableShape>: ViewModifier {
    let shape: S

    func body(content: Content) -> some View {
        if #available(iOS 26.0, *) {
            content.glassEffect(.regular.tint(DeckTheme.glass), in: shape)
        } else {
            drawn(content)
        }
    }

    private func drawn(_ content: Content) -> some View {
        content
            .background {
                ZStack {
                    shape.fill(.ultraThinMaterial)
                    shape.fill(DeckTheme.glass)
                }
            }
            .overlay {
                shape.strokeBorder(
                    LinearGradient(colors: [DeckTheme.glassHighlight, .clear], startPoint: .topLeading, endPoint: .bottomTrailing),
                    lineWidth: 1)
            }
            .overlay { shape.strokeBorder(DeckTheme.glassBorder, lineWidth: 0.5) }
    }
}

extension View {
    func glass<S: InsettableShape>(_ shape: S) -> some View {
        modifier(GlassSurface(shape: shape))
    }
}

/// A 44-point glass disc holding one symbol: the menu, settings and the actions at
/// the top of a screen.
struct GlassCircleButtonStyle: ButtonStyle {
    @Environment(\.isEnabled) private var isEnabled

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .labelStyle(.iconOnly)
            .font(.system(size: 19, weight: .medium))
            .foregroundStyle(isEnabled ? DeckTheme.text : DeckTheme.muted)
            .frame(width: 44, height: 44)
            .glass(Circle())
            .contentShape(Circle())
            .opacity(configuration.isPressed ? 0.8 : 1)
    }
}

extension ButtonStyle where Self == GlassCircleButtonStyle {
    static var deckGlass: GlassCircleButtonStyle { GlassCircleButtonStyle() }
}

/// A 44-point raised disc holding one symbol, for the menu sheet's own controls.
struct RaisedCircleButtonStyle: ButtonStyle {
    var color: Color = DeckTheme.raised
    @Environment(\.isEnabled) private var isEnabled

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .labelStyle(.iconOnly)
            .font(.system(size: 18, weight: .medium))
            .foregroundStyle(isEnabled ? DeckTheme.muted : DeckTheme.faint)
            .frame(width: 44, height: 44)
            .background(color, in: Circle())
            .contentShape(Circle())
            .opacity(configuration.isPressed ? 0.8 : 1)
    }
}

extension ButtonStyle where Self == RaisedCircleButtonStyle {
    static var deckRaisedCircle: RaisedCircleButtonStyle { RaisedCircleButtonStyle() }
}

// MARK: - Screen chrome

/// The hamburger that opens the menu sheet, at the leading edge of every screen. In a
/// split the menu is the list pane itself, so a list goes back to it.
struct MenuButton: View {
    @Environment(DeckStore.self) private var store
    @Environment(\.deckPane) private var pane
    var body: some View {
        Button { if pane == .list { store.selectedTab = .chat } else { store.menuPresented = true } } label: {
            Label("Menu", systemImage: pane == .list ? "chevron.backward" : "line.3.horizontal")
        }
        .buttonStyle(.deckGlass)
        .accessibilityLabel("Menu")
        .accessibilityHint(pane == .list ? "Goes back to your conversations and the other screens"
                                         : "Opens your conversations and the other screens")
        .accessibilityIdentifier("open-menu")
    }
}

/// The glass capsule naming the screen: a state mark, the title, a muted detail
/// and, when it opens a chooser, a chevron.
struct ScreenTitlePill: View {
    let title: String
    var detail: String? = nil
    var mark: StateMark.Form? = nil
    var live: Bool = false
    var chevron: Bool = false
    var identifier: String = "screen-title"
    var action: (() -> Void)? = nil
    @Environment(\.dynamicTypeSize) private var typeSize

    var body: some View {
        // Under the accessibility sizes, or when two actions leave too little room, the
        // pill keeps its name whole and drops the detail, which is still read out and
        // shown on the screen itself.
        let content = ViewThatFits(in: .horizontal) {
            if let detail, !typeSize.isAccessibilitySize { capsule(detail: detail) }
            capsule(detail: nil)
        }
        let spoken = [title, detail].compactMap { $0 }.joined(separator: ", ")
        if let action {
            // The button is the element, so VoiceOver reads it as one with its full name.
            Button(action: action) { content }
                .buttonStyle(PressDimStyle())
                .accessibilityLabel(spoken)
                .accessibilityIdentifier(identifier)
        } else {
            content
                .accessibilityElement(children: .ignore)
                .accessibilityLabel(spoken)
                .accessibilityAddTraits(.isHeader)
                .accessibilityIdentifier(identifier)
        }
    }

    private func capsule(detail: String?) -> some View {
        HStack(alignment: .center, spacing: 8) {
            if live {
                BreathingMark().padding(.trailing, -2)
            } else if let mark {
                StateMark(mark).padding(.trailing, -2)
            }
            Text(title).font(.deck(.callout, .semibold)).foregroundStyle(DeckTheme.text)
                .lineLimit(1)
                .layoutPriority(1)
            if let detail {
                Text(detail).font(.deck(.subheadline)).foregroundStyle(DeckTheme.muted)
                    .lineLimit(1)
            }
            if chevron {
                Image(systemName: "chevron.down").font(.system(size: 11, weight: .semibold))
                    .foregroundStyle(DeckTheme.muted).accessibilityHidden(true)
            }
        }
        .padding(.horizontal, chevron ? 16 : 18)
        .frame(minHeight: 44)
        .glass(Capsule())
        .contentShape(Capsule())
        .dynamicTypeSize(...DynamicTypeSize.xxxLarge)
    }
}

/// Dims while pressed and keeps its colours when disabled, for controls whose look
/// already says what they do.
struct PressDimStyle: ButtonStyle {
    func makeBody(configuration: Configuration) -> some View {
        configuration.label.opacity(configuration.isPressed ? 0.8 : 1)
    }
}

/// The floating row at the top of a screen: the menu at the leading edge, the
/// title pill between, and up to two actions at the trailing edge. `below` holds
/// anything the chrome carries under that row, such as the chat's instrument strip.
///
/// The closed Duo keeps a band at its side for the clock and camera. The buttons stand
/// in it, under the status area, where the system puts its own, and the row keeps the title.
struct ScreenChrome<Trailing: View, Below: View>: View {
    /// Where the system's Back control sits in the band, and the pitch of the items under
    /// it. The open screen's status area is shorter than the cover's.
    private var railTop: CGFloat { pane == .detail ? 120 : 174 }
    private static var railPitch: CGFloat { 60 }

    @Environment(\.deckPane) private var pane
    @Environment(\.deckRail) private var rail
    let title: ScreenTitlePill
    @ViewBuilder var trailing: Trailing
    @ViewBuilder var below: Below

    init(title: ScreenTitlePill, @ViewBuilder trailing: () -> Trailing, @ViewBuilder below: () -> Below) {
        self.title = title
        self.trailing = trailing()
        self.below = below()
    }

    var body: some View {
        VStack(spacing: 10) {
            if rail > 0 {
                title.frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
            } else {
                HStack(alignment: .center, spacing: 8) {
                    if pane != .detail { MenuButton() }
                    Spacer(minLength: pane == .detail ? 0 : 4)
                    title.layoutPriority(1)
                    Spacer(minLength: 4)
                    HStack(spacing: 8) { trailing }
                }
                .frame(minHeight: 44)
            }
            below
        }
        .padding(.horizontal, 16).padding(.top, 4).padding(.bottom, 12)
        // The same measure as the content column, so on an iPad the chrome sits over it.
        .frame(maxWidth: 792)
        .frame(maxWidth: .infinity)
        .contentShape(Rectangle())
        .background(alignment: .top) {
            // Solid over the status bar and the whole chrome, however tall the strip
            // makes it, then fading over 28 points into the content scrolling beneath.
            VStack(spacing: 0) {
                DeckTheme.background
                LinearGradient(colors: [DeckTheme.background, DeckTheme.background.opacity(0)],
                               startPoint: .top, endPoint: .bottom)
                    .frame(height: 28)
            }
            .padding(.bottom, -28)
            .ignoresSafeArea(edges: .top)
            .allowsHitTesting(false)
        }
        .overlay(alignment: .topTrailing) {
            if rail > 0 {
                VStack(spacing: Self.railPitch - 44) {
                    if pane != .detail { MenuButton() }
                    trailing
                }
                .frame(width: rail)
                .fixedSize()
                .offset(x: rail)
                .padding(.top, railTop)
                .ignoresSafeArea(edges: .top)
            }
        }
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("screen-chrome")
    }
}

extension ScreenChrome where Trailing == EmptyView, Below == EmptyView {
    init(title: ScreenTitlePill) {
        self.init(title: title, trailing: { EmptyView() }, below: { EmptyView() })
    }
}

extension ScreenChrome where Below == EmptyView {
    init(title: ScreenTitlePill, @ViewBuilder trailing: () -> Trailing) {
        self.init(title: title, trailing: trailing, below: { EmptyView() })
    }
}

/// Lays the chrome over the top of a scrolling screen and keeps the scroll content
/// clear of it, so the content scrolls beneath the chrome's fade rather than
/// starting below it. Apply to the root of a destination.
struct ChromeScaffold<Chrome: View>: ViewModifier {
    let chrome: Chrome
    @State private var height: CGFloat = 0

    func body(content: Content) -> some View {
        content
            .contentMargins(.top, height, for: .scrollContent)
            .overlay(alignment: .top) {
                // The chrome keeps its own height whatever the screen proposes, so the
                // margin it sets can never feed back into it.
                chrome
                    .fixedSize(horizontal: false, vertical: true)
                    .onGeometryChange(for: CGFloat.self) { $0.size.height } action: { height = $0 }
                    .accessibilitySortPriority(1)
            }
            .toolbar(.hidden, for: .navigationBar)
    }
}

extension View {
    func screenChrome<Chrome: View>(@ViewBuilder _ chrome: () -> Chrome) -> some View {
        modifier(ChromeScaffold(chrome: chrome()))
    }
}

/// The 7-point signal dot that breathes while something generates. Under Reduce
/// Motion it holds still.
struct BreathingMark: View {
    var diameter: CGFloat = 7
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var dimmed = false

    var body: some View {
        Circle().fill(DeckTheme.accent)
            .frame(width: diameter, height: diameter)
            .opacity(dimmed ? 0.55 : 1)
            .onAppear {
                guard !reduceMotion else { return }
                withAnimation(.easeInOut(duration: 1.2).repeatForever(autoreverses: true)) { dimmed = true }
            }
            .accessibilityHidden(true)
    }
}

/// A destination's section heading: the title and a muted detail on one baseline,
/// inset 4 points so it aligns with the group's text below.
struct ScreenSection<Detail: View>: View {
    let title: String
    @ViewBuilder var detail: Detail

    init(_ title: String, @ViewBuilder detail: () -> Detail) {
        self.title = title
        self.detail = detail()
    }

    var body: some View {
        ViewThatFits(in: .horizontal) {
            HStack(alignment: .firstTextBaseline, spacing: 12) {
                heading
                Spacer(minLength: 0)
                detail
            }
            VStack(alignment: .leading, spacing: 3) {
                heading
                detail
            }
        }
        .padding(.horizontal, 4)
    }

    private var heading: some View {
        Text(title).font(.deck(.subheadline, .semibold)).foregroundStyle(DeckTheme.text)
            .fixedSize(horizontal: false, vertical: true)
            .accessibilityAddTraits(.isHeader)
    }
}

extension ScreenSection where Detail == Text {
    init(_ title: String, detail: String) {
        self.init(title) { Text(detail).font(.deck(.footnote)).foregroundStyle(DeckTheme.muted) }
    }
}
