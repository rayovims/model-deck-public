import SwiftUI
import XCTest
@testable import ModelDeck

/// Where the window divides in each posture, and what stays open across a fold.
final class PaneTests: XCTestCase {
    private func layout(_ width: CGFloat, _ height: CGFloat, trailing: CGFloat = 0,
                        fold: CGRect? = nil, folded: Bool = false) -> PaneLayout {
        PaneLayout(size: CGSize(width: width, height: height),
                   insets: EdgeInsets(top: 0, leading: 0, bottom: 0, trailing: trailing), fold: fold, folded: folded)
    }

    func testTheClosedDuoIsOneColumnBesideItsBand() {
        let closed = layout(382, 644, trailing: 84)
        XCTAssertFalse(closed.isSplit)
        XCTAssertEqual(closed.rail, 84)
    }

    func testTheOpenDuoDividesAtItsCrease() {
        let crease = CGRect(x: 456, y: 0, width: 39, height: 669)
        let open = layout(867, 645, trailing: 84, fold: crease)
        XCTAssertEqual(open.split, .beside(list: 456, detail: 495), "Nothing is drawn between the crease's edges")
        XCTAssertEqual(open.rail, 84)
        XCTAssertEqual(layout(867, 645, trailing: 84, fold: crease, folded: true).split, open.split,
                       "Folding part way does not move the panes")
    }

    func testProppedLikeALaptopTheOpenedThingStandsAboveTheCrease() {
        let crease = CGRect(x: 0, y: 456, width: 669, height: 39)
        XCTAssertEqual(layout(669, 951, fold: crease, folded: true).split, .stacked(detail: 456, list: 495))
        guard case .beside = layout(669, 951, fold: crease).split else {
            return XCTFail("Lying flat, a crease across the page does not divide it")
        }
    }

    func testAnIPadDividesWithoutACrease() {
        XCTAssertEqual(layout(744, 1089).split, .beside(list: 342, detail: 342))
        XCTAssertEqual(layout(1366, 980).split, .beside(list: 380, detail: 380), "The list stops at a reading width")
    }

    func testAPhoneIsOneColumnInBothOrientations() {
        XCTAssertFalse(layout(402, 778).isSplit)
        XCTAssertFalse(layout(750, 381).isSplit, "Landscape is wide enough but too short")
        XCTAssertEqual(layout(750, 381).rail, 0)
    }

    @MainActor func testASelectionShowsInTheOtherPaneRatherThanOnTheListsOwnStack() {
        let store = DeckStore()
        store.open.library = [.model("demo-qwen-32b")]
        XCTAssertEqual(store.path(\.library, in: .single).wrappedValue, [.model("demo-qwen-32b")])
        let split = store.path(\.library, in: .list)
        XCTAssertEqual(split.wrappedValue, [])
        split.wrappedValue = []
        XCTAssertEqual(store.open.library, [.model("demo-qwen-32b")], "Unfolding must not clear what was open")
        store.path(\.library, in: .single).wrappedValue = []
        XCTAssertEqual(store.open.library, [], "Back on one column closes it")
    }

    func testClosingADestinationKeepsItsDraftsAndTheOthers() {
        var open = OpenDetails()
        open.task = ["task-1"]
        open.taskDrafts = ["task-1": "Also update the footer"]
        open.library = [.model("demo-qwen-32b")]
        open.close(.tasks)
        XCTAssertEqual(open.task, [])
        XCTAssertEqual(open.taskDrafts["task-1"], "Also update the footer")
        XCTAssertEqual(open.library, [.model("demo-qwen-32b")])
    }
}
