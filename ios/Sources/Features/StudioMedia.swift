import AVFoundation
import AVKit
import SwiftUI
import UniformTypeIdentifiers

/// Studio pictures read this session, so scrolling back does not fetch them again.
@MainActor
enum StudioImageCache {
    private static var images: [String: UIImage] = [:]
    private static var order: [String] = []

    static func image(_ path: String) -> UIImage? { images[path] }

    static func store(_ image: UIImage, for path: String) {
        if images[path] == nil { order.append(path) }
        images[path] = image
        while order.count > 80 { images[order.removeFirst()] = nil }
    }
}

/// A studio image or thumbnail, read through the scoped client with the owner key.
/// The hole ground shows while it loads, and a muted dash when there is none.
struct StudioImage: View {
    @Environment(DeckStore.self) private var store
    let path: String?
    var contentMode: ContentMode = .fill
    @State private var image: UIImage?
    @State private var failed = false

    var body: some View {
        ZStack {
            DeckTheme.hole
            if let image {
                Image(uiImage: image).resizable().aspectRatio(contentMode: contentMode)
            } else if path == nil || failed {
                Text("—").font(.deckMono(.footnote)).foregroundStyle(DeckTheme.muted)
            }
        }
        .clipped()
        .accessibilityHidden(true)
        .task(id: path) { await load() }
    }

    private func load() async {
        guard let path else { image = nil; return }
        if let cached = StudioImageCache.image(path) { image = cached; return }
        guard let api = store.api else { return }
        do {
            let media = try await api.media(path)
            guard !Task.isCancelled, let decoded = UIImage(data: media.data) else { failed = true; return }
            StudioImageCache.store(decoded, for: path)
            image = decoded
            failed = false
        } catch {
            if !Task.isCancelled { failed = true }
        }
    }
}

/// Serves a studio video to AVPlayer in byte ranges read through the scoped
/// client, so the owner key, the redirect refusal and the allowlist apply to
/// every read and the key never reaches AVFoundation's own loader.
final class StudioVideoLoader: NSObject, AVAssetResourceLoaderDelegate, @unchecked Sendable {
    static let scheme = "model-deck-studio"
    /// Two MiB per read keeps each answer well under the client's size limit.
    static let chunk = 2 * 1_024 * 1_024

    private let api: DeckAPI
    private let path: String
    private let queue = DispatchQueue(label: "studio-video-loader")
    /// Touched only on `queue`.
    private var reads: [ObjectIdentifier: Task<Void, Never>] = [:]
    private var totalLength: Int?

    init(api: DeckAPI, path: String) {
        self.api = api
        self.path = path
    }

    func makeAsset() -> AVURLAsset? {
        guard let url = URL(string: "\(Self.scheme):///\(path)") else { return nil }
        let asset = AVURLAsset(url: url)
        asset.resourceLoader.setDelegate(self, queue: queue)
        return asset
    }

    func resourceLoader(_ resourceLoader: AVAssetResourceLoader,
                        shouldWaitForLoadingOfRequestedResource loadingRequest: AVAssetResourceLoadingRequest) -> Bool {
        let key = ObjectIdentifier(loadingRequest)
        let known = totalLength
        reads[key] = Task { [api, path] in
            do {
                var total = known
                if let information = loadingRequest.contentInformationRequest {
                    let head = try await api.media(path, range: 0...1)
                    total = head.totalLength
                    let mime = head.contentType?.split(separator: ";").first.map { $0.trimmingCharacters(in: .whitespaces) }
                    information.contentType = mime.flatMap { UTType(mimeType: $0) }?.identifier ?? UTType.mpeg4Movie.identifier
                    information.contentLength = Int64(head.totalLength ?? 0)
                    information.isByteRangeAccessSupported = true
                }
                if let request = loadingRequest.dataRequest {
                    var offset = Int(request.currentOffset != 0 ? request.currentOffset : request.requestedOffset)
                    if total == nil { total = try await api.media(path, range: 0...1).totalLength }
                    let last = request.requestsAllDataToEndOfResource
                        ? (total ?? 0) - 1
                        : Int(request.requestedOffset) + request.requestedLength - 1
                    while offset <= last {
                        try Task.checkCancellation()
                        let part = try await api.media(path, range: offset...min(last, offset + Self.chunk - 1))
                        guard !part.data.isEmpty else { break }
                        request.respond(with: part.data)
                        offset += part.data.count
                    }
                }
                self.remember(total)
                loadingRequest.finishLoading()
            } catch is CancellationError {
            } catch {
                loadingRequest.finishLoading(with: error)
            }
        }
        return true
    }

    func resourceLoader(_ resourceLoader: AVAssetResourceLoader, didCancel loadingRequest: AVAssetResourceLoadingRequest) {
        reads.removeValue(forKey: ObjectIdentifier(loadingRequest))?.cancel()
    }

    private func remember(_ total: Int?) {
        queue.async { if let total { self.totalLength = total } }
    }
}

/// A studio clip: its poster until the owner plays it, then the system player.
struct StudioVideo: View {
    @Environment(DeckStore.self) private var store
    let path: String?
    var poster: String?
    var title: String
    var identifier: String
    @State private var player: AVPlayer?
    @State private var loader: StudioVideoLoader?

    var body: some View {
        ZStack {
            if let player {
                VideoPlayer(player: player)
            } else {
                StudioImage(path: poster)
                if path != nil {
                    Button(action: play) {
                        Image(systemName: "play.fill")
                            .font(.system(size: 20, weight: .semibold))
                            .foregroundStyle(DeckTheme.onAccent)
                            .frame(width: 52, height: 52)
                            .background(DeckTheme.accent, in: Circle())
                    }
                    .buttonStyle(PressDimStyle())
                    .accessibilityLabel("Play \(title)")
                    .accessibilityIdentifier(identifier)
                }
            }
        }
        .aspectRatio(16 / 9, contentMode: .fit)
        .background(DeckTheme.hole)
        .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
        .onChange(of: path) { _, _ in stop() }
        .onDisappear(perform: stop)
    }

    private func play() {
        guard let api = store.api, let path else { return }
        let loader = StudioVideoLoader(api: api, path: path)
        guard let asset = loader.makeAsset() else { return }
        self.loader = loader
        let player = AVPlayer(playerItem: AVPlayerItem(asset: asset))
        self.player = player
        player.play()
    }

    private func stop() {
        player?.pause()
        player = nil
        loader = nil
    }
}
