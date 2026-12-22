import SwiftUI
import PhotosUI

struct ImagesView: View {
    @Environment(DeckStore.self) private var store
    @Environment(\.scenePhase) private var scenePhase
    @Environment(\.deckSplit) private var split
    @State private var index: ImageIndex?
    @State private var problem: String?
    @State private var instanceID = ""
    @State private var model = ""
    @State private var kind = "image"
    @State private var frames = 73
    @State private var photo: PhotosPickerItem?
    @State private var startingImage: ChatAttachment?
    @State private var preparingImage = false
    @State private var imagePreparationID = UUID()
    @State private var prompt = ""
    @State private var negative = ""
    @State private var seed = ""
    @State private var size = 1024
    @State private var busy = false
    @State private var reading = false
    @State private var confirmation: InstanceAction?
    @State private var showingConfirmation = false
    @FocusState private var focused: Field?
    private enum Field { case prompt, negative, seed }

    private struct InstanceAction: Identifiable {
        let instance: ImageInstance
        let action: String
        let title: String
        var id: String { instance.id + action }
    }
    private var instance: ImageInstance? {
        index?.instances.first { $0.id == instanceID } ?? index?.instances.first { $0.online } ?? index?.instances.first
    }
    private var choices: [(id: String, name: String)] {
        (instance?.models ?? []).filter { $0.kind == kind }.map { ($0.id, $0.name) }
    }
    private var selectedModel: GenerationModel? { instance?.models?.first { $0.id == chosen } }

    private var chosen: String { choices.contains { $0.id == model } ? model : choices.first?.id ?? "" }
    private var seedValid: Bool { seed.isEmpty || (Int(seed).map { (0...4_294_967_295).contains($0) } ?? false) }

    /// In a split, the form in the list's pane and what it made in the other. Alone, one scroll.
    var body: some View {
        switch split {
        case .none: controls
        case .beside(let list, let detail):
            HStack(spacing: detail - list) {
                controls.frame(width: list)
                results
            }
        case .stacked(let detail, let list):
            VStack(spacing: list - detail) {
                results.frame(height: detail)
                controls
            }
        }
    }

