import XCTest

/// The app's --demo transport is an in-process fixture. These tests never authorize
/// a connection, load a DGX model, remove a real artifact, or perform live inference.
@MainActor
final class ModelDeckUITests: XCTestCase {
    private var app: XCUIApplication!
    /// Every destination the menu sheet reaches, in the order the sheet lists them.
    private let screens = ["chat", "tasks", "library", "machines", "discover", "activity"]

    override func setUpWithError() throws {
        continueAfterFailure = false
        XCUIDevice.shared.orientation = .landscapeRight
        XCUIDevice.shared.orientation = .portrait
    }

    override func tearDownWithError() throws {
        if let app {
            attachScreenshot("Final screen")
            app.terminate()
        }
        XCUIDevice.shared.orientation = .portrait
        app = nil
    }

    func testOnboardingRequiresAnOwnerKeyAndOffersDemo() {
        app = XCUIApplication()
        // The Debug bootstrap returns before Keychain reads for this argument.
        // No connection is attempted until the user supplies credentials.
        app.launchArguments = ["--ui-testing"]
        app.launch()
        forcePortrait()
        XCTAssertTrue(app.buttons["connect-server"].waitForExistence(timeout: 8))
        XCTAssertFalse(app.buttons["connect-server"].isEnabled)
        XCTAssertTrue(app.secureTextFields["owner-key"].exists)
        assertVisibleContentFits()
        attachScreenshot("Onboarding — private connection and demo")
        tap(app.buttons["explore-demo"])
        XCTAssertTrue(waitUntil(timeout: 10) { self.chrome.exists && self.isShowing("chat") },
            "The demo opens on Chat under its chrome")
        assertVisibleContentFits()
        attachScreenshot("Onboarding — entered isolated demo")
        openMenu()
        XCTAssertTrue(app.descendants(matching: .any)["demo-banner"].exists, "The menu's connection line says this is the demo")
        assertVisibleContentFits()
        attachScreenshot("Onboarding — the demo's menu")
    }

    func testMenuTilesReachEveryScreenAndTheConnectionSheet() {
        launch()
        for screen in screens {
            openScreen(screen)
            assertVisibleContentFits()
            attachScreenshot(screen.capitalized)
        }
        openConnectionSettings()
        assertVisibleContentFits()
        attachScreenshot("Connection settings")

        let install = "curl -fsS --create-dirs -o ~/.local/bin/model-deck https://demo.invalid/model-deck/cli && chmod +x ~/.local/bin/model-deck && "
        let command = app.descendants(matching: .any)["connection-launch-command"]
        let copyLaunch = app.buttons["connection-copy-launch"]
        tap(copyLaunch)
        XCTAssertTrue(command.label.hasSuffix(install + "~/.local/bin/model-deck launch claude --model demo-qwen-32b"),
            "Claude Code is the default app, and the command fetches the CLI from the demo gateway, got \(command.label)")
        XCTAssertTrue(waitUntil(timeout: 3) { copyLaunch.label.contains("Command copied") }, "The button reports the copy, got \(copyLaunch.label)")
        assertVisibleContentFits()
        attachScreenshot("Connection launch command for Claude Code")
        tap(app.buttons["connection-launch-app"])
        tap(app.buttons["Codex CLI"])
        XCTAssertTrue(waitUntil(timeout: 3) { command.label.hasSuffix("model-deck launch codex --model demo-qwen-32b") },
            "Choosing the app rewrites the command, got \(command.label)")
        XCTAssertTrue(copyLaunch.label.contains("Copy launch command"), "A new command resets the copy, got \(copyLaunch.label)")
        XCTAssertFalse(app.descendants(matching: .any)["connection-launch-no-tools"].exists, "A model with tool calling needs no warning")
        tap(app.buttons["connection-launch-model"])
        tap(app.buttons.matching(NSPredicate(format: "label BEGINSWITH 'DeepSeek'")).firstMatch)
        XCTAssertTrue(waitUntil(timeout: 3) { command.label.hasSuffix("model-deck launch codex --model demo-deepseek-reasoning") },
            "Choosing the model rewrites the command, got \(command.label)")
        XCTAssertTrue(app.descendants(matching: .any)["connection-launch-no-tools"].exists,
            "A model without tool calling says what the app cannot do with it")
        tap(copyLaunch)
        XCTAssertTrue(waitUntil(timeout: 3) { copyLaunch.label.contains("Command copied") })
        assertVisibleContentFits()
        attachScreenshot("Connection launch command copied")

        closeConnectionSettings()
        XCTAssertTrue(menuSheet.exists, "Closing Connection returns to the menu")
        closeMenu()
        XCTAssertTrue(waitUntil(timeout: 5) { self.chrome.exists && self.isShowing("activity") },
            "Closing the menu leaves the screen it was opened from")

        openScreen("chat")
        tap(chatInput)
        chatInput.press(forDuration: 1.1)
        let paste = app.menuItems["Paste"].waitForExistence(timeout: 2)
            ? app.menuItems["Paste"] : app.buttons["Paste"]
        tap(paste)
        XCTAssertEqual(chatInput.value as? String, install + "~/.local/bin/model-deck launch codex --model demo-deepseek-reasoning",
            "Paste returns the exact launch command")
    }

    func testLaunchSystemSwitchesTheCommandToWindowsPowerShell() {
        launch()
        openConnectionSettings()

        let unixInstall = "curl -fsS --create-dirs -o ~/.local/bin/model-deck https://demo.invalid/model-deck/cli && chmod +x ~/.local/bin/model-deck && "
        let windowsInstall = #"New-Item -ItemType Directory -Force $HOME\.model-deck | Out-Null; Invoke-WebRequest -UseBasicParsing https://demo.invalid/model-deck/cli -OutFile $HOME\.model-deck\model-deck.py; "#
        let windowsRerun = #"python $HOME\.model-deck\model-deck.py launch claude --model demo-qwen-32b"#
        let command = app.descendants(matching: .any)["connection-launch-command"]
        let copyLaunch = app.buttons["connection-copy-launch"]
        let system = app.buttons["connection-launch-system"]
        let rerunNote = app.staticTexts.matching(NSPredicate(format: "label BEGINSWITH 'After the first run'")).firstMatch

        tap(copyLaunch)
        XCTAssertTrue(command.label.hasSuffix(unixInstall + "~/.local/bin/model-deck launch claude --model demo-qwen-32b"),
            "Mac or Linux is the default system, got \(command.label)")
        XCTAssertTrue(waitUntil(timeout: 3) { copyLaunch.label.contains("Command copied") })
        attachScreenshot("Connection launch command for Mac or Linux")

        tap(system)
        tap(app.buttons["Windows"])
        XCTAssertTrue(waitUntil(timeout: 3) { command.label.hasSuffix(windowsInstall + windowsRerun) },
            "Windows rewrites the command for PowerShell, got \(command.label)")
        XCTAssertTrue(command.label.contains("PowerShell"), "The command says where to run it, got \(command.label)")
        XCTAssertTrue(copyLaunch.label.contains("Copy launch command"), "A new system resets the copy, got \(copyLaunch.label)")
        XCTAssertEqual(rerunNote.label, "After the first run, \(windowsRerun) starts it again without downloading.")
        assertVisibleContentFits()
        attachScreenshot("Connection launch command for Windows")

        tap(app.buttons["connection-launch-app"])
        tap(app.buttons["ChatGPT app"])
        XCTAssertTrue(waitUntil(timeout: 3) { command.label == "The ChatGPT app setup needs a Mac for now." },
            "Windows has no ChatGPT app command, got \(command.label)")
        XCTAssertFalse(copyLaunch.isEnabled, "There is no command to copy")
        XCTAssertFalse(rerunNote.exists, "There is no command to run again")
        XCTAssertTrue(app.staticTexts.matching(NSPredicate(format: "label BEGINSWITH 'To use this model in the ChatGPT app'")).firstMatch.exists,
            "The note says how to set up the ChatGPT app instead")
        assertVisibleContentFits()
        attachScreenshot("Connection launch on Windows for the ChatGPT app")

        tap(system)
        tap(app.buttons["Mac or Linux"])
        XCTAssertTrue(waitUntil(timeout: 3) { command.label.hasSuffix(unixInstall + "~/.local/bin/model-deck launch chatgpt --model demo-qwen-32b") },
            "Mac or Linux brings the ChatGPT app command back, got \(command.label)")
        XCTAssertTrue(copyLaunch.isEnabled)

        tap(system)
        tap(app.buttons["Windows"])
        tap(app.buttons["connection-launch-app"])
        tap(app.buttons["Claude Code"])
        tap(copyLaunch)
        XCTAssertTrue(waitUntil(timeout: 3) { copyLaunch.label.contains("Command copied") })
        closeConnectionSettings()
        closeMenu()
        tap(chatInput)
        chatInput.press(forDuration: 1.1)
        let paste = app.menuItems["Paste"].waitForExistence(timeout: 2)
            ? app.menuItems["Paste"] : app.buttons["Paste"]
        tap(paste)
        XCTAssertEqual(chatInput.value as? String, windowsInstall + windowsRerun, "Paste returns the exact Windows command")
    }

    func testServerServiceKeysSaveAndRemainConfiguredAtAccessibilityText() {
        launch(largeText: true)
        openConnectionSettings()
        assertVisibleContentFits()
        attachScreenshot("Accessibility text — Connection overview")

        let hubField = app.secureTextFields["huggingface-token"]
        focusConnectionField(hubField)
        hubField.typeText("hf_simulatorfixtureonly")
        XCTAssertTrue(app.keyboards.firstMatch.exists)
        app.toolbars.buttons["Done"].tap()
        tap(app.buttons["save-huggingface-token"])
        let hubStatus = app.staticTexts["huggingface-status"]
        XCTAssertTrue(waitUntil {
            self.app.alerts.firstMatch.exists || (hubStatus.exists && hubStatus.label.localizedCaseInsensitiveContains("saved"))
        })
        XCTAssertFalse(app.alerts.firstMatch.exists, "The fixture read token must be accepted without a validation alert")
        XCTAssertTrue(hubStatus.label.localizedCaseInsensitiveContains("saved"))
        XCTAssertTrue(app.buttons["save-huggingface-token"].isEnabled,
            "With a token saved, saving the cleared field removes it")
        assertVisibleContentFits()
        attachScreenshot("Accessibility text — Hugging Face token configured")

        let braveField = app.secureTextFields["brave-key"]
        focusConnectionField(braveField)
        braveField.typeText("brave_simulator_fixture_only")
        XCTAssertTrue(app.keyboards.firstMatch.exists)
        app.toolbars.buttons["Done"].tap()
        tap(app.buttons["save-brave-key"])
        let braveStatus = app.staticTexts["brave-status"]
        XCTAssertTrue(waitUntil {
            self.app.alerts.firstMatch.exists || (braveStatus.exists && braveStatus.label.localizedCaseInsensitiveContains("saved"))
        })
        XCTAssertFalse(app.alerts.firstMatch.exists, "The fixture search key must be accepted without a validation alert")
        XCTAssertTrue(braveStatus.label.localizedCaseInsensitiveContains("saved"))
        XCTAssertTrue(app.buttons["save-brave-key"].isEnabled,
            "With a key saved, saving the cleared field removes it")
        assertVisibleContentFits()
        attachScreenshot("Accessibility text — Brave Search key configured")
        app.swipeUp(velocity: .slow)
        assertVisibleContentFits()
        attachScreenshot("Accessibility text — Connection footer")

        closeConnectionSettings()
        openConnectionSettings()
        focusConnectionField(hubField)
        app.toolbars.buttons["Done"].tap()
        XCTAssertTrue(hubStatus.label.localizedCaseInsensitiveContains("saved"))
        focusConnectionField(braveField)
        app.toolbars.buttons["Done"].tap()
        XCTAssertTrue(braveStatus.label.localizedCaseInsensitiveContains("saved"))
        assertVisibleContentFits()
        attachScreenshot("Server credential statuses preserved after reopening")

        tap(app.buttons["save-brave-key"])
        XCTAssertTrue(waitUntil { braveStatus.label == "Search key needed" }, "Saving the empty field removes the search key")
        XCTAssertFalse(app.buttons["save-brave-key"].isEnabled, "With nothing saved, an empty field has nothing to save")
        tap(app.buttons["save-huggingface-token"])
        XCTAssertTrue(waitUntil { hubStatus.label == "Public models only" }, "Saving the empty field removes the read token")
        XCTAssertFalse(app.buttons["save-huggingface-token"].isEnabled)
        assertVisibleContentFits()
        attachScreenshot("Server credentials removed by saving empty fields")
    }

    func testChatUsesTheKeyboardAndReopensSavedConversation() {
        launch()
        let prompt = "A simulator-only conversation about clear interfaces."
        let input = chatInput
        tap(input)
        input.typeText(prompt)
        XCTAssertTrue(app.keyboards.firstMatch.waitForExistence(timeout: 5))
        assertInsideWindow(input)
        assertInsideWindow(app.buttons["send-message"])
        attachScreenshot("Chat — real keyboard and composer")
        tap(app.buttons["send-message"])
        XCTAssertTrue(app.buttons["stop-generation"].waitForExistence(timeout: 8))
        tap(app.buttons["dismiss-keyboard"])
        XCTAssertTrue(waitUntil(timeout: 20) { !self.app.buttons["stop-generation"].exists })
        assertCompletedResponseIsAboveComposer()
        attachScreenshot("Completed sample conversation")

        startNewConversation()
        XCTAssertTrue(waitUntil { !self.app.buttons["Copy response"].exists })
        openSavedConversation(savedConversation(containing: "A simulator-only conversation"))
        XCTAssertTrue(app.buttons["Copy response"].waitForExistence(timeout: 8))
        revealFully(app.staticTexts[prompt], missingAbove: true) { self.conversationViewport }
        assertVisibleContentFits()
        attachScreenshot("Conversation reopened from the menu")
    }

