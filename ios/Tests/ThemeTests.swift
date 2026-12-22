import XCTest
import UIKit
@testable import ModelDeck

/// The instruments' arithmetic and the system type the theme relies on.
final class ThemeTests: XCTestCase {
    // MARK: scale ceiling

    func testTheCeilingIsTheSmallestNiceStepWithRoomAboveTheReading() {
        XCTAssertEqual(ScaleCeiling(fitting: 62.4).max, 100)
        XCTAssertEqual(ScaleCeiling(fitting: 31.8).max, 50)
        XCTAssertEqual(ScaleCeiling(fitting: 101.3).max, 150)
        XCTAssertEqual(ScaleCeiling(fitting: 20).max, 25, "20 needs 24, which the 25 step holds")
        XCTAssertEqual(ScaleCeiling(fitting: 21).max, 50, "21 needs 25.2, past the 25 step")
        XCTAssertEqual(ScaleCeiling(fitting: 666).max, 800)
        XCTAssertEqual(ScaleCeiling(fitting: 700).max, 1000, "Past 800 the ceiling rounds up to a multiple of 200")
        XCTAssertEqual(ScaleCeiling(fitting: nil).max, 25)
        XCTAssertEqual(ScaleCeiling(fitting: -4).max, 25)
    }

    func testTheCeilingRisesAtOnceAndFallsOnlyWhenTheReadingFillsAtMostHalfALowerDial() {
        var ceiling = ScaleCeiling(fitting: 62.4)
        XCTAssertEqual(ceiling.hold(80), 100, "96 still fits under 100")
        XCTAssertEqual(ceiling.hold(90), 150, "108 does not, so the dial rises at once")
        XCTAssertEqual(ceiling.hold(60), 150, "Twice 60 still needs the 150 dial")
        XCTAssertEqual(ceiling.hold(45), 100, "Twice 45 fits the 100 dial, so it falls one step")
        XCTAssertEqual(ceiling.hold(31.8), 100, "Twice 31.8 needs 100, so the dial holds")
        XCTAssertEqual(ceiling.hold(nil), 100, "A missing reading keeps the dial")
        XCTAssertEqual(ceiling.hold(.nan), 100, "An invalid reading keeps the dial")
        XCTAssertEqual(ceiling.hold(0), 25)
    }

    func testASecondSampleOfTheSameReadingKeepsTheCeilingTheScaleDrew() {
        for reading in [0, 21.6, 45, 62.4, 101.3, 700] {
            var ceiling = ScaleCeiling()
            let drawn = ceiling.hold(reading)
            XCTAssertEqual(ceiling.hold(reading), drawn, "\(reading) rescaled the dial on its second sample")
        }
        var falling = ScaleCeiling(fitting: 120)
        let drawn = falling.hold(45)
        XCTAssertEqual(drawn, 100)
        XCTAssertEqual(falling.hold(45), drawn, "A dial that fell stays where it fell")
    }

    func testRatesKeepOneDecimalAndGroupThousands() {
        XCTAssertEqual(DeckFormat.rate(62.44), "62.4 tok/s")
        XCTAssertEqual(DeckFormat.rate(4216), "4,216.0 tok/s", "The test simulator uses the United States locale")
        XCTAssertEqual(DeckFormat.rate(nil), "—")
        XCTAssertEqual(DeckFormat.rate(.nan), "—")
    }

    func testRequestSourcesMatchTheWebClientsLabels() {
        XCTAssertEqual(DeckFormat.source("model-deck"), "\(Brand.name) chat")
        XCTAssertEqual(DeckFormat.source("ownlight"), "\(Brand.name) chat", "Servers still write the earlier name")
        XCTAssertEqual(DeckFormat.source("gateway"), "Gateway")
        XCTAssertEqual(DeckFormat.source("personal"), "Personal API")
        XCTAssertEqual(DeckFormat.source("customer"), "Other client")
        XCTAssertEqual(DeckFormat.source("opencode"), "Other client")
    }

    func testBytesUseTheWebClientsBinaryUnits() {
        XCTAssertEqual(DeckFormat.bytes(512), "512 B")
        XCTAssertEqual(DeckFormat.bytes(3_500), "3 KiB")
        XCTAssertEqual(DeckFormat.bytes(145_000_000), "138.3 MiB")
        XCTAssertEqual(DeckFormat.bytes(1_610_612_736), "1.5 GiB")
        XCTAssertEqual(DeckFormat.bytes(1_428 * 1_073_741_824), "1.4 TiB")
        XCTAssertEqual(DeckFormat.bytes(Int.max), "8388608.0 TiB", "Nothing larger than TiB, as on the web")
        XCTAssertEqual(DeckFormat.bytes(nil), "—")
    }

