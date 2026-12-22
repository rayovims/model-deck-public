import XCTest
import ImageIO
import UniformTypeIdentifiers
import UIKit
@testable import ModelDeck

final class MediaTests: XCTestCase {
    func testPhotoPreparationProducesBoundedJPEGAndStripsPrivateMetadata() throws {
        let original = try fixtureJPEG(width: 2800, height: 1800, includeMetadata: true)
        let originalProperties = try properties(original)
        XCTAssertNotNil(originalProperties[kCGImagePropertyGPSDictionary], "Fixture must contain metadata before testing its removal")
        let attachment = try ChatAttachment.prepare(original, name: "Fixture photo.jpg")
        let source = try XCTUnwrap(CGImageSourceCreateWithData(attachment.data as CFData, nil))
        XCTAssertEqual(CGImageSourceGetType(source) as String?, UTType.jpeg.identifier)
        XCTAssertEqual(CGImageSourceGetCount(source), 1)
        XCTAssertLessThanOrEqual(attachment.data.count, 1_024 * 1_024)
        let output = try properties(attachment.data)
        let width = try XCTUnwrap(output[kCGImagePropertyPixelWidth] as? Int)
        let height = try XCTUnwrap(output[kCGImagePropertyPixelHeight] as? Int)
        XCTAssertEqual(max(width, height), 1536)
        XCTAssertGreaterThan(min(width, height), 0)
        XCTAssertNil(output[kCGImagePropertyGPSDictionary], "GPS location must not leave the photo picker")
        let exif = output[kCGImagePropertyExifDictionary] as? [CFString: Any]
        XCTAssertNil(exif?[kCGImagePropertyExifUserComment])
        XCTAssertNil(exif?[kCGImagePropertyExifDateTimeOriginal])
        let tiff = output[kCGImagePropertyTIFFDictionary] as? [CFString: Any]
        XCTAssertNil(tiff?[kCGImagePropertyTIFFArtist])
        let iptc = output[kCGImagePropertyIPTCDictionary] as? [CFString: Any]
        XCTAssertNil(iptc?[kCGImagePropertyIPTCCaptionAbstract])
        XCTAssertEqual(attachment.name, "Fixture photo.jpg")
        XCTAssertEqual(attachment.payload.object?["name"]?.string, attachment.name)
        let encoded = try XCTUnwrap(attachment.payload.object?["dataUrl"]?.string)
        XCTAssertTrue(encoded.hasPrefix("data:image/jpeg;base64,"))
        XCTAssertEqual(Data(base64Encoded: String(encoded.dropFirst("data:image/jpeg;base64,".count))), attachment.data)
    }

    func testOrientationIsAppliedBeforeMetadataIsRemoved() throws {
        let original = try fixtureJPEG(width: 2400, height: 1200, orientation: 6)
        let attachment = try ChatAttachment.prepare(original)
        let output = try properties(attachment.data)
        let width = try XCTUnwrap(output[kCGImagePropertyPixelWidth] as? Int)
        let height = try XCTUnwrap(output[kCGImagePropertyPixelHeight] as? Int)
        XCTAssertGreaterThan(height, width, "A camera orientation of 6 should turn the landscape pixels upright")
        XCTAssertEqual(height, 1536)
        XCTAssertTrue(output[kCGImagePropertyOrientation] == nil || (output[kCGImagePropertyOrientation] as? Int) == 1)
    }

    func testSmallPhotoDoesNotUpscale() throws {
        let original = try fixtureJPEG(width: 80, height: 40)
        let attachment = try ChatAttachment.prepare(original)
        let output = try properties(attachment.data)
        XCTAssertEqual(output[kCGImagePropertyPixelWidth] as? Int, 80)
        XCTAssertEqual(output[kCGImagePropertyPixelHeight] as? Int, 40)
    }