    func testAQueuedMessageWaitsThroughAStopAndSendsOnRequest() {
        launch()
        tap(chatInput)
        chatInput.typeText("UI test stop generation")
        tap(app.buttons["send-message"])
        let stop = app.buttons["stop-generation"]
        XCTAssertTrue(stop.waitForExistence(timeout: 8))
        tap(chatInput)
        chatInput.typeText("Queued follow-up")
        tap(app.buttons["queue-message"])
        let queued = app.descendants(matching: .any)["queued-message"]
        XCTAssertTrue(queued.waitForExistence(timeout: 5))
        XCTAssertTrue(app.staticTexts["Sends when this reply ends"].exists)
        XCTAssertFalse(app.buttons["send-queued"].exists, "A running reply sends the queue itself")
        attachScreenshot("Queued message while the reply runs")
        tap(stop)
        tap(app.buttons["dismiss-keyboard"])
        let sendQueued = app.buttons["send-queued"]
        XCTAssertTrue(sendQueued.waitForExistence(timeout: 8))
        XCTAssertTrue(app.staticTexts["Stopped"].exists)
        XCTAssertTrue(queued.exists, "A stopped reply holds the queued message")
        assertVisibleContentFits()
        attachScreenshot("Held queue after a stopped reply")
        tap(sendQueued)
        XCTAssertTrue(stop.waitForExistence(timeout: 8))
        XCTAssertFalse(queued.exists)
        XCTAssertTrue(app.staticTexts["Queued follow-up"].waitForExistence(timeout: 5))
        attachScreenshot("Queued message sent on request")
    }

    func testStopEndsTheFixtureRequestAndOffersRetry() {
        launch()
        tap(chatInput)
        chatInput.typeText("UI test stop generation")
        tap(app.buttons["send-message"])
        let stop = app.buttons["stop-generation"]
        XCTAssertTrue(stop.waitForExistence(timeout: 8))
        tap(stop)
        tap(app.buttons["dismiss-keyboard"])
        XCTAssertTrue(app.buttons["retry-response"].waitForExistence(timeout: 8))
        assertRetryIsAboveComposer()
        XCTAssertFalse(stop.exists)
        XCTAssertTrue(app.staticTexts["Stopped"].exists)
        attachScreenshot("Stopped response — retry remains available")
    }

    func testFailedResponseCanBeRetriedSuccessfully() {
        launch()
        tap(chatInput)
        chatInput.typeText("UI test retry response")
        tap(app.buttons["send-message"])
        tap(app.buttons["dismiss-keyboard"])
        let retry = app.buttons["retry-response"]
        XCTAssertTrue(retry.waitForExistence(timeout: 12))
        assertRetryIsAboveComposer()
        let interrupted = app.descendants(matching: .any).matching(NSPredicate(format: "label CONTAINS 'interrupted'")).firstMatch
        XCTAssertTrue(interrupted.exists, "The failed reply says it was interrupted")
        attachScreenshot("Fixture failure — recoverable error")
        tap(retry)
        XCTAssertTrue(app.buttons["stop-generation"].waitForExistence(timeout: 8))
        XCTAssertTrue(waitUntil(timeout: 20) { !self.app.buttons["stop-generation"].exists })
        assertCompletedResponseIsAboveComposer()
        XCTAssertFalse(interrupted.exists, "Successful retry replaces the failed response")
        XCTAssertTrue(retry.exists, "Retry stays available after any settled reply, as on the web")
        assertVisibleContentFits()
        attachScreenshot("Retried response succeeded")
    }

    func testEveryScreenFitsAccessibilityTextWithLongModelNames() {
        launch(scenario: "long-text", largeText: true)
        for screen in screens {
            openScreen(screen)
            if screen == "chat" { assertChatComposerIsUnobscured() }
            assertVisibleContentFits()
            attachScreenshot("Accessibility text — \(screen.capitalized)")
            if app.scrollViews.firstMatch.exists {
                app.scrollViews.firstMatch.swipeUp(velocity: .slow)
                assertVisibleContentFits()
                attachScreenshot("Accessibility text — \(screen.capitalized) scrolled")
            }
        }
        openMenu()
        assertVisibleContentFits()
        attachScreenshot("Accessibility text — Menu")
        openConnectionSettings()
        assertVisibleContentFits()
        attachScreenshot("Accessibility text — Connection")
    }

    func testLongNamesKeepEveryScreenReadable() {
        launch(scenario: "long-text")
        for screen in screens {
            openScreen(screen)
            assertVisibleContentFits()
            attachScreenshot("Long names — \(screen.capitalized)")
        }
    }

    func testMachinesListEachMachineWithMemoryLoadedModelsAndTheRegistryEntry() {
        launch(tab: "machines")
        XCTAssertTrue(app.staticTexts["DGX Spark pair"].waitForExistence(timeout: 8), "The pair leads, as the models use it")
        let sparkMemory = app.descendants(matching: .any)["memory-grille-head"]
        XCTAssertTrue(sparkMemory.exists, "Each machine leads with its memory grille")
        XCTAssertTrue(sparkMemory.label.hasPrefix("Memory, Spark 1, ") && sparkMemory.label.hasSuffix("GiB in use"),
                      "The grille carries its label and figure, got \(sparkMemory.label)")
        XCTAssertTrue(app.buttons["machine-chat-demo-qwen-32b"].exists, "The loaded model is listed under the machine that runs it")
        assertVisibleContentFits()
        attachScreenshot("Machines — the Spark pair")
        XCTAssertTrue(scrollToFind(app.descendants(matching: .any)["memory-grille-m3-ultra"]), "The Mac is its own section")
        let label = app.textFields["add-machine-label"]
        XCTAssertTrue(scrollToFind(label), "A guard with a registry offers the entry for a new Mac")
        // The field has to sit clear of the chrome, not merely exist, before it can take the keyboard.
        revealFully(label) { self.machinesViewport }
        tap(label)
        XCTAssertTrue(app.keyboards.firstMatch.waitForExistence(timeout: 5))
        label.typeText("Studio 2")
        XCTAssertTrue(app.staticTexts["Machine id: studio-2"].waitForExistence(timeout: 3), "The short label forms the machine id")
        app.toolbars.buttons["Done"].exists ? app.toolbars.buttons["Done"].tap() : ()
        // This form has no keyboard toolbar; Return ends editing, so later drags move the list rather than land on the keyboard.
        if app.keyboards.firstMatch.exists { label.typeText("\n") }
        XCTAssertTrue(waitUntil { !self.app.keyboards.firstMatch.exists }, "Return closes the keyboard")
        assertVisibleContentFits()
        attachScreenshot("Machines — registry entry for a new Mac")

        let windowsPC = app.segmentedControls["add-machine-kind"].buttons["Windows PC"]
        revealFully(windowsPC) { self.machinesViewport }
        tap(windowsPC)
        XCTAssertTrue(app.staticTexts["Python on the PC"].waitForExistence(timeout: 3), "A Windows PC asks for the Python on the PC")
        XCTAssertFalse(app.staticTexts["Python for MLX"].exists)
        let broadcast = app.textFields["add-machine-broadcast"]
        XCTAssertTrue(scrollToFind(broadcast), "A Windows PC entry carries its Wake-on-LAN address")
        revealFully(broadcast) { self.machinesViewport }
        assertVisibleContentFits()
        attachScreenshot("Machines — registry entry for a Windows PC")
    }

    func testAWindowsPCLeadsWithItsGPUsAndSleepsAndWakes() {
        launch(tab: "machines")
        let memory = app.descendants(matching: .any)["memory-grille-dual-5090"]
        XCTAssertTrue(scrollToFind(memory), "The PC is its own section")
        XCTAssertEqual(memory.label, "GPU memory, Dual 5090, 10 of 64 GiB in use", "A PC's reading leads with its GPUs")
        func row(_ title: String, _ reading: String) -> XCUIElement {
            app.descendants(matching: .any).matching(NSPredicate(format: "label BEGINSWITH %@ AND label CONTAINS %@", title, reading)).firstMatch
        }
        XCTAssertTrue(row("System memory", "14 of 64 GiB in use").exists, "System memory is a row, worded like the grille")
        XCTAssertTrue(row("All memory", "24 of 128 GiB in use").exists, "All memory is a row, worded like the grille")
        XCTAssertFalse(app.buttons["machine-sleep-m3-ultra"].exists, "A machine without power control offers no power change")
        let sleep = app.buttons["machine-sleep-dual-5090"]
        revealFully(sleep) { self.machinesViewport }
        assertVisibleContentFits()
        attachScreenshot("Machines — a Windows PC led by its GPU memory")

        tap(sleep)
        XCTAssertTrue(app.staticTexts["Going to sleep."].waitForExistence(timeout: 8), "The section says the change is under way")
        let asleep = app.staticTexts["Dual 5090 is asleep. Wake it to use its models."]
        XCTAssertTrue(asleep.waitForExistence(timeout: 15), "The section reports the change once the guard reads it")
        XCTAssertTrue(waitUntil { memory.exists && memory.label.hasSuffix("machine asleep") },
                      "A machine that is asleep has no memory reading")
        let wake = app.buttons["machine-wake-dual-5090"]
        revealFully(wake) { self.machinesViewport }
        assertVisibleContentFits()
        attachScreenshot("Machines — the Windows PC asleep")

        tap(wake)
        XCTAssertTrue(app.staticTexts["Waking Dual 5090. It answers within about a minute."].waitForExistence(timeout: 8))
        XCTAssertTrue(sleep.waitForExistence(timeout: 15), "Put to sleep returns once the PC answers")
        XCTAssertTrue(waitUntil { memory.exists && memory.label.hasSuffix("GiB in use") }, "The GPU memory reading returns with the PC")
        attachScreenshot("Machines — the Windows PC awake again")
    }

    func testACopyHeldOnlyByThePCGetsItsProfileThere() {
        launch(tab: "library")
        selectLibrarySection("Files")
        tap(app.buttons["artifact-card-dddd00000000000000000005"])
        XCTAssertTrue(app.navigationBars["Downloaded model"].waitForExistence(timeout: 5))
        let configure = app.buttons["configure-artifact"]
        XCTAssertTrue(configure.waitForExistence(timeout: 5))
        XCTAssertTrue(configure.isEnabled, "A GGUF copy only the PC holds gets its llama.cpp profile there")
        tap(configure)
        XCTAssertTrue(app.navigationBars["Create profile"].waitForExistence(timeout: 5))
        let tune = app.buttons["tune-profile"]
        XCTAssertTrue(scrollToFind(tune))
        XCTAssertFalse(tune.isEnabled, "Maximum settings are computed for the Sparks only")
        let host = app.staticTexts.matching(NSPredicate(format: "label BEGINSWITH 'This llama.cpp profile runs on Dual 5090'")).firstMatch
        XCTAssertTrue(scrollToFind(host), "The sheet names the machine the profile runs on")
        assertVisibleContentFits()
        attachScreenshot("Create profile — a llama.cpp profile on the Windows PC")
    }

    func testAMachineShowsItsRequestsInsteadOfALock() {
        launch(scenario: "parallel", tab: "machines")
        let pair = app.descendants(matching: .any)["lane-activity-head"]
        XCTAssertTrue(pair.waitForExistence(timeout: 10), "The Spark pair shows the requests it serves")
        XCTAssertTrue(pair.label.contains("5 requests"), "Four running and one queued, got \(pair.label)")
        XCTAssertFalse(app.descendants(matching: .any)["lane-activity-m3-ultra"].exists, "An idle machine shows no activity")
        assertVisibleContentFits()
        attachScreenshot("Machines — the Spark pair's requests beside its name")

        openScreen("library")
        let macLoad = app.buttons["model-load-demo-mlx-qwen"]
        XCTAssertTrue(scrollToFind(macLoad))
        XCTAssertTrue(macLoad.isEnabled, "Requests on the Sparks leave the M3 Ultra's controls available")
        tap(macLoad)
        XCTAssertTrue(app.buttons["model-unload-demo-mlx-qwen"].waitForExistence(timeout: 25),
                      "The M3 Ultra loads while the Sparks keep serving")
        assertVisibleContentFits()
        attachScreenshot("Library — a model loaded on the M3 Ultra while the Sparks serve")
    }

    func testASecondConversationSendsWhileAnotherReplyRuns() {
        launch()
        tap(chatInput)
        chatInput.typeText("UI test stop generation")
        tap(app.buttons["send-message"])
        let stop = app.buttons["stop-generation"]
        XCTAssertTrue(stop.waitForExistence(timeout: 8))
        startNewConversation()
        XCTAssertTrue(waitUntil { !stop.exists }, "The new conversation has no reply running")
        tap(chatInput)
        chatInput.typeText("Parallel question")
        let send = app.buttons["send-message"]
        XCTAssertTrue(waitUntil { send.isEnabled }, "Another conversation's reply never holds this one")
        tap(send)
        XCTAssertTrue(stop.waitForExistence(timeout: 8), "The second conversation answers while the first still runs")
        tap(app.buttons["dismiss-keyboard"])
        attachScreenshot("Chat — a second conversation answering beside the first")
        openMenu()
        for title in ["UI test stop generation", "Parallel question"] {
            XCTAssertTrue(savedConversation(containing: title).waitForExistence(timeout: 5), "The menu lists \(title)")
        }
        assertVisibleContentFits()
        attachScreenshot("Menu — both running conversations listed")
    }