    func testDurationsAndPercentagesShowAbsurdReadingsAsMissing() {
        XCTAssertEqual(DeckFormat.duration(580), "580 ms")
        XCTAssertEqual(DeckFormat.duration(4_200), "4.2 s")
        XCTAssertEqual(DeckFormat.duration(125_000), "2m 5s")
        for absurd in [1e300, -1e300, .infinity, .nan] {
            XCTAssertEqual(DeckFormat.duration(absurd), "—")
            XCTAssertEqual(LiveMetrics.percent(absurd), "—")
        }
    }

    func testReadingsAlternatingAcrossAStepRescaleTheDialOnlyOnce() {
        var ceiling = ScaleCeiling(fitting: 40)
        XCTAssertEqual(ceiling.max, 50)
        let drawn = [43.0, 40, 43, 40, 43].map { ceiling.hold($0) }
        XCTAssertEqual(drawn, [100, 100, 100, 100, 100])
    }

    func testMajorDivisionsKeepEveryNumeralWhole() {
        XCTAssertEqual(ScaleCeiling.majorStep(for: 25), 5)
        XCTAssertEqual(ScaleCeiling.majorStep(for: 50), 10)
        XCTAssertEqual(ScaleCeiling.majorStep(for: 100), 25)
        XCTAssertEqual(ScaleCeiling.majorStep(for: 150), 50)
        XCTAssertEqual(ScaleCeiling.majorStep(for: 300), 100)
        XCTAssertEqual(ScaleCeiling.majorStep(for: 600), 150)
        XCTAssertEqual(ScaleCeiling.majorStep(for: 1000), 250)
        for step in ScaleCeiling.steps + [1000, 1200] {
            let major = ScaleCeiling.majorStep(for: step)
            XCTAssertEqual(step.truncatingRemainder(dividingBy: major), 0, "\(step) does not end on a major tick")
            XCTAssertEqual(major.truncatingRemainder(dividingBy: 1), 0, "\(step) has a fractional numeral")
        }
    }

    func testMinorTicksGiveEveryDialTenToTwentyIntervals() {
        let intervals = ScaleCeiling.steps.map { $0 / ScaleCeiling.minorStep(for: $0) }
        XCTAssertEqual(intervals, [10, 10, 20, 15, 20, 15, 20, 20, 20])
        for step in ScaleCeiling.steps + [1000] {
            let perMajor = ScaleCeiling.majorStep(for: step) / ScaleCeiling.minorStep(for: step)
            XCTAssertEqual(perMajor.truncatingRemainder(dividingBy: 1), 0, "\(step) puts a major tick between minor ticks")
        }
    }

    // MARK: memory grille

    func testTheGrillePitchFillsTheWidthEvenlyAndStopsAtTwoAndAHalfCells() {
        XCTAssertEqual(MemoryGrille.pitch(across: 376, columns: 32, cellSize: 6), 370.0 / 31, accuracy: 0.001,
                       "The 440-point phone panel fills its width")
        XCTAssertEqual(MemoryGrille.pitch(across: 376, columns: 32, cellSize: 5), 371.0 / 31, accuracy: 0.001,
                       "The small grille in a Machines row spans the same phone row")
        XCTAssertEqual(MemoryGrille.pitch(across: 688, columns: 32, cellSize: 6), 15, "A wide panel holds the pitch at two and a half cells")
        XCTAssertEqual(MemoryGrille.pitch(across: 220, columns: 16, cellSize: 6), 214.0 / 15, accuracy: 0.001)
        XCTAssertEqual(MemoryGrille.pitch(across: 200, columns: 32, cellSize: 6), 9.6, accuracy: 0.001,
                       "Too narrow a width reports the tightest pitch, which overflows it")
        XCTAssertEqual(MemoryGrille.pitch(across: nil, columns: 32, cellSize: 6), 9.6, accuracy: 0.001)
    }

    func testTheGrilleLightsTheRoundedShareOfSixtyFourCells() {
        XCTAssertEqual(MemoryGrille.litCells(used: 58, total: 64), 58)
        XCTAssertEqual(MemoryGrille.litCells(used: 112, total: 128), 56)
        XCTAssertEqual(MemoryGrille.litCells(used: 26, total: 256), 7, "6.5 cells round up")
        XCTAssertEqual(MemoryGrille.litCells(used: 0.49, total: 64), 0)
        XCTAssertEqual(MemoryGrille.litCells(used: 0.5, total: 64), 1)
        XCTAssertEqual(MemoryGrille.litCells(used: 63.4, total: 64), 63)
        XCTAssertEqual(MemoryGrille.reading(used: 58, total: 64), "58 of 64 GiB in use")
    }

    func testAZeroOrMissingTotalLightsNothing() {
        XCTAssertEqual(MemoryGrille.litCells(used: 12, total: 0), 0)
        XCTAssertEqual(MemoryGrille.litCells(used: 12, total: -8), 0)
        XCTAssertEqual(MemoryGrille.litCells(used: 12, total: nil), 0)
        XCTAssertEqual(MemoryGrille.litCells(used: nil, total: 64), 0)
        XCTAssertEqual(MemoryGrille.reading(used: 12, total: 0), "—")
    }

