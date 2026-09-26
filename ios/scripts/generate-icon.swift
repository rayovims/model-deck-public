#!/usr/bin/env swift
// Ownlight: the shared open O with a separate blue light segment.
// Regenerate with: swift scripts/generate-icon.swift
import Foundation
import CoreGraphics
import ImageIO
import UniformTypeIdentifiers

let size = 1024
let colorSpace = CGColorSpace(name: CGColorSpace.sRGB)!
let context = CGContext(data: nil, width: size, height: size, bitsPerComponent: 8,
                        bytesPerRow: size * 4, space: colorSpace,
                        bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue)!
context.setAllowsAntialiasing(true)
context.setShouldAntialias(true)

func color(_ hex: UInt32) -> CGColor {
    CGColor(colorSpace: colorSpace, components: [
        CGFloat((hex >> 16) & 0xFF) / 255, CGFloat((hex >> 8) & 0xFF) / 255, CGFloat(hex & 0xFF) / 255, 1
    ])!
}

let ground = color(0x000000)
let legend = color(0xF5F5F5)
let signal = color(0x78A9FF)
context.setFillColor(ground)
context.fill(CGRect(x: 0, y: 0, width: size, height: size))
context.translateBy(x: 0, y: CGFloat(size))
context.scaleBy(x: CGFloat(size) / 100, y: -CGFloat(size) / 100)

// Same radii and angles as lib/brand.ts in the web client.
func segment(from start: Double, to end: Double, fill: CGColor) {
    let a = CGFloat(start * .pi / 180)
    let b = CGFloat(end * .pi / 180)
    let center = CGPoint(x: 50, y: 50)
    let path = CGMutablePath()
    path.addArc(center: center, radius: 34, startAngle: a, endAngle: b, clockwise: false)
    path.addLine(to: CGPoint(x: 50 + 23 * cos(b), y: 50 + 23 * sin(b)))
    path.addArc(center: center, radius: 23, startAngle: b, endAngle: a, clockwise: true)
    path.closeSubpath()
    context.setFillColor(fill)
    context.addPath(path)
    context.fillPath()
}
segment(from: -20, to: 280, fill: legend)
segment(from: 286, to: 334, fill: signal)

let output = CommandLine.arguments.dropFirst().first
    ?? "Sources/App/Assets.xcassets/AppIcon.appiconset/AppIcon.png"
let url = URL(fileURLWithPath: output)
let image = context.makeImage()!
let destination = CGImageDestinationCreateWithURL(url as CFURL, UTType.png.identifier as CFString, 1, nil)!
CGImageDestinationAddImage(destination, image, nil)
guard CGImageDestinationFinalize(destination) else { fatalError("Unable to save app icon") }
print("Generated opaque 1024px icon: \(url.path)")