    func testALockedDeckLeavesTheComposerToTheGuard() {
        launch(scenario: "locked")
        tap(chatInput)
        chatInput.typeText("A message while recovery holds the machines.")
        let send = app.buttons["send-message"]
        XCTAssertTrue(waitUntil { send.isEnabled }, "state.locked locks model controls, not chat")
        tap(send)
        let refusal = app.alerts["The operation did not finish"]
        XCTAssertTrue(refusal.waitForExistence(timeout: 8), "The guard stays authoritative and answers with its reason")
        XCTAssertTrue(refusal.staticTexts.matching(NSPredicate(format: "label CONTAINS 'recovery'")).firstMatch.exists)
        attachScreenshot("Locked deck — the guard's reason for refusing a message")
        tap(refusal.buttons["Close"])
        XCTAssertTrue(waitUntil { !refusal.exists })
    }

    func testTheOwnerResumesRecoveryFromActivity() {
        launch(scenario: "locked", tab: "activity")
        let resume = app.buttons["resume-recovery"]
        XCTAssertTrue(resume.waitForExistence(timeout: 8), "Activity offers a way out of the lock it shows")
        tap(resume)
        let confirmation = app.alerts["Resume recovery?"]
        XCTAssertTrue(confirmation.waitForExistence(timeout: 5), "Resuming asks first, since it unloads every model")
        attachScreenshot("Activity — confirming recovery")
        tap(confirmation.buttons["Resume recovery"])
        XCTAssertTrue(waitUntil { !resume.exists }, "The lock and its control leave once the guard reopens admission")
    }

    func testLibraryGroupsLoadedProfilesFirstAndLoadsFromTheRow() {
        launch(tab: "library")
        let pair = app.descendants(matching: .any)["library-group-group-spark-pair"]
        XCTAssertTrue(pair.waitForExistence(timeout: 8), "Profiles are grouped by machine by default")
        XCTAssertTrue(pair.label.hasPrefix("Spark pair"), pair.label)
        XCTAssertTrue(app.descendants(matching: .any)["library-group-dual-5090"].exists)
        tap(app.buttons["library-grouping"])
        tap(app.buttons["Grouped by stage"])
        XCTAssertTrue(app.staticTexts["Loaded"].waitForExistence(timeout: 8))
        XCTAssertTrue(app.staticTexts["On disk"].exists)
        let load = app.buttons["model-load-demo-personal-vision"]
        XCTAssertTrue(scrollToFind(load), "Load sits beside the row")
        tap(load)
        XCTAssertTrue(app.buttons["model-unload-demo-personal-vision"].waitForExistence(timeout: 25),
                      "The row offers Unload once the model is ready")
        assertVisibleContentFits()
        attachScreenshot("Library — loaded from the row")
    }

    func testLibraryFiltersByNameAndRuntimeAndSaysWhenNothingMatches() {
        launch(tab: "library")
        let filter = app.textFields["library-filter"]
        XCTAssertTrue(filter.waitForExistence(timeout: 8))
        tap(filter)
        filter.typeText("NInfer")
        XCTAssertTrue(app.buttons["model-card-demo-pc-ninfer"].waitForExistence(timeout: 3))
        XCTAssertFalse(app.buttons["model-card-demo-qwen-32b"].exists, "The filter hides profiles whose name does not match")
        tap(app.buttons["library-runtime"])
        tap(app.buttons["MLX"])
        XCTAssertTrue(app.staticTexts["No matching profiles"].waitForExistence(timeout: 3))
        attachScreenshot("Library — no matching profiles")
        tap(app.buttons["clear-library-filter"])
        XCTAssertTrue(app.buttons["model-card-demo-qwen-32b"].waitForExistence(timeout: 3), "Clearing the filter shows every profile again")
    }

    func testUnloadAsksFirstAndKeepsTheModelWhenCancelled() {
        launch(tab: "library")
        let unload = app.buttons["model-unload-demo-qwen-32b"]
        XCTAssertTrue(scrollToFind(unload), "A loaded model offers Unload beside its row")
        tap(unload)
        let alert = app.alerts.firstMatch
        XCTAssertTrue(alert.waitForExistence(timeout: 5), "Unload asks before freeing the memory")
        XCTAssertTrue(alert.label.hasPrefix("Unload Qwen 3.5 32B"))
        XCTAssertTrue(alert.staticTexts.containing(NSPredicate(format: "label BEGINSWITH %@", "It frees its memory on Spark 1.")).firstMatch.exists)
        attachScreenshot("Library — unload confirmation")
        tap(alert.buttons["Keep it loaded"])
        XCTAssertTrue(unload.waitForExistence(timeout: 3), "Keep it loaded leaves the model loaded")
        tap(unload)
        XCTAssertTrue(alert.waitForExistence(timeout: 5))
        tap(alert.buttons["Unload model"])
        XCTAssertTrue(app.buttons["model-load-demo-qwen-32b"].waitForExistence(timeout: 15), "The row offers Load once the model is unloaded")
    }

    func testPuttingAMachineWithALoadedModelToSleepAsksFirst() {
        launch(tab: "library")
        let load = app.buttons["model-load-demo-pc-coder"]
        XCTAssertTrue(scrollToFind(load))
        tap(load)
        XCTAssertTrue(app.buttons["model-unload-demo-pc-coder"].waitForExistence(timeout: 25))
        openScreen("machines")
        let sleep = app.buttons["machine-sleep-dual-5090"]
        XCTAssertTrue(scrollToFind(sleep))
        tap(sleep)
        let alert = app.alerts["Put Dual 5090 to sleep?"]
        XCTAssertTrue(alert.waitForExistence(timeout: 5), "Sleep asks first while the PC holds a loaded model")
        XCTAssertTrue(alert.staticTexts["Qwen Coder 30B, Q4_K_M is loaded on Dual 5090. Putting it to sleep unloads the model."].exists)
        attachScreenshot("Machines — sleep confirmation")
        tap(alert.buttons["Keep it awake"])
        XCTAssertTrue(sleep.waitForExistence(timeout: 3), "Keep it awake leaves the PC awake")
        XCTAssertFalse(app.staticTexts["Going to sleep."].exists)
        tap(sleep)
        tap(app.alerts.firstMatch.buttons["Put to sleep"])
        XCTAssertTrue(app.staticTexts["Going to sleep."].waitForExistence(timeout: 8))
    }

    func testAssistantRepliesRenderTablesTaskListsAndCopyableCode() {
        launch()
        tap(chatInput)
        chatInput.typeText("UI test quick reply")
        tap(app.buttons["send-message"])
        tap(app.buttons["dismiss-keyboard"])
        XCTAssertTrue(app.buttons["copy-code"].waitForExistence(timeout: 15), "A fenced block offers Copy code")
        XCTAssertTrue(app.staticTexts["Runtime profiles, loaded first"].exists, "A GitHub table renders its cells")
        XCTAssertTrue(app.images["Done"].exists, "A task list shows its checked item")
        assertVisibleContentFits()
        attachScreenshot("Chat — Markdown reply with a table, a task list and code")
    }

