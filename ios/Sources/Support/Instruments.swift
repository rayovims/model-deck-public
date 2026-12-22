import SwiftUI

// MARK: - Scale ceiling

/// The full-scale reading of a rate dial: the smallest nice step at least 1.2
/// times the reading. It rises as soon as a reading needs more room and falls
/// only when a reading would fill at most half of a lower dial, so the scale
/// does not rescale on every sample.
struct ScaleCeiling: Equatable {
    static let steps: [Double] = [25, 50, 100, 150, 200, 300, 400, 600, 800]

    private(set) var max: Double

    init(fitting reading: Double? = nil) {
        max = Self.nice(atLeast: (reading.flatMap(Self.valid) ?? 0) * 1.2)
    }

    /// The smallest step at or above `minimum`; past the last step, the next multiple of 200.
    static func nice(atLeast minimum: Double) -> Double {
        steps.first { $0 >= minimum } ?? (minimum / 200).rounded(.up) * 200
    }

    /// Major divisions that put every numeral on a whole number.
    static func majorStep(for ceiling: Double) -> Double {
        switch ceiling {
        case ...25: return 5
        case ...50: return 10
        case ...100: return 25
        case ...200: return 50
        case ...400: return 100
        default: return ceiling / 4
        }
    }

    /// Minor ticks halve a division of 10 or less and split a wider one in fifths,
    /// so a dial carries 10 to 20 intervals.
    static func minorStep(for ceiling: Double) -> Double {
        let major = majorStep(for: ceiling)
        return major <= 10 ? major / 2 : major / 5
    }

    /// Takes one sample and returns the ceiling to draw. A missing or non-finite
    /// reading keeps the current ceiling.
    @discardableResult
    mutating func hold(_ reading: Double?) -> Double {
        guard let reading = reading.flatMap(Self.valid) else { return max }
        if reading * 1.2 > max {
            max = Self.nice(atLeast: reading * 1.2)
        } else if Self.nice(atLeast: reading * 2) < max {
            max = Self.nice(atLeast: reading * 2)
        }
        return max
    }

    private static func valid(_ reading: Double) -> Double? {
        reading.isFinite ? Swift.max(0, reading) : nil
    }
}

// MARK: - Tuning scale

/// A printed tuning scale with one needle. A live needle is the signal colour and
/// settles on a damped spring; a resting needle, muted with an open ball, marks
/// the last measured value; an off scale has no needle.
struct TuningScale: View {
    enum Mode: Equatable { case live, rest, off }
    enum Size { case panel, hero }

    private let value: Double?
    private let fixedMax: Double?
    private let mode: Mode
    private let size: Size
    @State private var ceiling: ScaleCeiling
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.displayScale) private var displayScale

    /// Without `max` the scale holds its own sticky ceiling for `value`. A given
    /// `max` is raised to the nearest nice ceiling so numerals stay whole.
    init(value: Double?, max: Double? = nil, state: Mode, size: Size = .panel) {
        self.value = value
        fixedMax = max.map(ScaleCeiling.nice(atLeast:))
        mode = state
        self.size = size
        _ceiling = State(initialValue: ScaleCeiling(fitting: value))
    }

    var body: some View {
        let top = fixedMax ?? drawnCeiling
        let dial = Dial(size)
        let numerals = Array(stride(from: 0, through: top, by: ScaleCeiling.majorStep(for: top)))
        VStack(alignment: .leading, spacing: dial.numeralGap) {
            Canvas { context, canvas in
                drawTicks(context, canvas, top: top, dial: dial)
            }
            .frame(height: dial.height)
            .overlay(alignment: .topLeading) {
                if mode != .off { needle(top: top, dial: dial) }
            }
            // The numerals are the printed legend of the dial and stop growing at the
            // largest standard size, where they would collide; VoiceOver reads the value.
            StopLabels(fractions: numerals.map { CGFloat($0 / top) }) {
                ForEach(numerals, id: \.self) { reading in
                    Text(reading.formatted(.number.precision(.fractionLength(0))))
                        .font(.deckMono(dial.numeralStyle))
                        .foregroundStyle(DeckTheme.muted)
                }
            }
            .dynamicTypeSize(...DynamicTypeSize.xxxLarge)
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("Generation rate")
        .accessibilityValue(spokenReading)
        .accessibilityAddTraits(.updatesFrequently)
        .onChange(of: value) { _, reading in
            ceiling.hold(reading)
        }
    }

    /// The ceiling the reading on screen needs, worked out while drawing so a new
    /// reading's first frame, needle included, already uses it; `onChange` keeps it.
    private var drawnCeiling: Double {
        var held = ceiling
        return held.hold(value)
    }

    private var reading: Double? {
        value.flatMap { $0.isFinite ? $0 : nil }
    }

    private var spokenReading: String {
        guard let reading, mode != .off else { return "No reading" }
        let figure = String(format: "%.1f tokens per second", reading)
        return mode == .rest ? "Last reply, " + figure : figure
    }

    private func needle(top: Double, dial: Dial) -> some View {
        let fraction = CGFloat(Swift.min(1, Swift.max(0, (reading ?? 0) / top)))
        return GeometryReader { proxy in
            Needle(mode: mode, dial: dial)
                .frame(width: Needle.width, height: dial.height)
                .offset(x: 0.5 + fraction * (proxy.size.width - 1) - Needle.width / 2)
                .animation(reduceMotion ? nil : .spring(response: 0.45, dampingFraction: 0.72), value: fraction)
        }
    }

    private func drawTicks(_ context: GraphicsContext, _ canvas: CGSize, top: Double, dial: Dial) {
        let minor = ScaleCeiling.minorStep(for: top)
        let minorsPerMajor = Int((ScaleCeiling.majorStep(for: top) / minor).rounded())
        let intervals = Int((top / minor + 0.001).rounded(.down))
        func tick(at reading: Double, from tickTop: CGFloat) -> CGRect {
            let centre = 0.5 + CGFloat(reading / top) * (canvas.width - 1)
            // Snapped to the pixel grid so a one-point tick stays crisp at any scale.
            let left = ((centre - 0.5) * displayScale).rounded() / displayScale
            return CGRect(x: left, y: tickTop, width: 1, height: dial.baseline - tickTop)
        }
        var minors = Path()
        var majors = Path()
        for index in 0...intervals {
            if index % minorsPerMajor == 0 {
                majors.addRect(tick(at: Double(index) * minor, from: dial.majorTop))
            } else {
                minors.addRect(tick(at: Double(index) * minor, from: dial.minorTop))
            }
        }
        if Double(intervals) * minor < top - minor / 2 {
            majors.addRect(tick(at: top, from: dial.majorTop))
        }
        minors.addRect(CGRect(x: 0, y: dial.baseline, width: canvas.width, height: 1))
        context.fill(minors, with: .color(DeckTheme.borderStrong))
        context.fill(majors, with: .color(DeckTheme.text))
    }
}

