import SwiftUI

/// The Magazine mark: a loaded model at the front, the rest of the deck fanned behind
/// it. The web client's lib/brand.ts and scripts/generate-icon.swift use the same geometry.
struct BrandMark: View {
    private static let bounds = CGRect(x: 12.5, y: 6.25, width: 85.5, height: 87.5)

    var body: some View {
        Canvas { context, canvas in
            let unit = min(canvas.width / Self.bounds.width, canvas.height / Self.bounds.height)
            context.translateBy(x: canvas.width / 2 - Self.bounds.midX * unit, y: canvas.height / 2 - Self.bounds.midY * unit)
            context.scaleBy(x: unit, y: unit)
            context.fill(Self.deck, with: .color(DeckTheme.text))
            context.fill(Self.loaded, with: .color(DeckTheme.brand), style: FillStyle(eoFill: true))
        }
        .aspectRatio(Self.bounds.width / Self.bounds.height, contentMode: .fit)
        .accessibilityHidden(true)
    }

    private static let deck = Path { path in
        path.addLines([CGPoint(x: 55, y: 10), CGPoint(x: 83, y: 29), CGPoint(x: 55, y: 71)])
        path.closeSubpath()
        path.addLines([CGPoint(x: 82, y: 49), CGPoint(x: 98, y: 78), CGPoint(x: 54, y: 91)])
        path.closeSubpath()
    }

    private static let loaded = Path { path in
        path.move(to: CGPoint(x: 12.5, y: 6.25))
        path.addLine(to: CGPoint(x: 43.75, y: 6.25))
        path.addLine(to: CGPoint(x: 43.75, y: 93.75))
        path.addLine(to: CGPoint(x: 23, y: 93.75))
        path.addQuadCurve(to: CGPoint(x: 12.5, y: 83), control: CGPoint(x: 12.5, y: 93.75))
        path.closeSubpath()
        path.addEllipse(in: CGRect(x: 20.125, y: 70.125, width: 16, height: 16))
    }
}
