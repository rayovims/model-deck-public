#if DEBUG
import SwiftUI

/// Every instrument and re-skinned component in each of its states, for screenshot
/// checks. Launch with --gallery; add --gallery-section followed by a section name
/// (chrome, strip, scales, figures, grilles, marks, tracks, controls, lists, meters,
/// sample) to show one section, and --large-text for the accessibility size.
struct InstrumentGallery: View {
    enum Section: String, CaseIterable, Identifiable {
        case chrome, strip, scales, figures, grilles, marks, tracks, controls, lists, meters, sample

        var id: String { rawValue }

        var title: String {
            switch self {
            case .chrome: return "Chrome, glass and the menu tiles"
            case .strip: return "Telemetry strip"
            case .scales: return "Tuning scale"
            case .figures: return "Rate figure"
            case .grilles: return "Memory grille"
            case .marks: return "State mark"
            case .tracks: return "Model track"
            case .controls: return "Pills, keys and the prominent button"
            case .lists: return "Groups, rows and badges"
            case .meters: return "Meters, cards and the empty state"
            case .sample: return "Sample"
            }
        }
    }

    @State private var section: Section?

    init() {
        let arguments = ProcessInfo.processInfo.arguments
        let named = arguments.firstIndex(of: "--gallery-section").flatMap { index in
            arguments.indices.contains(index + 1) ? Section(rawValue: arguments[index + 1]) : nil
        }
        _section = State(initialValue: named)
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 32) {
                    ForEach(section.map { [$0] } ?? Section.allCases) { shown in
                        VStack(alignment: .leading, spacing: 12) {
                            DeckSectionTitle(title: shown.title)
                            content(for: shown)
                        }
                    }
                }
                .padding(.horizontal, 16)
                .padding(.vertical, 12)
            }
            .background(DeckTheme.background)
            .navigationTitle("Instruments")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Menu {
                        Picker("Section", selection: $section) {
                            Text("All sections").tag(Section?.none)
                            ForEach(Section.allCases) { Text($0.title).tag(Section?.some($0)) }
                        }
                    } label: {
                        Label("Choose a section", systemImage: "list.bullet")
                    }
                }
            }
        }
    }

    @ViewBuilder
    private func content(for shown: Section) -> some View {
        switch shown {
        case .chrome: ChromeSection()
        case .strip: StripSection()
        case .scales: ScalesSection()
        case .figures: FiguresSection()
        case .grilles: GrillesSection()
        case .marks: MarksSection()
        case .tracks: TracksSection()
        case .controls: ControlsSection()
        case .lists: ListsSection()
        case .meters: MetersSection()
        case .sample: SampleSection()
        }
    }
}

private struct Specimen<Content: View>: View {
    let caption: String
    @ViewBuilder var content: Content

    init(_ caption: String, @ViewBuilder content: () -> Content) {
        self.caption = caption
        self.content = content()
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(caption).font(.deck(.caption)).foregroundStyle(DeckTheme.muted)
                .fixedSize(horizontal: false, vertical: true)
            content
        }
    }
}

/// A row of controls that stacks under the accessibility text sizes.
private struct SpecimenRow<Content: View>: View {
    @Environment(\.dynamicTypeSize) private var typeSize
    @ViewBuilder var content: Content

    var body: some View {
        let layout = typeSize.isAccessibilitySize
            ? AnyLayout(VStackLayout(alignment: .leading, spacing: 8))
            : AnyLayout(HStackLayout(alignment: .center, spacing: 10))
        layout { content }
    }
}

