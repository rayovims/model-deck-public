# Verification

Native project: `Ownlight.xcodeproj`, scheme `Ownlight`. Tests run on this Mac with Xcode 26.4 and iOS 26.4 Simulator. The physical-device target supports iOS 17 and later.

## Test isolation

All chat, load/unload, download and deletion test operations use the in-process `DemoBackend`. Network contract tests use an isolated URLProtocol transport. UI tests explicitly launch demo mode. No DGX inference, model loading, file deletion or session change is performed for iOS testing.

The only live requests are authenticated GETs through the app's intended native Foundation transport; the owner key is never printed or bundled. On September 10, 2026, both GET state and GET storage returned HTTP 200. The app's actual Swift DTOs decoded 14 models, two machines, 20 storage copies and two disks. An earlier storage check returned HTTP 404 while the separate backend agent was implementing that feature; the app also handles older servers with an update-needed message.

## Build and signing

The simulator build uses normal Xcode ad-hoc signing, including a generated application identifier. The real Simulator Keychain save/replace/load/delete test passes; it does not mock secure storage. iPhone builds use automatic signing with the team and bundle prefix from `Config/Local.xcconfig`. Simulator execution and hardware compilation do not establish that a particular phone is provisioned.

## Automated verification

- Core, media and store tests: **36 passed, zero failures**. Results: `.build/Results/Final-Core-Recovery.xcresult`.
- Signed Simulator build-for-testing: passed. Log: `.build/final-simulator-build.log`.
- Release compilation for generic iPhone hardware: passed with signing disabled for this compile-only check. Log: `.build/final-device-release-build.log`.

| Device and configuration                             | Verified coverage                                                                                                                                                                                                                                       | Result bundles under `.build/Results`                                                             |
| ---------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------- |
| iPhone 15 Pro, 393 × 852 pt                          | All 24 UI scenarios passed across the full suite and focused corrections.                                                                                                                                                                               | `Full-iPhone15Pro.xcresult`, `Refined-iPhone15Pro.xcresult`, `Photo-Storage-iPhone15Pro.xcresult` |
| iPhone SE, 375 × 667 pt                              | All 24 UI scenarios passed: 21 in the full run, followed by all three corrected cases passing together.                                                                                                                                                 | `Full-iPhoneSE.xcresult`, `Refined-iPhoneSE.xcresult`                                             |
| iPhone SE, actual system accessibility text size AX3 | Six scenarios covered: every tab, keyboard/chat history, failed-response retry, model/file details and defaults, server credential settings, and storage preview/confirmation. The final chat regression run passed all three cases with zero failures. | `System-AX3-iPhoneSE.xcresult`, `Verified-AX3-Chat.xcresult`                                      |
| iPad mini (A17 Pro), 744 × 1133 pt                   | Four scenarios passed together with zero failures: onboarding, all native tabs/Connection, keyboard/chat history, and landscape navigation/keyboard.                                                                                                    | `Verified-iPad-mini.xcresult`                                                                     |

The full phone suite also covers dark appearance, small text, long names, load/unload affordances, model defaults, profile and artifact removal, Discover/downloads, pause/resume/cancel, protected storage and per-machine deletion, requests/OpenCode clipboard export, locked sessions and offline recovery. Each scenario uses real native controls. Layout assertions check horizontal bounds and card containment; completion/retry assertions require controls to be visible above the composer without a corrective test swipe.

Initial failures were investigated with the recorded UI hierarchy and screenshots, then corrected and rerun. The matrix counts distinct scenarios across those runs; it does not describe the earlier full bundles as zero-failure runs. Earlier failed bundles remain locally available for traceability.

## Visual and interaction checks

Manual computer use exercised the native keyboard and Send control, plus portrait/landscape Simulator presentation. XCTest additionally operated the real software keyboard, native Photos picker, sheets, navigation, confirmation alerts and clipboard. Selected unedited images are included in [screenshots/README.md](screenshots/README.md).

Testing found and fixed the following visible behaviors:

- Completed responses and Retry now scroll into view after their final layout.
- Accessibility-sized chat uses fully measured message rows to avoid blank areas caused by changing lazy row-height estimates. Its editor spans the full width with actions in a separate row.
- Landscape typing keeps the composer and keyboard controls reachable.
- Long model names and label/value facts wrap or stack within their available width.
- Photo and storage tests reveal their targets precisely on short screens. Credential tests verify keyboard focus, and iPad tests recognize the native top tabs.
- A saved-key regression verifies failed startup recovery, explicit retry, demo exit, successful reconnection and Keychain cleanup without re-entering the key.

