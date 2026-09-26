import SwiftUI

@main
struct OwnlightApp: App {
    @State private var store = DeckStore()

    init() { DeckTheme.applyChrome() }

    var body: some Scene {
        WindowGroup {
            Group {
                #if DEBUG
                if ProcessInfo.processInfo.arguments.contains("--gallery") { InstrumentGallery() } else { AppRootView() }
                #else
                AppRootView()
                #endif
            }
                .environment(store)
                .tint(DeckTheme.accent)
                .foregroundStyle(DeckTheme.text)
                // The instrument panel is one dark ramp, as on the web.
                .preferredColorScheme(.dark)
                .modifier(UITestTextSize())
        }
    }
}

/// The text size the UI tests and screenshots ask for. The window's trait carries
/// it into every sheet and pushed screen, which a view modifier alone would not.
private struct UITestTextSize: ViewModifier {
    func body(content: Content) -> some View {
        #if DEBUG
        if ProcessInfo.processInfo.arguments.contains("--large-text") {
            content.dynamicTypeSize(.accessibility3).background(WindowTextSize(category: .accessibilityExtraLarge))
        } else if ProcessInfo.processInfo.arguments.contains("--small-text") {
            content.dynamicTypeSize(.xSmall).background(WindowTextSize(category: .extraSmall))
        } else { content }
        #else
        content
        #endif
    }
}

#if DEBUG
private struct WindowTextSize: UIViewRepresentable {
    let category: UIContentSizeCategory

    func makeUIView(context: Context) -> TraitSettingView { TraitSettingView(category: category) }
    func updateUIView(_ view: TraitSettingView, context: Context) {}

    final class TraitSettingView: UIView {
        let category: UIContentSizeCategory
        init(category: UIContentSizeCategory) {
            self.category = category
            super.init(frame: .zero)
            isUserInteractionEnabled = false
        }
        required init?(coder: NSCoder) { nil }
        override func didMoveToWindow() {
            super.didMoveToWindow()
            window?.traitOverrides.preferredContentSizeCategory = category
        }
    }
}
#endif

/// Chat is the home screen; the menu sheet reaches every other destination. There
/// is no tab bar: each destination fills the screen under its own floating chrome.
struct AppRootView: View {
    @Environment(DeckStore.self) private var store
    @Environment(\.scenePhase) private var scenePhase
    @Environment(\.verticalSizeClass) private var verticalSize
    @State private var operationNotices = OperationNotices()
    /// A failed operation's notice stays until it is dismissed.
    @State private var failureNotice: String?

    var body: some View {
        @Bindable var store = store
        Group {
            if store.isConnected {
                VStack(spacing: 0) {
                    if !(verticalSize == .compact && store.isComposing) {
                        if !store.isReachable { connectionBanner }
                        if let notice = store.notice { noticeBanner(notice) }
                        if let loading = store.state?.loading { ModelLoadStrip(progress: loading) }
                    }
                    destinations
                }
                .background(DeckTheme.background)
                .sheet(isPresented: $store.menuPresented) {
                    MenuSheet().deckSheet().modifier(UITestTextSize())
                }
            } else {
                ConnectionView(isSheet: false)
            }
        }
        // Attached outside the connected branch so a workspace change cannot leave
        // the question on screen with nothing listening for the answer.
        .modelMemorySheet(store.memory)
        .task { await store.bootstrap() }
        .task(id: "\(scenePhase)-\(store.isConnected)-\(store.isDemo)") {
            guard scenePhase == .active, store.isConnected else { return }
            while !Task.isCancelled {
                await store.refresh()
                // Anything in flight polls faster so the live numbers keep moving.
                do { try await Task.sleep(for: .seconds(store.requestsInFlight || store.state?.loading != nil ? 1 : 5)) }
                catch { return }
            }
        }
        .onChange(of: scenePhase) { _, phase in
            if phase == .active || phase == .background {
                store.loadingActivity.setAppInBackground(phase == .background) { await store.refresh() }
            }
        }
        .onChange(of: store.state?.operations, initial: true) { _, _ in
            guard let state = store.state,
                  let notice = operationNotices.notice(for: state, workspace: store.api.map { ObjectIdentifier($0) }) else { return }
            failureNotice = notice.failed ? notice.message : nil
            store.notice = notice.message
        }
        .alert("The operation did not finish", isPresented: Binding(get: { store.errorMessage != nil }, set: { if !$0 { store.clearError() } })) {
            Button("Close") { store.clearError() }
        } message: { Text(store.errorMessage ?? "Refresh and check the current status before trying again.") }
        .overlay {
            if scenePhase != .active && !store.isDemo {
                ZStack {
                    DeckTheme.background.ignoresSafeArea()
                    VStack(spacing: 18) {
                        BrandMark().frame(width: 44, height: 44)
                        Text(Brand.name).font(.deck(.title2, .semibold))
                    }
                }.accessibilityHidden(true)
            }
        }
    }