    func testCorruptOversizedAndInvalidNameInputsFailBeforeSending() throws {
        for data in [Data(), Data("not a photo".utf8), Data([0xff, 0xd8, 0xff, 0x00, 0x42])] {
            XCTAssertThrowsError(try ChatAttachment.prepare(data)) { error in XCTAssertTrue(error is DeckAPIError) }
        }
        let tooLarge = Data(repeating: 0, count: 40 * 1_024 * 1_024 + 1)
        XCTAssertThrowsError(try ChatAttachment.prepare(tooLarge))
        let valid = try fixtureJPEG(width: 16, height: 16)
        XCTAssertThrowsError(try ChatAttachment.prepare(valid, name: ""))
        XCTAssertThrowsError(try ChatAttachment.prepare(valid, name: String(repeating: "x", count: 161)))
    }

    func testAnimatedImageIsRejectedInsteadOfSilentlyLosingFrames() throws {
        let renderer = UIGraphicsImageRenderer(size: CGSize(width: 16, height: 16))
        let image = renderer.image { context in UIColor.systemOrange.setFill(); context.fill(CGRect(x: 0, y: 0, width: 16, height: 16)) }
        let pixels = try XCTUnwrap(image.cgImage)
        let data = NSMutableData()
        let destination = try XCTUnwrap(CGImageDestinationCreateWithData(data, UTType.gif.identifier as CFString, 2, nil))
        let options = [kCGImagePropertyGIFDictionary: [kCGImagePropertyGIFDelayTime: 0.1]] as CFDictionary
        CGImageDestinationAddImage(destination, pixels, options)
        CGImageDestinationAddImage(destination, pixels, options)
        XCTAssertTrue(CGImageDestinationFinalize(destination))
        let source = try XCTUnwrap(CGImageSourceCreateWithData(data, nil))
        XCTAssertEqual(CGImageSourceGetCount(source), 2)
        XCTAssertThrowsError(try ChatAttachment.prepare(data as Data))
    }

    private func fixtureJPEG(width: Int, height: Int, includeMetadata: Bool = false, orientation: Int = 1) throws -> Data {
        let format = UIGraphicsImageRendererFormat()
        format.scale = 1
        format.opaque = true
        let renderer = UIGraphicsImageRenderer(size: CGSize(width: width, height: height), format: format)
        let image = renderer.image { context in
            UIColor.systemTeal.setFill()
            context.fill(CGRect(x: 0, y: 0, width: width, height: height))
            UIColor.systemOrange.setFill()
            context.fill(CGRect(x: 0, y: 0, width: width / 2, height: height / 2))
        }
        let output = NSMutableData()
        let destination = try XCTUnwrap(CGImageDestinationCreateWithData(output, UTType.jpeg.identifier as CFString, 1, nil))
        var metadata: [CFString: Any] = [kCGImageDestinationLossyCompressionQuality: 0.9, kCGImagePropertyOrientation: orientation]
        if includeMetadata {
            metadata[kCGImagePropertyGPSDictionary] = [kCGImagePropertyGPSLatitude: 1.25, kCGImagePropertyGPSLatitudeRef: "N",
                                                       kCGImagePropertyGPSLongitude: 2.5, kCGImagePropertyGPSLongitudeRef: "E"]
            metadata[kCGImagePropertyExifDictionary] = [kCGImagePropertyExifUserComment: "Private fixture comment",
                                                        kCGImagePropertyExifDateTimeOriginal: "2020:01:01 01:01:01"]
            metadata[kCGImagePropertyTIFFDictionary] = [kCGImagePropertyTIFFArtist: "Private fixture artist"]
            metadata[kCGImagePropertyIPTCDictionary] = [kCGImagePropertyIPTCCaptionAbstract: "Private fixture caption"]
        }
        CGImageDestinationAddImage(destination, try XCTUnwrap(image.cgImage), metadata as CFDictionary)
        XCTAssertTrue(CGImageDestinationFinalize(destination))
        return output as Data
    }

    private func properties(_ data: Data) throws -> [CFString: Any] {
        let source = try XCTUnwrap(CGImageSourceCreateWithData(data as CFData, nil))
        return try XCTUnwrap(CGImageSourceCopyPropertiesAtIndex(source, 0, nil) as? [CFString: Any])
    }
}