The AX3 checks use `simctl ui … content_size accessibility-extra-large`, including native sheets; the system setting was restored to `large` afterward. The debug-only `--large-text` flag alone does not establish the text size of every native sheet. Model-defaults screenshots show the first field at AX3; the normal-size defaults test also edits, saves and reopens a numeric value. Physical-device installation, older iOS runtimes and every possible content/font-size combination were not exercised.

Shell syntax, project builds and Git whitespace checks passed. The deliverable file set was scanned privately against the existing dedicated owner key; no credential, environment file or signing profile is included.

## Additional hands-on pass after permission approval

On September 10, Accessibility and Screen Recording both reported granted. The original CLI connection stalled while reading Simulator accessibility and returned a black Mac-window capture. The alternate computer-use connection successfully exposed native controls and screenshots, so the manual pass continued through it.

- **iPad mini:** typed and sent a prompt, inspected the completed response and Activity entry, switched between Chat, Activity and Library, selected a Simulator sample photo in the native Photos picker, confirmed its prepared thumbnail, and sent an image-only message. Model details, scrolling through generation settings, and the downloaded-file deletion confirmation were inspected. Cancel returned to the intact downloaded-file details.
- **iPhone SE:** launched from the home-screen icon, scrolled onboarding, entered demo mode, pressed an actual software-keyboard key, sent the message, dismissed the keyboard, and verified the completed response's Copy control above the composer. Connection settings scrolled to the lower service-key instructions and appearance controls; the address and explanatory text wrapped within the narrow screen.
- **iPhone 15 Pro:** used the Simulator's native Rotate control to inspect portrait and landscape, then restored upright portrait. Some coordinate taps in phone windows had no effect and are not counted as successful interactions; the previously completed XCTest phone-navigation coverage remains the evidence for those flows.

No new application layout defect was found in this pass, and no application source changes or additional automated test runs were needed. These interactions used the offline demo; no live inference, model loading or deletion was performed. Computer-use screenshots are also visible in the task's tool history.

## Review pass on September 11, 2026

After the review fixes (coalesced refresh, deferred conversation creation, retry body parity, key-rejection message, app-switcher privacy cover, shared OpenCode export, native empty states and copy), the unit suite passed 37 of 37 and the UI suite passed 24 of 24 on the dedicated Ownlight iOS Tests simulator (iPhone 17 Pro, iOS 26.4). Every tab was also screenshotted in light, dark, and long-name configurations on a separate simulator from the same build.

## Layout pass on September 11, 2026

Library, Discover, Activity, and Model storage now present lists as grouped rows (`DeckGroup` and `DeckRow`) instead of stacked cards; Activity leads with one figure and a summary line; the empty chat no longer shows prompt suggestions; duplicate headings under the navigation titles were removed; the card radius is 12 points. Every accessibility identifier was kept. Results on the dedicated Ownlight iOS Tests simulator (iPhone 17 Pro, iOS 26.4): unit suite 37 of 37, UI suite 24 of 24 in 623 seconds. A Release compile for physical iPhone hardware (`generic/platform=iOS`, signing disabled) succeeded with no warnings in app sources. Screens were captured in light, dark, and long-name configurations from the same build.

## Queued messages on September 14, 2026

The composer now queues a message while this conversation's reply runs (`DeckStore.queues`, `ChatView.queuedRows`), sends one queued message after each completed reply, holds the queue after a stopped or failed reply until Send or a new message, and keeps the model the conversation used when the message was queued. On the dedicated Ownlight iOS Tests simulator (iPhone 17 Pro, iOS 26.4): unit suite 66 of 66, including three new StoreTests for auto-send, hold and manual send, and resume after a new message; UI suite 33 of 34 in 913 seconds, with the new `testAQueuedMessageWaitsThroughAStopAndSendsOnRequest` passing. The one failure, `testLandscapeTabsAndKeyboardStayInsideSafeArea`, stopped at its first rotation wait before any interaction and passed on the Ownlight iPhone 17 Pro Max QA simulator from the same build, so it is that simulator's rotation state rather than the app.

## Level with the web client on September 14, 2026

The app now mirrors the web client through its dark instrument panel restyle (`ownlight` commit `7a11980`): a Machines tab fed by the guard's own machine list (`Fleet.swift` mirrors `lib/machines.ts`), machine labels beside every model in Chat, Library, Activity and the Connect sheet, Markdown replies with tables, task lists and copyable code (`Markdown.swift` mirrors `components/markdown.tsx`), Library grouped by loaded state with Chat and Load or Unload beside each row, Discover destinations read from the machines that store models, and the blue-tinted dark ramp with bundled IBM Plex Sans and Plex Mono. Light appearance and the appearance setting are gone, as on the web.