    /// Chat stays alive underneath whichever destination the menu opened, so a draft
    /// and a scrolled thread survive a visit to Library or Machines.
    private var destinations: some View {
        let chat = store.selectedTab == .chat
        return ZStack {
            ChatView()
                .opacity(chat ? 1 : 0)
                .allowsHitTesting(chat)
                .accessibilityHidden(!chat)
            if !chat { destination(store.selectedTab) }
        }
        .overlay(alignment: .leading) {
            // Chat has nothing to go back to, so a swipe in from its leading edge opens
            // the menu, the way the conversations are reached in other chat apps. The
            // composer's foot is left to the composer.
            if chat {
                Color.clear
                    .frame(width: 14)
                    .contentShape(Rectangle())
                    .gesture(DragGesture(minimumDistance: 12).onEnded { drag in
                        if drag.translation.width > 60, abs(drag.translation.height) < drag.translation.width {
                            store.menuPresented = true
                        }
                    })
                    .padding(.top, 120).padding(.bottom, 110)
                    .accessibilityHidden(true)
            }
        }
        .sensoryFeedback(.impact(weight: .light), trigger: store.state?.loading?.model) { old, new in old != nil && new == nil }
        .id(store.api.map { ObjectIdentifier($0) })
    }

    @ViewBuilder private func destination(_ tab: DeckTab) -> some View {
        switch tab {
        case .chat: EmptyView()
        case .tasks: TasksView()
        case .library: LibraryView()
        case .machines: MachinesView()
        case .discover: DiscoverView()
        case .activity: ActivityView()
        case .studio: ImagesView()
        case .images: ImagesView()
        }
    }

    /// The saved state is still shown while the server does not answer.
    private var connectionBanner: some View {
        HStack(alignment: .center, spacing: 10) {
            StateMark(.unavailable).centredOnCapitals(of: .footnote)
            Text(store.connectionProblem ?? "Connection unavailable. Showing saved state.")
                .font(.deck(.footnote)).foregroundStyle(DeckTheme.text)
                .fixedSize(horizontal: false, vertical: true)
                .padding(.vertical, 10)
            Spacer(minLength: 0)
            Button { Task { await store.refresh() } } label: {
                Image(systemName: "arrow.clockwise").font(.system(size: 15, weight: .medium)).frame(width: 44, height: 44)
            }
            .tint(DeckTheme.accent)
            .accessibilityLabel("Retry connection")
        }
        .padding(.leading, 16).padding(.trailing, 2)
        .background(DeckTheme.surface, in: RoundedRectangle(cornerRadius: DeckTheme.groupRadius, style: .continuous))
        .padding(.horizontal, 16).padding(.top, 4).padding(.bottom, 6)
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("connection-banner")
    }

    private func noticeBanner(_ notice: String) -> some View {
        let failed = notice == failureNotice
        return HStack(alignment: .center, spacing: 10) {
            Image(systemName: failed ? "exclamationmark.circle" : "info.circle")
                .foregroundStyle(failed ? DeckTheme.error : DeckTheme.muted)
                .accessibilityHidden(true)
            Text(notice).font(.deck(.footnote)).foregroundStyle(DeckTheme.text)
                .fixedSize(horizontal: false, vertical: true)
                .padding(.vertical, 10)
            Spacer(minLength: 0)
            Button { store.notice = nil } label: {
                Image(systemName: "xmark").font(.system(size: 13, weight: .semibold)).foregroundStyle(DeckTheme.muted)
                    .frame(width: 44, height: 44)
            }.accessibilityLabel("Dismiss update")
        }
        .padding(.leading, 14).padding(.trailing, 2)
        .background(DeckTheme.surface, in: RoundedRectangle(cornerRadius: DeckTheme.groupRadius, style: .continuous))
        .padding(.horizontal, 16).padding(.top, 4).padding(.bottom, 6)
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("notice-banner")
        .task(id: notice) {
            guard !failed else { return }
            try? await Task.sleep(for: .seconds(5))
            if store.notice == notice { store.notice = nil }
        }
    }
}

/// Mirrors the web client's operation watch in components/deck.tsx. Each load,
/// unload or profile operation is noticed once, when it stops running. One that
/// finished 20 seconds or more before the server's clock is skipped, except a
/// failure first seen after the workspace's first snapshot, which shows whatever
/// its age.
struct OperationNotices {
    struct Notice: Equatable {
        var message: String
        var failed: Bool
    }

