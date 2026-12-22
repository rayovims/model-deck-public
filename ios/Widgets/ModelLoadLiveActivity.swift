import ActivityKit
import SwiftUI
import WidgetKit

@main
struct ModelDeckWidgets: WidgetBundle {
    var body: some Widget { ModelLoadLiveActivity() }
}

struct ModelLoadLiveActivity: Widget {
    var body: some WidgetConfiguration {
        ActivityConfiguration(for: ModelLoadActivityAttributes.self) { context in
            ModelLoadActivityView(context: context)
                .padding(16)
                .activityBackgroundTint(DeckTheme.surface)
                .activitySystemActionForegroundColor(DeckTheme.text)
        } dynamicIsland: { context in
            DynamicIsland {
                DynamicIslandExpandedRegion(.leading) {
                    Label { Text(context.attributes.isDemo ? "\(Brand.name) demo" : Brand.name) } icon: { BrandMark().frame(width: 14, height: 14) }
                        .font(.deck(.caption, .medium))
                        .foregroundStyle(DeckTheme.muted)
                }
                DynamicIslandExpandedRegion(.trailing) {
                    LoadActivityReading(context: context)
                        .padding(.trailing, 6)
                }
                DynamicIslandExpandedRegion(.bottom) {
                    ModelLoadActivityView(context: context, showReading: false)
                        .padding(.horizontal, 8).padding(.bottom, 10)
                }
            } compactLeading: {
                Group {
                    if context.state.phase == .ready {
                        Image(systemName: "checkmark").foregroundStyle(DeckTheme.ready)
                    } else {
                        BrandMark().frame(width: 18, height: 18)
                    }
                }
                .accessibilityElement(children: .ignore)
                .accessibilityLabel(context.attributes.isDemo ? "Demo model load" : "Model load")
            } compactTrailing: {
                Text(compactReading(context)).font(.deck(.caption, .medium)).monospacedDigit()
                    .foregroundStyle(DeckTheme.text)
                    .accessibilityLabel(context.state.status(isStale: context.isStale))
                    .accessibilityValue(context.isStale ? "" : "Estimated \(context.state.percentage)")
            } minimal: {
                Image(systemName: compactSymbol(context))
                    .foregroundStyle(context.state.phase == .ready ? DeckTheme.ready : DeckTheme.muted)
                    .accessibilityLabel(context.state.status(isStale: context.isStale))
            }
            .keylineTint(DeckTheme.borderStrong)
        }
    }

    private func compactReading(_ context: ActivityViewContext<ModelLoadActivityAttributes>) -> String {
        if context.state.phase == .ready { return "Ready" }
        if context.isStale || context.state.phase == .unavailable { return "—" }
        if context.state.phase != .loading { return "!" }
        return context.state.fraction == nil ? "…" : "≈\(context.state.percentage)"
    }

    private func compactSymbol(_ context: ActivityViewContext<ModelLoadActivityAttributes>) -> String {
        if context.state.phase == .ready { return "checkmark" }
        if context.isStale || context.state.phase == .unavailable { return "arrow.clockwise" }
        if context.state.phase == .failed { return "exclamationmark" }
        return "square.stack.3d.up"
    }
}

private struct ModelLoadActivityView: View {
    let context: ActivityViewContext<ModelLoadActivityAttributes>
    var showReading = true

    private var current: Bool { context.state.phase == .loading && !context.isStale }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Text(context.attributes.modelName)
                    .font(.deck(.headline)).lineLimit(2)
                    .foregroundStyle(DeckTheme.text)
                if showReading {
                    Spacer(minLength: 0)
                    LoadActivityReading(context: context)
                }
            }
            Text(context.attributes.machineName).font(.deck(.caption))
                .foregroundStyle(DeckTheme.muted).lineLimit(1)
            if current, let fraction = context.state.fraction {
                DeckMeter(fraction: fraction)
                    .accessibilityLabel("Estimated model loading progress")
                    .accessibilityValue(context.state.percentage)
            }
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Text(context.state.status(isStale: context.isStale))
                    .foregroundStyle(statusColor)
                Spacer(minLength: 0)
                if context.attributes.isDemo { Text("Demo").foregroundStyle(DeckTheme.muted) }
                if current {
                    Text("\(context.state.elapsedSeconds.formatted(.number.precision(.fractionLength(0))))s elapsed")
                        .monospacedDigit().foregroundStyle(DeckTheme.muted)
                }
            }
            .font(.deck(.caption)).lineLimit(2)
        }
        .accessibilityElement(children: .combine)
    }

    private var statusColor: Color {
        switch context.state.phase {
        case .ready: return DeckTheme.ready
        case .failed: return DeckTheme.error
        case .stopped, .unavailable: return DeckTheme.muted
        case .loading: return context.isStale ? DeckTheme.muted : DeckTheme.text2
        }
    }
}

private struct LoadActivityReading: View {
    let context: ActivityViewContext<ModelLoadActivityAttributes>

    var body: some View {
        if context.state.phase == .loading && !context.isStale {
            Text("Estimated \(context.state.percentage)")
                .font(.deck(.caption, .medium)).monospacedDigit()
                .foregroundStyle(DeckTheme.text2)
        } else if context.state.phase == .ready {
            Image(systemName: "checkmark").foregroundStyle(DeckTheme.ready)
                .accessibilityLabel("Ready")
        }
    }
}