private struct Dial {
    let ballCentre: CGFloat = 4
    let majorTop: CGFloat = 11
    let restCentre: CGFloat
    let minorTop: CGFloat
    let baseline: CGFloat
    let numeralGap: CGFloat
    let numeralStyle: Font.TextStyle
    var height: CGFloat { baseline + 4 }

    init(_ size: TuningScale.Size) {
        switch size {
        case .panel:
            restCentre = 16
            minorTop = 19
            baseline = 35
            numeralGap = 2
            numeralStyle = .caption2
        case .hero:
            restCentre = 18
            minorTop = 24
            baseline = 45
            numeralGap = 3
            numeralStyle = .subheadline
        }
    }
}

private struct Needle: View {
    static let width: CGFloat = 10
    let mode: TuningScale.Mode
    let dial: Dial

    var body: some View {
        Canvas { context, canvas in
            let mid = canvas.width / 2
            switch mode {
            case .live:
                context.fill(Path(CGRect(x: mid - 1, y: dial.ballCentre, width: 2, height: canvas.height - dial.ballCentre)),
                             with: .color(DeckTheme.accent))
                context.fill(Path(ellipseIn: CGRect(x: mid - 4, y: dial.ballCentre - 4, width: 8, height: 8)),
                             with: .color(DeckTheme.accent))
            case .rest:
                let ball = CGRect(x: mid - 3.25, y: dial.restCentre - 3.25, width: 6.5, height: 6.5)
                context.fill(Path(CGRect(x: mid - 1, y: ball.maxY, width: 2, height: canvas.height - ball.maxY)),
                             with: .color(DeckTheme.muted))
                context.stroke(Path(ellipseIn: ball), with: .color(DeckTheme.muted), lineWidth: 1.5)
            case .off:
                break
            }
        }
    }
}

/// Places each label under its stop: centred on it but held inside the bounds,
/// so the first label starts at the leading edge and the last ends at the trailing one.
private struct StopLabels: Layout {
    let fractions: [CGFloat]

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let sizes = subviews.map { $0.sizeThatFits(.unspecified) }
        return CGSize(width: proposal.width ?? sizes.reduce(0) { $0 + $1.width },
                      height: sizes.map(\.height).max() ?? 0)
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        for (subview, fraction) in zip(subviews, fractions) {
            let size = subview.sizeThatFits(.unspecified)
            let centre = bounds.minX + 0.5 + fraction * (bounds.width - 1)
            let x = Swift.min(Swift.max(bounds.minX, centre - size.width / 2), bounds.maxX - size.width)
            subview.place(at: CGPoint(x: x, y: bounds.minY), proposal: ProposedViewSize(size))
        }
    }
}

// MARK: - Rate figure

/// The tokens-per-second figure, one construction at every size: Space Mono
/// numerals in the inherited foreground, a muted "—" without a reading, then the
/// unit when given, then "estimated" beside an estimate. At hero and panel sizes the
/// frame starts at the top of the capitals, not the line, so the figure lines up
/// with the top of the instrument beside it.
struct RateFigure: View {
    enum Size { case hero, panel, row }

