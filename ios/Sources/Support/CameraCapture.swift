import AVFoundation
import SwiftUI
import UIKit
import UniformTypeIdentifiers

/// Camera permission belongs to capture, not to opening the chat or attachment menu.
enum CameraAccess {
    enum State: Equatable {
        case checking, ready, unavailable, denied, restricted
    }

    @MainActor static var isAvailable: Bool {
        UIImagePickerController.isSourceTypeAvailable(.camera)
    }

    static func state(isAvailable: Bool, authorization: AVAuthorizationStatus) -> State {
        guard isAvailable else { return .unavailable }
        switch authorization {
        case .authorized: return .ready
        case .notDetermined: return .checking
        case .denied: return .denied
        case .restricted: return .restricted
        @unknown default: return .restricted
        }
    }

    static func usesDemoFixture(isDemo: Bool, arguments: [String] = ProcessInfo.processInfo.arguments) -> Bool {
        #if DEBUG && targetEnvironment(simulator)
        return isDemo && arguments.contains("--demo") && arguments.contains("--ui-testing")
        #else
        return false
        #endif
    }

    @MainActor static func request() async -> State {
        let current = state(isAvailable: isAvailable, authorization: AVCaptureDevice.authorizationStatus(for: .video))
        guard current == .checking else { return current }
        let granted = await AVCaptureDevice.requestAccess(for: .video)
        return granted ? .ready : state(isAvailable: isAvailable, authorization: AVCaptureDevice.authorizationStatus(for: .video))
    }
}

enum CameraPhoto {
    /// Render the displayed orientation into a bounded image, then use the same
    /// JPEG validation and metadata removal as photos selected from the library.
    static func prepare(_ image: UIImage) throws -> ChatAttachment {
        guard image.images == nil else { throw DeckAPIError("Take a still photo to send it to chat.") }
        let size: CGSize
        if let pixels = image.cgImage {
            switch image.imageOrientation {
            case .left, .leftMirrored, .right, .rightMirrored:
                size = CGSize(width: pixels.height, height: pixels.width)
            default:
                size = CGSize(width: pixels.width, height: pixels.height)
            }
        } else {
            size = CGSize(width: image.size.width * image.scale, height: image.size.height * image.scale)
        }
        guard size.width.isFinite, size.height.isFinite, size.width > 0, size.height > 0 else {
            throw DeckAPIError("The camera photo could not be read. Take another photo and try again.")
        }
        let scale = min(1, 1536 / max(size.width, size.height))
        let outputSize = CGSize(width: max(1, floor(size.width * scale)), height: max(1, floor(size.height * scale)))
        let format = UIGraphicsImageRendererFormat()
        format.scale = 1
        format.opaque = true
        let normalized = UIGraphicsImageRenderer(size: outputSize, format: format).image { context in
            UIColor(DeckTheme.background).setFill()
            context.fill(CGRect(origin: .zero, size: outputSize))
            image.draw(in: CGRect(origin: .zero, size: outputSize))
        }
        guard let data = normalized.jpegData(compressionQuality: 0.95) else {
            throw DeckAPIError("The camera photo could not be prepared. Take another photo and try again.")
        }
        return try ChatAttachment.prepare(data, name: "Camera photo.jpg")
    }

    #if DEBUG && targetEnvironment(simulator)
    static func demoFixture() -> UIImage {
        let format = UIGraphicsImageRendererFormat()
        format.scale = 1
        format.opaque = true
        return UIGraphicsImageRenderer(size: CGSize(width: 640, height: 480), format: format).image { context in
            UIColor(DeckTheme.surface).setFill()
            context.fill(CGRect(x: 0, y: 0, width: 640, height: 480))
            UIColor(DeckTheme.raised).setFill()
            context.fill(CGRect(x: 40, y: 40, width: 560, height: 400))
            let title: NSString = "Demo camera fixture"
            title.draw(at: CGPoint(x: 70, y: 190), withAttributes: [
                .font: UIFont.systemFont(ofSize: 36, weight: .semibold),
                .foregroundColor: UIColor(DeckTheme.text)
            ])
            let caption: NSString = "Offline test photo"
            caption.draw(at: CGPoint(x: 70, y: 245), withAttributes: [
                .font: UIFont.systemFont(ofSize: 24), .foregroundColor: UIColor(DeckTheme.muted)
            ])
        }
    }
    #endif
}

/// Present full screen. A nil result is cancellation and never changes the draft.
/// The owner app appends a successful attachment only after checking its current
/// conversation and remaining image slots again.
struct CameraCaptureView: View {
    let isDemo: Bool
    let onComplete: (Result<ChatAttachment, Error>?) -> Void
    @Environment(\.openURL) private var openURL
    @Environment(\.scenePhase) private var scenePhase
    @State private var access = CameraAccess.State.checking

    private var usesFixture: Bool { CameraAccess.usesDemoFixture(isDemo: isDemo) }

