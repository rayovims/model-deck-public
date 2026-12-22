import SwiftUI

/// How the window divides. One column on a phone and on the closed Duo; on an open
/// Duo and an iPad the list stands beside what it opened. Propped like a laptop, the
/// opened thing takes the half above the fold and the list the half below it.
struct PaneLayout: Equatable {
    enum Split: Equatable {
        case none
        /// The list's trailing edge and the opened pane's leading edge, from the leading side.
        case beside(list: CGFloat, detail: CGFloat)
        /// The opened pane's bottom edge and the list's top edge, from the top.
        case stacked(detail: CGFloat, list: CGFloat)
    }

    var split: Split = .none
    /// The band the closed Duo keeps at one side for its clock, camera and controls.
    var rail: CGFloat = 0

    var isSplit: Bool { split != .none }

    init() {}

    /// `fold` is the crease in the same coordinates as `size`; `folded` is true while
    /// the phone is part open, when nothing can cross it.
    init(size: CGSize, insets: EdgeInsets, fold: CGRect?, folded: Bool) {
        if insets.trailing - insets.leading >= 48 { rail = insets.trailing }
        guard size.width >= 640, size.height >= 500 else { return }
        if let fold, fold.height > fold.width, fold.minX > 280, fold.maxX < size.width - 280 {
            split = .beside(list: fold.minX, detail: fold.maxX)
        } else if let fold, folded, fold.width > fold.height, fold.minY > 240, fold.maxY < size.height - 240 {
            split = .stacked(detail: fold.minY, list: fold.maxY)
        } else {
            let list = min(380, max(320, size.width * 0.46)).rounded()
            split = .beside(list: list, detail: list)
        }
    }

    @MainActor init(_ proxy: GeometryProxy) {
        var fold: CGRect?
        var folded = false
        if #available(iOS 27.1, *) {
            let regions = proxy.reservedRegions(kind: .division, options: .includeInactive)
            fold = regions.first?.frame
            folded = regions.first?.isActive == true
        }
        self.init(size: proxy.size, insets: proxy.safeAreaInsets, fold: fold, folded: folded)
    }
}

/// Where a screen stands: alone, as the list beside what it opened, or as that opened thing.
enum DeckPane { case single, list, detail }

private struct DeckPaneKey: EnvironmentKey { static let defaultValue = DeckPane.single }
private struct DeckRailKey: EnvironmentKey { static let defaultValue: CGFloat = 0 }
private struct DeckSplitKey: EnvironmentKey { static let defaultValue = PaneLayout.Split.none }

extension EnvironmentValues {
    var deckPane: DeckPane {
        get { self[DeckPaneKey.self] }
        set { self[DeckPaneKey.self] = newValue }
    }
    var deckRail: CGFloat {
        get { self[DeckRailKey.self] }
        set { self[DeckRailKey.self] = newValue }
    }
    var deckSplit: PaneLayout.Split {
        get { self[DeckSplitKey.self] }
        set { self[DeckSplitKey.self] = newValue }
    }
}

/// What each destination has open. It lives in the store, not in the screens, so
/// folding the phone keeps the selection, the reading place and a half-written reply.
struct OpenDetails {
    enum LibraryItem: Hashable { case model(String), artifact(String) }

    var task: [String] = []
    var library: [LibraryItem] = []
    var machine: String?
    var request: [String] = []
    /// The opened request as its row showed it; one from an earlier session is nowhere else.
    var trace: RequestTrace?
    var repository: [String] = []
    /// The first search result, shown beside the results until another is opened.
    var foundRepository: String?
    var taskDrafts: [String: String] = [:]
    var places: [String: CGFloat] = [:]

    /// Puts a destination back at its list. The drafts stay.
    mutating func close(_ tab: DeckTab) {
        switch tab {
        case .tasks: task = []
        case .library: library = []
        case .discover: repository = []
        case .activity: request = []
        case .chat, .machines, .images, .studio: break
        }
    }
}

extension DeckStore {
    /// A navigation path that pushes only while the screen stands alone. In a split
    /// the same selection shows in the other pane, so the list's own stack stays empty.
    func path<Item: Hashable>(_ keyPath: WritableKeyPath<OpenDetails, [Item]>, in pane: DeckPane) -> Binding<[Item]> {
        Binding(get: { pane == .single ? self.open[keyPath: keyPath] : [] },
                set: { if pane == .single { self.open[keyPath: keyPath] = $0 } })
    }

    func openRequest(_ trace: RequestTrace) {
        open.trace = trace
        open.request = [trace.id]
    }

    /// What the other pane shows for each list: the selection, or the row the owner most
    /// likely wants until there is one.
    var shownTask: String? {
        guard let tasks = taskIndex?.tasks else { return nil }
        if let id = open.task.last { return id }
        return (tasks.first(where: TaskWords.needsOwner) ?? tasks.first { TaskWords.isActive($0.status) } ?? tasks.first)?.id
    }

    var shownLibraryItem: OpenDetails.LibraryItem? {
        switch open.library.last {
        case .model(let id) where models.contains { $0.id == id }: return .model(id)
        case .artifact(let id) where state?.artifacts.contains { $0.id == id } == true: return .artifact(id)
        default:
            let first = models.first { state?.running.contains($0.id) == true } ?? models.first
            return first.map { .model($0.id) }
        }
    }

    var shownMachineSection: FleetSection? {
        fleet.sections.first { $0.id == open.machine } ?? fleet.sections.first
    }

    var shownRequest: RequestTrace? {
        guard let id = open.request.last else { return traces.first }
        return traces.first { $0.id == id } ?? open.trace
    }

    var shownRepository: String? { open.repository.last ?? open.foundRepository }
}

/// Returns a scrolled detail to where the owner left it when a fold rebuilds it. Only
/// the owner's own scrolling is recorded, so the layout settling cannot overwrite it.
private struct KeepsPlace: ViewModifier {
    let id: String

    func body(content: Content) -> some View {
        if #available(iOS 18.0, *) { content.modifier(KeepsScrollPosition(id: id)) } else { content }
    }
}

@available(iOS 18.0, *)
private struct KeepsScrollPosition: ViewModifier {
    @Environment(DeckStore.self) private var store
    let id: String
    @State private var position = ScrollPosition(edge: .top)

    func body(content: Content) -> some View {
        content
            .scrollPosition($position)
            .onScrollPhaseChange { _, phase, context in
                if phase == .idle || phase == .decelerating {
                    store.open.places[id] = context.geometry.contentOffset.y + context.geometry.contentInsets.top
                }
            }
            .task(id: id) {
                guard let place = store.open.places[id], place > 1 else { return }
                position.scrollTo(y: place)
            }
    }
}

extension View {
    func keepsPlace(_ id: String) -> some View { modifier(KeepsPlace(id: id)) }

    /// The selection ground on the row whose detail stands in the other pane.
    func openedRow(_ opened: Bool) -> some View {
        background(opened ? DeckTheme.selection : Color.clear)
            .accessibilityAddTraits(opened ? .isSelected : [])
    }
}