    private let value: Double?
    private let estimated: Bool
    private let unit: String?
    private let size: Size
    @ScaledMetric(relativeTo: .largeTitle) private var heroPoints: CGFloat = 64
    @ScaledMetric(relativeTo: .largeTitle) private var panelPoints: CGFloat = 40

    /// `unit` is the short unit set right after the figure, such as "tok/s" in a row.
    init(value: Double?, estimated: Bool = false, unit: String? = nil, size: Size = .row) {
        self.value = value
        self.estimated = estimated
        self.unit = unit
        self.size = size
    }

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 5) {
            if let reading {
                Text(DeckFormat.figure(reading))
                    .font(font)
                    .tracking(size == .hero ? -0.03 * heroPoints : 0)
                    .lineLimit(1)
                    .minimumScaleFactor(size == .row ? 1 : 0.5)
            } else {
                // Same point size, so the line box and baseline match the figure's, but
                // standard width and a light stroke: in the figure face the dash prints as a bar.
                Text("—").font(dashFont).foregroundStyle(DeckTheme.muted)
            }
            if let unit {
                Text(unit).font(.deckMono(size == .row ? .caption : .subheadline)).foregroundStyle(DeckTheme.muted)
            }
            if estimated, reading != nil {
                Text("estimated").font(.deckMono(.caption)).foregroundStyle(DeckTheme.muted)
            }
        }
        .padding(.top, -spaceAboveCapitals)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(spoken)
    }

    private var reading: Double? {
        value.flatMap { $0.isFinite ? $0 : nil }
    }

    private var font: Font {
        switch size {
        case .hero: return .deckFigure(size: heroPoints)
        case .panel: return .deckFigure(size: panelPoints)
        case .row: return .deckMono(.caption)
        }
    }

    /// The line's space above the capitals, which the frame drops at the display sizes.
    /// The descent below the baseline stays: it is what keeps a caption under the figure
    /// clear of a group separator's tail at every text size.
    private var spaceAboveCapitals: CGFloat {
        let points: CGFloat
        switch size {
        case .hero: points = heroPoints
        case .panel: points = panelPoints
        case .row: return 0
        }
        let figure = DeckType.figureFont(size: points)
        return figure.ascender - figure.capHeight
    }

    private var dashFont: Font {
        switch size {
        case .hero: return .deckMono(size: heroPoints, relativeTo: .largeTitle)
        case .panel: return .deckMono(size: panelPoints, relativeTo: .largeTitle)
        case .row: return .deckMono(.caption)
        }
    }

    private var spoken: String {
        guard let reading else { return "No rate reading" }
        return String(format: "%.1f tokens per second", reading) + (estimated ? ", estimated" : "")
    }
}

// MARK: - Memory grille

/// Memory as a grille of 64 cells, lit in proportion to the memory in use.
/// Never shown without the label row that names it.
struct MemoryGrille: View {
    /// `.asleep` and `.offline` draw every cell open; `.unknown` shows holes only.
    enum Mode: Equatable { case reading, asleep, offline, unknown }
    static let cellCount = 64

    private let title: String
    private let used: Double?
    private let total: Double?
    private let mode: Mode
    private let cellSize: CGFloat
    @Environment(\.dynamicTypeSize) private var typeSize

    /// `title` names the memory for VoiceOver, such as "GPU memory" or
    /// "Memory, Spark 1"; `used` and `total` are GiB.
    init(title: String, used: Double?, total: Double?, state: Mode = .reading, cellSize: CGFloat = 6) {
        self.title = title
        self.used = used
        self.total = total
        mode = state
        self.cellSize = cellSize
    }

    static func litCells(used: Double?, total: Double?) -> Int {
        guard let (used, total) = valid(used: used, total: total) else { return 0 }
        return Int((Swift.min(1, Swift.max(0, used / total)) * Double(cellCount)).rounded())
    }

    /// "58 of 64 GiB in use", or "—" without a usable reading.
    static func reading(used: Double?, total: Double?) -> String {
        guard let (used, total) = valid(used: used, total: total) else { return "—" }
        return String(format: "%.0f of %.0f GiB in use", used, total)
    }

    private static func valid(used: Double?, total: Double?) -> (Double, Double)? {
        guard let used, let total, used.isFinite, total.isFinite, total > 0 else { return nil }
        return (used, total)
    }

    /// The distance between cell centres, the same across and down: it fills `width`
    /// between 1.6 and 2.5 cell diameters, so 5-point cells still span a phone row.
    /// Without a width, or in one too narrow, it is the tightest pitch, which is how
    /// the grille measures whether its columns fit.
    static func pitch(across width: CGFloat?, columns: Int, cellSize: CGFloat) -> CGFloat {
        let tightest = cellSize * 1.6
        guard let width, columns > 1 else { return tightest }
        return Swift.min(Swift.max((width - cellSize) / CGFloat(columns - 1), tightest), cellSize * 2.5)
    }

