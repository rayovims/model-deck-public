import XCTest

final class SafariKeyboardTests: XCTestCase {
    @MainActor
    func testComposerWithSoftwareKeyboard() throws {
        continueAfterFailure = false
        executionTimeAllowance = 90
        let safari = XCUIApplication(bundleIdentifier: "com.apple.mobilesafari")
        let device = XCUIDevice.shared
        let originalOrientation = device.orientation
        defer { device.orientation = originalOrientation }
        device.orientation = .portrait
        let value = ProcessInfo.processInfo.environment["MODEL_DECK_TEST_URL"] ?? "http://localhost:4311/?view=chat"
        guard let url = URL(string: value) else { XCTFail("Invalid MODEL_DECK_TEST_URL"); return }
        safari.terminate()
        safari.open(url)
        XCTAssertTrue(safari.wait(for: .runningForeground, timeout: 15))
        let composer = safari.textViews["Message your model"].firstMatch
        XCTAssertTrue(composer.waitForExistence(timeout: 20), safari.debugDescription)
        let initial = XCTAttachment(screenshot: XCUIScreen.main.screenshot())
        initial.name = "before-keyboard"; initial.lifetime = .keepAlways; add(initial)
        composer.tap()
        let keyboard = safari.keyboards.firstMatch
        let appeared = keyboard.waitForExistence(timeout: 10)
        let focused = XCTAttachment(screenshot: XCUIScreen.main.screenshot())
        focused.name = "after-composer-tap"; focused.lifetime = .keepAlways; add(focused)
        XCTAssertTrue(appeared, "Software keyboard did not appear. This runner does not change Simulator keyboard settings.")
        composer.typeText("Model Deck keyboard layout diagnostic")
        XCTAssertTrue((composer.value as? String)?.contains("keyboard layout diagnostic") == true)
        try checkGeometry(safari, composer, keyboard, name: "portrait-keyboard")
        device.orientation = .landscapeLeft
        XCTAssertTrue(keyboard.waitForExistence(timeout: 5))
        try checkGeometry(safari, composer, keyboard, name: "landscape-keyboard")
        safari.buttons["Done"].firstMatch.tap()
        XCTAssertTrue(keyboard.waitForNonExistence(timeout: 5))
        let libraryTab = safari.buttons["Library"].firstMatch
        XCTAssertTrue(libraryTab.waitForExistence(timeout: 5))
        XCTAssertTrue(libraryTab.isHittable)
        XCTAssertTrue(safari.buttons["New conversation"].firstMatch.isHittable)
        device.orientation = .portrait
        libraryTab.tap()
        XCTAssertTrue(composer.waitForNonExistence(timeout: 5))
        let settings = safari.buttons["Settings for Diagnostic model"].firstMatch
        XCTAssertTrue(settings.waitForExistence(timeout: 5))
        settings.tap()
        XCTAssertTrue(safari.buttons["Save model defaults"].firstMatch.waitForExistence(timeout: 5))
        let mobileSettings = XCTAttachment(screenshot: XCUIScreen.main.screenshot())
        mobileSettings.name = "native-model-settings"; mobileSettings.lifetime = .keepAlways; add(mobileSettings)
        safari.buttons["Close"].firstMatch.tap()
        safari.buttons["Developer"].firstMatch.tap()
        safari.buttons["Connect an app"].firstMatch.tap()
        let openCodeTab = safari.descendants(matching: .any)["OpenCode"].firstMatch
        XCTAssertTrue(openCodeTab.waitForExistence(timeout: 5))
        openCodeTab.tap()
        let copy = safari.buttons["Copy OpenCode model"].firstMatch
        XCTAssertTrue(copy.waitForExistence(timeout: 5))
        if !copy.isHittable { safari.swipeUp() }
        XCTAssertTrue(copy.isHittable)
        copy.tap()
        // The button keeps its accessible action name after copying. Validate
        // the resulting Simulator clipboard with simctl pbpaste after the run.
        let connection = XCTAttachment(screenshot: XCUIScreen.main.screenshot())
        connection.name = "native-opencode"; connection.lifetime = .keepAlways; add(connection)
        // No return key, Send tap, or inference request is made.
    }

    @MainActor
    private func checkGeometry(_ safari: XCUIApplication, _ composer: XCUIElement, _ keyboard: XCUIElement, name: String) throws {
        var lastFrames = ""
        var unchangedSince = Date()
        let stable = NSPredicate { _, _ in
            let send = safari.buttons["Send message"].firstMatch
            let done = safari.buttons["Done"].firstMatch
            let main = safari.otherElements["main"].firstMatch
            let frames = "\(composer.frame);\(send.frame);\(keyboard.frame);\(done.frame)"
            if frames != lastFrames { lastFrames = frames; unchangedSince = Date(); return false }
            let limit = min(keyboard.frame.minY, done.exists ? done.frame.minY : keyboard.frame.minY, main.frame.maxY)
            return main.exists && Date().timeIntervalSince(unchangedSince) >= 1.5 && composer.frame.minY >= main.frame.minY - 1 && send.frame.minY >= main.frame.minY - 1 && composer.frame.maxY <= limit + 1 && composer.frame.width > 40 && send.frame.maxY <= limit + 1
        }
        let wait = XCTNSPredicateExpectation(predicate: stable, object: nil)
        let outcome = XCTWaiter.wait(for: [wait], timeout: 10)
        let shot = XCTAttachment(screenshot: XCUIScreen.main.screenshot())
        shot.name = name
        shot.lifetime = .keepAlways
        add(shot)
        let tree = XCTAttachment(string: safari.debugDescription)
        tree.name = "\(name)-accessibility"
        tree.lifetime = .keepAlways
        add(tree)
        XCTAssertEqual(outcome, .completed, "Composer overlaps software keyboard. Composer=\(composer.frame); keyboard=\(keyboard.frame)")
        XCTAssertTrue(composer.isHittable, "Composer is not reachable above keyboard")
        let send = safari.buttons["Send message"].firstMatch
        XCTAssertTrue(send.isHittable, "Send must stay reachable with the keyboard open")
        XCTAssertLessThanOrEqual(send.frame.maxY, keyboard.frame.minY + 3)
    }
}
