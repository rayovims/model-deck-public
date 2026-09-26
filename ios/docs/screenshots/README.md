# Verified simulator screenshots

## Ownlight identity

September 26, 2026, iPhone 17 Pro on iOS 26.4. The public build uses the
Ownlight name, open O mark, neutral black surfaces and blue accent. These
unedited simulator captures use the offline demo and contain no owner data.

- [Connection screen and logo](ownlight-onboarding.png)
- [Navigation and new palette](ownlight-menu.png)

The captures below document earlier designs and predate the Ownlight palette.

## September 18 design

September 18, 2026, iPhone 17 Pro on iOS 26.4, using only the offline demo. These nine are `xcrun simctl io screenshot` captures of the Debug build after the Claude Design "Ownlight - App" redesign, taken through the app's DEBUG launch arguments (`--demo --ui-testing` with `--chat`, `--send`, `--menu`, `--tab`, `--scenario` and `--large-text`), unedited.

| Image                                                    | What it shows                                                                                                                                          |
| -------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------ |
| [Chat while generating](design-chat-generating.png)      | The floating chrome with the model pill, the telemetry strip with the live rate and its trace, the breathing "Generating" line, and the teal Stop key. |
| [Chat after a reply](design-chat-reply.png)              | The owner's bubble, the reply on the canvas, its measurements in Space Mono, Retry response and the glass composer.                                    |
| [Menu sheet](design-menu.png)                            | The five destination tiles with live readings, the conversations and New conversation.                                                                 |
| [Chat at accessibility text](design-chat-large-text.png) | The strip as two rows of two cells and the composer split into two rows at the accessibility 3 size.                                                   |
| [Library](design-library.png)                            | Profiles and Files segments, the loaded model's card with Chat, Unload and its track, the profiles on disk with Load.                                  |
| [Machines](design-machines.png)                          | Each fleet section with its lane activity, memory figures, grilles, readings lines, the loaded model and the PC's power control.                       |
| [Discover](design-discover.png)                          | The search capsule with the format menu, the transfer card with its live meter, and the popular models.                                                |
| [Activity](design-activity.png)                          | The parallel scenario: the hero rate, the tuning scale, the readings line and the requests in flight.                                                  |
| [Tasks](design-tasks.png)                                | The task service's conversations and tasks with their status marks, the projects and New conversation.                                                 |

## Earlier captures

September 16, 2026, iPhone 17 Pro on iOS 26.4, using only the offline demo:

| Image                                                       | What was verified                                                                                                                   |
| ----------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------- |
| [Compact chat telemetry](chat-compact-telemetry.png)        | Machine readings replace the tuning scale, the large rate stays on the right, and the model title has a disclosure chevron.         |
| [Model loading in Dynamic Island](model-loading-island.png) | The expanded system Live Activity shows the model, machine, estimated progress and elapsed time without clipping its rounded edges. |

These two originals come from the final 46-of-46 UI run, `.build/DerivedData/Logs/Test/Test-Ownlight-2026.09.16_00-47-24--0400.xcresult`, attachments `9C93614D-1D4E-4AF5-8E3A-27B2667324FA` and `5321D462-8190-4A30-A569-558186C6EEF2`. Both PNGs are copied without modification.

## Earlier captures

These are unedited XCTest screenshots from dedicated iPhone 15 Pro and iPhone SE simulators on iOS 26.4, captured on September 10, 2026. Every screen uses the app’s isolated demo backend. Model names, messages, downloads, and storage operations are fixtures; no live machine was changed. The attached photo is this project’s original app icon.

| Image                                                | What was verified                                                                                                                                                      | Source test and result bundle                                                                    |
| ---------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------ |
| [Chat with a photo](chat-with-photo.png)             | Native Photos selection prepares an image attachment and enables Send without text. The same test also sends and reopens the image message.                            | `testPhotoPickerAttachesSendsAndReopensAnImageOnlyMessage`, `Photo-Storage-iPhone15Pro.xcresult` |
| [Model library](library.png)                         | Native library navigation, model status, readable cards, and tab controls.                                                                                             | `testNativeTabsAndConnectionSheet`, `Full-iPhone15Pro.xcresult`                                  |
| [Storage deletion preview](storage-preview.png)      | Exact model copy, destination, recovered space, and expiry are shown before deletion. The same test verifies both cancellation choices and confirmed fixture deletion. | `testStoragePreviewCanBeCancelledBeforeDeletingExactCopy`, `Photo-Storage-iPhone15Pro.xcresult`  |
| [Retry after failure](retry-response.png)            | A failed response automatically reveals the whole Retry button above the composer; retry completes successfully.                                                       | `testFailedResponseCanBeRetriedSuccessfully`, `Refined-iPhone15Pro.xcresult`                     |
| [Landscape keyboard](landscape-keyboard.png)         | Actual software keyboard input, Dismiss, and Send fit the landscape window.                                                                                            | `testLandscapeTabsAndKeyboardStayInsideSafeArea`, `Refined-iPhone15Pro.xcresult`                 |
| [Accessibility keyboard](accessibility-keyboard.png) | iPhone SE at the system AX3 text size: the editor uses the full width, with keyboard dismissal and Send in a separate row.                                             | `testChatUsesTheKeyboardAndReopensSavedConversation`, `Verified-AX3-Chat.xcresult`               |

The named source tests passed. Their result bundles and exported attachment manifests are retained locally under `.build/Results` and `.build/screenshots`; those generated files are ignored by Git. These copied PNGs are byte-for-byte identical to their exported attachments. See [verification.md](../verification.md) for the complete device matrix and test results.

The accessibility keyboard original is attachment `0DF0CF96-572F-417F-9064-CC0DD4CC1AC8`.

Original attachment IDs: `3905C0BC-E471-48BA-8567-AE506D03C266` (photo), `FF83E489-4DA1-4AE9-8BE8-32CEBF45E4D2` (library), `60BD6C4D-F7AC-476C-AAC9-AECE867E2EBC` (storage), `0FCF8574-ADF5-4903-AC50-73D20BAF517D` (retry), and `2E742B64-AC43-417C-9C60-B467EE695799` (keyboard).

These captures predate the September 11, 2026 layout change, which replaced the card stacks in Library, Discover, and Activity with grouped rows and removed the prompt suggestions from the empty chat, the September 14, 2026 restyle to the web client's dark instrument panel in IBM Plex, and the September 15, 2026 Braun Instrument Panel redesign, which moved the app to warm charcoal panels, bone legends, one signal yellow, printed tuning scales and memory grilles, and the system font in place of IBM Plex. The current appearance is in the verification log for those dates.