    var body: some View {
        let lit = mode == .reading ? Self.litCells(used: used, total: total) : 0
        // Under the accessibility sizes the grille halves its columns and doubles its
        // cells; a narrow width shrinks them, then halves the columns.
        ViewThatFits(in: .horizontal) {
            if typeSize.isAccessibilitySize {
                cells(columns: 16, diameter: cellSize * 2, lit: lit)
            } else {
                cells(columns: 32, diameter: cellSize, lit: lit)
                cells(columns: 32, diameter: cellSize - 1, lit: lit)
            }
            cells(columns: 16, diameter: cellSize, lit: lit)
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(spoken)
    }

    private var spoken: String {
        switch mode {
        case .reading where Self.valid(used: used, total: total) != nil:
            return "\(title), \(Self.reading(used: used, total: total))"
        case .asleep:
            return "\(title), machine asleep"
        case .offline:
            return "\(title), machine offline"
        case .reading, .unknown:
            return "\(title), no reading"
        }
    }

    private func cells(columns: Int, diameter: CGFloat, lit: Int) -> some View {
        GrilleFrame(columns: columns, cellSize: diameter) {
            GrilleCells(columns: columns, lit: Double(lit), mode: mode, cellSize: diameter)
                .animation(.easeOut(duration: 0.15), value: lit)
        }
    }
}

/// Sizes the grille to its columns at an even pitch rather than stretching it, so a
/// wide container leaves the grille leading-aligned at its widest pitch.
private struct GrilleFrame: Layout {
    let columns: Int
    let cellSize: CGFloat

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let pitch = MemoryGrille.pitch(across: proposal.width, columns: columns, cellSize: cellSize)
        let rows = MemoryGrille.cellCount / columns
        return CGSize(width: CGFloat(columns - 1) * pitch + cellSize, height: CGFloat(rows - 1) * pitch + cellSize)
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        for subview in subviews {
            subview.place(at: bounds.origin, proposal: ProposedViewSize(bounds.size))
        }
    }
}

/// The cells themselves. The lit count animates, so a changed reading lights or
/// darkens cells in order with the boundary cell crossfading.
private struct GrilleCells: View, Animatable {
    let columns: Int
    var lit: Double
    let mode: MemoryGrille.Mode
    let cellSize: CGFloat

    var animatableData: Double {
        get { lit }
        set { lit = newValue }
    }

    var body: some View {
        Canvas { context, canvas in
            let count = MemoryGrille.cellCount
            let rows = count / columns
            let pitchX = (canvas.width - cellSize) / CGFloat(columns - 1)
            let pitchY = rows > 1 ? (canvas.height - cellSize) / CGFloat(rows - 1) : 0
            func cell(_ index: Int) -> CGRect {
                CGRect(x: CGFloat(index % columns) * pitchX, y: CGFloat(index / columns) * pitchY,
                       width: cellSize, height: cellSize)
            }
            if mode == .asleep || mode == .offline {
                var rings = Path()
                for index in 0..<count { rings.addEllipse(in: cell(index).insetBy(dx: 0.5, dy: 0.5)) }
                context.stroke(rings, with: .color(DeckTheme.borderStrong), lineWidth: 1)
                return
            }
            let whole = Int(lit.rounded(.down))
            var holes = Path()
            var cells = Path()
            for index in 0..<count {
                if index < whole {
                    cells.addEllipse(in: cell(index))
                } else {
                    holes.addEllipse(in: cell(index))
                }
            }
            context.fill(holes, with: .color(DeckTheme.hole))
            context.fill(cells, with: .color(DeckTheme.litCell))
            let partial = lit - Double(whole)
            if partial > 0, whole < count {
                context.fill(Path(ellipseIn: cell(whole)), with: .color(DeckTheme.litCell.opacity(partial)))
            }
        }
    }
}

// MARK: - Instrument label row

/// The label over an instrument: the muted title on the left, the reading on the right.
struct InstrumentLabelRow: View {
    private let title: String
    private let value: String
    private let style: Font.TextStyle

    /// `style` sets both texts: footnote under a panel instrument, subheadline where
    /// the reading sits among a list's rows, as in Machines.
    init(title: String, value: String, style: Font.TextStyle = .footnote) {
        self.title = title
        self.value = value
        self.style = style
    }

    var body: some View {
        ViewThatFits(in: .horizontal) {
            HStack(alignment: .firstTextBaseline, spacing: 12) {
                titleText
                Spacer(minLength: 0)
                valueText
            }
            VStack(alignment: .leading, spacing: 2) {
                titleText
                valueText
            }
        }
        .accessibilityElement(children: .combine)
    }

    private var titleText: some View {
        Text(title).font(.deck(style)).foregroundStyle(DeckTheme.muted)
            .fixedSize(horizontal: false, vertical: true)
    }