On the dedicated Ownlight iOS Tests simulator (iPhone 17 Pro, iOS 26.4): unit suite 75 of 75, including nine new FleetTests for the fleet join, model titles, destination labels, the registry-entry checks, the Markdown parser and the font registration. The UI suite has 37 scenarios, with new ones for the Machines tab and its registry entry, the Library row controls and a Markdown reply. An earlier full run passed 36 of 37, the one failure being the new Machines scenario tapping its field under the tab bar, which the test now reveals first. On the final build the full run was stopped by macOS for low memory after 26 scenarios had passed; the remaining 11 ran on their own and passed 10, and the one failure, the session picker not switching to the imported history, passed on an immediate rerun of that scenario, so it is a flaky menu tap in XCTest rather than the app. Every scenario has passed on this build. Screenshots of every tab were taken at 393 points on an iPhone 15 Pro simulator from the same build and read against the design rules: one dominant number per screen, no stat tiles, no decorative tiles in Discover, Plex everywhere including the navigation and tab chrome. Two layout corrections came out of that review before the final run: the Machines note only appears when the list leaves something out, and it stacks under its button at accessibility text sizes.

## Machine lanes and Windows PCs on September 15, 2026

The app now matches web commits `6d9eb1d`, `28f856d`, `27870d7`, `a4d341a`, `ea5da3a`, `144f0b3` and `2c70ea5`. Any number of conversations can send to a loaded model at once, and a lock no longer blocks the composer. Each machine's lane (`state.lanes`) disables only that machine's Library, Create profile, Model settings and storage controls. Machines shows each lane's requests or operation, leads a Windows PC with its GPU memory, offers Put to sleep and Wake up, and Add a machine produces a Windows PC entry. A GGUF copy held only by a Windows PC gets its llama.cpp profile there.

New unit tests: FleetTests for Windows PC inference and power state, lane lookup, PC profile placement, the GPU-first memory reading, the PC summary and the Windows PC registry entry; CoreTests for the power routes, tolerant lane and power decoding, and the guard's PC reading with a power note; StoreTests for a held machine disabling only its own controls, a locked deck that still sends, a guard without lanes, wake and sleep under a lock, and an open conversation keeping its model; MonitorTests for a load on the M3 Ultra while Spark 1 serves, the PC's sleep and wake with each refusal, PC profile placement and the tuning refusal.

New UI scenarios: `testAWindowsPCLeadsWithItsGPUsAndSleepsAndWakes`, `testACopyHeldOnlyByThePCGetsItsProfileThere`, `testAMachineShowsItsRequestsInsteadOfALock` (which also loads a model on the M3 Ultra while the Sparks serve), `testASecondConversationSendsWhileAnotherReplyRuns` and `testALockedDeckLeavesTheComposerToTheGuard`. The Machines scenario also opens the Windows PC form. Two scenarios changed to match the web: the credential test removes both saved keys by saving empty fields, and the retry test expects Retry to stay after a successful reply.

The first full UI run passed 39 of 42. Two chat scenarios, the keyboard conversation and the photo picker, failed with the app's main thread busy for more than 30 seconds after a completed reply was scrolled back. Samples of the app showed SwiftUI re-placing the conversation's lazy stack every frame. The keyboard scenario passed 5 of 5 iterations on commit `f81fba9` and hung on the working tree. Bisecting traced the hang to Retry, now shown after every settled reply, drawn as a `.bordered` button inside that lazy stack. With the default borderless style it passed 5 of 5 iterations, and Retry stays in the same place.

Results on the final build, on the dedicated Ownlight iOS Tests simulator (iPhone 17 Pro, iOS 26.4): unit suite 87 of 87, UI suite 41 of 42 in 1,227 seconds. The one failure, `testLandscapeTabsAndKeyboardStayInsideSafeArea`, stops at its first rotation wait before any interaction. It failed the same way when rerun alone on that simulator and passed on a stock iPhone 17 Pro simulator (iOS 26.4) built from the same source, so it is that simulator's rotation state, as on September 14. Other agents' simulators were running on this Mac during these runs. No live wake, sleep, load or inference was performed; every power change, load and chat went through `DemoBackend`.

## Braun Instrument Panel redesign, September 15, 2026