/// The floating chrome and the sheet's controls, on the canvas they float over.
private struct ChromeSection: View {
    @State private var segment = "Profiles"

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            Specimen("Title pills: plain, with a mark and detail, choosable, live") {
                VStack(alignment: .leading, spacing: 10) {
                    ScreenTitlePill(title: "Library", detail: "8 profiles")
                    ScreenTitlePill(title: "Qwen 3.5 32B", detail: "Spark 1", mark: .live, chevron: true, action: {})
                    ScreenTitlePill(title: "Activity", detail: "live", live: true)
                }
            }
            Specimen("Glass circles: enabled, disabled, and the sheet's raised circles") {
                SpecimenRow {
                    Button {} label: { Label("Menu", systemImage: "line.3.horizontal") }.buttonStyle(.deckGlass)
                    Button {} label: { Label("Downloads", systemImage: "arrow.down.circle") }.buttonStyle(.deckGlass).disabled(true)
                    Button {} label: { Label("Connection settings", systemImage: "gearshape") }.buttonStyle(.deckRaisedCircle)
                    Button {} label: { Label("Close", systemImage: "xmark") }.buttonStyle(.deckRaisedCircle)
                }
            }
            Specimen("Capsule segments") {
                DeckSegments(selection: $segment, options: [("Profiles", "Profiles"), ("Files", "Files")], identifier: "gallery-segments")
            }
            Specimen("Breathing mark beside its words") {
                HStack(spacing: 8) {
                    BreathingMark()
                    Text("Generating · 312 tokens").font(.deckMono(.caption)).foregroundStyle(DeckTheme.muted)
                }
            }
        }
    }
}

/// The chat's instrument strip in its states.
private struct StripSection: View {
    private static let trace: [Double] = [41, 44, 43, 47, 46, 49, 52, 50, 48, 51, 55, 53]

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            Specimen("Live, with its recent trace") {
                TelemetryStrip(readings: .init(rate: 47.2, live: true, history: Self.trace, watts: 138, temperature: 51, gpu: 82))
            }
            Specimen("Resting on the last reply") {
                TelemetryStrip(readings: .init(rate: 31.8, live: false, watts: 24, temperature: 41, gpu: 3))
            }
            Specimen("No readings") {
                TelemetryStrip(readings: .init())
            }
        }
    }
}

private struct ScalesSection: View {
    private static let walk: [Double] = [12.4, 38.0, 62.4, 94.8, 141.0, 41.2, 18.6]
    @State private var step = 2

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            InstrumentPanel {
                Specimen("Live, 62.4 on a 100 dial") { TuningScale(value: 62.4, max: 100, state: .live) }
                InstrumentRule()
                Specimen("Live, 18.2 on a 25 dial") { TuningScale(value: 18.2, max: 25, state: .live) }
                InstrumentRule()
                Specimen("Rest, last reply 31.8 on a 50 dial") { TuningScale(value: 31.8, max: 50, state: .rest) }
                InstrumentRule()
                Specimen("Off, no reading") { TuningScale(value: nil, max: 100, state: .off) }
            }
            InstrumentPanel {
                Specimen("Hero, 101.3 on a 150 dial") { TuningScale(value: 101.3, max: 150, state: .live, size: .hero) }
            }
            InstrumentPanel {
                Specimen("Sticky ceiling, reading \(Self.walk[step].formatted())") {
                    TuningScale(value: Self.walk[step], state: .live)
                }
                Button("Step the reading") { step = (step + 1) % Self.walk.count }
                    .buttonStyle(.deckPill)
            }
        }
    }
}