    private var valueText: some View {
        Text(value).font(.deckMono(style == .subheadline ? .caption : .caption2)).foregroundStyle(DeckTheme.muted)
            .fixedSize(horizontal: false, vertical: true)
    }
}

// MARK: - State mark

/// State carried by the mark's form, so colour is never the only signal: solid
/// while live, a dashed ring while changing, an open ring at rest and a struck
/// ring when unavailable.
struct StateMark: View {
    enum Form: Equatable {
        /// Online, running, generating.
        case live
        /// Loading, waking, going to sleep, processing.
        case changing
        /// Asleep, offline, queued.
        case idle
        /// Failed, missing.
        case unavailable
        /// Answering or generating right now: solid, in the signal colour.
        case answering

        /// The form a status colour from the older call sites stands for: ready is
        /// live, accent (progress) is changing, error is unavailable, and anything
        /// else, a warning included, is idle.
        init(_ color: Color) {
            switch color {
            case DeckTheme.ready: self = .live
            case DeckTheme.accent: self = .answering
            case DeckTheme.error: self = .unavailable
            default: self = .idle
            }
        }
    }

    private let form: Form
    private let label: String?
    @ScaledMetric(relativeTo: .body) private var diameter: CGFloat = 8

    /// Pass `label` only when no text beside the mark already says the state;
    /// without one the mark is hidden from VoiceOver.
    init(_ form: Form, label: String? = nil) {
        self.form = form
        self.label = label
    }

    var body: some View {
        Canvas { context, canvas in
            let bounds = CGRect(origin: .zero, size: canvas)
            let line = bounds.width * 0.1875
            let ring = bounds.insetBy(dx: line / 2, dy: line / 2)
            switch form {
            case .live:
                context.fill(Path(ellipseIn: bounds), with: .color(DeckTheme.ready))
            case .answering:
                context.fill(Path(ellipseIn: bounds), with: .color(DeckTheme.accent))
            case .changing:
                let segment = .pi * ring.width / 6
                context.stroke(Path(ellipseIn: ring), with: .color(DeckTheme.muted),
                               style: StrokeStyle(lineWidth: line, dash: [segment * 0.55, segment * 0.45]))
            case .idle:
                context.stroke(Path(ellipseIn: ring), with: .color(DeckTheme.muted), lineWidth: line)
            case .unavailable:
                var struck = Path(ellipseIn: ring)
                struck.move(to: CGPoint(x: ring.minX, y: ring.maxY))
                struck.addLine(to: CGPoint(x: ring.maxX, y: ring.minY))
                context.stroke(struck, with: .color(DeckTheme.muted), lineWidth: line)
            }
        }
        .frame(width: diameter, height: diameter)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(label ?? "")
        .accessibilityHidden(label == nil)
    }
}

extension View {
    /// In an HStack aligned on `.firstTextBaseline`, centres this view on the
    /// capitals of the first line of text set in `style`, at any text size.
    func centredOnCapitals(of style: Font.TextStyle) -> some View {
        modifier(CapitalsCentre(style: style))
    }
}

private struct CapitalsCentre: ViewModifier {
    @ScaledMetric private var halfCapital: CGFloat

    init(style: Font.TextStyle) {
        let standard = UITraitCollection(preferredContentSizeCategory: .large)
        let capital = UIFont.preferredFont(forTextStyle: style.uiKit, compatibleWith: standard).capHeight
        _halfCapital = ScaledMetric(wrappedValue: capital / 2, relativeTo: style)
    }

    func body(content: Content) -> some View {
        content.alignmentGuide(.firstTextBaseline) { $0[VerticalAlignment.center] + halfCapital }
    }
}


// MARK: - Model track

/// A model's life as one track with four stops. The mark is the signal colour while
/// answering, solid at rest and dashed while loading, with the estimated share of
/// the load filled in.
struct ModelTrack: View {
    enum Stage: Equatable {
        case onDisk
        case loading(fraction: Double?)
        case ready
        case answering
    }

    private static let stops = ["On disk", "Loading", "Ready", "Answering"]
    private let stage: Stage
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.dynamicTypeSize) private var typeSize

    init(stage: Stage) {
        self.stage = stage
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            TrackCanvas(position: position, mark: mark, filled: loadedShare != nil)
                .animation(reduceMotion ? nil : .timingCurve(0.22, 1, 0.36, 1, duration: 0.25), value: position)
                .frame(height: 16)
            if typeSize.isAccessibilitySize {
                Text(Self.stops[stopIndex]).font(.deck(.caption2, .medium)).foregroundStyle(DeckTheme.text)
            } else {
                StopLabels(fractions: [0, 1.0 / 3, 2.0 / 3, 1]) {
                    ForEach(Self.stops.indices, id: \.self) { index in
                        Text(Self.stops[index])
                            .font(.deck(.caption2, index == stopIndex ? .medium : .regular))
                            .foregroundStyle(index == stopIndex ? DeckTheme.text : DeckTheme.muted)
                    }
                }
            }
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("Model stage")
        .accessibilityValue(spokenStage)
    }

    private var stopIndex: Int {
        switch stage {
        case .onDisk: return 0
        case .loading: return 1
        case .ready: return 2
        case .answering: return 3
        }
    }

    private var loadedShare: Double? {
        guard case .loading(let fraction?) = stage, fraction.isFinite else { return nil }
        return Swift.min(1, Swift.max(0, fraction))
    }

    private var position: CGFloat {
        if case .loading = stage { return CGFloat(loadedShare ?? 1) / 3 }
        return CGFloat(stopIndex) / 3
    }

    private var mark: TrackCanvas.Mark {
        switch stage {
        case .onDisk, .ready: return .solid(DeckTheme.text)
        case .loading: return .dashed
        case .answering: return .solid(DeckTheme.accent)
        }
    }

    private var spokenStage: String {
        guard let share = loadedShare else { return Self.stops[stopIndex] }
        return "Loading, about \(Int((share * 100).rounded()))%"
    }
}