    var body: some View {
        Group {
            #if DEBUG && targetEnvironment(simulator)
            if usesFixture {
                fixture
            } else {
                capture
            }
            #else
            capture
            #endif
        }
        .task {
            guard !usesFixture else { return }
            let result = await CameraAccess.request()
            guard !Task.isCancelled else { return }
            access = result
        }
        .onChange(of: scenePhase) { _, phase in
            // Returning from Settings can make a previously denied camera usable.
            guard phase == .active, !usesFixture, access == .denied || access == .restricted else { return }
            access = CameraAccess.state(isAvailable: CameraAccess.isAvailable,
                                        authorization: AVCaptureDevice.authorizationStatus(for: .video))
        }
    }

    @ViewBuilder private var capture: some View {
        if access == .ready {
            NativeCameraCapture(onComplete: onComplete).ignoresSafeArea()
        } else {
            NavigationStack {
                VStack(spacing: 20) {
                    if access == .checking {
                        ProgressView("Opening camera…").tint(DeckTheme.accent)
                    } else {
                        EmptyState(title: access == .unavailable ? "Camera unavailable" : "Camera access needed",
                                   message: cameraMessage, symbol: "camera")
                        if access == .denied {
                            Button("Open Settings") {
                                if let url = URL(string: UIApplication.openSettingsURLString) { openURL(url) }
                            }
                            .buttonStyle(.deckProminent)
                            .accessibilityIdentifier("camera-open-settings")
                        }
                    }
                }
                .padding(24)
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .background(DeckTheme.background)
                .foregroundStyle(DeckTheme.text)
                .navigationTitle("Take photo")
                .navigationBarTitleDisplayMode(.inline)
                .deckNavigationBar()
                .toolbar { cancelToolbar }
            }
            .tint(DeckTheme.accent)
        }
    }

    private var cameraMessage: String {
        switch access {
        case .unavailable: "This device has no available camera. Choose a photo from your library instead."
        case .denied: "Allow camera access in Settings to take a photo, or choose one from your library."
        case .restricted: "Camera access is restricted on this device. Choose a photo from your library instead."
        default: "Allow camera access to take a photo for this chat."
        }
    }

    @ToolbarContentBuilder private var cancelToolbar: some ToolbarContent {
        ToolbarItem(placement: .cancellationAction) {
            Button("Cancel") { onComplete(nil) }
                .frame(minHeight: 44)
                .accessibilityIdentifier("camera-cancel")
        }
    }

    #if DEBUG && targetEnvironment(simulator)
    private var fixture: some View {
        NavigationStack {
            ScrollView {
                VStack(spacing: 24) {
                    Text("Demo camera fixture").font(.deck(.headline))
                    Text("The simulator uses this offline photo to test chat attachments.")
                        .font(.deck(.body)).foregroundStyle(DeckTheme.muted)
                        .multilineTextAlignment(.center)
                    Image(uiImage: CameraPhoto.demoFixture())
                        .resizable().scaledToFit()
                        .accessibilityLabel("Demo camera fixture photo")
                    Button("Use demo photo") {
                        onComplete(Result { try CameraPhoto.prepare(CameraPhoto.demoFixture()) })
                    }
                    .buttonStyle(.deckProminent)
                    .accessibilityIdentifier("camera-use-demo-photo")
                }
                .padding(24).frame(maxWidth: 640).frame(maxWidth: .infinity)
            }
            .background(DeckTheme.background)
            .foregroundStyle(DeckTheme.text)
            .navigationTitle("Take photo")
            .navigationBarTitleDisplayMode(.inline)
            .deckNavigationBar()
            .toolbar { cancelToolbar }
        }
        .tint(DeckTheme.accent)
    }
    #endif
}

private struct NativeCameraCapture: UIViewControllerRepresentable {
    let onComplete: (Result<ChatAttachment, Error>?) -> Void

    func makeUIViewController(context: Context) -> UIImagePickerController {
        let picker = UIImagePickerController()
        // Availability and authorization have been checked before this view exists.
        picker.sourceType = .camera
        picker.mediaTypes = [UTType.image.identifier]
        picker.cameraCaptureMode = .photo
        picker.allowsEditing = false
        picker.delegate = context.coordinator
        return picker
    }

    func updateUIViewController(_ controller: UIImagePickerController, context: Context) {}
    func makeCoordinator() -> Coordinator { Coordinator(onComplete: onComplete) }

    final class Coordinator: NSObject, UIImagePickerControllerDelegate, UINavigationControllerDelegate {
        private let onComplete: (Result<ChatAttachment, Error>?) -> Void
        private var finished = false

        init(onComplete: @escaping (Result<ChatAttachment, Error>?) -> Void) { self.onComplete = onComplete }

        func imagePickerControllerDidCancel(_ picker: UIImagePickerController) { finish(nil) }

        func imagePickerController(_ picker: UIImagePickerController, didFinishPickingMediaWithInfo info: [UIImagePickerController.InfoKey: Any]) {
            guard let image = info[.originalImage] as? UIImage else {
                finish(.failure(DeckAPIError("The camera did not return a photo. Take another photo and try again.")))
                return
            }
            // Captures are not written to the photo library. Only the normalized,
            // metadata-free attachment leaves this view after Use Photo is tapped.
            finish(Result { try CameraPhoto.prepare(image) })
        }

        private func finish(_ result: Result<ChatAttachment, Error>?) {
            guard !finished else { return }
            finished = true
            onComplete(result)
        }
    }
}