private struct FiguresSection: View {
    var body: some View {
        InstrumentPanel {
            Specimen("Hero") { RateFigure(value: 101.3, size: .hero) }
            InstrumentRule()
            Specimen("Hero over its caption, with grouped digits") {
                VStack(alignment: .leading, spacing: 0) {
                    RateFigure(value: 1412.6, size: .hero)
                    Text("tokens per second across 3 requests").font(.deck(.subheadline)).foregroundStyle(DeckTheme.muted)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            InstrumentRule()
            Specimen("Panel, estimated") { RateFigure(value: 62.4, estimated: true, size: .panel) }
            InstrumentRule()
            Specimen("Row, measured and estimated, with its unit") {
                SpecimenRow {
                    RateFigure(value: 62.4, unit: "tok/s")
                    RateFigure(value: 38.9, estimated: true, unit: "tok/s")
                }
            }
            InstrumentRule()
            Specimen("Missing, at hero, panel and row sizes") {
                SpecimenRow {
                    RateFigure(value: nil, size: .hero)
                    RateFigure(value: nil, size: .panel)
                    RateFigure(value: nil, unit: "tok/s")
                }
            }
        }
    }
}

private struct GrillesSection: View {
    var body: some View {
        InstrumentPanel {
            grille("Partial", title: "GPU memory", used: 58, total: 64)
            InstrumentRule()
            grille("Empty", title: "Memory, Spark 1", used: 0, total: 128)
            InstrumentRule()
            grille("Full, with use above the total", title: "Memory", used: 70, total: 64)
            InstrumentRule()
            grille("Asleep", title: "Memory, Dual 5090", value: "Asleep", state: .asleep)
            InstrumentRule()
            grille("Offline", title: "Memory, M3 Ultra", value: "Offline", state: .offline)
            InstrumentRule()
            grille("Unknown", title: "Memory", value: "—", state: .unknown)
            InstrumentRule()
            Specimen("Subheadline label, as in a Machines row") {
                VStack(alignment: .leading, spacing: 8) {
                    InstrumentLabelRow(title: "GPU memory", value: "10 of 64 GiB", style: .subheadline)
                        .accessibilityHidden(true)
                    MemoryGrille(title: "GPU memory, Dual 5090", used: 9.8, total: 63.6, cellSize: 5)
                }
            }
            InstrumentRule()
            Specimen("16 columns in a 186-point width") {
                VStack(alignment: .leading, spacing: 6) {
                    InstrumentLabelRow(title: "Memory", value: MemoryGrille.reading(used: 26, total: 256))
                        .accessibilityHidden(true)
                    MemoryGrille(title: "Memory", used: 26, total: 256)
                }
                .frame(width: 186)
            }
            InstrumentRule()
            Specimen("Compact cells, 4.5 points") {
                MemoryGrille(title: "Memory, Spark 2", used: 106, total: 128, cellSize: 4.5)
            }
        }
    }

    private func grille(_ caption: String, title: String, used: Double, total: Double) -> some View {
        Specimen(caption) {
            VStack(alignment: .leading, spacing: 6) {
                InstrumentLabelRow(title: title, value: MemoryGrille.reading(used: used, total: total))
                    .accessibilityHidden(true)
                MemoryGrille(title: title, used: used, total: total)
            }
        }
    }

    private func grille(_ caption: String, title: String, value: String, state: MemoryGrille.Mode) -> some View {
        Specimen(caption) {
            VStack(alignment: .leading, spacing: 6) {
                InstrumentLabelRow(title: title, value: value).accessibilityHidden(true)
                MemoryGrille(title: title, used: nil, total: nil, state: state)
            }
        }
    }
}

private struct MarksSection: View {
    var body: some View {
        InstrumentPanel {
            mark(.live, "Live", "Online, running, generating")
            InstrumentRule()
            mark(.changing, "Changing", "Loading, waking, going to sleep, processing")
            InstrumentRule()
            mark(.idle, "Idle", "Asleep, offline, queued")
            InstrumentRule()
            mark(.unavailable, "Unavailable", "Failed, missing")
            InstrumentRule()
            Specimen("Labelled for VoiceOver when no text says the state") {
                HStack(spacing: 16) {
                    StateMark(.live, label: "Online")
                    StateMark(.changing, label: "Loading")
                    StateMark(.idle, label: "Asleep")
                    StateMark(.unavailable, label: "Failed")
                }
            }
        }
    }

    private func mark(_ form: StateMark.Form, _ title: String, _ detail: String) -> some View {
        VStack(alignment: .leading, spacing: 3) {
            HStack(alignment: .firstTextBaseline, spacing: 10) {
                StateMark(form).centredOnCapitals(of: .body)
                Text(title).font(.deck(.body, .semibold))
            }
            Text(detail).font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                .fixedSize(horizontal: false, vertical: true)
        }
    }
}

private struct TracksSection: View {
    private static let life: [ModelTrack.Stage] = [.onDisk, .loading(fraction: 0.15), .loading(fraction: 0.7), .ready, .answering, .ready]
    @State private var step = 0

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            InstrumentPanel {
                Specimen("On disk") { ModelTrack(stage: .onDisk) }
                InstrumentRule()
                Specimen("Loading, no estimate") { ModelTrack(stage: .loading(fraction: nil)) }
                InstrumentRule()
                Specimen("Loading, about 40%, estimated") { ModelTrack(stage: .loading(fraction: 0.4)) }
                InstrumentRule()
                Specimen("Ready") { ModelTrack(stage: .ready) }
                InstrumentRule()
                Specimen("Answering") { ModelTrack(stage: .answering) }
            }
            InstrumentPanel {
                Specimen("Moving between stages") { ModelTrack(stage: Self.life[step]) }
                Button("Advance the stage") { step = (step + 1) % Self.life.count }
                    .buttonStyle(.deckPill)
            }
        }
    }
}