private struct TrackCanvas: View, Animatable {
    enum Mark { case solid(Color), dashed }

    var position: CGFloat
    let mark: Mark
    let filled: Bool

    var animatableData: CGFloat {
        get { position }
        set { position = newValue }
    }

    var body: some View {
        Canvas { context, canvas in
            let inset: CGFloat = 1.25
            let span = canvas.width - inset * 2
            let mid = canvas.height / 2
            var hairline = Path(CGRect(x: inset, y: mid - 0.5, width: span, height: 1))
            for stop in 0...3 {
                hairline.addRect(CGRect(x: inset + span * CGFloat(stop) / 3 - 0.5, y: mid - 4, width: 1, height: 8))
            }
            context.fill(hairline, with: .color(DeckTheme.borderStrong))
            let x = inset + span * position
            if filled {
                context.fill(Path(CGRect(x: inset, y: mid - 2, width: x - inset, height: 4)), with: .color(DeckTheme.litCell))
            }
            switch mark {
            case .solid(let colour):
                context.fill(Path(CGRect(x: x - 1.25, y: 0, width: 2.5, height: canvas.height)), with: .color(colour))
            case .dashed:
                var line = Path()
                line.move(to: CGPoint(x: x, y: 0))
                line.addLine(to: CGPoint(x: x, y: canvas.height))
                context.stroke(line, with: .color(DeckTheme.text), style: StrokeStyle(lineWidth: 2, dash: [2.5, 1.5]))
            }
        }
    }
}

// MARK: - Instrument panel

/// The lighter panel instruments sit on. Separate its sections with `InstrumentRule`.
struct InstrumentPanel<Content: View>: View {
    @ViewBuilder var content: Content

    var body: some View {
        let shape = RoundedRectangle(cornerRadius: DeckTheme.panelRadius, style: .continuous)
        VStack(alignment: .leading, spacing: 14) { content }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(16)
            .background(DeckTheme.surface, in: shape)
    }
}

/// The hairline rule between sections of an instrument panel.
struct InstrumentRule: View {
    var body: some View {
        Rectangle().fill(DeckTheme.border).frame(height: 1).accessibilityHidden(true)
    }
}

// MARK: - Buttons

/// The round signal key for Send, Stop and Queue. Give it a `Label`; the key shows
/// the symbol and VoiceOver reads the title.
struct DeckKeyButtonStyle: ButtonStyle {
    func makeBody(configuration: Configuration) -> some View {
        DeckKeyFace(pressed: configuration.isPressed) { configuration.label }
    }
}

extension ButtonStyle where Self == DeckKeyButtonStyle {
    static var deckKey: DeckKeyButtonStyle { DeckKeyButtonStyle() }
}

/// The key's face, drawn by `.deckKey` and shown pressed in the gallery.
struct DeckKeyFace<Glyph: View>: View {
    private let pressed: Bool
    private let glyph: Glyph
    @Environment(\.isEnabled) private var isEnabled

    init(pressed: Bool = false, @ViewBuilder glyph: () -> Glyph) {
        self.pressed = pressed
        self.glyph = glyph()
    }

    var body: some View {
        glyph
            .labelStyle(.iconOnly)
            .font(.system(size: 17, weight: .bold))
            .foregroundStyle(isEnabled ? DeckTheme.onAccent : DeckTheme.muted)
            .frame(width: 44, height: 44)
            .background { cap }
            .opacity(pressed ? 0.8 : 1)
            .contentShape(Circle())
    }

    @ViewBuilder private var cap: some View {
        Circle().fill(isEnabled ? DeckTheme.accent : DeckTheme.raised)
    }
}

/// A raised capsule for a row action: a signal label for the primary action
/// (Chat, Load, Wake up, Download), a text label for quiet ones such as Unload,
/// and an error label for destructive ones. 36 points tall inside a 44-point target.
struct DeckPillButtonStyle: ButtonStyle {
    enum Kind { case primary, quiet, destructive }
    var kind: Kind = .primary