    func testPhotoPickerAttachesSendsAndReopensAnImageOnlyMessage() {
        launch()
        tap(app.buttons["attach-photos"])
        tap(app.buttons["choose-photo-library"])
        // The native Photos picker exposes its grid thumbnails as Images on
        // current iOS. The imported original icon sorts before sample photos.
        let photo = app.images.matching(identifier: "PXGGridLayout-Info").firstMatch
        XCTAssertTrue(photo.waitForExistence(timeout: 8),
            "Seed this dedicated simulator's Photos with the app icon before the suite")
        // Photos is a remote system view: its image AX nodes can report false
        // for isHittable even when the exact thumbnail is visibly on screen.
        // Use that observed element's bounds, then verify native selection.
        assertInsideWindow(photo)
        XCTAssertGreaterThan(photo.frame.width, 30)
        XCTAssertGreaterThanOrEqual(photo.frame.minY, app.navigationBars["Photos"].frame.maxY)
        photo.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5)).tap()
        let done = app.navigationBars["Photos"].buttons["Done"]
        XCTAssertTrue(waitUntil { done.exists && done.isEnabled }, "Selecting the fixture enables native Photos Done")
        assertInsideWindow(done)
        attachScreenshot("Native Photos picker — fixture selected")
        done.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5)).tap()
        XCTAssertTrue(app.buttons["Remove Photo 1.jpg"].waitForExistence(timeout: 12))
        XCTAssertTrue(app.buttons["send-message"].isEnabled, "An attached image can be sent without text")
        assertChatComposerIsUnobscured()
        attachScreenshot("Photo picker — image prepared in composer")
        tap(app.buttons["send-message"])
        XCTAssertTrue(app.buttons["stop-generation"].waitForExistence(timeout: 8))
        XCTAssertTrue(waitUntil(timeout: 20) { !self.app.buttons["stop-generation"].exists })
        revealConversationPhoto()
        XCTAssertFalse(app.buttons["Remove Photo 1.jpg"].exists)
        openMenu()
        let saved = app.buttons.matching(NSPredicate(format: "identifier BEGINSWITH 'chat-row-'")).firstMatch
        XCTAssertTrue(saved.waitForExistence(timeout: 5))
        let identifier = saved.identifier
        startNewConversation()
        openSavedConversation(app.buttons[identifier])
        revealConversationPhoto()
        attachScreenshot("Image-only conversation reopened with its photo")
    }

    func testCameraCanCancelCaptureRemoveAndSendAnImage() {
        launch()
        tap(app.buttons["attach-photos"])
        tap(app.buttons["take-picture"])
        XCTAssertTrue(app.staticTexts["Demo camera fixture"].waitForExistence(timeout: 5))
        tap(app.buttons["camera-cancel"])
        XCTAssertFalse(app.buttons["send-message"].isEnabled)
        tap(app.buttons["attach-photos"])
        tap(app.buttons["take-picture"])
        tap(app.buttons["camera-use-demo-photo"])
        let remove = app.buttons.matching(NSPredicate(format: "label BEGINSWITH 'Remove ' AND label CONTAINS '.jpg'")).firstMatch
        XCTAssertTrue(remove.waitForExistence(timeout: 8))
        XCTAssertTrue(app.buttons["send-message"].isEnabled)
        attachScreenshot("Camera photo prepared for chat")
        tap(app.buttons["web-tools"])
        XCTAssertTrue(waitUntil { self.app.buttons["web-tools"].value as? String == "On" })
        XCTAssertTrue(remove.exists, "Creating the conversation for Web tools must preserve the photo draft")
        tap(app.buttons["web-tools"])
        tap(remove)
        XCTAssertFalse(app.buttons["send-message"].isEnabled)
        for _ in 0..<4 {
            tap(app.buttons["attach-photos"])
            tap(app.buttons["take-picture"])
            tap(app.buttons["camera-use-demo-photo"])
            XCTAssertTrue(remove.waitForExistence(timeout: 8))
        }
        XCTAssertFalse(app.buttons["attach-photos"].isEnabled, "Four camera photos fill this message's attachment limit")
        tap(app.buttons["send-message"])
        XCTAssertTrue(app.buttons["stop-generation"].waitForExistence(timeout: 8))
        XCTAssertTrue(waitUntil(timeout: 20) { !self.app.buttons["stop-generation"].exists })
        revealConversationPhoto(named: "Camera photo.jpg")
        XCTAssertFalse(remove.exists)
        attachScreenshot("Camera images sent in a conversation")
    }

    func testVisibleDeleteConversationCanCancelAndRemoveTheOpenChat() {
        launch()
        tap(chatInput)
        chatInput.typeText("UI test quick reply")
        tap(app.buttons["send-message"])
        tap(app.buttons["dismiss-keyboard"])
        XCTAssertTrue(app.buttons["retry-response"].waitForExistence(timeout: 12))
        openMenu()
        let row = app.buttons.matching(NSPredicate(format: "identifier BEGINSWITH 'chat-row-'")).firstMatch
        XCTAssertTrue(row.waitForExistence(timeout: 5))
        let rowID = row.identifier
        tap(deleteAction(for: rowID))
        XCTAssertTrue(app.alerts["Delete this conversation?"].waitForExistence(timeout: 5))
        tap(app.alerts.buttons["Cancel"])
        XCTAssertTrue(app.buttons[rowID].exists)
        tap(deleteAction(for: rowID))
        attachScreenshot("Delete conversation names its target")
        tap(app.alerts.buttons["Delete conversation"])
        XCTAssertTrue(waitUntil { !self.app.buttons[rowID].exists })
        closeMenu()
        XCTAssertTrue(app.staticTexts["No messages yet"].waitForExistence(timeout: 5))
        XCTAssertFalse(app.buttons["Copy response"].exists)
        attachScreenshot("Deleted open conversation leaves an empty chat")
    }

    func testModelLoadingAppearsInTheDynamicIsland() {
        launch(scenario: "loading", tab: "library", liveActivities: true)
        let load = app.buttons["model-load-demo-mlx-qwen"]
        XCTAssertTrue(scrollToFind(load))
        tap(load)
        XCTAssertTrue(app.descendants(matching: .any)["load-strip"].waitForExistence(timeout: 8))
        XCUIDevice.shared.press(.home)
        let springboard = XCUIApplication(bundleIdentifier: "com.apple.springboard")
        let island = springboard.descendants(matching: .any).matching(NSPredicate(
            format: "label CONTAINS[c] 'model load' OR label CONTAINS[c] 'Estimated' OR label CONTAINS[c] 'Loading model'"
        )).firstMatch
        XCTAssertTrue(island.waitForExistence(timeout: 8), "The system exposes the model loading Live Activity")
        let compact = XCTAttachment(screenshot: XCUIScreen.main.screenshot())
        compact.name = "Model loading — Dynamic Island compact"
        compact.lifetime = .keepAlways
        add(compact)
        island.press(forDuration: 1.2)
        let expanded = XCTAttachment(screenshot: XCUIScreen.main.screenshot())
        expanded.name = "Model loading — Dynamic Island expanded"
        expanded.lifetime = .keepAlways
        add(expanded)
        app.activate()
        XCTAssertTrue(app.buttons["model-unload-demo-mlx-qwen"].waitForExistence(timeout: 30))
        XCTAssertFalse(app.descendants(matching: .any)["load-strip"].exists)
    }

    func testSmallTextAndLongLabelsRemainWithinTheirCards() {
        launch(scenario: "long-text", smallText: true)
        for screen in screens {
            openScreen(screen)
            assertVisibleContentFits()
            attachScreenshot("Small Dynamic Type — \(screen.capitalized)")
        }
        openScreen("library")
        tap(app.buttons["open-downloads"])
        assertVisibleContentFits()
        attachScreenshot("Small Dynamic Type — Transfers")
    }

    func testModelAndArtifactDetailsFitAccessibilityText() {
        launch(scenario: "long-text", tab: "library", largeText: true)
        tap(app.buttons["model-card-demo-qwen-32b"])
        assertVisibleContentFits()
        attachScreenshot("Accessibility text — Model detail")
        tap(app.buttons["model-settings"])
        XCTAssertTrue(app.navigationBars["Model settings"].waitForExistence(timeout: 5))
        assertVisibleContentFits()
        attachScreenshot("Accessibility text — Model defaults")
        app.swipeUp(velocity: .slow)
        assertVisibleContentFits()
        attachScreenshot("Accessibility text — Model defaults scrolled")
        tap(app.buttons["close-model-settings"])
        tap(app.navigationBars.buttons["Library"])
        selectLibrarySection("Files")
        tap(app.buttons["artifact-card-dddd00000000000000000001"])
        XCTAssertFalse(app.buttons["delete-artifact"].isEnabled, "A referenced artifact must not be deletable")
        assertVisibleContentFits()
        attachScreenshot("Accessibility text — Downloaded model")
        app.swipeUp(velocity: .slow)
        assertVisibleContentFits()
        attachScreenshot("Accessibility text — Downloaded model scrolled")
        tap(app.navigationBars.buttons["Library"])
        tap(app.buttons["open-downloads"])
        assertVisibleContentFits()
        attachScreenshot("Accessibility text — Downloads")
    }

    func testLandscapeScreensAndKeyboardStayInsideSafeArea() {
        launch(scenario: "long-text")
        XCUIDevice.shared.orientation = .landscapeLeft
        XCTAssertTrue(waitUntil { self.app.windows.firstMatch.frame.width > self.app.windows.firstMatch.frame.height })
        for screen in screens {
            openScreen(screen)
            assertVisibleContentFits()
            attachScreenshot("Landscape — \(screen.capitalized)")
        }
        openScreen("chat")
        let input = app.textViews["chat-input"].exists
            ? app.textViews["chat-input"] : app.textFields["chat-input"]
        tap(input)
        input.typeText("A landscape keyboard layout check.")
        XCTAssertTrue(app.keyboards.firstMatch.waitForExistence(timeout: 5), "Exercise the real software keyboard")
        assertInsideWindow(input)
        assertInsideWindow(app.buttons["send-message"])
        attachScreenshot("Landscape — actual keyboard")
    }

    func testLockedSessionKeepsManagementUnavailable() {
        launch(scenario: "locked", tab: "library")
        let modelCard = app.buttons.matching(NSPredicate(format: "identifier BEGINSWITH 'model-card-'")).firstMatch
        tap(modelCard)
        let load = app.buttons["load-model"]
        XCTAssertTrue(load.waitForExistence(timeout: 5))
        XCTAssertFalse(load.isEnabled, "Session lease must disable model management")
        XCTAssertTrue(app.staticTexts.matching(NSPredicate(format: "label CONTAINS[c] 'session'")).firstMatch.waitForExistence(timeout: 5))
        assertVisibleContentFits()
        attachScreenshot("Session reserved — model actions unavailable")
    }

    func testArtifactDeletionNamesTheTargetAndHonorsCancel() {
        launch(tab: "library")
        selectLibrarySection("Files")
        let artifact = app.buttons["artifact-card-dddd00000000000000000002"]
        tap(artifact)
        tap(app.buttons["delete-artifact"])
        XCTAssertTrue(app.buttons["Delete files"].waitForExistence(timeout: 5))
        attachScreenshot("Delete model files — review exact target")
        tap(app.buttons["Cancel"])
        XCTAssertTrue(app.navigationBars["Downloaded model"].exists, "Cancel preserves the selected artifact")
        tap(app.buttons["delete-artifact"])
        tap(app.buttons["Delete files"])
        XCTAssertTrue(waitUntil { !self.app.navigationBars["Downloaded model"].exists && self.isShowing("library") },
            "Confirmed deletion returns to the Library root")
        XCTAssertTrue(waitUntil(timeout: 15) { !artifact.exists },
            "Confirmed deletion removes only the selected fixture artifact after its queued operation finishes")
        attachScreenshot("Fixture artifact removed")
    }

    func testModelDefaultsSaveAndReopen() {
        launch(tab: "library")
        tap(app.buttons["model-card-demo-qwen-32b"])
        tap(app.buttons["model-settings"])
        XCTAssertTrue(app.navigationBars["Model settings"].waitForExistence(timeout: 5))
        let temperature = app.textFields["default-temperature"]
        replaceText(in: temperature, with: "0.35")
        XCTAssertTrue(app.keyboards.firstMatch.exists)
        attachScreenshot("Model defaults — numeric keyboard")
        // The keyboard Done button closes only the keyboard; the navigation Done
        // button has a stable identifier and would discard unsaved edits.
        app.toolbars.buttons["Done"].tap()
        tap(app.buttons["save-model-defaults"])
        XCTAssertTrue(app.navigationBars["Model details"].waitForExistence(timeout: 8))
        tap(app.buttons["model-settings"])
        XCTAssertEqual(app.textFields["default-temperature"].value as? String, "0.35")
        assertVisibleContentFits()
        attachScreenshot("Saved model defaults reopened")
    }

    func testModelLoadThenStartConversation() {
        launch(tab: "library")
        tap(app.buttons["model-card-demo-minimax-dual"])
        let load = app.buttons["load-model"]
        XCTAssertTrue(load.label.contains("Load"))
        tap(load)
        XCTAssertTrue(waitUntil(timeout: 25) { self.app.buttons["load-model"].label.contains("Unload") },
            "Fixture model reaches Ready after load progress")
        attachScreenshot("Loaded fixture model")
        openScreen("chat")
        XCTAssertTrue(titlePill(for: "chat").label.localizedCaseInsensitiveContains("minimax"),
            "Loading a model selects it in Chat without using Chat with model")
        attachScreenshot("Loaded model selected automatically in Chat")
        // Library opens at its root again; the detail is chosen afresh.
        openScreen("library")
        tap(app.buttons["model-card-demo-minimax-dual"])
        tap(app.buttons["chat-with-model"])
        XCTAssertTrue(waitUntil { self.chrome.exists && self.isShowing("chat") }, "Chat with model opens Chat")
        XCTAssertTrue(titlePill(for: "chat").label.localizedCaseInsensitiveContains("minimax"))
        assertVisibleContentFits()
    }

    func testRemovingProfileKeepsItsDownloadedFiles() {
        launch(tab: "library")
        tap(app.buttons["model-card-demo-personal-vision"])
        tap(app.buttons["remove-profile"])
        XCTAssertTrue(app.buttons["Remove profile"].waitForExistence(timeout: 5))
        attachScreenshot("Remove runtime profile — exact target")
        tap(app.buttons["Cancel"])
        XCTAssertTrue(app.navigationBars["Model details"].exists)
        tap(app.buttons["remove-profile"])
        tap(app.buttons["Remove profile"])
        XCTAssertTrue(waitUntil { !self.app.navigationBars["Model details"].exists && self.isShowing("library") },
            "Removing the profile returns to the Library root")
        XCTAssertTrue(waitUntil(timeout: 15) { !self.app.buttons["model-card-demo-personal-vision"].exists })
        app.swipeDown(velocity: .slow)
        selectLibrarySection("Files")
        XCTAssertTrue(app.buttons["artifact-card-dddd00000000000000000001"].waitForExistence(timeout: 5),
            "Removing a runtime profile preserves downloaded model files")
        attachScreenshot("Downloaded files preserved after profile removal")
    }

    func testDownloadsPauseResumeAndCancelWithConfirmation() {
        launch(tab: "library")
        tap(app.buttons["open-downloads"])
        let identifier = "dddd00000000000000000021"
        tap(app.buttons["pause-download-\(identifier)"])
        XCTAssertTrue(app.buttons["resume-download-\(identifier)"].waitForExistence(timeout: 8))
        attachScreenshot("Download paused")
        tap(app.buttons["resume-download-\(identifier)"])
        XCTAssertTrue(app.buttons["pause-download-\(identifier)"].waitForExistence(timeout: 8))
        tap(app.buttons["cancel-download-\(identifier)"])
        XCTAssertTrue(app.buttons["Cancel download"].waitForExistence(timeout: 5))
        attachScreenshot("Cancel download — confirmation")
        tap(app.buttons["Keep downloading"])
        XCTAssertTrue(app.buttons["pause-download-\(identifier)"].exists)
        tap(app.buttons["cancel-download-\(identifier)"])
        tap(app.buttons["Cancel download"])
        XCTAssertTrue(app.buttons["delete-download-\(identifier)"].waitForExistence(timeout: 8))
        assertVisibleContentFits()
        attachScreenshot("Download cancelled — partial file recovery")
    }

    func testDiscoverSearchInspectsFilesAndStartsDownload() {
        launch(tab: "discover")
        let search = app.textFields["hub-search"]
        tap(search)
        search.typeText("Qwen")
        XCTAssertTrue(app.keyboards.firstMatch.waitForExistence(timeout: 5))
        assertInsideWindow(search)
        XCTAssertTrue(app.buttons["hub-search-clear"].exists, "A typed query offers its clear control")
        attachScreenshot("Discover — search with real keyboard")
        search.typeText("\n")
        let repository = "demo-lab/Qwen-3.5-4B-GGUF"
        tap(app.buttons["hub-result-\(repository)"])
        XCTAssertTrue(app.navigationBars["Model files"].waitForExistence(timeout: 8))
        XCTAssertTrue(app.staticTexts["Nowhere yet"].exists, "The repository says no machine holds a copy yet")
        XCTAssertTrue(app.staticTexts["A choice with a vision projector lets the model read images in chat. Without one it reads text only."].exists)
        assertVisibleContentFits()
        attachScreenshot("Repository — pinned revision and model files")
        tap(app.buttons["download-destination-both"])
        let download = app.buttons["download-model"]
        XCTAssertTrue(download.isEnabled)
        tap(download)
        XCTAssertTrue(app.navigationBars["Downloads"].waitForExistence(timeout: 8))
        XCTAssertTrue(app.staticTexts[repository].waitForExistence(timeout: 8))
        XCTAssertTrue(app.staticTexts["Qwen-3.5-4B-Q4_K_M.gguf"].exists)
        assertVisibleContentFits()
        attachScreenshot("New fixture transfer to both Sparks")
    }

    func testRequestDetailsOpenConversationAndConfigurationCopies() {
        launch(tab: "activity")
        tap(app.buttons["request-row-dddd00000000000000000031"])
        XCTAssertTrue(app.navigationBars["Request details"].waitForExistence(timeout: 5))
        XCTAssertTrue(app.staticTexts["Prompt processing"].exists)
        assertVisibleContentFits()
        attachScreenshot("Request detail — timings and token measurements")
        tap(app.buttons["Open conversation"])
        XCTAssertTrue(waitUntil { self.chrome.exists && self.isShowing("chat") }, "Open conversation shows Chat")
        XCTAssertTrue(app.buttons["Copy response"].waitForExistence(timeout: 8))
        // Activity opens at its root again once Chat has been shown.
        openScreen("activity")
        tap(app.buttons["api-connection"])
        XCTAssertTrue(app.navigationBars["Connect an app"].waitForExistence(timeout: 5))
        tap(app.buttons["copy-opencode"])
        XCTAssertTrue(waitUntil(timeout: 3) { self.app.buttons["copy-opencode"].label.contains("Model entry copied") },
            "The model-only view is the default, got \(app.buttons["copy-opencode"].label)")
        // The export choice sits above the copied block; bring it out from under the bar.
        app.swipeDown(velocity: .slow)
        tap(app.segmentedControls["opencode-export"].buttons["Whole configuration"])
        XCTAssertTrue(waitUntil(timeout: 3) { self.app.buttons["copy-opencode"].label.contains("Copy OpenCode configuration") },
            "Switching the export resets the copy, got \(app.buttons["copy-opencode"].label)")
        tap(app.buttons["copy-opencode"])
        XCTAssertTrue(waitUntil(timeout: 3) { self.app.buttons["copy-opencode"].label.contains("Configuration copied") },
            "The button reports the copy, got \(app.buttons["copy-opencode"].label)")
        assertVisibleContentFits()
        attachScreenshot("Connection configuration copied")
        tap(app.buttons["Done"])
        openScreen("chat")
        tap(chatInput)
        chatInput.press(forDuration: 1.1)
        let paste = app.menuItems["Paste"].waitForExistence(timeout: 2)
            ? app.menuItems["Paste"] : app.buttons["Paste"]
        tap(paste)
        let pasted = chatInput.value as? String ?? ""
        XCTAssertTrue(pasted.contains("https://demo.invalid/v1"), "Paste verifies the actual copied API configuration")
        XCTAssertTrue(pasted.contains("demo-qwen-32b"))
        XCTAssertFalse(pasted.contains("Bearer "), "The copied client configuration excludes owner credentials")
        assertInsideWindow(chatInput)
        attachScreenshot("Copied demo configuration pasted into native field")
    }

    func testProtectedStorageExplainsWhyDeletionIsUnavailable() {
        launch(tab: "library")
        tap(app.buttons["storage-management"])
        openStorageItem(app.buttons["storage-item-disk-dddd00000000000000000052"])
        XCTAssertTrue(app.navigationBars["Stored model"].waitForExistence(timeout: 5))
        XCTAssertTrue(app.staticTexts["Protected model files"].exists)
        XCTAssertFalse(app.buttons["review-storage-delete"].isEnabled,
            "Protected model files cannot acquire a deletion preview")
        assertVisibleContentFits()
        attachScreenshot("Protected model storage — reason and disabled deletion")
    }

    func testStoragePreviewCanBeCancelledBeforeDeletingExactCopy() {
        launch(tab: "library")
        tap(app.buttons["storage-management"])
        let item = app.buttons["storage-item-disk-dddd00000000000000000051"]
        openStorageItem(item)
        tap(app.buttons["review-storage-delete"])
        XCTAssertTrue(app.navigationBars["Review deletion"].waitForExistence(timeout: 8))
        XCTAssertTrue(app.staticTexts["Unused research model, demo copy"].exists)
        assertVisibleContentFits()
        attachScreenshot("Storage deletion preview — exact target and reclaimed space")
        tap(app.buttons["cancel-storage-review"])
        XCTAssertFalse(app.navigationBars["Review deletion"].exists)
        tap(app.navigationBars["Stored model"].buttons["BackButton"])
        XCTAssertTrue(item.exists, "Cancelling a preview leaves the server's model copy intact")
        openStorageItem(item)
        tap(app.buttons["review-storage-delete"])
        tap(app.buttons["confirm-storage-delete"])
        XCTAssertTrue(app.alerts.firstMatch.waitForExistence(timeout: 5))
        tap(app.alerts.buttons["Keep model"])
        XCTAssertTrue(app.navigationBars["Review deletion"].exists)
        tap(app.buttons["confirm-storage-delete"])
        attachScreenshot("Storage deletion — final explicit confirmation")
        tap(app.alerts.buttons["Delete model copy"])
        XCTAssertTrue(app.navigationBars["Model storage"].waitForExistence(timeout: 8))
        XCTAssertTrue(waitUntil(timeout: 15) { !item.exists })
        attachScreenshot("Confirmed model copy removed from storage inventory")
    }

    func testManagedStorageDeletionKeepsTheOtherSparkCopy() {
        launch(tab: "library")
        tap(app.buttons["storage-management"])
        let head = app.buttons["storage-item-managed-dddd00000000000000000001-head"]
        openStorageItem(head)
        tap(app.buttons["review-storage-delete"])
        XCTAssertTrue(app.navigationBars["Review deletion"].waitForExistence(timeout: 8))
        XCTAssertTrue(app.staticTexts.matching(NSPredicate(format: "label CONTAINS 'demo-personal-vision'")).firstMatch.exists,
            "Review names the runtime profile that will also be removed")
        attachScreenshot("Managed storage review — affected profile and one destination")
        tap(app.buttons["confirm-storage-delete"])
        tap(app.alerts.buttons["Delete model copy"])
        XCTAssertTrue(app.navigationBars["Model storage"].waitForExistence(timeout: 8))
        XCTAssertTrue(waitUntil(timeout: 15) { !head.exists })
        openStorageItem(app.buttons["storage-item-managed-dddd00000000000000000001-worker"])
        XCTAssertTrue(app.navigationBars["Stored model"].waitForExistence(timeout: 5))
        XCTAssertTrue(app.staticTexts.matching(NSPredicate(format: "label CONTAINS 'Spark 2'")).firstMatch.exists,
            "The separately stored copy on Spark 2 remains available")
        assertVisibleContentFits()
        attachScreenshot("Other Spark copy preserved after scoped deletion")
    }

    func testOfflineStateExplainsRecoveryAndKeepsNavigationUsable() {
        launch(scenario: "offline")
        let offline = app.staticTexts.matching(NSPredicate(format: "label CONTAINS[c] 'offline' OR label CONTAINS[c] 'connect'"))
        XCTAssertTrue(offline.firstMatch.waitForExistence(timeout: 8))
        tap(chatInput)
        chatInput.typeText("This draft stays on the phone while the demo fleet is offline.")
        XCTAssertFalse(app.buttons["send-message"].isEnabled, "Offline state cannot admit inference")
        tap(app.buttons["dismiss-keyboard"])
        for screen in screens {
            openScreen(screen)
            assertVisibleContentFits()
            attachScreenshot("Offline — \(screen.capitalized)")
        }
    }

    func testParallelRequestsShowLiveRateSequencesAndAQueuedRequest() {
        launch(scenario: "parallel", tab: "activity")
        XCTAssertTrue(app.staticTexts["Live generation rate"].waitForExistence(timeout: 10),
                      "The monitor leads with one live generation rate")
        let sequences = app.staticTexts.matching(NSPredicate(format: "label CONTAINS '4 of 4 busy'")).firstMatch
        XCTAssertTrue(sequences.waitForExistence(timeout: 8), "Four sequences are busy on the loaded profile")
        XCTAssertTrue(sequences.label.contains("1 queued"), "The fifth request waits for a free sequence, got \(sequences.label)")
        XCTAssertTrue(sequences.label.contains("KV cache"), "The runtime's own counters join the sequences, got \(sequences.label)")
        assertVisibleContentFits()
        attachScreenshot("Activity — four requests in flight, one queued")

        let inFlight = app.buttons.matching(NSPredicate(format: "identifier BEGINSWITH 'in-flight-'"))
        XCTAssertEqual(inFlight.count, 5, "Every admitted and queued request is listed")
        XCTAssertTrue(app.buttons["inspect-live-request"].waitForExistence(timeout: 5))
        let queuedHelp = app.staticTexts["Waiting for a free sequence. Requests run in the order they arrived."]
        XCTAssertFalse(queuedHelp.exists, "A running request is followed before a waiting one")
        // Generating rows lead and the queued request comes last; following it changes the pane below.
        tap(inFlight.element(boundBy: inFlight.count - 1))
        XCTAssertTrue(queuedHelp.waitForExistence(timeout: 5), "The pane follows the request that was chosen")
        assertVisibleContentFits()
        attachScreenshot("Activity — following one request")
    }

    func testTheRequestLogAndSessionSummaryDescribeTheCurrentSession() {
        launch(tab: "activity")
        let logLine = app.staticTexts.matching(NSPredicate(format: "label CONTAINS 'from Personal API for'")).firstMatch
        XCTAssertTrue(scrollToFind(logLine), "The request log names each request by its source and model")
        XCTAssertTrue(scrollToFind(app.staticTexts["session-output-tokens"]),
                      "The session leads with its recorded output tokens")
        assertVisibleContentFits()
        attachScreenshot("Activity — session totals and request log")

        tap(app.buttons["session-picker"])
        let imported = app.buttons["Imported history"].waitForExistence(timeout: 3)
            ? app.buttons["Imported history"] : app.staticTexts["Imported history"]
        tap(imported)
        XCTAssertTrue(waitUntil(timeout: 12) {
            self.scrollToFind(self.app.buttons["request-row-dddd00000000000000000032"], swipes: 3)
        }, "Choosing an earlier session shows the requests it recorded")
        assertVisibleContentFits()
        attachScreenshot("Activity — an earlier session")
    }

    func testRequestDetailShowsTheBodyTheReplyAndItsStreamEvents() {
        launch(tab: "activity")
        tap(app.buttons["request-row-dddd00000000000000000031"])
        XCTAssertTrue(app.navigationBars["Request details"].waitForExistence(timeout: 5))
        XCTAssertTrue(app.staticTexts["Prompt processing"].exists)
        let payloads = app.segmentedControls["payload-section"]
        XCTAssertTrue(scrollToFind(payloads), "Personal requests keep an encrypted payload preview")
        tap(payloads.buttons["Request"])
        XCTAssertTrue(waitUntil(timeout: 5) {
            self.app.staticTexts.matching(NSPredicate(format: "value CONTAINS 'demo-qwen-32b' OR label CONTAINS 'demo-qwen-32b'")).firstMatch.exists
                || self.app.textViews.matching(NSPredicate(format: "value CONTAINS 'demo-qwen-32b'")).firstMatch.exists
        }, "The request tab shows the effective JSON sent to the model")
        assertVisibleContentFits()
        attachScreenshot("Request details — the body sent to the model")
        tap(payloads.buttons["Reply"])
        assertVisibleContentFits()
        attachScreenshot("Request details — the assembled reply")
    }

    func testLoadingAModelAsksWhichResidentModelsMayBeUnloaded() {
        launch(tab: "library")
        tap(app.buttons["model-card-demo-personal-coder"])
        XCTAssertTrue(app.navigationBars["Model details"].waitForExistence(timeout: 5))
        tap(app.buttons["load-model"])
        XCTAssertTrue(app.navigationBars["Choose models to unload"].waitForExistence(timeout: 8),
                      "A load that does not fit asks before unloading anything")
        XCTAssertFalse(app.buttons["confirm-unload"].isEnabled, "Nothing is unloaded until a model is chosen")
        assertVisibleContentFits()
        attachScreenshot("Choosing which resident model to unload")
        tap(app.buttons["unload-candidate-demo-qwen-32b"])
        XCTAssertTrue(app.buttons["confirm-unload"].isEnabled)
        tap(app.buttons["confirm-unload"])
        XCTAssertTrue(waitUntil(timeout: 20) {
            self.app.staticTexts.matching(NSPredicate(format: "label CONTAINS 'Ready'")).firstMatch.exists
        }, "The chosen model is unloaded and the new one loads")
        assertVisibleContentFits()
        attachScreenshot("Model loaded after the chosen unload")
    }

    func testCancellingTheUnloadChoiceLeavesEveryModelLoaded() {
        launch(tab: "library")
        tap(app.buttons["model-card-demo-personal-coder"])
        tap(app.buttons["load-model"])
        XCTAssertTrue(app.navigationBars["Choose models to unload"].waitForExistence(timeout: 8))
        tap(app.buttons["cancel-unload"])
        XCTAssertTrue(waitUntil(timeout: 5) { !self.app.navigationBars["Choose models to unload"].exists })
        XCTAssertFalse(app.alerts.firstMatch.exists, "Cancelling a model choice is not an error")
        openScreen("activity")
        XCTAssertTrue(app.staticTexts.matching(NSPredicate(format: "label CONTAINS '1 model loaded'")).firstMatch
            .waitForExistence(timeout: 8), "The resident model stayed loaded")
    }

    func testModelSettingsEditParallelRequestsAndTheImageLimit() {
        launch(tab: "library")
        tap(app.buttons["model-card-demo-personal-coder"])
        tap(app.buttons["model-settings"])
        XCTAssertTrue(app.navigationBars["Model settings"].waitForExistence(timeout: 5))
        let parallel = app.textFields["model-parallel"]
        XCTAssertTrue(scrollToFind(parallel))
        XCTAssertEqual(parallel.value as? String, "4")
        tap(parallel)
        parallel.typeText(XCUIKeyboardKey.delete.rawValue + "8")
        let images = app.textFields["model-images"]
        XCTAssertTrue(images.exists, "A vision profile on vLLM exposes its image limit")
        // The keyboard accessory's Done, not the sheet's own Done, which would close it.
        tap(app.toolbars.buttons["Done"])
        assertVisibleContentFits()
        attachScreenshot("Model settings — parallel requests and the image limit")
        let apply = app.buttons["apply-model-context"]
        XCTAssertTrue(scrollToFind(apply), "Changing a runtime setting offers the reload")
        XCTAssertTrue(apply.isEnabled)
        tap(apply)
        XCTAssertTrue(waitUntil(timeout: 20) { !self.app.navigationBars["Model settings"].exists })
        XCTAssertTrue(waitUntil(timeout: 20) {
            self.app.staticTexts.matching(NSPredicate(format: "label BEGINSWITH 'Parallel requests'"))
                .firstMatch.label.contains("8 at once")
        }, "The model details report the saved setting")
        tap(app.buttons["model-settings"])
        XCTAssertTrue(scrollToFind(app.textFields["model-parallel"]))
        XCTAssertEqual(app.textFields["model-parallel"].value as? String, "8", "The saved profile reopens with its new setting")
    }

    func testMaximumSettingsAreMeasuredBeforeCreatingAProfile() {
        launch(tab: "library")
        selectLibrarySection("Files")
        tap(app.buttons["artifact-card-dddd00000000000000000003"])
        XCTAssertTrue(app.navigationBars["Downloaded model"].waitForExistence(timeout: 5))
        tap(app.buttons["configure-artifact"])
        XCTAssertTrue(app.navigationBars["Create profile"].waitForExistence(timeout: 5))
        let measure = app.buttons["tune-profile"]
        XCTAssertTrue(scrollToFind(measure))
        tap(measure)
        let measured = app.staticTexts.matching(NSPredicate(format: "label BEGINSWITH 'Parallel requests'")).firstMatch
        XCTAssertTrue(measured.waitForExistence(timeout: 25), "The maximum settings are measured on the machines")
        XCTAssertTrue(app.staticTexts.matching(NSPredicate(format: "label BEGINSWITH 'Cache'")).firstMatch.exists,
                      "The measurement says how much cache those settings need")
        assertVisibleContentFits()
        attachScreenshot("Create profile — maximum settings these Sparks hold")
    }

    func testChatShowsContextUseAndLiveProgressWhileItAnswers() {
        launch()
        tap(chatInput)
        chatInput.typeText("UI test stop generation")
        tap(app.buttons["send-message"])
        let progress = app.descendants(matching: .any)["chat-progress"]
        XCTAssertTrue(progress.waitForExistence(timeout: 10), "The composer reports the stage the request is in")
        XCTAssertTrue(waitUntil(timeout: 12) {
            self.app.staticTexts.matching(NSPredicate(format: "label CONTAINS 'context used'")).firstMatch.exists
        }, "The header reports how much of the window this conversation has used")
        assertVisibleContentFits()
        attachScreenshot("Chat — live progress and context use")
        tap(app.buttons["stop-generation"])
        XCTAssertTrue(app.buttons["retry-response"].waitForExistence(timeout: 10))
    }

    /// The telemetry strip in the chrome names each reading for the answering
    /// machines on every conversation, empty or not, and opens the machine details.
    func testTheChatStripPrintsItsReadingsAndOpensTheMachineDetails() {
        launch()
        let strip = app.buttons["chat-instrument"]
        XCTAssertTrue(strip.waitForExistence(timeout: 8), "The chrome carries the telemetry strip")
        XCTAssertTrue(strip.isEnabled, "A chosen model gives the strip its machines")
        func readings() -> String { strip.value as? String ?? "" }
        let resting = readings()
        XCTAssertTrue(resting.hasPrefix("No rate reading") || resting.contains("tokens per second"),
                      "The strip leads with the rate, got \(resting)")
        XCTAssertTrue(resting.contains("watts") || resting.contains("power not reported"), "The strip names the power, got \(resting)")
        XCTAssertTrue(resting.contains("degrees") || resting.contains("temperature not reported"),
                      "The strip names the temperature, got \(resting)")
        XCTAssertTrue(resting.contains("GPU"), "The strip names the GPU load, got \(resting)")
        assertVisibleContentFits()
        attachScreenshot("Chat — the strip over an empty conversation")

        tap(chatInput)
        chatInput.typeText("UI test quick reply")
        tap(app.buttons["send-message"])
        tap(app.buttons["dismiss-keyboard"])
        XCTAssertTrue(app.buttons["retry-response"].waitForExistence(timeout: 12))
        XCTAssertTrue(strip.exists, "The strip stays in the chrome once the conversation has started")
        XCTAssertTrue(waitUntil(timeout: 10) { readings().contains("tokens per second, last reply") },
                      "The rate cell keeps the last reply's measured rate and says whose it is, got \(readings())")
        assertVisibleContentFits()
        attachScreenshot("Chat — the strip after the first reply")

        tap(strip)
        let detail = app.descendants(matching: .any)["chat-machine-detail"]
        XCTAssertTrue(detail.waitForExistence(timeout: 5), "Tapping the strip opens the machine details")
        XCTAssertTrue(app.descendants(matching: .any)["detail-memory-grille-head"].exists,
                      "The sheet carries the full grille for the machine the model runs on")
        assertVisibleContentFits()
        attachScreenshot("Chat — machine details opened from the strip")
        tap(app.buttons["Done"])
        XCTAssertTrue(waitUntil { !detail.exists }, "Done closes the machine details")
    }

    func testDeletingSessionDataStartsAnEmptySession() {
        launch(tab: "activity")
        let delete = app.buttons["delete-session-data"]
        XCTAssertTrue(scrollToFind(delete))
        tap(delete)
        XCTAssertTrue(app.alerts.firstMatch.waitForExistence(timeout: 5))
        tap(app.alerts.buttons["Delete all session data"])
        XCTAssertTrue(waitUntil(timeout: 12) {
            self.app.staticTexts["Listening for requests"].exists
        }, "Every record is gone and a new session is recording")
        assertVisibleContentFits()
        attachScreenshot("Activity — session data deleted")
    }

    // MARK: - Menu and Tasks

    func testTheMenuListsEveryDestinationWithAReadingAndTheDemoConversation() {
        launch()
        openMenu()
        XCTAssertTrue(app.descendants(matching: .any)["demo-banner"].exists, "The header's connection line says this is the demo")
        XCTAssertTrue(app.buttons["menu-chat"].exists, "The wordmark returns to Chat")
        XCTAssertTrue(app.buttons["connection-settings"].exists)
        for screen in screens.dropFirst() {
            let tile = app.buttons["menu-\(screen)"]
            XCTAssertTrue(tile.waitForExistence(timeout: 8), "The menu offers \(screen)")
            XCTAssertEqual(tile.label, screen.capitalized, "The tile is named after its screen")
            let reading = tile.value as? String ?? ""
            XCTAssertFalse(reading.isEmpty, "The \(screen) tile speaks its reading from the fleet")
        }
        let conversation = app.buttons["chat-row-dddd00000000000000000011"]
        XCTAssertTrue(conversation.waitForExistence(timeout: 5), "The demo conversation is listed")
        XCTAssertTrue(conversation.label.contains("A workspace that goes with you"), "The row names the conversation, got \(conversation.label)")
        XCTAssertTrue(app.buttons["new-chat"].exists && app.buttons["new-chat"].isEnabled, "New conversation waits at the foot")
        assertVisibleContentFits()
        attachScreenshot("Menu — destinations, readings and the demo conversation")
        closeMenu()
        XCTAssertTrue(waitUntil { self.chrome.exists && self.isShowing("chat") }, "Closing the menu returns to Chat")
    }

    func testCreateReplacesStudioInTheMenu() {
        launch()
        openMenu()
        XCTAssertFalse(app.buttons["menu-studio"].exists)
        XCTAssertTrue(app.buttons["menu-images"].waitForExistence(timeout: 8))
        closeMenu()
        openScreen("images")
        XCTAssertTrue(app.buttons["generation-kind"].waitForExistence(timeout: 8))
        attachScreenshot("Create — simple generation")
    }

    func testTheMenuFiltersConversationsByDayAndChatCopiesTheTranscript() {
        launch()
        openMenu()
        XCTAssertTrue(app.staticTexts["Today"].waitForExistence(timeout: 5), "Conversations sit under the day they last changed")
        let filter = app.textFields["conversation-filter"]
        tap(filter)
        filter.typeText("no such talk")
        XCTAssertTrue(app.staticTexts["No conversation matches this filter."].waitForExistence(timeout: 3))
        replaceText(in: filter, with: "workspace")
        let conversation = app.buttons["chat-row-dddd00000000000000000011"]
        XCTAssertTrue(conversation.waitForExistence(timeout: 3), "The filter matches the conversation's title")
        attachScreenshot("Menu — filtered conversations")
        tap(conversation)
        let actions = app.buttons["chat-actions"]
        XCTAssertTrue(actions.waitForExistence(timeout: 8))
        tap(actions)
        let copy = app.buttons["copy-conversation"]
        XCTAssertTrue(copy.waitForExistence(timeout: 5), "A conversation with messages offers Copy conversation")
        tap(copy)
        XCTAssertTrue(waitUntil(timeout: 3) { !copy.exists && actions.isHittable }, "Copying closes the menu and leaves the chrome as it was")
    }

    func testTasksOpensFromTheMenuAndAConversationTakesAFollowUp() {
        launch()
        openScreen("tasks")
        let running = app.buttons["task-row-dddd00000000000000000081"]
        XCTAssertTrue(running.waitForExistence(timeout: 10), "The index lists the assistant conversation")
        XCTAssertTrue(running.label.contains("Check the fabric link between the Sparks"), "got \(running.label)")
        XCTAssertTrue(app.buttons["task-row-dddd00000000000000000082"].exists, "The completed coding task is listed")
        XCTAssertTrue(app.buttons["task-row-dddd00000000000000000083"].exists, "The failed coding task is listed")
        XCTAssertTrue(app.buttons["add-project"].exists, "Add project sits in the chrome")
        XCTAssertTrue(scrollToFind(app.descendants(matching: .any)["project-row-dddd00000000000000000071"]), "The assistant project is listed")
        XCTAssertTrue(app.descendants(matching: .any)["project-row-dddd00000000000000000072"].exists, "The coding project is listed")
        XCTAssertTrue(scrollToFind(app.buttons["new-task"]), "New conversation waits at the foot")
        assertVisibleContentFits()
        attachScreenshot("Tasks — the fixture conversation, tasks and projects")

        tap(running)
        XCTAssertTrue(app.navigationBars["Conversation"].waitForExistence(timeout: 5))
        let status = app.descendants(matching: .any)["task-status"]
        XCTAssertTrue(status.waitForExistence(timeout: 5))
        XCTAssertTrue(app.descendants(matching: .any)["task-message-dddd00000000000000000092"].exists, "The reply row is listed")
        XCTAssertTrue(waitUntil(timeout: 15) { status.label.contains("Ready to chat") },
                      "The demo reply completes a few seconds after the index loads, got \(status.label)")
        XCTAssertTrue(app.staticTexts.matching(NSPredicate(format: "label CONTAINS 'is healthy'")).firstMatch.exists,
                      "The completed reply renders its text")
        assertVisibleContentFits()
        attachScreenshot("Conversation — the completed reply")

        let input = conversationInput
        tap(input)
        input.typeText("Is the link saturated?")
        XCTAssertTrue(app.keyboards.firstMatch.waitForExistence(timeout: 5))
        tap(app.buttons["send-conversation-message"])
        XCTAssertTrue(app.staticTexts["You: Is the link saturated?"].waitForExistence(timeout: 8), "The follow-up joins the thread")
        XCTAssertTrue(waitUntil(timeout: 15) { status.label.contains("Ready to chat") && !self.app.staticTexts["Thinking and working…"].exists },
                      "The follow-up gets its reply, got \(status.label)")
        XCTAssertTrue(app.staticTexts.matching(NSPredicate(format: "label CONTAINS 'Spark 1 only'")).firstMatch.waitForExistence(timeout: 5),
                      "The second reply renders its text")
        tap(app.buttons["Dismiss keyboard"])
        XCTAssertTrue(waitUntil { !self.app.keyboards.firstMatch.exists })
        assertVisibleContentFits()
        attachScreenshot("Conversation — a follow-up and its reply")
    }

    func testACodingTaskDetailShowsItsStepsResultAndTestsDisclosure() {
        launch(tab: "tasks")
        tap(app.buttons["task-row-dddd00000000000000000082"])
        XCTAssertTrue(app.navigationBars["Task"].waitForExistence(timeout: 5))
        let status = app.descendants(matching: .any)["task-status"]
        XCTAssertTrue(status.waitForExistence(timeout: 5))
        XCTAssertEqual(status.label, "Ready for review", "A completed coding task waits for its review")
        XCTAssertFalse(app.buttons["retry-task"].exists, "A completed task has nothing to retry")
        XCTAssertTrue(app.staticTexts["Add a retry to the download queue"].exists, "The detail leads with the task's title")
        XCTAssertTrue(scrollToFind(app.descendants(matching: .any)["step-step-1"]), "The plan's steps are listed")
        XCTAssertTrue(app.descendants(matching: .any)["step-step-2"].exists)
        XCTAssertTrue(app.staticTexts["Add a retry policy to the download queue"].exists)
        assertVisibleContentFits()
        attachScreenshot("Task — steps")
        XCTAssertTrue(scrollToFind(app.staticTexts["Result"]), "The result follows the steps")
        XCTAssertTrue(app.staticTexts.matching(NSPredicate(format: "label CONTAINS 'retried up to three times'")).firstMatch.exists,
                      "The result renders the summary")
        let tests = app.descendants(matching: .any)["task-tests"]
        XCTAssertTrue(scrollToFind(tests), "The tests fold under a hairline")
        XCTAssertTrue(app.staticTexts["Tests passed"].exists)
        XCTAssertFalse(app.staticTexts["swift test"].exists, "Passed tests start folded")
        tap(tests)
        XCTAssertTrue(app.staticTexts["swift test"].waitForExistence(timeout: 5), "Opening the disclosure shows the command")
        XCTAssertTrue(app.staticTexts.matching(NSPredicate(format: "label CONTAINS 'Executed 43 tests'")).firstMatch.exists,
                      "The disclosure shows the test output")
        assertVisibleContentFits()
        attachScreenshot("Task — result and tests")
        let changes = app.buttons["task-changes"]
        XCTAssertTrue(scrollToFind(changes), "The diff folds under the tests")
        tap(changes)
        // The disclosure's identifier is stamped on everything it holds, so the
        // button is matched by its label rather than its own `copy-patch`.
        XCTAssertTrue(app.buttons.matching(NSPredicate(format: "label == 'Copy patch'")).firstMatch.waitForExistence(timeout: 5),
                      "The diff offers Copy patch")
        XCTAssertTrue(app.staticTexts.matching(NSPredicate(format: "label CONTAINS 'diff --git a/lib/download-queue.ts'")).firstMatch.exists,
                      "The disclosure shows the diff")
    }

    // MARK: - Helpers

    /// Scrolls a long screen until the element is in the accessibility tree. Reads
    /// only need existence; `revealFully` stays for controls that must be tapped.
    @discardableResult
    private func scrollToFind(_ element: XCUIElement, swipes: Int = 10) -> Bool {
        for _ in 0..<swipes {
            if element.exists { settle(element); return true }
            app.scrollViews.firstMatch.swipeUp(velocity: .fast)
        }
        return element.exists
    }

    /// A fling keeps a list moving after the swipe, and a tap during that only
    /// stops it: wait until the element's frame holds still. The first match
    /// stands in for a query an identifier matches more than once.
    private func settle(_ element: XCUIElement) {
        let target = element.firstMatch
        var previous = target.frame
        for _ in 0..<12 {
            Thread.sleep(forTimeInterval: 0.25)
            let frame = target.frame
            if frame == previous { return }
            previous = frame
        }
    }

    func testImageGenerationAndInstanceControls() {
        launch(tab: "images")
        func tapImageControl(_ button: XCUIElement) {
            revealFully(button) {
                let window = app.windows.firstMatch.frame
                return CGRect(x: window.minX + 8, y: chromeBottom + 8, width: window.width - 16,
                              height: window.maxY - chromeBottom - 40)
            }
            tap(button)
        }
        let prompt = app.descendants(matching: .any)["image-prompt"].firstMatch
        tapImageControl(prompt)
        prompt.typeText("Fixture mountain at sunrise")
        tap(app.buttons["image-dismiss-keyboard"])
        XCTAssertTrue(waitUntil { !self.app.keyboards.firstMatch.exists })
        tapImageControl(app.buttons["generate-image"])
        XCTAssertTrue(app.staticTexts["Completed on Dual 5090"].waitForExistence(timeout: 15))
        XCTAssertTrue(app.buttons["Share image"].waitForExistence(timeout: 15))
        attachScreenshot("Images — generated fixture preview")
        tapImageControl(app.buttons["Unload ComfyUI models"])
        XCTAssertTrue(app.alerts.firstMatch.waitForExistence(timeout: 5))
        tap(app.alerts.buttons["Cancel"])
        tapImageControl(app.buttons["Stop ComfyUI"])
        tap(app.alerts.buttons["Stop ComfyUI"])
        XCTAssertTrue(app.buttons["Start ComfyUI"].waitForExistence(timeout: 8))
        tapImageControl(app.buttons["Start ComfyUI"])
        XCTAssertTrue(app.alerts.firstMatch.waitForExistence(timeout: 8))
        tap(app.alerts.buttons["Start ComfyUI"])
        XCTAssertTrue(app.buttons["Stop ComfyUI"].waitForExistence(timeout: 8))
        assertVisibleContentFits()
    }

    func testVideoGenerationAndPlayback() {
        launch(tab: "images")
        tap(app.buttons["generation-kind"])
        tap(app.buttons["Video"])
        XCTAssertTrue(app.staticTexts["Fixture LTX 2"].waitForExistence(timeout: 8))
        for attempt in 0..<2 {
            let choose = app.buttons["Choose starting image"]
            revealFully(choose) { self.app.windows.firstMatch.frame.insetBy(dx: 12, dy: 100) }
            tap(choose)
            let photo = app.images.matching(identifier: "PXGGridLayout-Info").firstMatch
            XCTAssertTrue(photo.waitForExistence(timeout: 8))
            photo.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5)).tap()
            let done = app.navigationBars["Photos"].buttons["Done"]
            if done.exists { done.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5)).tap() }
            let remove = app.buttons["Remove starting image"]
            XCTAssertTrue(remove.waitForExistence(timeout: 12))
            if attempt == 0 { tap(remove); XCTAssertFalse(remove.exists) }
        }
        let prompt = app.descendants(matching: .any)["image-prompt"].firstMatch
        revealFully(prompt) { self.app.windows.firstMatch.frame.insetBy(dx: 12, dy: 100) }
        tap(prompt)
        prompt.typeText("Fixture cup turning slowly")
        tap(app.buttons["image-dismiss-keyboard"])
        let generate = app.buttons["generate-image"]
        revealFully(generate) { self.app.windows.firstMatch.frame.insetBy(dx: 12, dy: 100) }
        tap(generate)
        XCTAssertTrue(app.staticTexts["Completed on Dual 5090"].waitForExistence(timeout: 15))
        let play = app.buttons["generated-video"]
        XCTAssertTrue(play.waitForExistence(timeout: 15))
        revealFully(play) { self.app.windows.firstMatch.frame.insetBy(dx: 12, dy: 100) }
        tap(play)
        XCTAssertTrue(waitUntil { !play.exists })
        attachScreenshot("Create — generated video playback")
        assertVisibleContentFits()
    }

    func testImagesLargeTextAndOffline() {
        launch(tab: "images", largeText: true)
        XCTAssertTrue(app.buttons["generate-image"].waitForExistence(timeout: 8))
        XCTAssertFalse(app.buttons["generate-image"].isEnabled)
        assertVisibleContentFits()
        attachScreenshot("Images — Dynamic Type")
        app.terminate()
        launch(scenario: "offline", tab: "images")
        XCTAssertTrue(app.staticTexts.containing(NSPredicate(format: "label CONTAINS %@", "demo fleet is offline")).firstMatch.waitForExistence(timeout: 8))
        attachScreenshot("Images — offline")
    }

    private func launch(scenario: String = "standard", tab: String = "chat", largeText: Bool = false, smallText: Bool = false, liveActivities: Bool = false) {
        app = XCUIApplication()
        app.launchArguments = ["--demo", "--ui-testing", "--scenario", scenario, "--tab", tab]
        if largeText { app.launchArguments.append("--large-text") }
        if smallText { app.launchArguments.append("--small-text") }
        if liveActivities { app.launchArguments.append("--test-live-activities") }
        app.launch()
        forcePortrait()
        XCTAssertTrue(waitUntil(timeout: 10) { self.chrome.exists && self.isShowing(tab) },
            "Demo must enter the native app on \(tab) without live credentials")
    }

    private func forcePortrait() {
        // Explicitly transition through landscape: a prior manual Simulator
        // rotation can otherwise leave the sensor state out of sync with XCTest.
        XCUIDevice.shared.orientation = .landscapeRight
        _ = waitUntil(timeout: 5) { self.app.windows.firstMatch.frame.width > self.app.windows.firstMatch.frame.height }
        XCUIDevice.shared.orientation = .portrait
        XCTAssertTrue(waitUntil(timeout: 8) {
            let frame = self.app.windows.firstMatch.frame
            return frame.height > frame.width && frame.width > 100
        }, "Each test starts with the actual app window in portrait")
    }

    // MARK: Chrome and menu

    /// The floating chrome: the menu button, the title pill and the glass actions,
    /// plus the strip on Chat. Chat stays alive underneath every other destination
    /// and XCUITest still lists its hidden elements, so Chat's chrome is matched
    /// first wherever the app is; use `chromeBottom` and `isShowing` for the screen
    /// that is actually showing.
    private var chrome: XCUIElement {
        app.descendants(matching: .any).matching(identifier: "screen-chrome").firstMatch
    }

    private var menuSheet: XCUIElement {
        app.descendants(matching: .any).matching(identifier: "menu-sheet").firstMatch
    }

    /// The pill naming a screen; on Chat it is the model picker.
    private func titlePill(for tab: String) -> XCUIElement {
        app.descendants(matching: .any).matching(identifier: tab == "chat" ? "model-picker" : "screen-title-\(tab)").firstMatch
    }

    private var destinationPills: XCUIElementQuery {
        app.descendants(matching: .any).matching(NSPredicate(format: "identifier BEGINSWITH 'screen-title-'"))
    }

    /// A destination's pill exists only while that destination is on screen; Chat
    /// is showing when no destination and no pushed or presented screen is, since
    /// its picker is always in the tree and its own bar stays hidden.
    private func isShowing(_ tab: String) -> Bool {
        if tab == "chat" {
            return titlePill(for: "chat").exists && destinationPills.count == 0 && app.navigationBars.count == 0
        }
        return titlePill(for: tab).exists
    }

    /// The menu button of the screen that is showing: the last one in the tree,
    /// after Chat's.
    private var menuButton: XCUIElement {
        let buttons = app.buttons.matching(identifier: "open-menu")
        return buttons.element(boundBy: max(0, buttons.count - 1))
    }

    /// Where the chrome's controls end on the screen that is showing, with the
    /// chrome's 12-point bottom padding. Its background fades on for another 28
    /// points, which the `screen-chrome` accessibility frame includes, so content
    /// is readable and reachable from here down.
    private var chromeBottom: CGFloat {
        let last: XCUIElement
        if destinationPills.count > 0 {
            last = destinationPills.firstMatch
        } else {
            let strip = app.buttons.matching(identifier: "chat-instrument").firstMatch
            last = strip.exists ? strip : titlePill(for: "chat")
        }
        return last.exists ? last.frame.maxY + 12 : app.windows.firstMatch.frame.minY
    }

    private func openMenu(file: StaticString = #filePath, line: UInt = #line) {
        if menuSheet.exists { return }
        // The chrome belongs to the roots: a pushed detail goes back to its root first.
        for _ in 0..<3 where !menuButton.isHittable {
            let back = app.navigationBars.buttons["BackButton"].firstMatch
            guard back.exists else { break }
            back.tap()
            _ = waitUntil(timeout: 3) { self.menuButton.isHittable }
        }
        tap(menuButton, file: file, line: line)
        XCTAssertTrue(menuSheet.waitForExistence(timeout: 5), "The menu sheet opens from the chrome", file: file, line: line)
    }

    private func closeMenu(file: StaticString = #filePath, line: UInt = #line) {
        tap(app.buttons["close-menu"], file: file, line: line)
        XCTAssertTrue(waitUntil { !self.menuSheet.exists }, "Close dismisses the menu", file: file, line: line)
    }

    /// Reaches a destination the way the owner does: through the menu's tile, or the
    /// wordmark for Chat, then waits for that screen's title pill.
    private func openScreen(_ tab: String, file: StaticString = #filePath, line: UInt = #line) {
        openMenu(file: file, line: line)
        tap(app.buttons["menu-\(tab)"], file: file, line: line)
        XCTAssertTrue(waitUntil { !self.menuSheet.exists }, "Choosing \(tab) closes the menu", file: file, line: line)
        XCTAssertTrue(waitUntil { self.chrome.exists && self.isShowing(tab) },
            "The \(tab) screen shows its title pill", file: file, line: line)
    }

    private func openConnectionSettings(file: StaticString = #filePath, line: UInt = #line) {
        openMenu(file: file, line: line)
        tap(app.buttons["connection-settings"], file: file, line: line)
        XCTAssertTrue(app.navigationBars["Connection"].waitForExistence(timeout: 5), "The Connection sheet opens from the menu", file: file, line: line)
    }

    /// Done on the Connection sheet returns to the menu underneath it.
    private func closeConnectionSettings(file: StaticString = #filePath, line: UInt = #line) {
        tap(app.navigationBars["Connection"].buttons["Done"], file: file, line: line)
        XCTAssertTrue(waitUntil { !self.app.navigationBars["Connection"].exists }, "Done closes Connection", file: file, line: line)
    }

    /// A new conversation starts from the menu, which holds the compose control.
    private func startNewConversation(file: StaticString = #filePath, line: UInt = #line) {
        openMenu(file: file, line: line)
        tap(app.buttons["new-chat"], file: file, line: line)
        XCTAssertTrue(waitUntil { !self.menuSheet.exists }, "Composing closes the menu", file: file, line: line)
        XCTAssertTrue(waitUntil { self.isShowing("chat") }, "Composing shows Chat", file: file, line: line)
    }

    private func savedConversation(containing title: String) -> XCUIElement {
        app.buttons.matching(NSPredicate(format: "identifier BEGINSWITH 'chat-row-' AND label CONTAINS %@", title)).firstMatch
    }

    /// Opens a saved conversation from the menu's list, which closes the menu.
    private func openSavedConversation(_ row: XCUIElement, file: StaticString = #filePath, line: UInt = #line) {
        openMenu(file: file, line: line)
        XCTAssertTrue(row.waitForExistence(timeout: 5), "The menu lists the conversation", file: file, line: line)
        tap(row, file: file, line: line)
        XCTAssertTrue(waitUntil { !self.menuSheet.exists }, "Opening a conversation closes the menu", file: file, line: line)
    }

    /// Swipes a conversation row in the menu until its Delete action shows.
    private func deleteAction(for rowID: String, file: StaticString = #filePath, line: UInt = #line) -> XCUIElement {
        let delete = app.buttons["delete-chat-" + String(rowID.dropFirst("chat-row-".count))]
        if !(delete.exists && delete.isHittable) {
            let row = app.buttons[rowID]
            XCTAssertTrue(row.waitForExistence(timeout: 5), "Missing \(rowID)", file: file, line: line)
            row.swipeLeft()
            XCTAssertTrue(delete.waitForExistence(timeout: 5), "Swiping the row reveals Delete", file: file, line: line)
        }
        return delete
    }

    // MARK: Viewports and fields

    /// The Machines list between the chrome and the bottom of the screen.
    private var machinesViewport: CGRect {
        let window = app.windows.firstMatch.frame
        let top = chromeBottom + 8
        let bottom = window.maxY - 20
        return CGRect(x: window.minX + 8, y: top, width: window.width - 16, height: max(0, bottom - top))
    }

    private var chatInput: XCUIElement {
        if app.textViews["chat-input"].exists { return app.textViews["chat-input"] }
        return app.textFields["chat-input"]
    }

    private var conversationInput: XCUIElement {
        if app.textViews["conversation-input"].exists { return app.textViews["conversation-input"] }
        return app.textFields["conversation-input"]
    }

    private func selectLibrarySection(_ label: String) {
        let segment = app.buttons["library-section-\(label)"]
        // A scrolled segment may report hittable while sitting underneath the
        // chrome's fade. Reveal it below the chrome before tapping.
        for _ in 0..<5 {
            if segment.exists, segment.frame.minY > chromeBottom + 4 { break }
            app.scrollViews.firstMatch.swipeDown(velocity: .slow)
        }
        tap(segment)
        XCTAssertTrue(segment.isSelected || waitUntil { segment.isSelected }, "The Library section changed to \(label)")
    }

    private func openStorageItem(_ item: XCUIElement, file: StaticString = #filePath, line: UInt = #line) {
        XCTAssertTrue(app.navigationBars["Model storage"].waitForExistence(timeout: 5), file: file, line: line)
        revealFully(item, file: file, line: line) {
            let window = app.windows.firstMatch.frame
            let navigation = app.navigationBars["Model storage"].frame
            var top = navigation.maxY + 8
            var bottom = window.maxY - 20
            let search = app.searchFields["Filter model copies"]
            if search.exists && search.isHittable {
                // Native iOS can put search in bottom chrome or below the title.
                if search.frame.midY > window.midY { bottom = search.frame.minY - 24 }
                else { top = max(top, search.frame.maxY + 8) }
            }
            return CGRect(x: navigation.minX + 8, y: top,
                width: navigation.width - 16, height: max(0, bottom - top))
        }
        tap(item, file: file, line: line)
        XCTAssertTrue(app.navigationBars["Stored model"].waitForExistence(timeout: 5),
            "Tapping the visible model copy opens its detail", file: file, line: line)
    }

    private func focusConnectionField(_ field: XCUIElement, file: StaticString = #filePath, line: UInt = #line) {
        revealFully(field, file: file, line: line) {
            let navigation = app.navigationBars["Connection"].frame
            let scroll = app.scrollViews.containing(.secureTextField, identifier: field.identifier).firstMatch.frame
            let top = max(navigation.maxY, scroll.minY) + 8
            let bottom = min(scroll.maxY, app.windows.firstMatch.frame.maxY) - 20
            return CGRect(x: navigation.minX + 8, y: top,
                width: navigation.width - 16, height: max(0, bottom - top))
        }
        tap(field, file: file, line: line)
        XCTAssertTrue(app.keyboards.firstMatch.waitForExistence(timeout: 5),
            "Tapping the fully visible credential field opens the real keyboard before typing", file: file, line: line)
        XCTAssertTrue(waitUntil { field.frame.maxY <= self.app.keyboards.firstMatch.frame.minY },
            "The focused credential field stays above the keyboard", file: file, line: line)
    }

    private func revealConversationPhoto(named name: String = "Photo 1.jpg", file: StaticString = #filePath, line: UInt = #line) {
        // The latest reply scrolls to the bottom. On a short screen the earlier
        // photo leaves the LazyVStack's accessibility tree until scrolled back.
        let photo = app.images.matching(identifier: name).firstMatch
        revealFully(photo, missingAbove: true, file: file, line: line) { self.conversationViewport }
        XCTAssertGreaterThan(photo.frame.width, 30, "The saved message renders its actual photo", file: file, line: line)
        assertVisibleContentFits(file: file, line: line)
    }

    /// The thread between the chrome, which the thread scrolls under, and the composer.
    private var conversationViewport: CGRect {
        let scroll = app.scrollViews.firstMatch.frame
        let composer = app.descendants(matching: .any).matching(identifier: "chat-composer").firstMatch.frame
        // The chrome and its strip lie over the top of the thread, so a drag that
        // starts on them never reaches the scroll view: the readable area begins below.
        let top = max(scroll.minY, chromeBottom) + 8
        let bottom = composer.minY - 8
        return CGRect(x: scroll.minX + 8, y: top, width: scroll.width - 16, height: max(0, bottom - top))
    }

    /// AX can call a control hittable while only a sliver is visible. Move by
    /// bounded, measured drags so small screens do not alternate past a target.
    /// Each caller supplies the actual content area excluding its visible chrome.
    private func revealFully(_ element: XCUIElement, missingAbove: Bool = false,
        file: StaticString = #filePath, line: UInt = #line, viewport: () -> CGRect) {
        for _ in 0..<20 {
            let bounds = viewport()
            XCTAssertGreaterThan(bounds.height, 80, "Expected a usable scroll viewport", file: file, line: line)
            if element.exists && bounds.contains(element.frame) { return }
            let maxStep = min(CGFloat(180), bounds.height * 0.55)
            let wanted = element.exists ? bounds.midY - element.frame.midY : (missingAbove ? maxStep : -maxStep)
            let step = wanted < 0 ? -min(maxStep, max(24, -wanted)) : min(maxStep, max(24, wanted))
            let origin = app.windows.firstMatch.coordinate(withNormalizedOffset: .zero)
            let start = origin.withOffset(CGVector(dx: bounds.midX, dy: bounds.midY - step / 2))
            let end = origin.withOffset(CGVector(dx: bounds.midX, dy: bounds.midY + step / 2))
            start.press(forDuration: 0.05, thenDragTo: end, withVelocity: .slow, thenHoldForDuration: 0.1)
        }
        XCTAssertTrue(element.exists && viewport().contains(element.frame),
            "The entire \(element.identifier) must be visible inside \(viewport()) before interaction; frame \(element.frame)",
            file: file, line: line)
    }

    private func tap(_ element: XCUIElement, file: StaticString = #filePath, line: UInt = #line) {
        let appeared = element.exists || element.waitForExistence(timeout: 5)
        if !appeared || !element.isHittable {
            for _ in 0..<7 {
                let isAbove = element.exists && element.frame.maxY < app.windows.firstMatch.frame.midY
                if isAbove { app.swipeDown(velocity: .slow) }
                else { app.swipeUp(velocity: .slow) }
                if element.exists && element.isHittable { break }
            }
            if element.exists { settle(element) }
        }
        XCTAssertTrue(element.exists, "Missing \(element)", file: file, line: line)
        XCTAssertTrue(element.isHittable, "Control cannot be reached: \(element)", file: file, line: line)
        XCTAssertTrue(element.isEnabled || waitUntil { element.isEnabled },
            "Control stayed disabled: \(element)", file: file, line: line)
        element.tap()
    }

    private func replaceText(in element: XCUIElement, with replacement: String) {
        tap(element)
        let current = element.value as? String ?? ""
        element.typeText(String(repeating: XCUIKeyboardKey.delete.rawValue, count: current.count) + replacement)
    }

    private func assertInsideWindow(_ element: XCUIElement, file: StaticString = #filePath, line: UInt = #line) {
        XCTAssertTrue(element.exists, file: file, line: line)
        let viewport = app.windows.firstMatch.frame.insetBy(dx: -1, dy: -1)
        XCTAssertTrue(viewport.contains(element.frame), "\(element.identifier) is outside window: \(element.frame), window \(viewport)", file: file, line: line)
    }

    private func assertChatComposerIsUnobscured(file: StaticString = #filePath, line: UInt = #line) {
        let input = chatInput
        assertInsideWindow(input, file: file, line: line)
        let window = app.windows.firstMatch.frame
        var bottom = window.maxY
        // The chrome hides while typing in a compact height; the window's top stands in then.
        let top = chromeBottom
        if app.keyboards.firstMatch.exists {
            bottom = app.keyboards.firstMatch.frame.minY
        }
        XCTAssertLessThanOrEqual(input.frame.maxY, bottom + 2,
            "Chat input must stay above the keyboard or screen edge", file: file, line: line)
        XCTAssertGreaterThanOrEqual(input.frame.minY, top - 2,
            "Chat input must stay below the chrome", file: file, line: line)
        XCTAssertTrue(input.isHittable, "Chat input remains reachable at large Dynamic Type", file: file, line: line)
    }

    private func assertRetryIsAboveComposer(file: StaticString = #filePath, line: UInt = #line) {
        let retry = app.buttons["retry-response"]
        let composer = app.descendants(matching: .any).matching(identifier: "chat-composer").firstMatch
        XCTAssertTrue(waitUntil {
            guard retry.exists, composer.exists else { return false }
            return retry.frame.maxY <= composer.frame.minY - 2
                && retry.frame.minY >= self.chromeBottom
        }, "The failed/stopped response must automatically reveal Retry between the chrome and the composer", file: file, line: line)
        XCTAssertTrue(retry.isHittable, "Retry is visibly reachable without a corrective test swipe", file: file, line: line)
    }

    private func assertCompletedResponseIsAboveComposer(file: StaticString = #filePath, line: UInt = #line) {
        let copy = app.buttons["Copy response"].firstMatch
        let composer = app.descendants(matching: .any).matching(identifier: "chat-composer").firstMatch
        XCTAssertTrue(waitUntil {
            guard copy.exists, composer.exists, copy.frame.width > 0 else { return false }
            return self.conversationViewport.contains(copy.frame)
        }, "A completed response must automatically reveal Copy fully above the composer", file: file, line: line)
        XCTAssertTrue(copy.isHittable,
            "The completed response action is reachable without a corrective test swipe", file: file, line: line)
    }

    /// Read a single atomic accessibility snapshot. Vertical scrolling is allowed;
    /// horizontal overflow and a label escaping its own card are not.
    private func assertVisibleContentFits(file: StaticString = #filePath, line: UInt = #line) {
        let snapshot: XCUIElementSnapshot
        do { snapshot = try app.snapshot() }
        catch {
            XCTFail("Could not capture app layout: \(error)", file: file, line: line)
            return
        }
        func firstWindow(in node: XCUIElementSnapshot) -> XCUIElementSnapshot? {
            if node.elementType == .window { return node }
            for child in node.children {
                if let window = firstWindow(in: child) { return window }
            }
            return nil
        }
        let viewport = firstWindow(in: snapshot)?.frame ?? snapshot.frame
        XCTAssertGreaterThan(viewport.width, 100, file: file, line: line)
        let checkedTypes: Set<XCUIElement.ElementType> = [.staticText, .button, .textField, .textView, .secureTextField]
        let cardPrefixes = ["model-card-", "artifact-card-", "download-row-", "hub-result-", "request-row-", "message-", "storage-item-"]
        var checked = 0
        func inspect(_ node: XCUIElementSnapshot, card: CGRect? = nil) {
            // Keyboard virtual/preview frames are owned by iOS, outside app layout.
            guard node.elementType != .keyboard else { return }
            let frame = node.frame
            let ownCard = cardPrefixes.contains { node.identifier.hasPrefix($0) } ? frame.insetBy(dx: -2, dy: -2) : card
            if checkedTypes.contains(node.elementType), frame.width > 0, frame.height > 0,
               frame.intersects(viewport), frame.intersection(viewport).height > 8 {
                XCTAssertGreaterThanOrEqual(frame.minX, viewport.minX - 2,
                    "Left overflow: \(node.identifier) \(node.label) \(frame)", file: file, line: line)
                XCTAssertLessThanOrEqual(frame.maxX, viewport.maxX + 2,
                    "Right overflow: \(node.identifier) \(node.label) \(frame)", file: file, line: line)
                if node.elementType == .staticText, let ownCard {
                    XCTAssertTrue(ownCard.contains(frame),
                        "Label leaves its card: \(node.label), text \(frame), card \(ownCard)", file: file, line: line)
                }
                checked += 1
            }
            for child in node.children { inspect(child, card: ownCard) }
        }
        inspect(snapshot)
        XCTAssertGreaterThan(checked, 3, "Expected visible app content to measure", file: file, line: line)
    }

    private func waitUntil(timeout: TimeInterval = 8, _ condition: @escaping () -> Bool) -> Bool {
        let predicate = NSPredicate { _, _ in condition() }
        return XCTWaiter.wait(for: [XCTNSPredicateExpectation(predicate: predicate, object: nil)], timeout: timeout) == .completed
    }

    private func attachScreenshot(_ name: String) {
        guard app != nil else { return }
        // Full-display captures preserve rotation; app-window captures on the
        // current Simulator can crop landscape into a portrait-sized canvas.
        let attachment = XCTAttachment(screenshot: XCUIScreen.main.screenshot())
        attachment.name = name
        attachment.lifetime = .keepAlways
        add(attachment)
    }
}
