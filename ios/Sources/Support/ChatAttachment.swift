import Foundation
import ImageIO
import UIKit

struct ChatAttachment: Identifiable, Sendable {
    let id = UUID()
    let name: String
    let data: Data
    var dataURL: String { "data:image/jpeg;base64," + data.base64EncodedString() }
    var payload: JSONValue { .object(["name": .string(name), "dataUrl": .string(dataURL)]) }

    /// Decode a bounded thumbnail and re-encode it, removing camera/GPS metadata.
    static func prepare(_ original: Data, name: String = "Photo.jpg") throws -> ChatAttachment {
        guard !name.isEmpty, name.count <= 160,
              original.count <= 40 * 1024 * 1024,
              let source = CGImageSourceCreateWithData(original as CFData, nil),
              CGImageSourceGetCount(source) == 1 else { throw DeckAPIError("Choose a still photo smaller than 40 MB.") }
        let options: [CFString: Any] = [
            kCGImageSourceCreateThumbnailFromImageAlways: true,
            kCGImageSourceCreateThumbnailWithTransform: true,
            kCGImageSourceThumbnailMaxPixelSize: 1536,
            kCGImageSourceShouldCacheImmediately: true
        ]
        guard let thumbnail = CGImageSourceCreateThumbnailAtIndex(source, 0, options as CFDictionary) else {
            throw DeckAPIError("This photo could not be read. Choose a different image.")
        }
        let image = UIImage(cgImage: thumbnail)
        for quality in [0.85, 0.7, 0.55, 0.4, 0.25] {
            if let data = image.jpegData(compressionQuality: quality), data.count <= 1024 * 1024 {
                return ChatAttachment(name: name, data: data)
            }
        }
        throw DeckAPIError("This photo is too detailed to send. Crop it and try again.")
    }
}