    func testUseAboveTheTotalLightsEveryCellAndNeverMore() {
        XCTAssertEqual(MemoryGrille.litCells(used: 70, total: 64), 64)
        XCTAssertEqual(MemoryGrille.litCells(used: .infinity, total: 64), 0, "An infinite reading is not a reading")
        XCTAssertEqual(MemoryGrille.litCells(used: -3, total: 64), 0)
    }

    // MARK: state mark

    func testStatusColoursMapToTheFormsTheirStatesTake() {
        XCTAssertEqual(StateMark.Form(DeckTheme.ready), .live)
        XCTAssertEqual(StateMark.Form(DeckTheme.accent), .answering, "The signal colour stands for something answering now")
        XCTAssertEqual(StateMark.Form(DeckTheme.warn), .idle, "A warning is a steady state, not a change")
        XCTAssertEqual(StateMark.Form(DeckTheme.error), .unavailable)
        XCTAssertEqual(StateMark.Form(DeckTheme.muted), .idle)
    }

    // MARK: type

    func testTheThemeShipsItsTwoFacesAndNothingElse() {
        let registered = Bundle.main.object(forInfoDictionaryKey: "UIAppFonts") as? [String] ?? []
        XCTAssertEqual(Set(registered), ["SpaceGrotesk-Regular.ttf", "SpaceGrotesk-Medium.ttf", "SpaceGrotesk-SemiBold.ttf",
                                         "SpaceMono-Regular.ttf", "SpaceMono-Bold.ttf"])
        for name in ["SpaceGrotesk-Regular", "SpaceGrotesk-Medium", "SpaceGrotesk-SemiBold", "SpaceMono-Regular", "SpaceMono-Bold"] {
            XCTAssertNotNil(UIFont(name: name, size: 17), "\(name) did not register from the bundle")
        }
        XCTAssertFalse(UIFont.familyNames.contains { $0.hasPrefix("IBM Plex") }, "IBM Plex is still registered")
        XCTAssertEqual(DeckType.grotesk(.regular), "SpaceGrotesk-Regular")
        XCTAssertEqual(DeckType.grotesk(.medium), "SpaceGrotesk-Medium")
        XCTAssertEqual(DeckType.grotesk(.semibold), "SpaceGrotesk-SemiBold")
        XCTAssertEqual(DeckType.grotesk(.bold), "SpaceGrotesk-SemiBold", "The mock uses three weights; heavier asks settle on the heaviest")
        XCTAssertEqual(DeckType.mono(.regular), "SpaceMono-Regular")
        XCTAssertEqual(DeckType.mono(.bold), "SpaceMono-Bold")
        XCTAssertEqual(DeckType.points(.body), 17)
        XCTAssertEqual(DeckType.points(.callout), 16)
        XCTAssertEqual(DeckType.points(.caption), 12)
    }

    // MARK: conversation times

    func testAConversationTimeReadsTheClockTodayTheWeekdayThisWeekAndTheDateBeyond() {
        let calendar = Calendar.current
        let now = calendar.date(from: DateComponents(year: 2026, month: 9, day: 18, hour: 13, minute: 8))!
        let today = calendar.date(bySettingHour: 10, minute: 4, second: 0, of: now)!
        XCTAssertEqual(DeckFormat.recency(today.timeIntervalSince1970, now: now), today.formatted(date: .omitted, time: .shortened))
        let tuesday = calendar.date(byAdding: .day, value: -3, to: now)!
        XCTAssertEqual(DeckFormat.recency(tuesday.timeIntervalSince1970, now: now), tuesday.formatted(.dateTime.weekday(.abbreviated)))
        let lastWeek = calendar.date(byAdding: .day, value: -9, to: now)!
        XCTAssertEqual(DeckFormat.recency(lastWeek.timeIntervalSince1970, now: now), lastWeek.formatted(.dateTime.month(.abbreviated).day()))
    }

    func testReadingLinesSetFiguresInMonoAndWordsInGrotesk() {
        func faces(_ line: String) -> [String] {
            ReadingLine.runs(line).map { ($0.face == .figure ? "F:" : "W:") + $0.text }
        }
        XCTAssertEqual(faces("1.39 TB free on Spark 1"), ["F:1.39 TB", "W: free on Spark 1"],
                       "A unit stays with its figure and a machine's number with its name")
        XCTAssertEqual(faces("0 of 4 busy, KV cache 6.0%"), ["F:0", "W: of", "F: 4", "W: busy, KV cache", "F: 6.0%"])
        XCTAssertEqual(faces("GPU — · — W"), ["W:GPU", "F: — · — W"])
        XCTAssertEqual(faces("No model loaded"), ["W:No model loaded"])
    }
}