    private var workspace: ObjectIdentifier?
    private var seen: Set<String> = []
    private var seeded = false

    /// A new workspace starts a new watch. When several operations finish in one
    /// snapshot the last one read is shown, as on the web.
    mutating func notice(for state: DeckState, workspace: ObjectIdentifier?) -> Notice? {
        if workspace != self.workspace { self = OperationNotices(workspace: workspace) }
        var latest: Notice?
        for operation in state.operations where !["queued", "running"].contains(operation.status) && !seen.contains(operation.id) {
            seen.insert(operation.id)
            let stale = state.serverTime - (operation.completedAt ?? 0) >= 20
            let error = operation.error.flatMap { $0.isEmpty ? nil : $0 }
            let failed = error != nil || operation.status == "failed"
            if failed ? stale && !seeded : stale { continue }
            latest = failed
                ? Notice(message: error ?? "The model operation did not finish. Check Machines, Model operations, before trying again.", failed: true)
                : Notice(message: Self.completed(operation.kind), failed: false)
        }
        seeded = true
        return latest
    }

    private init(workspace: ObjectIdentifier?) { self.workspace = workspace }
    init() {}

    private static func completed(_ kind: String) -> String {
        switch kind {
        case "load": return "Model loaded and ready."
        case "configure": return "Runtime profile created."
        case "unload": return "Models unloaded."
        default: return "Library updated."
        }
    }
}

/// The web's load banner: the model that is loading, how long it has taken beside
/// the time loads usually take, and an estimated meter.
private struct ModelLoadStrip: View {
    @Environment(DeckStore.self) private var store
    let progress: LoadProgress

    private var title: String {
        guard let model = store.models.first(where: { $0.id == progress.model }) else { return "Loading \(progress.model)" }
        return "Loading \(store.fleet.modelTitle(model)) on \(store.fleet.modelMachine(model))"
    }
    private var fraction: Double { min(1, max(0, progress.fraction)) }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            ViewThatFits(in: .horizontal) {
                HStack(alignment: .firstTextBaseline, spacing: 12) {
                    titleText
                    Spacer(minLength: 8)
                    timing
                }
                VStack(alignment: .leading, spacing: 2) {
                    titleText
                    timing
                }
            }
            DeckMeter(fraction: fraction, live: true)
                .accessibilityLabel("Estimated model loading progress")
                .accessibilityValue(LiveMetrics.percent(fraction * 100))
        }
        .padding(.horizontal, 16).padding(.vertical, 12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(DeckTheme.surface, in: RoundedRectangle(cornerRadius: DeckTheme.groupRadius, style: .continuous))
        .padding(.horizontal, 16).padding(.top, 4).padding(.bottom, 6)
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("load-strip")
    }

    private var titleText: some View {
        Text(title).font(.deck(.callout, .semibold)).fixedSize(horizontal: false, vertical: true)
    }

    private var timing: some View {
        Text("\(DeckFormat.duration(progress.elapsedSeconds * 1000)) elapsed · about \(DeckFormat.duration(progress.typicalSeconds * 1000))")
            .font(.deckMono(.caption)).foregroundStyle(DeckTheme.muted)
            .fixedSize(horizontal: false, vertical: true)
    }
}

/// Ownlight's open O, using the same geometry as the app icon and web mark.
struct BrandMark: View {
    var body: some View {
        Canvas { context, canvas in
            let unit = min(canvas.width, canvas.height) / 76
            let transform = CGAffineTransform(
                a: unit, b: 0, c: 0, d: unit,
                tx: (canvas.width - 76 * unit) / 2 - 12 * unit,
                ty: (canvas.height - 76 * unit) / 2 - 12 * unit)
            func segment(_ start: Double, _ end: Double) -> Path {
                var path = Path()
                let center = CGPoint(x: 50, y: 50)
                path.addArc(center: center, radius: 34,
                            startAngle: .degrees(start), endAngle: .degrees(end), clockwise: false)
                let angle = end * .pi / 180
                path.addLine(to: CGPoint(x: 50 + 23 * cos(angle), y: 50 + 23 * sin(angle)))
                path.addArc(center: center, radius: 23,
                            startAngle: .degrees(end), endAngle: .degrees(start), clockwise: true)
                path.closeSubpath()
                return path.applying(transform)
            }
            context.fill(segment(-20, 280), with: .color(DeckTheme.text))
            context.fill(segment(286, 334), with: .color(DeckTheme.accent))
        }
        .aspectRatio(1, contentMode: .fit)
        .accessibilityHidden(true)
    }
}