    func makeBody(configuration: Configuration) -> some View {
        DeckPillFace(kind: kind, pressed: configuration.isPressed) { configuration.label }
    }
}

extension ButtonStyle where Self == DeckPillButtonStyle {
    static var deckPill: DeckPillButtonStyle { DeckPillButtonStyle() }
    static func deckPill(_ kind: DeckPillButtonStyle.Kind) -> DeckPillButtonStyle { DeckPillButtonStyle(kind: kind) }
}

/// The pill's face, drawn by `.deckPill` and shown pressed in the gallery.
struct DeckPillFace<Title: View>: View {
    private let kind: DeckPillButtonStyle.Kind
    private let pressed: Bool
    private let title: Title
    @Environment(\.isEnabled) private var isEnabled

    init(kind: DeckPillButtonStyle.Kind = .primary, pressed: Bool = false, @ViewBuilder title: () -> Title) {
        self.kind = kind
        self.pressed = pressed
        self.title = title()
    }

    var body: some View {
        title
            .font(.deck(.subheadline, .semibold))
            .foregroundStyle(ink)
            .padding(.horizontal, 14)
            .padding(.vertical, 6)
            .frame(minWidth: 44, minHeight: 36)
            .background(DeckTheme.raised, in: Capsule())
            .padding(.vertical, 4)
            .contentShape(Rectangle())
            .opacity(pressed ? 0.8 : 1)
    }

    private var ink: Color {
        guard isEnabled else { return DeckTheme.muted }
        switch kind {
        case .primary: return DeckTheme.accent
        case .quiet: return DeckTheme.text
        case .destructive: return DeckTheme.error
        }
    }
}

// MARK: - Telemetry strip

/// A mono line of readings the way every measurement on Activity prints: each
/// figure in the text colour, its word muted, and readings parted by a dot.
struct ReadingsLine: View {
    enum Part: Equatable {
        case figure(String)
        case muted(String)
        case separator
    }

    let parts: [Part]

    /// A figure with its unit, or a muted dash in place of a missing reading.
    static func reading(_ figure: String?, unit: String) -> [Part] {
        [.figure(figure ?? "—"), .muted(unit)]
    }

    /// Several readings on one line, a dot between each.
    static func joined(_ readings: [[Part]]) -> [Part] {
        Array(readings.joined(separator: [Part.separator]))
    }

    var body: some View {
        parts.reduce(Text("")) { line, part in
            switch part {
            case .figure(let value):
                return line + Text(value).foregroundStyle(value == "—" ? DeckTheme.muted : DeckTheme.text)
            case .muted(let value):
                return line + ReadingLine.text(value, .caption)
            case .separator:
                return line + Text(" · ")
            }
        }
        .font(.deckMono(.caption))
        .foregroundStyle(DeckTheme.muted)
        .fixedSize(horizontal: false, vertical: true)
    }
}

/// The chat's instrument strip: the generation rate with its recent trace, then
/// the answering machine's power, temperature and GPU load, in four printed cells.
/// A reading the machine does not report prints as "—".
struct TelemetryStrip: View {
    struct Readings: Equatable {
        var rate: Double?
        var live = false
        var history: [Double] = []
        var watts: Double?
        var temperature: Double?
        var gpu: Double?
    }

    let readings: Readings
    /// At rest the strip is one line of readings; it opens to its four cells while a reply runs.
    var compact = false
    @Environment(\.dynamicTypeSize) private var typeSize

    var body: some View {
        let shape = RoundedRectangle(cornerRadius: DeckTheme.stripRadius, style: .continuous)
        Group {
            if compact {
                restingLine
            } else if typeSize.isAccessibilitySize {
                VStack(spacing: 0) {
                    HStack(spacing: 0) { rateCell; rule; wattsCell }
                    Rectangle().fill(DeckTheme.border).frame(height: 1)
                    HStack(spacing: 0) { temperatureCell; rule; gpuCell }
                }
                .fixedSize(horizontal: false, vertical: true)
            } else {
                // The rate cell takes one and a half shares of the width, the others one each.
                GeometryReader { proxy in
                    let unit = (proxy.size.width - 3) / 4.5
                    HStack(spacing: 0) {
                        rateCell.frame(width: unit * 1.5)
                        rule
                        wattsCell.frame(width: unit)
                        rule
                        temperatureCell.frame(width: unit)
                        rule
                        gpuCell.frame(width: unit)
                    }
                }
                .frame(height: 52)
            }
        }
        .background(DeckTheme.surface, in: shape)
        .overlay(shape.strokeBorder(DeckTheme.border, lineWidth: 0.5))
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("Instruments")
        .accessibilityValue(spoken)
        .accessibilityAddTraits(.updatesFrequently)
    }