The app moved to the design the owner approved from the 440 × 956 pt previews: the re-valued warm charcoal ramp with bone legends and one signal yellow (`Theme.swift`), the instruments themselves (`Instruments.swift`: tuning scale, rate figure, memory grille, state mark, model track, instrument panel and the button styles), the redesigned Chat, Machines, Library, Discover, Activity and Connection screens, and the DEBUG gallery behind `--gallery`. IBM Plex and its `UIAppFonts` entries are gone; type is the system font, with `.deckFigure` for every rate figure and scale numeral.

Verified on the regenerated project:

- `xcodegen generate`, then a Release compile for generic iPhone hardware (`generic/platform=iOS`, signing disabled for this compile-only check): succeeded, with no warning or error printed, producing `Release-iphoneos/Ownlight.app`.
- On the dedicated Ownlight iOS Tests simulator (iPhone 17 Pro, iOS 26.4), `./scripts/test.sh`: unit suite **99 of 99** with zero failures in 46.9 seconds, and UI suite **43 of 43** with zero failures in 1,184 seconds. The forty-third scenario is `testTheChatPanelKeepsItsGrilleOnlyWhileTheConversationIsEmpty`, which proves the panel rule the owner asked for: the memory grille shows on an empty conversation, collapses to the reading line once the thread holds a message or a reply runs, and the panel opens the machine detail on a tap. The unit total is CoreTests 29, FleetTests 10, MediaTests 5, MonitorTests 26, StoreTests 16 and the new ThemeTests 13, which cover the scale ceiling's nice steps and its sticky hold, the rate format, the grille's pitch and lit-cell arithmetic, the state-mark forms and the theme resolving figures without a bundled font.
- Nothing failed, so no scenario was rerun and no scenario was flaky. `testLandscapeTabsAndKeyboardStayInsideSafeArea`, which stopped at its first rotation wait on this simulator on September 14 and 15, passed here in 33.3 seconds on the first attempt.
- No application source change was needed. The scenarios that touch the redesigned structure passed as written: New conversation inside the Conversations sheet, the "N of M GiB in use" grille labels and memory rows on Machines, the Library row's Chat and Load or Unload, and the instrument panel, which `conversationViewport` now excludes from the readable area of the thread.
- One test still described the old presentation: the iPad top-tab symbol map in `tabButton`, which named Discover's retired `sparkle.magnifyingglass` glyph. It now names the `magnifyingglass` the tab uses. That map is the iPad path only, so the iPhone suite above, whose runner was built before the correction, neither exercised nor depended on it; `testNativeTabsAndConnectionSheet` was rerun with the correction on the Ownlight Native iPad mini simulator and passed, 1 of 1 in 34.0 seconds.

Every run used the offline `DemoBackend`; no machine was woken, slept, loaded or asked for inference.

## Camera, loading Live Activity and chat controls, September 16, 2026

The chat panel now places memory, GPU, watts and temperature beside the right-aligned rate figure; its tuning scale is removed. The model picker has a disclosure chevron. The attachment menu offers the native camera and photo library, appends mixed selections up to four images per message, and preserves photos when the draft is first saved for Web tools or a failed send. Camera images use the existing bounded, metadata-free JPEG pipeline. Conversation history exposes a visible trash control and confirms the named chat, including stopping its response and clearing its queue. Successful deletion cannot be reversed by an older poll.

Model loads create a WidgetKit Live Activity with compact, expanded and minimal Dynamic Island presentations and a Lock Screen card. Percentages are explicitly estimated and cannot claim completion before the server confirms it. The app polls for a finite iOS background execution window, holds that window through the terminal ActivityKit update, and marks a reading stale after 15 seconds without updates. Continuous updates after suspension require backend ActivityKit push support, which is outside this iOS workspace. No credentials, server addresses or conversation content enter the activity payload.

- Final unit run: **114 passed, zero failures**, using `scripts/test.sh --unit-only`. Log: `.build/ownlight-final-unit.log`.
- Final full UI run on the dedicated iPhone 17 Pro simulator (iOS 26.4): **46 passed, zero failures**, in 1,327.9 seconds, using `scripts/test.sh --ui-only`. This includes the final draft-preservation fix, background lifecycle fixes, and expanded Dynamic Island insets. Log: `.build/ownlight-final-ui.log`.
- Focused UI pass: **5 passed, zero failures**, covering camera cancellation/capture/removal/four-image send, native Photos selection and reopen, visible chat deletion with Cancel, compact chat telemetry, and the actual compact/expanded Dynamic Island. This pass preceded the draft-preservation and background-lifecycle review fixes; the full regression run below exercises the final source. Results: `.build/DerivedData/Logs/Test/Test-Ownlight-2026.09.16_00-40-40--0400.xcresult`.
- Final Release compilation for generic iPhone hardware, with signing disabled for the compile check: **succeeded**. Log: `.build/ownlight-final-phone-compile.log`.
- Separate iPhone SE (375 × 667 pt, iOS 26.4) pass: **4 passed, zero failures**, covering every tab at accessibility text with long names, camera attachments and draft preservation, compact telemetry/machine details, and deleting the open conversation. Results: `.build/OwnlightFeatures-SE.xcresult`.