    private var results: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 22) {
                if let index {
                    history(index.jobs)
                    storage(index.storage ?? [])
                }
            }
            .padding(.horizontal, 16).padding(.top, 16).padding(.bottom, 40)
            .frame(maxWidth: 760, alignment: .leading).frame(maxWidth: .infinity)
        }
        .background(DeckTheme.background)
        .accessibilityIdentifier("images-results")
    }

    private var controls: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 22) {
                    if store.isDemo { Text("Demo").font(.deck(.caption)).foregroundStyle(DeckTheme.muted) }
                    if let problem { TaskProblemLine(problem) }
                    if let index {
                        form
                        if split == .none {
                            history(index.jobs)
                            storage(index.storage ?? [])
                        }
                        instances(index.instances)
                    } else if problem == nil {
                        ProgressView("Detecting ComfyUI instances")
                    }
                }
                .padding(.horizontal, 16).padding(.top, 16).padding(.bottom, 40)
                .frame(maxWidth: 760, alignment: .leading).frame(maxWidth: .infinity)
            }
            .accessibilityIdentifier("images-scroll")
            .scrollDismissesKeyboard(.interactively)
            .background(DeckTheme.background)
            .screenChrome { ScreenChrome(title: ScreenTitlePill(title: "Create", detail: nil, identifier: "screen-title-images")) }
            .refreshable { await refresh() }
            .task(id: photo) {
                guard let photo else { return }
                let preparationID = UUID()
                imagePreparationID = preparationID
                startingImage = nil
                preparingImage = true
                defer { if imagePreparationID == preparationID { preparingImage = false } }
                do {
                    guard let data = try await photo.loadTransferable(type: Data.self) else { throw DeckAPIError("The selected photo could not be loaded.") }
                    let prepared = try await Task.detached { try ChatAttachment.prepare(data, name: "Starting image.jpg") }.value
                    guard !Task.isCancelled else { return }
                    startingImage = prepared
                } catch { if !Task.isCancelled { problem = error.localizedDescription } }
            }
            .toolbar {
                ToolbarItemGroup(placement: .keyboard) {
                    Spacer()
                    Button("Hide keyboard") { focused = nil }.accessibilityIdentifier("image-dismiss-keyboard")
                }
            }
            .task(id: scenePhase) {
                guard scenePhase == .active else { return }
                while !Task.isCancelled {
                    await refresh()
                    do { try await Task.sleep(for: .seconds(5)) } catch { return }
                }
            }
            .alert(confirmation?.title ?? "ComfyUI", isPresented: $showingConfirmation, presenting: confirmation) { action in
                Button(action.title, role: action.action == "start" ? nil : .destructive) { Task { await control(action) } }
                Button("Cancel", role: .cancel) {}
            } message: { action in
                Text("\(action.title) for \(action.instance.name) on \(store.fleet.label(action.instance.machine)). Stop and unload require an empty queue. Refresh afterward to check the instance and memory.")
            }
        }
    }

    private var form: some View {
        VStack(alignment: .leading, spacing: 14) {
            ScreenSection(kind == "video" ? "Create a video" : "Create an image", detail: kind == "video" ? "Silent video" : "ComfyUI")
            imageChoice("Create", value: kind, options: [("image", "Image"), ("video", "Video")]) {
                kind = $0; model = ""; size = $0 == "video" ? 768 : 1024
            }.accessibilityIdentifier("generation-kind")
            imageChoice("Instance", value: instance?.id ?? "", options: (index?.instances ?? []).map {
                (id: $0.id, name: "\(store.fleet.label($0.machine)) — \($0.name)")
            }) { instanceID = $0; model = "" }
                .accessibilityIdentifier("image-instance")
            imageChoice("Model", value: chosen, options: choices) { model = $0 }
                .accessibilityIdentifier("image-model")
            if choices.isEmpty {
                Text("No supported \(kind) models are available here. Start an instance with an SD / SDXL image model or LTX 2 video model and its text encoder, then refresh.")
                    .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
            }
            Text("Prompt").font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
            TextField(kind == "video" ? "Describe the scene and motion" : "Describe the image", text: $prompt, axis: .vertical)
                .focused($focused, equals: .prompt).lineLimit(3...8).imageInput().accessibilityIdentifier("image-prompt")
            Text("Negative prompt").font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
            TextField("Optional", text: $negative, axis: .vertical)
                .focused($focused, equals: .negative).imageInput().accessibilityIdentifier("image-negative")
            if kind == "video" {
                imageChoice("Duration", value: String(frames), options: [("49", "2 seconds"), ("73", "3 seconds"), ("121", "5 seconds")]) { frames = Int($0) ?? 73 }
            }
            if selectedModel?.acceptsImage == true {
                PhotosPicker(selection: $photo, matching: .images, photoLibrary: .shared()) {
                    Label(preparingImage ? "Preparing image" : "Choose starting image", systemImage: "photo")
                }.buttonStyle(.deckPill)
                if startingImage != nil {
                    Button("Remove starting image") { startingImage = nil; photo = nil }.buttonStyle(.deckPill)
                }
            }
            imageChoice("Size", value: String(size), options: (kind == "video" ? [512, 768] : [512, 768, 1024]).map {
                (id: String($0), name: "\($0) × \(kind == "video" && $0 == 768 ? 512 : $0)")
            }) { size = Int($0) ?? 1024 }
            Text("Seed").font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
            TextField("Random", text: $seed).keyboardType(.numberPad).focused($focused, equals: .seed).imageInput()
                .accessibilityIdentifier("image-seed")
            Button(busy ? "Working" : "Generate \(kind)") { focused = nil; Task { await generate() } }
                .buttonStyle(.deckProminent).accessibilityIdentifier("generate-image")
                .disabled(busy || preparingImage || problem != nil || !store.canManage || instance?.online != true || chosen.isEmpty || prompt.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || prompt.count > 8000 || negative.count > 8000 || !seedValid)
            Text("Models already in memory stay loaded. Generation may need you to unload other models first.")
                .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
        }
        .font(.deck(.body)).tint(DeckTheme.accent)
        .textFieldStyle(.plain)
    }

    private func imageChoice(_ title: String, value: String, options: [(id: String, name: String)], change: @escaping (String) -> Void) -> some View {
        let selected = options.first { $0.id == value }?.name ?? "None available"
        return Menu {
            Picker(title, selection: Binding(get: { value }, set: change)) {
                ForEach(options, id: \.id) { Text($0.name).tag($0.id) }
            }
        } label: {
            VStack(alignment: .leading, spacing: 6) {
                Text(title).font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                HStack(alignment: .firstTextBaseline, spacing: 12) {
                    Text(selected).font(.deck(.callout, .medium)).foregroundStyle(DeckTheme.text)
                        .fixedSize(horizontal: false, vertical: true)
                    Spacer(minLength: 0)
                    Image(systemName: "chevron.up.chevron.down").foregroundStyle(DeckTheme.accent)
                }
            }
            .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
            .padding(12).background(DeckTheme.hole, in: RoundedRectangle(cornerRadius: 12))
        }
        .buttonStyle(.plain).disabled(options.isEmpty)
        .accessibilityLabel(title).accessibilityValue(selected)
    }

    private func instances(_ rows: [ImageInstance]) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            ScreenSection("ComfyUI instances", detail: "Status and memory")
            Text("Discovery checks known GPU machines on ports 8188 and 8189. Other ports and service controls come from server configuration.")
                .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
            ForEach(rows) { row in
                DeckCard {
                    VStack(alignment: .leading, spacing: 12) {
                        Text(store.fleet.label(row.machine)).font(.deck(.headline))
                        Text(row.name).font(.deck(.callout))
                        HStack {
                            StateMark(row.online ? row.isBusy ? .answering : .idle : .unavailable)
                            Text(row.online ? "\(row.running ?? 0) running, \(row.queued ?? 0) queued" : "Unreachable")
                                .font(.deckMono(.caption))
                        }
                        if let problem = row.problem { Text(problem).font(.deck(.footnote)).foregroundStyle(DeckTheme.muted) }
                        ForEach(Array(row.devices.enumerated()), id: \.offset) { _, device in
                            Text(device.name).font(.deck(.footnote))
                            LabeledContent("Device memory free", value: DeckFormat.bytes(device.vram_free))
                            LabeledContent("ComfyUI PyTorch reserved", value: DeckFormat.bytes(device.torch_vram_total))
                        }
                        if row.online {
                            Text("Reserved memory can include cached models. Device memory also includes other processes; these readings are not added together.")
                                .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                            Button("Unload ComfyUI models") { confirmation = InstanceAction(instance: row, action: "free", title: "Unload ComfyUI models"); showingConfirmation = true }
                                .buttonStyle(.deckPill).disabled(busy || !store.canManage || row.isBusy)
                            if row.canStop {
                                Button("Stop ComfyUI") { confirmation = InstanceAction(instance: row, action: "stop", title: "Stop ComfyUI"); showingConfirmation = true }
                                    .buttonStyle(.deckPill).disabled(busy || !store.canManage || row.isBusy)
                            }
                        } else if row.canStart {
                            Button("Start ComfyUI") { confirmation = InstanceAction(instance: row, action: "start", title: "Start ComfyUI"); showingConfirmation = true }
                                .buttonStyle(.deckPill).disabled(busy || !store.canManage)
                        }
                        if !row.canStart && !row.canStop {
                            Text("Service controls are not configured for this endpoint.").font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                        }
                    }
                }
            }
        }
    }

    private func storage(_ rows: [GenerationStorage]) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            ForEach(rows) { row in
                ScreenSection("Storage on " + store.fleet.label(row.machine), detail: "Disk usage")
                ForEach(row.groups, id: \.name) { group in
                    LabeledContent(group.name, value: "\(DeckFormat.bytes(group.bytes)) in \(group.files) files")
                        .font(.deck(.callout))
                }
                Text("File sizes measured \(Date(timeIntervalSince1970: row.checkedAt).formatted(date: .omitted, time: .shortened)). Shared folders appear once. Nested links are excluded.")
                    .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                if let problem = row.problem { TaskProblemLine(problem) }
            }
        }
    }

    private func history(_ jobs: [ImageJob]) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            ScreenSection("Generation history", detail: "Saved on the server")
            if jobs.isEmpty {
                Text("Nothing generated yet. Select a model and describe what to create.").font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
            }
            ForEach(jobs) { job in
                VStack(alignment: .leading, spacing: 10) {
                    Text("\(DeckFormat.status(job.status)) on \(store.fleet.label(job.machine))").font(.deck(.headline))
                    Text(job.prompt).font(.deck(.body))
                    Text("Seed \(job.seed)").font(.deckMono(.caption)).foregroundStyle(DeckTheme.muted)
                    if let error = job.error { TaskProblemLine(error) }
                    ForEach(job.media ?? job.images.map { GenerationMedia(path: $0, kind: "image") }, id: \.path) { media in
                        if media.kind == "video" {
                            GeneratedVideoView(path: media.path)
                        } else { GeneratedImageView(path: media.path, prompt: job.prompt) }
                    }
                }
                DeckRule()
            }
        }
    }

    @MainActor private func refresh() async {
        guard let api = store.api, !reading else { return }
        reading = true
        defer { reading = false }
        do {
            let value: ImageIndex = try await api.request("images")
            guard !Task.isCancelled else { return }
            index = value; problem = nil
        } catch { if !Task.isCancelled { problem = error.localizedDescription } }
    }
    @MainActor private func generate() async {
        guard let api = store.api, let instance else { return }
        busy = true
        defer { busy = false }
        var body: [String: JSONValue] = ["instance": .string(instance.id), "model": .string(chosen),
            "prompt": .string(prompt), "negative": .string(negative), "width": .number(Double(size)),
            "height": .number(Double(kind == "video" && size == 768 ? 512 : size)), "steps": 20]
        if kind == "video" { body["frames"] = .number(Double(frames)) }
        if selectedModel?.acceptsImage == true, let startingImage { body["image"] = startingImage.payload }
        if let seed = Double(seed) { body["seed"] = .number(seed) }
        do { try await api.send("images/jobs", body: .object(body)); await refresh() }
        catch { problem = error.localizedDescription }
    }
    @MainActor private func control(_ action: InstanceAction) async {
        guard let api = store.api else { return }
        busy = true
        defer { busy = false }
        do { try await api.send("images/instances/\(action.instance.id)/\(action.action)", body: .object([:])); await refresh() }
        catch { problem = error.localizedDescription }
    }
}

