#!/usr/bin/env swift
// Model Deck's Magazine mark as the app icon: on slate, on the system's dark ground,
// and in greys for the tinted Home Screen.
// Regenerate with: swift scripts/generate-icon.swift
import Foundation
import CoreGraphics
import ImageIO
import UniformTypeIdentifiers

let size = 1024
let colorSpace = CGColorSpace(name: CGColorSpace.sRGB)!

func color(_ hex: UInt32) -> CGColor {
    CGColor(colorSpace: colorSpace, components: [
        CGFloat((hex >> 16) & 0xFF) / 255, CGFloat((hex >> 8) & 0xFF) / 255, CGFloat(hex & 0xFF) / 255, 1
    ])!
}

// Same geometry as Sources/Support/BrandMark.swift, in a 100-unit square.
func drawMark(in context: CGContext, deck: CGColor, loaded: CGColor) {
    context.addLines(between: [CGPoint(x: 55, y: 10), CGPoint(x: 83, y: 29), CGPoint(x: 55, y: 71)])
    context.closePath()
    context.addLines(between: [CGPoint(x: 82, y: 49), CGPoint(x: 98, y: 78), CGPoint(x: 54, y: 91)])
    context.closePath()
    context.setFillColor(deck)
    context.fillPath()
    context.move(to: CGPoint(x: 12.5, y: 6.25))
    context.addLine(to: CGPoint(x: 43.75, y: 6.25))
    context.addLine(to: CGPoint(x: 43.75, y: 93.75))
    context.addLine(to: CGPoint(x: 23, y: 93.75))
    context.addQuadCurve(to: CGPoint(x: 12.5, y: 83), control: CGPoint(x: 12.5, y: 93.75))
    context.closePath()
    context.addEllipse(in: CGRect(x: 20.125, y: 70.125, width: 16, height: 16))
    context.setFillColor(loaded)
    context.fillPath(using: .evenOdd)
}

func write(_ name: String, ground: CGColor?, deck: CGColor, loaded: CGColor) {
    let alpha: CGImageAlphaInfo = ground == nil ? .premultipliedLast : .noneSkipLast
    let context = CGContext(data: nil, width: size, height: size, bitsPerComponent: 8, bytesPerRow: size * 4,
                            space: colorSpace, bitmapInfo: alpha.rawValue)!
    if let ground {
        context.setFillColor(ground)
        context.fill(CGRect(x: 0, y: 0, width: size, height: size))
    }
    // The mark stands 60% as tall as the icon, clear of the corners iOS cuts.
    let unit = CGFloat(size) * 0.60 / 87.5
    context.translateBy(x: CGFloat(size) / 2 - 55.25 * unit, y: CGFloat(size) / 2 + 50 * unit)
    context.scaleBy(x: unit, y: -unit)
    drawMark(in: context, deck: deck, loaded: loaded)
    let url = URL(fileURLWithPath: "Sources/App/Assets.xcassets/AppIcon.appiconset/\(name).png")
    let destination = CGImageDestinationCreateWithURL(url as CFURL, UTType.png.identifier as CFString, 1, nil)!
    CGImageDestinationAddImage(destination, context.makeImage()!, nil)
    guard CGImageDestinationFinalize(destination) else { fatalError("Unable to save \(url.path)") }
    print("Generated \(url.path)")
}

write("AppIcon", ground: color(0x14171B), deck: color(0xF2F4F5), loaded: color(0xFF705E))
write("AppIcon-Dark", ground: nil, deck: color(0xF2F4F5), loaded: color(0xFF705E))
// The loaded card is the brightest, so it still stands out once iOS tints the greys.
write("AppIcon-Tinted", ground: color(0x000000), deck: color(0x8E8E8E), loaded: color(0xFFFFFF))
