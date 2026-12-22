import AVFoundation
import ImageIO
import UIKit
import UniformTypeIdentifiers
import XCTest
@testable import ModelDeck

final class CameraTests: XCTestCase {
    func testPermissionStatesDoNotOfferCameraWithoutHardwareOrAuthorization() {
        XCTAssertEqual(CameraAccess.state(isAvailable: false, authorization: .authorized), .unavailable)
        XCTAssertEqual(CameraAccess.state(isAvailable: false, authorization: .notDetermined), .unavailable)
        XCTAssertEqual(CameraAccess.state(isAvailable: true, authorization: .notDetermined), .checking)
        XCTAssertEqual(CameraAccess.state(isAvailable: true, authorization: .denied), .denied)
        XCTAssertEqual(CameraAccess.state(isAvailable: true, authorization: .restricted), .restricted)
        XCTAssertEqual(CameraAccess.state(isAvailable: true, authorization: .authorized), .ready)
    }

    func testDemoCaptureRequiresBothLaunchFlagsAndAnOfflineStore() {
        XCTAssertFalse(CameraAccess.usesDemoFixture(isDemo: false, arguments: ["--demo", "--ui-testing"]))
        XCTAssertFalse(CameraAccess.usesDemoFixture(isDemo: true, arguments: []))
        XCTAssertFalse(CameraAccess.usesDemoFixture(isDemo: true, arguments: ["--demo"]))
        XCTAssertFalse(CameraAccess.usesDemoFixture(isDemo: true, arguments: ["--ui-testing"]))
        #if DEBUG && targetEnvironment(simulator)
        XCTAssertTrue(CameraAccess.usesDemoFixture(isDemo: true, arguments: ["--demo", "--ui-testing"]))
        #else
        XCTAssertFalse(CameraAccess.usesDemoFixture(isDemo: true, arguments: ["--demo", "--ui-testing"]))
        #endif
    }

    func testCameraPhotoUsesSharedBoundedJPEGAttachmentPipeline() throws {
        let attachment = try CameraPhoto.prepare(fixtureImage(width: 2800, height: 1400))
        let source = try XCTUnwrap(CGImageSourceCreateWithData(attachment.data as CFData, nil))
        let properties = try XCTUnwrap(CGImageSourceCopyPropertiesAtIndex(source, 0, nil) as? [CFString: Any])
        XCTAssertEqual(CGImageSourceGetType(source) as String?, UTType.jpeg.identifier)
        XCTAssertEqual(properties[kCGImagePropertyPixelWidth] as? Int, 1536)
        XCTAssertEqual(properties[kCGImagePropertyPixelHeight] as? Int, 768)
        XCTAssertLessThanOrEqual(attachment.data.count, 1024 * 1024)
        XCTAssertNil(properties[kCGImagePropertyGPSDictionary])
        let exif = properties[kCGImagePropertyExifDictionary] as? [CFString: Any]
        XCTAssertNil(exif?[kCGImagePropertyExifUserComment])
        XCTAssertNil(exif?[kCGImagePropertyExifDateTimeOriginal])
        XCTAssertEqual(attachment.name, "Camera photo.jpg")
        XCTAssertTrue(attachment.dataURL.hasPrefix("data:image/jpeg;base64,"))
    }

    func testPortraitAndMirroredCameraOrientationsBecomeUprightPixels() throws {
        let image = fixtureImage(width: 2800, height: 1400)
        let pixels = try XCTUnwrap(image.cgImage)
        for orientation: UIImage.Orientation in [.left, .right, .leftMirrored, .rightMirrored] {
            let attachment = try CameraPhoto.prepare(UIImage(cgImage: pixels, scale: 1, orientation: orientation))
            let source = try XCTUnwrap(CGImageSourceCreateWithData(attachment.data as CFData, nil))
            let properties = try XCTUnwrap(CGImageSourceCopyPropertiesAtIndex(source, 0, nil) as? [CFString: Any])
            XCTAssertEqual(properties[kCGImagePropertyPixelWidth] as? Int, 768)
            XCTAssertEqual(properties[kCGImagePropertyPixelHeight] as? Int, 1536)
            XCTAssertTrue(properties[kCGImagePropertyOrientation] == nil || properties[kCGImagePropertyOrientation] as? Int == 1)
        }
    }

    func testSmallCameraImagesStaySmallAndInvalidCaptureFails() throws {
        let attachment = try CameraPhoto.prepare(fixtureImage(width: 32, height: 16))
        let source = try XCTUnwrap(CGImageSourceCreateWithData(attachment.data as CFData, nil))
        let properties = try XCTUnwrap(CGImageSourceCopyPropertiesAtIndex(source, 0, nil) as? [CFString: Any])
        XCTAssertEqual(properties[kCGImagePropertyPixelWidth] as? Int, 32)
        XCTAssertEqual(properties[kCGImagePropertyPixelHeight] as? Int, 16)
        XCTAssertThrowsError(try CameraPhoto.prepare(UIImage()))
        let animated = try XCTUnwrap(UIImage.animatedImage(with: [fixtureImage(width: 16, height: 16), fixtureImage(width: 16, height: 16)], duration: 1))
        XCTAssertThrowsError(try CameraPhoto.prepare(animated))
    }

    private func fixtureImage(width: Int, height: Int) -> UIImage {
        let format = UIGraphicsImageRendererFormat()
        format.scale = 1
        format.opaque = true
        return UIGraphicsImageRenderer(size: CGSize(width: width, height: height), format: format).image { context in
            UIColor(DeckTheme.surface).setFill()
            context.fill(CGRect(x: 0, y: 0, width: width, height: height))
            UIColor(DeckTheme.text).setFill()
            context.fill(CGRect(x: 0, y: 0, width: width / 2, height: height / 2))
        }
    }
}