private struct GeneratedVideoView: View {
    @Environment(DeckStore.self) private var store
    let path: String
    @State private var ready = false
    @State private var problem: String?
    @State private var attempt = 0
    var body: some View {
        VStack(alignment: .leading) {
            if ready {
                StudioVideo(path: path, poster: nil, title: "generated video", identifier: "generated-video")
            } else if let problem {
                TaskProblemLine(problem)
                Button("Retry video") { attempt += 1 }.buttonStyle(.deckPill)
            } else { ProgressView("Loading video") }
        }.task(id: path + String(attempt)) {
            guard let api = store.api else { return }
            do {
                let media = try await api.media(path, range: 0...1)
                guard media.contentType?.hasPrefix("video/mp4") == true else { throw DeckAPIError("This generated video could not be read.") }
                if !Task.isCancelled { ready = true; problem = nil }
            } catch { if !Task.isCancelled { problem = error.localizedDescription } }
        }
    }
}

private struct GeneratedImageView: View {
    @Environment(DeckStore.self) private var store
    let path: String
    let prompt: String
    @State private var image: UIImage?
    @State private var problem: String?
    @State private var attempt = 0
    var body: some View {
        VStack(alignment: .leading) {
            if let image {
                Image(uiImage: image).resizable().scaledToFit().accessibilityLabel("Generated image: " + prompt)
                ShareLink(item: Image(uiImage: image), preview: SharePreview("Generated image", image: Image(uiImage: image))) {
                    Label("Share image", systemImage: "square.and.arrow.up")
                }.buttonStyle(.deckPill)
            } else if let problem {
                TaskProblemLine(problem)
                Button("Retry image") { attempt += 1 }.buttonStyle(.deckPill)
            } else { ProgressView("Loading image") }
        }
        .task(id: path + String(attempt)) {
            guard let api = store.api else { return }
            do {
                let media = try await api.media(path)
                guard let decoded = UIImage(data: media.data) else { throw DeckAPIError("This generated image could not be read.") }
                if !Task.isCancelled { image = decoded; problem = nil }
            } catch { if !Task.isCancelled { problem = error.localizedDescription } }
        }
    }
}

private extension View {
    func imageInput() -> some View {
        self.padding(.horizontal, 12).padding(.vertical, 10)
            .frame(minHeight: 44)
            .background(DeckTheme.hole, in: RoundedRectangle(cornerRadius: 12))
    }
}
