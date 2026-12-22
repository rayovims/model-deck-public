import SwiftUI

@main
struct ModelDeckApp: App {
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
    @State private var panes = PaneLayout()

    var body: some View {
        @Bindable var store = store
        Group {
            if store.isConnected {
                destinations
                .background(DeckTheme.background)
                .background {
                    // Measured apart from the keyboard, which must not fold the panes away.
                    Color.clear
                        .onGeometryChange(for: PaneLayout.self) { PaneLayout($0) } action: { panes = $0 }
                        .ignoresSafeArea(.keyboard)
                }
                // Chat stays alive under the other screens, and would keep its keyboard up over them.
                .onChange(of: store.selectedTab) { left, _ in
                    dismissKeyboard()
                    // In one column a screen left behind starts again at its list; beside
                    // its list, and across a fold, what was open stays open.
                    if !panes.isSplit { store.open.close(left) }
                }
                .onChange(of: panes.isSplit) { _, split in if split { store.menuPresented = false } }
                .sheet(isPresented: $store.menuPresented) {
                    MenuSheet().environment(\.deckRail, panes.rail).deckSheet().modifier(UITestTextSize())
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

    @ViewBuilder private var banners: some View {
        if !(verticalSize == .compact && store.isComposing) {
            if !store.isReachable { connectionBanner }
            if let notice = store.notice { noticeBanner(notice) }
            if let loading = store.state?.loading { ModelLoadStrip(progress: loading) }
        }
    }

    /// Chat stays alive underneath whichever destination is open, so a draft and a
    /// scrolled thread survive a visit to Library or Machines. A fold only moves these
    /// views: each keeps its place in the tree, and with it its scroll and its fields.
    private var destinations: some View {
        let chat = store.selectedTab == .chat
        let split = panes.isSplit
        // Create puts its form and its results in the two panes itself.
        let spans = [.images, .studio].contains(store.selectedTab)
        let detailShown = split && !chat && !spans && hasDetail
        let chatShown = split ? !detailShown && !spans : chat
        return VStack(spacing: 0) {
            if !split { banners }
            GeometryReader { area in
                ZStack(alignment: .topLeading) {
                    VStack(spacing: 0) {
                        if split && !spans { banners }
                        ZStack {
                            ChatView()
                                .opacity(chatShown ? 1 : 0)
                                .allowsHitTesting(chatShown)
                                .accessibilityHidden(!chatShown)
                            if detailShown { detail }
                        }
                    }
                    .environment(\.deckPane, split ? .detail : .single)
                    .padding(detailInsets(area.size))
                    if split || !chat {
                        Group {
                            if chat {
                                MenuSheet().background(DeckTheme.sheet)
                                    // The composer's keyboard is not the menu's to make room for.
                                    .ignoresSafeArea(.keyboard)
                            } else {
                                destination(store.selectedTab)
                            }
                        }
                        .environment(\.deckPane, split ? .list : .single)
                        .environment(\.deckRail, besideRail)
                        .padding(spans ? EdgeInsets() : listInsets(area.size))
                    }
                    if split { divider }
                }
            }
        }
        .environment(\.deckSplit, panes.split)
        .environment(\.deckRail, panes.rail)
        // Propped like a laptop, the keyboard lies on the lower half and covers only the list.
        .ignoresSafeArea(stacked ? .keyboard : [])
        .overlay(alignment: .leading) {
            // Chat has nothing to go back to, so a swipe in from its leading edge opens
            // the menu, the way the conversations are reached in other chat apps. The
            // composer's foot is left to the composer.
            if chat && !split {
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

    /// A list with a pane beside it stands clear of the band at the window's edge.
    private var besideRail: CGFloat {
        if case .beside = panes.split { return 0 }
        return panes.rail
    }

    private var stacked: Bool {
        if case .stacked = panes.split { return true }
        return false
    }

    private func detailInsets(_ size: CGSize) -> EdgeInsets {
        switch panes.split {
        case .none: return EdgeInsets()
        case .beside(_, let detail): return EdgeInsets(top: 0, leading: detail, bottom: 0, trailing: 0)
        case .stacked(let detail, _): return EdgeInsets(top: 0, leading: 0, bottom: max(0, size.height - detail), trailing: 0)
        }
    }

    private func listInsets(_ size: CGSize) -> EdgeInsets {
        switch panes.split {
        case .none: return EdgeInsets()
        case .beside(let list, _): return EdgeInsets(top: 0, leading: 0, bottom: 0, trailing: max(0, size.width - list))
        case .stacked(_, let list): return EdgeInsets(top: list, leading: 0, bottom: 0, trailing: 0)
        }
    }

    /// The seam between the panes, drawn along the fold where there is one.
    @ViewBuilder private var divider: some View {
        switch panes.split {
        case .none: EmptyView()
        case .beside(let list, let detail):
            Rectangle().fill(DeckTheme.border).frame(width: 1)
                .offset(x: (list + detail) / 2)
                .ignoresSafeArea().accessibilityHidden(true)
        case .stacked(let detail, let list):
            Rectangle().fill(DeckTheme.border).frame(height: 1)
                .offset(y: (list + detail) / 2)
                .ignoresSafeArea(edges: .horizontal).accessibilityHidden(true)
        }
    }

    // MARK: The opened pane

    private var hasDetail: Bool {
        switch store.selectedTab {
        case .chat, .images, .studio: return false
        case .tasks: return store.shownTask != nil
        case .library: return store.shownLibraryItem != nil
        case .machines: return store.shownMachineSection != nil
        case .discover: return store.shownRepository != nil
        case .activity: return store.shownRequest != nil
        }
    }

    /// What the list beside it has open. Until something is, the row the owner most
    /// likely wants; with nothing to open at all, the conversation keeps the pane.
    private var detail: some View {
        NavigationStack {
            switch store.selectedTab {
            case .chat, .images, .studio: EmptyView()
            case .tasks: if let id = store.shownTask { TaskDestination(id: id).id(id) }
            case .library: if let item = store.shownLibraryItem { LibraryDestination(item: item).id(item) }
            case .machines: if let section = store.shownMachineSection { MachineSectionDetail(section: section).id(section.id) }
            case .discover: if let id = store.shownRepository { RepositoryDestination(id: id).id(id) }
            case .activity: if let trace = store.shownRequest { RequestDetailView(trace: trace).id(trace.id) }
            }
        }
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