private struct ControlsSection: View {
    var body: some View {
        InstrumentPanel {
            Specimen("Pills, enabled") {
                SpecimenRow {
                    Button("Chat") {}.buttonStyle(.deckPill)
                    Button("Unload") {}.buttonStyle(.deckPill(.quiet))
                    Button("Delete copy") {}.buttonStyle(.deckPill(.destructive))
                }
            }
            Specimen("Pills, pressed") {
                SpecimenRow {
                    DeckPillFace(kind: .primary, pressed: true) { Text("Load") }
                    DeckPillFace(kind: .quiet, pressed: true) { Text("Unload") }
                    DeckPillFace(kind: .destructive, pressed: true) { Text("Delete copy") }
                }
            }
            Specimen("Pills, disabled") {
                SpecimenRow {
                    Button("Wake up") {}.buttonStyle(.deckPill)
                    Button("Put to sleep") {}.buttonStyle(.deckPill(.quiet))
                    Button("Delete copy") {}.buttonStyle(.deckPill(.destructive))
                }
                .disabled(true)
            }
            InstrumentRule()
            Specimen("Keys: send, stop and queue, then pressed, then disabled") {
                SpecimenRow {
                    Button {} label: { Label("Send", systemImage: "arrow.up") }.buttonStyle(.deckKey)
                    Button {} label: { Label("Stop", systemImage: "stop.fill") }.buttonStyle(.deckKey)
                    Button {} label: { Label("Queue", systemImage: "text.append") }.buttonStyle(.deckKey)
                    DeckKeyFace(pressed: true) { Label("Send", systemImage: "arrow.up") }
                    Button {} label: { Label("Send", systemImage: "arrow.up") }.buttonStyle(.deckKey).disabled(true)
                }
            }
            InstrumentRule()
            Specimen("Prominent, enabled and disabled") {
                SpecimenRow {
                    Button("Connect securely") {}.buttonStyle(.deckProminent)
                    Button("Connect securely") {}.buttonStyle(.deckProminent).disabled(true)
                }
            }
        }
    }
}