Camera hardware is unavailable in Simulator. Its capture-flow tests use an explicitly labelled offline fixture requiring both `--demo` and `--ui-testing`; permission, orientation, JPEG sizing and metadata handling have unit coverage. A real camera capture still needs a phone check. All requests, loads and deletions in these tests use the offline fixture only.

Manual computer use on the iPhone SE simulator opened the attachment menu, used the labelled camera fixture, sent its photo, inspected the completed reply and compact telemetry, opened model selection through the chevron, and opened then cancelled the named conversation deletion. The camera photo reached the conversation and Cancel preserved its history row. The cua-driver CLI failed while reading Simulator; the alternate computer-use connection completed this pass with before/after screenshots.

## The Claude Design "Ownlight - App" redesign and the Tasks screen, September 18, 2026

Every screen now follows the Claude Design mock "Ownlight - App": warm charcoal with one teal signal, Space Grotesk for what reads and Space Mono for what is measured (both bundled under the SIL Open Font License and registered for the app and the widget), floating glass chrome over every destination, and a menu sheet in place of the tab bar. Chat carries a telemetry strip (rate with its recent trace, watts, temperature, GPU) under the model pill; the menu holds Tasks, Library, Machines, Discover and Activity with a live reading each, the conversations and New conversation. Library, Machines, Discover and Activity were rebuilt to their artboards; Tasks is new and mirrors the web client's Tasks page against the guard's `orchestration` routes, with demo fixtures that stream a conversation reply and step a coding task through its phases.

- Final unit run on the dedicated iPhone 17 Pro simulator (iOS 26.4): **127 passed, zero failures**, in 75.1 seconds, using `scripts/test.sh --unit-only`. Log: `.build/ownlight-design-unit.log`. This includes 12 new task tests (words and marks, request ids, the wake helper, the demo routes for starting, following, stopping and retrying a task, adding a project) and the theme tests for the bundled faces and the conversation times.
- Final full UI run on the iPhone 17 Pro simulator (iOS 26.4, Photos seeded with the app icon): **49 passed, zero failures**, in 1,351.7 seconds, using the whole `OwnlightUITests` class on the final build. Log: `.build/ownlight-design-ui.log`; results: `.build/DerivedData-uitests/Logs/Test/Test-Ownlight-2026.09.18_02-58-35--0400.xcresult`. The suite was rewritten for the menu navigation (every "tab" walk now opens the menu and taps a tile, conversations open and delete from the menu's rows, the Discover search is a text field, the Library segments are buttons) and gained three tests: the menu lists every destination with a reading and the demo conversation; Tasks opens from the menu, a running conversation completes and takes a follow-up; a coding task's detail shows its steps, result and tests. The Dynamic Island test still passes, so the widget extension registers the bundled faces.
- Screens were captured with `xcrun simctl io screenshot` through the DEBUG launch arguments, at the default size and at accessibility 3, on iPhone 17 Pro, and compared against the artboards; the captures in `docs/screenshots/design-*.png` are unedited. An accessibility-size layout loop in the first cut of the chrome (the strip's hairline rules grew with every proposal) was found this way and fixed by giving the chrome its own height.
- iPad mini: Chat, the menu sheet and Machines were captured once; the chrome keeps the content's 760-point measure.
- Not verified here: a real device, the Live Activity's fonts on the Lock Screen, VoiceOver traversal beyond the labels the UI tests read, and the task service against the live guard (the demo fixtures follow `lib/task-types.ts`; the guard's own routes were not exercised from the phone).

## September 26, 2026: Ownlight identity

The app, targets, scheme and shared artwork now use Ownlight. Neutral black
surfaces, white text and a blue signal replace the warm palette. The new open O
is shared by the app icon, in-app mark and web favicon. Existing installs can
keep their bundle identity and Keychain through the local bundle-suffix setting.

The renamed native target passed 166 unit tests and all 58 interaction tests
on iPhone 17 Pro with iOS 27.0, with zero failures. The final public source also
built with generic signing configuration and passed 166 unit tests on iOS 26.4.
The final icon, connection screen and navigation were reviewed on that simulator.
[Current captures](screenshots/README.md) use the offline demo. No live server,
model or machine was changed.