    /// "22.4 tok/s last reply" at the leading edge and the machine's load at the trailing one.
    private var restingLine: some View {
        let load = ReadingsLine.joined([
            ReadingsLine.reading(readings.watts.map { String(format: "%.0f", $0) }, unit: " W"),
            ReadingsLine.reading(readings.temperature.map { String(format: "%.0f", $0) }, unit: " °C"),
            [.muted("GPU ")] + [.figure(readings.gpu.map { String(format: "%.0f%%", $0) } ?? "—")]
        ])
        return ViewThatFits(in: .horizontal) {
            HStack(alignment: .firstTextBaseline, spacing: 12) {
                restingRate
                Spacer(minLength: 0)
                ReadingsLine(parts: load).fixedSize()
            }
            VStack(alignment: .leading, spacing: 2) {
                restingRate
                ReadingsLine(parts: load)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.vertical, 6)
        }
        .padding(.horizontal, 14)
        .frame(minHeight: 36)
    }

    private var restingRate: some View {
        ReadingsLine(parts: readings.rate.map { [.figure(DeckFormat.figure($0)), .muted(" tok/s last reply")] }
                     ?? [.figure("—"), .muted(" tok/s")])
            .fixedSize()
    }

    /// Fills the row it sits in without ever asking for more than the cells need.
    private var rule: some View {
        Rectangle().fill(DeckTheme.border).frame(width: 1).frame(maxHeight: .infinity)
    }

    private var rateCell: some View {
        cell("TOK/S", spacing: 0) {
            Text(readings.rate.map(DeckFormat.figure) ?? "—")
                .font(.deckMono(size: 20, relativeTo: .title3, .bold))
                .foregroundStyle(readings.live ? DeckTheme.text : DeckTheme.muted)
                .lineLimit(1).minimumScaleFactor(0.7)
        }
        .overlay(alignment: .topTrailing) {
            if readings.history.count > 1 {
                Sparkline(values: readings.history)
                    .stroke(DeckTheme.accent, style: StrokeStyle(lineWidth: 1.5, lineJoin: .round))
                    .frame(width: 48, height: 30)
                    .padding(.top, 10).padding(.trailing, 10)
                    .accessibilityHidden(true)
            }
        }
    }

    private var wattsCell: some View {
        cell("WATTS") { value(readings.watts.map { String(format: "%.0f", $0) }) }
    }

    private var temperatureCell: some View {
        cell("TEMP") { value(readings.temperature.map { String(format: "%.0f°", $0) }) }
    }

    private var gpuCell: some View {
        cell("GPU") {
            value(readings.gpu.map { String(format: "%.0f%%", $0) })
        }
        .overlay(alignment: .bottom) {
            GeometryReader { proxy in
                ZStack(alignment: .leading) {
                    Rectangle().fill(Color.white.opacity(0.08))
                    Rectangle().fill(DeckTheme.accent)
                        .frame(width: proxy.size.width * CGFloat(min(1, max(0, (readings.gpu ?? 0) / 100))))
                }
            }
            .frame(height: 2)
            .clipShape(Capsule())
            .padding(.horizontal, 12).padding(.bottom, 8)
            .accessibilityHidden(true)
        }
    }

    private func cell<Content: View>(_ label: String, spacing: CGFloat = 2, @ViewBuilder content: () -> Content) -> some View {
        VStack(alignment: .leading, spacing: spacing) {
            Text(label).font(.deckMono(size: 10, relativeTo: .caption2)).tracking(0.4)
                .foregroundStyle(DeckTheme.muted)
            content()
        }
        .padding(.horizontal, 12)
        .frame(maxWidth: .infinity, minHeight: 52, alignment: .leading)
    }

    private func value(_ text: String?) -> some View {
        Text(text ?? "—").font(.deckMono(.callout)).foregroundStyle(text == nil ? DeckTheme.muted : DeckTheme.text)
            .lineLimit(1).minimumScaleFactor(0.7)
    }

    private var spoken: String {
        var parts: [String] = []
        if let rate = readings.rate { parts.append(String(format: "%.1f tokens per second", rate) + (readings.live ? "" : ", last reply")) }
        else { parts.append("No rate reading") }
        parts.append(readings.watts.map { String(format: "%.0f watts", $0) } ?? "power not reported")
        parts.append(readings.temperature.map { String(format: "%.0f degrees", $0) } ?? "temperature not reported")
        parts.append(readings.gpu.map { String(format: "GPU %.0f percent", $0) } ?? "GPU load not reported")
        return parts.joined(separator: ", ")
    }
}

/// The recent readings as one polyline, scaled to its own range.
struct Sparkline: Shape {
    var values: [Double]

    func path(in rect: CGRect) -> Path {
        var path = Path()
        guard values.count > 1, let low = values.min(), let high = values.max() else { return path }
        let span = max(high - low, 0.01)
        let inset: CGFloat = 2
        for (index, value) in values.enumerated() {
            let x = rect.minX + CGFloat(index) / CGFloat(values.count - 1) * rect.width
            let y = rect.maxY - inset - CGFloat((value - low) / span) * (rect.height - inset * 2)
            if index == 0 { path.move(to: CGPoint(x: x, y: y)) } else { path.addLine(to: CGPoint(x: x, y: y)) }
        }
        return path
    }
}