private struct ListsSection: View {
    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            DeckSectionTitle(title: "Loaded", detail: "3 models")
            DeckGroup {
                DeckRow("Qwen3.8 27B", detail: "Dual 5090, 4 in parallel, 131K context", status: DeckTheme.ready, trailing: {
                    StatusBadge("Ready", color: DeckTheme.ready)
                })
                DeckRow("DeepSeek V4.1", detail: "Spark pair, estimated from past loads", mark: .changing, trailing: {
                    StatusBadge("Loading", mark: .changing, color: DeckTheme.accent)
                })
                DeckRow("GLM 5 Air", detail: "Spark 1, 4 in parallel, 64K context", divider: false)
            }
            DeckSectionTitle(title: "Hugging Face access", detail: "Public models only", mark: .idle)
            DeckGroup {
                DeckFactRow("Output tokens", value: "12,480")
                DeckFactRow("Average prompt speed", value: DeckFormat.rate(1412.6))
                Button {} label: { DeckRow("Pressed ground, clipped to the corners", divider: false) }
                    .buttonStyle(.deckPressedRow)
            }
            DeckSectionTitle(title: "Status badges", detail: "Mark and caption, no chip")
            DeckCard {
                SpecimenRow {
                    StatusBadge("Ready", color: DeckTheme.ready)
                    StatusBadge("Downloading", color: DeckTheme.accent)
                    StatusBadge("Queued")
                }
                SpecimenRow {
                    StatusBadge("Generating", mark: .live, color: DeckTheme.text)
                    StatusBadge("Low disk", color: DeckTheme.warn)
                    StatusBadge("Failed", color: DeckTheme.error)
                }
                DeckGroupLabel(title: "Status dots for the older call sites")
                HStack(spacing: 14) {
                    StatusDot(color: DeckTheme.ready)
                    StatusDot(color: DeckTheme.warn)
                    StatusDot(color: DeckTheme.muted)
                    StatusDot(color: DeckTheme.error)
                }
            }
        }
    }
}

private struct MetersSection: View {
    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            DeckCard {
                Specimen("Live meter, 62% transferred") { DeckMeter(fraction: 0.62, live: true) }
                Specimen("Idle meter, 35% in use") { DeckMeter(fraction: 0.35) }
                FlexibleMetrics {
                    MetricView(title: "Completion tokens", value: "812")
                    MetricView(title: "First token", value: "0.41 s")
                }
            }
            DeckGroup {
                EmptyState(title: "No requests yet",
                           message: "Requests from chats and connected apps appear here while they run.",
                           symbol: "waveform.path.ecg")
            }
        }
    }
}

/// The Chat instrument panel composed from the primitives with sample figures.
private struct SampleSection: View {
    @Environment(\.dynamicTypeSize) private var typeSize

    var body: some View {
        InstrumentPanel {
            let stacked = typeSize.isAccessibilitySize
            let layout = stacked
                ? AnyLayout(VStackLayout(alignment: .leading, spacing: 10))
                : AnyLayout(HStackLayout(alignment: .top, spacing: 16))
            layout {
                TuningScale(value: 62.4, max: 100, state: .live)
                VStack(alignment: stacked ? .leading : .trailing, spacing: 0) {
                    RateFigure(value: 62.4, size: .panel)
                    Text("tokens per second").font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                }
                .fixedSize()
                .accessibilityHidden(true)
            }
            InstrumentRule()
            VStack(alignment: .leading, spacing: 8) {
                InstrumentLabelRow(title: "GPU memory", value: MemoryGrille.reading(used: 58, total: 64))
                    .accessibilityHidden(true)
                MemoryGrille(title: "GPU memory", used: 58, total: 64)
            }
            ViewThatFits(in: .horizontal) {
                HStack(spacing: 18) { readings }
                VStack(alignment: .leading, spacing: 4) { readings }
            }
        }
    }

    @ViewBuilder private var readings: some View {
        reading("GPU", "93%")
        reading("Power", "612 W")
        reading("Temperature", "71 °C")
    }

    private func reading(_ title: String, _ value: String) -> some View {
        (Text(title + " ").foregroundStyle(DeckTheme.muted) + Text(value).foregroundStyle(DeckTheme.text))
            .font(.deck(.footnote))
            .monospacedDigit()
            .fixedSize(horizontal: false, vertical: true)
    }
}
#endif
