import SwiftUI
import PhotosUI

struct ChatView: View {
    @Environment(DeckStore.self) private var store
    @Environment(\.verticalSizeClass) private var verticalSize
    @Environment(\.dynamicTypeSize) private var typeSize
    @State private var draft = ""
    @State private var pickerPresented = false
    @State private var settingsPresented = false
    @State private var transcriptCopied = 0
    @State private var detailPresented = false
    @State private var selectedPhotos: [PhotosPickerItem] = []
    @State private var photosPresented = false
    @State private var cameraPresented = false
    @State private var cameraContextID: UUID?
    @State private var cameraModelID = ""
    @State private var attachments: [ChatAttachment] = []
    @State private var preparingPhotos = false
    /// The live rate's recent samples, drawn as the strip's trace.
    @State private var rateHistory: [Double] = []
    @FocusState private var inputFocused: Bool

    private var compactTyping: Bool { verticalSize == .compact && inputFocused }
    private var responseActive: Bool { store.chat?.activeRequest != nil }
    private var lastAssistant: ChatMessage? { store.chat?.messages.last(where: { $0.role == "assistant" }) }
    private var model: DeckModel? { store.conversationModel }
    /// The chat route accepts four images in one message; a vLLM profile's
    /// maxImages also caps the whole conversation (DeckStore.imageLimitError).
    private let imageLimit = 4
    /// The guard that stores conversations and makes web calls runs on the head.
    private var guardMachine: String { store.fleet.label("head") }
    private var webOn: Bool { store.chat?.parameters.web == true }

    var body: some View {
        NavigationStack {
                ScrollViewReader { proxy in
                    ScrollView {
                        Group {
                            if typeSize.isAccessibilitySize {
                                // Large streaming text can invalidate lazy row-height
                                // estimates and leave the viewport blank after scrolling.
                                VStack(alignment: .leading, spacing: 24) { threadRows }
                            } else {
                                LazyVStack(alignment: .leading, spacing: 24) { threadRows }
                            }
                        }
                        // The chrome lies over the thread, so the first row keeps a gutter
                        // under it rather than reading as if it were stuck to its edge.
                        .padding(.horizontal, 20).padding(.top, 14).padding(.bottom, 16)
                        .frame(maxWidth: 760).frame(maxWidth: .infinity)
                    }
                    .scrollDismissesKeyboard(.interactively)
                    .onChange(of: store.chat?.messages.last?.content) { _, _ in
                        if responseActive { proxy.scrollTo("chat-bottom", anchor: .bottom) }
                    }
                    .onChange(of: store.chat?.messages.count) { _, _ in proxy.scrollTo("chat-bottom", anchor: .bottom) }
                    .task(id: "\(lastAssistant?.status ?? "")-\(responseActive)") {
                        guard ["completed", "failed", "cancelled"].contains(lastAssistant?.status ?? ""), !responseActive else { return }
                        // The terminal update can add the final response text or
                        // Retry, and the strip folds to one line once the request
                        // clears. Wait for that layout before revealing the new bottom.
                        do { try await Task.sleep(for: .milliseconds(80)) } catch { return }
                        guard !Task.isCancelled else { return }
                        withAnimation(.easeOut(duration: 0.2)) { proxy.scrollTo("chat-bottom", anchor: .bottom) }
                    }
                    .onChange(of: inputFocused) { _, value in
                        store.isComposing = value
                        if value { proxy.scrollTo("chat-bottom", anchor: .bottom) }
                    }
                    .safeAreaInset(edge: .bottom, spacing: 0) { composer }
                }
            .background(DeckTheme.background)
            .screenChrome { if !compactTyping { chatChrome } }
            .onChange(of: rate) { _, current in
                guard current.mode == .live, let value = current.value else { return }
                rateHistory.append(value)
                if rateHistory.count > 30 { rateHistory.removeFirst(rateHistory.count - 30) }
            }
            .onChange(of: store.chat?.activeRequest) { _, request in
                if request != nil { rateHistory = [] }
            }
            // A light tap when a reply the owner may have looked away from finishes.
            .sensoryFeedback(.impact(weight: .light), trigger: lastAssistant?.status) { old, new in
                old == "running" && new == "completed"
            }
            .sheet(isPresented: $pickerPresented) { ModelPickerSheet() }
            .sheet(isPresented: $detailPresented) { if let model { ChatMachineDetail(model: model) } }
            .sheet(isPresented: $settingsPresented) { ChatSettingsView() }
            .photosPicker(isPresented: $photosPresented, selection: $selectedPhotos,
                          maxSelectionCount: max(1, imageLimit - attachments.count), matching: .images)
            .fullScreenCover(isPresented: $cameraPresented) {
                CameraCaptureView(isDemo: store.isDemo) { result in
                    cameraPresented = false
                    guard let result, cameraContextID == store.draftContextID, cameraModelID == store.selectedModelID else { return }
                    switch result {
                    case .success(let attachment): appendAttachments([attachment])
                    case .failure(let error): store.errorMessage = error.localizedDescription
                    }
                }
            }
            .onDisappear { inputFocused = false; store.isComposing = false }
            .task(id: selectedPhotos) {
                let photos = selectedPhotos
                guard !photos.isEmpty else { return }
                let contextID = store.draftContextID
                let modelID = store.selectedModelID
                preparingPhotos = true
                do {
                    var prepared: [ChatAttachment] = []
                    for (index, photo) in photos.prefix(imageLimit).enumerated() {
                        try Task.checkCancellation()
                        guard let data = try await photo.loadTransferable(type: Data.self) else { throw DeckAPIError("The selected photo could not be loaded.") }
                        let attachment = try await Task.detached(priority: .userInitiated) {
                            try ChatAttachment.prepare(data, name: "Photo \(index + 1).jpg")
                        }.value
                        try Task.checkCancellation()
                        prepared.append(attachment)
                    }
                    guard photos == selectedPhotos else { return }
                    preparingPhotos = false
                    if contextID == store.draftContextID, modelID == store.selectedModelID {
                        appendAttachments(prepared)
                    }
                    selectedPhotos = []
                } catch is CancellationError {
                    // The current selection's task owns its preparation state.
                } catch {
                    guard !Task.isCancelled, photos == selectedPhotos || selectedPhotos.isEmpty else { return }
                    preparingPhotos = false
                    selectedPhotos = []
                    store.errorMessage = error.localizedDescription
                }
            }
            .onChange(of: store.selectedModelID) { _, _ in
                if store.selectedModel?.capabilities?.vision != true, !attachments.isEmpty || !selectedPhotos.isEmpty {
                    attachments = []; selectedPhotos = []
                    preparingPhotos = false
                    store.notice = "Images removed because this model accepts text only."
                }
            }
            .onChange(of: store.draftContextID) { _, _ in
                draft = ""; attachments = []; selectedPhotos = []; preparingPhotos = false; rateHistory = []
            }
        }
    }

    // MARK: Chrome

    /// The floating chrome: the menu, the model over its machine (which opens the
    /// picker), the conversation's settings, and the instrument strip beneath, which
    /// opens the machine details.
    private var chatChrome: some View {
        let title = model.map(store.fleet.modelTitle) ?? "Choose a model"
        let machine = model.map(store.fleet.modelMachine)
        let state = model.map(machineState)
        let choosable = !(responseActive || store.isBusy)
        return ScreenChrome(title: ScreenTitlePill(title: title, detail: machine, mark: state?.form, chevron: true,
                                                   identifier: "model-picker", action: choosable ? chooseModel : nil)) {
            // One action, so the pill keeps room for the model and its machine: the
            // conversation's settings, with Copy conversation beside them once it has messages.
            let copyable = store.chat.map { !$0.messages.isEmpty } ?? false
            Menu {
                Button { settingsPresented = true } label: { Label("Chat settings", systemImage: "slider.horizontal.3") }
                    .disabled(store.selectedModel == nil || responseActive)
                    .accessibilityIdentifier("chat-settings")
                if copyable, let chat = store.chat {
                    Button {
                        UIPasteboard.general.setItems([[UIPasteboard.typeAutomatic: chat.transcript(modelName: model.map(store.fleet.modelTitle) ?? "Model")]],
                                                      options: [.localOnly: true, .expirationDate: Date().addingTimeInterval(120)])
                        transcriptCopied += 1
                        AccessibilityNotification.Announcement("Conversation copied").post()
                    } label: { Label("Copy conversation", systemImage: "doc.on.doc") }
                    .accessibilityIdentifier("copy-conversation")
                }
            } label: {
                Label("Conversation actions", systemImage: "slider.horizontal.3")
            }
            .buttonStyle(.deckGlass)
            .accessibilityIdentifier("chat-actions")
            // The menu closes as the copy lands, so the confirmation is felt rather than shown.
            .sensoryFeedback(.success, trigger: transcriptCopied)
        } below: {
            Button { detailPresented = true } label: { TelemetryStrip(readings: telemetry, compact: !responseActive) }
                .buttonStyle(PressDimStyle())
                .disabled(model == nil)
                .accessibilityHint("Opens machine details")
                .accessibilityIdentifier("chat-instrument")
        }
    }

    /// Only what the answering machines report. A pair sums its power and shows the
    /// warmer temperature and the busier GPU; a missing reading stays missing.
    private var telemetry: TelemetryStrip.Readings {
        let machines = model.map { store.fleet.modelMachineIDs($0).compactMap(store.fleet.machine) } ?? []
        let readings = machines.filter(\.online).compactMap(\.telemetry)
        let watts = readings.compactMap(\.powerWatts)
        let current = rate
        return TelemetryStrip.Readings(
            rate: current.value, live: current.mode == .live, history: rateHistory,
            watts: watts.isEmpty ? nil : watts.reduce(0, +),
            temperature: readings.compactMap(\.temperature).max(),
            gpu: readings.compactMap(\.gpuUtilization).max())
    }

    /// A machine with power control that is not answering, which the thread names.
    private func awayMachine(_ model: DeckModel) -> FleetMachine? {
        store.fleet.modelMachineIDs(model).compactMap(store.fleet.machine)
            .first { $0.power != nil && ($0.power?.isChanging == true || !$0.online) }
    }

    private func chooseModel() {
        guard !(responseActive || store.isBusy) else { return }
        inputFocused = false
        pickerPresented = true
    }

    /// The state of the machines a model runs on, by the form of its mark.
    private func machineState(_ model: DeckModel) -> (form: StateMark.Form, word: String) {
        let machines = store.fleet.modelMachineIDs(model).compactMap(store.fleet.machine)
        if machines.contains(where: { $0.power?.isWaking == true }) { return (.changing, "waking up") }
        if machines.contains(where: { $0.power?.isSleeping == true }) { return (.changing, "going to sleep") }
        if machines.contains(where: { $0.power?.isAsleep == true }) { return (.idle, "asleep") }
        if machines.isEmpty || machines.contains(where: { !$0.online }) { return (.idle, "offline") }
        return (.live, "online")
    }

    // MARK: Rate

    /// Only real readings: this conversation's running request, then the last
    /// completed reply's trace, and nothing when neither has measured a rate.
    private var rate: ChatRate {
        if let requestID = store.chat?.activeRequest {
            guard let trace = store.traces.first(where: { $0.id == requestID }) else { return .waiting("Waiting for the model") }
            switch trace.status {
            case "generating":
                let reading = LiveMetrics.generationRate([trace], counters: store.state?.runtime ?? [])
                return ChatRate(mode: reading.value == nil ? .off : .live, value: reading.value,
                                estimated: reading.estimated, caption: "tokens per second")
            case "processing":
                return .waiting(promptPercent(trace.promptProgress).map { "Processing prompt, \($0)%" } ?? "Processing prompt")
            default:
                return .waiting(DeckFormat.status(trace.status))
            }
        }
        if let reply = store.chat?.messages.last(where: { $0.role == "assistant" && $0.status == "completed" }),
           let trace = store.traces.first(where: { $0.id == reply.requestId }), let value = trace.decodeTps {
            return ChatRate(mode: .rest, value: value, estimated: trace.decodeTpsEstimated == true, caption: "last reply, tok/s")
        }
        return ChatRate(mode: .off, value: nil, estimated: false, caption: "tokens per second")
    }

    // MARK: Thread

    @ViewBuilder private var threadRows: some View {
        if store.state?.online == false {
            Label("Your machines are offline. Chat will be available when they reconnect.", systemImage: "wifi.slash")
                .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted).fixedSize(horizontal: false, vertical: true)
                .accessibilityIdentifier("offline-banner")
        }
        if let model, let resting = awayMachine(model) {
            InstrumentPanel { PowerNote(machine: resting) }
        }
        if let messages = store.chat?.messages, !messages.isEmpty {
            // Retry sits in the last reply's footer beside Copy; a conversation that ends
            // on the owner's message, with no reply to hold it, keeps it on its own line.
            let retryInReply = !responseActive && messages.last?.role == "assistant"
            ForEach(messages) { message in
                ChatMessageRow(message: message, latestReply: message.id == lastAssistant?.id,
                               offersRetry: retryInReply && message.id == messages.last?.id)
            }
            // Borderless on purpose: a .bordered button in this lazy stack kept SwiftUI
            // re-placing every row each frame once a settled conversation was scrolled back.
            if !responseActive && !retryInReply {
                Button {
                    Task { _ = await store.sendMessage("", retry: true) }
                } label: {
                    Label("Retry response", systemImage: "arrow.clockwise").font(.deck(.subheadline, .semibold)).frame(minHeight: 44)
                }
                .buttonStyle(.borderless)
                .disabled(!store.canSend)
                .accessibilityIdentifier("retry-response")
            }
        } else {
            chatWelcome
        }
        // Scrolling brings this to the composer's edge; its height keeps the last
        // reply's Retry and Copy clear of the composer's fade.
        Color.clear.frame(height: 12).id("chat-bottom")
    }

    /// An empty conversation opens onto the machine it is about to talk to: the model,
    /// where it runs and how, and the memory each of its machines holds right now.
    @ViewBuilder private var chatWelcome: some View {
        if let model {
            let machines = store.fleet.modelMachineIDs(model).compactMap(store.fleet.machine)
            let loaded = store.state?.running.contains(model.id) == true
            VStack(alignment: .leading, spacing: 14) {
                InstrumentPanel {
                    VStack(alignment: .leading, spacing: 4) {
                        HStack(alignment: .firstTextBaseline, spacing: 8) {
                            StateMark(loaded ? .live : .idle).centredOnCapitals(of: .title3)
                            Text(store.fleet.modelTitle(model)).font(.deck(.title3, .semibold)).foregroundStyle(DeckTheme.text)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                        ReadingLine.text(welcomeFacts(model, loaded: loaded), .footnote)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    .accessibilityElement(children: .combine)
                    ForEach(machines, id: \.id) { machine in
                        let reading = Fleet.memoryReading(machine)
                        VStack(alignment: .leading, spacing: 8) {
                            HStack(alignment: .firstTextBaseline, spacing: 12) {
                                Text(machine.label).font(.deck(.footnote, .medium)).foregroundStyle(DeckTheme.text)
                                Spacer(minLength: 0)
                                ReadingLine.text(reading.map { String(format: "%.0f of %.0f GiB", $0.total - $0.free, $0.total) + ($0.gpu ? " VRAM" : "") }
                                                 ?? (machine.online ? "—" : "Offline"), .caption)
                            }
                            MemoryGrille(title: "Memory, \(machine.label)", used: reading.map { $0.total - $0.free }, total: reading?.total,
                                         state: machine.online ? .reading : machine.power?.isAsleep == true ? .asleep : .offline)
                        }
                    }
                    if !loaded {
                        Text("Not loaded yet. Your first message loads it, which can take a few minutes.")
                            .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
                .accessibilityIdentifier("chat-welcome-machine")
                VStack(alignment: .leading, spacing: 4) {
                    Text("No messages yet").font(.deck(.callout, .semibold)).foregroundStyle(DeckTheme.text)
                    Text("Replies and history stay on \(guardMachine). Tap the model's name above to talk to another one.")
                        .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                        .fixedSize(horizontal: false, vertical: true)
                }
                .padding(.horizontal, 4)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        } else {
            EmptyState(title: "No model chosen",
                       message: "Tap Choose a model above to pick one from your Library.",
                       symbol: "cpu")
                .frame(maxWidth: .infinity)
        }
    }

    /// "Spark 1 · llama.cpp · 131K context · 4 parallel".
    private func welcomeFacts(_ model: DeckModel, loaded: Bool) -> String {
        let context = model.context.formatted(.number.notation(.compactName).precision(.fractionLength(0)))
        var parts = [store.fleet.modelMachine(model), libraryEngineName(model.engine), "\(context) context"]
        if loaded { parts.append(model.concurrency > 1 ? "\(model.concurrency) parallel" : "1 at a time") }
        else { parts.append(model.memoryGiB.formatted(.number.precision(.fractionLength(0...1))) + " GiB") }
        return parts.joined(separator: " · ")
    }

    // MARK: Composer

    private var composer: some View {
        VStack(alignment: .leading, spacing: 8) {
            if preparingPhotos {
                HStack(spacing: 8) {
                    ProgressView().controlSize(.small)
                    Text("Preparing photos…").font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                        .fixedSize(horizontal: false, vertical: true)
                }.padding(.horizontal, 4)
            }
            if !store.queuedMessages.isEmpty && !compactTyping { queuedRows }
            if !attachments.isEmpty && !compactTyping { attachmentStrip }
            if typeSize.isAccessibilitySize {
                composerInput
                    .padding(.horizontal, 16)
                    .glass(RoundedRectangle(cornerRadius: DeckTheme.composerRadius, style: .continuous))
                HStack(alignment: .center, spacing: 4) {
                    tools
                    Spacer(minLength: 0)
                    dismissKey
                    keys
                }
            } else {
                HStack(alignment: .bottom, spacing: 0) {
                    tools
                    composerInput
                        .padding(.leading, hasTools ? 6 : 14).padding(.trailing, 6)
                    dismissKey
                    keys
                }
                .padding(4)
                .glass(RoundedRectangle(cornerRadius: DeckTheme.composerRadius, style: .continuous))
            }
            if let note = composerNote, !compactTyping, !typeSize.isAccessibilitySize {
                Text(note).font(.deck(.caption)).foregroundStyle(DeckTheme.faint)
                    .frame(maxWidth: .infinity).multilineTextAlignment(.center)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .padding(.horizontal, 16).padding(.top, compactTyping ? 4 : 8).padding(.bottom, 8)
        .frame(maxWidth: 760).frame(maxWidth: .infinity)
        .background(alignment: .top) {
            // Solid under the controls, fading up into the last rows of the thread.
            LinearGradient(stops: [.init(color: DeckTheme.background.opacity(0), location: 0),
                                   .init(color: DeckTheme.background, location: 0.5)],
                           startPoint: .top, endPoint: .bottom)
                .padding(.top, -24)
                .allowsHitTesting(false)
        }
        .accessibilityElement(children: .contain).accessibilityIdentifier("chat-composer")
    }

    private var hasTools: Bool {
        !compactTyping && (model?.capabilities?.vision == true || model?.capabilities?.tools == true)
    }

    @ViewBuilder private var tools: some View {
        if model?.capabilities?.vision == true && !compactTyping {
            Menu {
                Button {
                    inputFocused = false
                    cameraContextID = store.draftContextID
                    cameraModelID = store.selectedModelID
                    cameraPresented = true
                } label: { Label("Take a picture", systemImage: "camera") }
                    .accessibilityIdentifier("take-picture")
                Button { inputFocused = false; photosPresented = true } label: {
                    Label("Choose from library", systemImage: "photo.on.rectangle")
                }
                .accessibilityIdentifier("choose-photo-library")
            } label: {
                Image(systemName: "plus").font(.deck(.body)).imageScale(.large)
                    .dynamicTypeSize(...DynamicTypeSize.xxxLarge).frame(width: 44, height: 44)
            }
            .tint(DeckTheme.muted)
            .accessibilityLabel("Attach photos").accessibilityIdentifier("attach-photos")
            .disabled(preparingPhotos || attachments.count >= imageLimit || !(store.canSend || store.canQueue))
        }
        if model?.capabilities?.tools == true && !compactTyping {
            Button { Task { await store.setWebTools(!webOn) } } label: {
                Image(systemName: "globe").font(.deck(.body)).imageScale(.large)
                    .dynamicTypeSize(...DynamicTypeSize.xxxLarge).frame(width: 44, height: 44)
            }
            .tint(webOn ? DeckTheme.accent : DeckTheme.muted)
            .accessibilityLabel("Web tools").accessibilityValue(webOn ? "On" : "Off")
            .accessibilityIdentifier("web-tools")
            .disabled(responseActive || store.isBusy || !store.isReachable || store.selectedModel == nil)
        }
    }

    @ViewBuilder private var dismissKey: some View {
        if inputFocused {
            Button { inputFocused = false } label: {
                Image(systemName: "keyboard.chevron.compact.down").font(.deck(.body))
                    .dynamicTypeSize(...DynamicTypeSize.xxxLarge).frame(width: 44, height: 44)
            }
            .tint(DeckTheme.muted)
            .accessibilityLabel("Dismiss keyboard").accessibilityIdentifier("dismiss-keyboard")
        }
    }

    /// One signal key. While this conversation's reply runs it stops the reply, and a
    /// typed draft takes the key to queue itself, so Stop moves aside and a thumb that
    /// reaches for Send never ends the reply by accident.
    @ViewBuilder private var keys: some View {
        if responseActive {
            if hasDraft {
                Button { Task { await store.stopResponse() } } label: {
                    Image(systemName: "stop.fill").font(.deck(.footnote, .bold)).foregroundStyle(DeckTheme.text)
                        .frame(width: 44, height: 44)
                        .background(DeckTheme.raised, in: Circle())
                }
                .buttonStyle(TitleButtonStyle())
                .accessibilityLabel("Stop response").accessibilityIdentifier("stop-generation").disabled(store.isBusy)
                .padding(.trailing, 4)
                Button { queueDraft() } label: { Label("Queue message", systemImage: "text.badge.plus") }
                    .buttonStyle(.deckKey)
                    .disabled(!canQueue).accessibilityLabel("Queue message").accessibilityIdentifier("queue-message")
            } else {
                Button { Task { await store.stopResponse() } } label: { Label("Stop response", systemImage: "stop.fill") }
                    .buttonStyle(.deckKey)
                    .accessibilityLabel("Stop response").accessibilityIdentifier("stop-generation").disabled(store.isBusy)
            }
        } else {
            Button { send() } label: {
                if store.isBusy { ProgressView().tint(DeckTheme.muted) }
                else { Label("Send message", systemImage: "arrow.up") }
            }
            .buttonStyle(.deckKey)
            .disabled(!canSubmit).accessibilityLabel("Send message").accessibilityIdentifier("send-message")
        }
    }

    private var attachmentStrip: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 10) {
                ForEach(attachments) { attachment in
                    HStack(spacing: 2) {
                        if let image = UIImage(data: attachment.data) {
                            Image(uiImage: image).resizable().scaledToFill().frame(width: 40, height: 40)
                                .clipShape(RoundedRectangle(cornerRadius: 10, style: .continuous))
                        }
                        Button {
                            if let index = attachments.firstIndex(where: { $0.id == attachment.id }) {
                                attachments.remove(at: index)
                            }
                        } label: { Image(systemName: "xmark.circle.fill").frame(width: 44, height: 44) }
                            .tint(DeckTheme.muted)
                            .accessibilityLabel("Remove \(attachment.name)")
                            .accessibilityValue("Photo \((attachments.firstIndex { $0.id == attachment.id } ?? 0) + 1) of \(attachments.count)")
                    }
                    .padding(.leading, 4)
                    .background(DeckTheme.surface, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
                }
            }
        }
        .accessibilityIdentifier("chat-attachments")
    }

    private var queuedRows: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(responseActive
                 ? (store.queueHeld ? "Held. Send it after this reply ends." : "Sends when this reply ends")
                 : store.isBusy ? "Sending…"
                 : store.queueHeld ? "Held. Send now, or it follows your next message." : "Sends when your machines are free")
                .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted).fixedSize(horizontal: false, vertical: true).padding(.horizontal, 4)
            ForEach(Array(store.queuedMessages.enumerated()), id: \.element.id) { index, message in
                HStack(spacing: 8) {
                    VStack(alignment: .leading, spacing: 2) {
                        if !message.content.isEmpty {
                            Text(message.content).font(.deck(.subheadline)).foregroundStyle(DeckTheme.text)
                                .lineLimit(2).fixedSize(horizontal: false, vertical: true)
                        }
                        if !message.images.isEmpty {
                            Text(message.images.count == 1 ? "One image" : "\(message.images.count) images")
                                .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                        }
                    }
                    .padding(.vertical, 8)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    if !responseActive && index == 0 {
                        Button("Send") { Task { await store.sendQueuedMessage() } }
                            .buttonStyle(.deckPill).disabled(!store.canSend)
                            .accessibilityLabel("Send queued message").accessibilityIdentifier("send-queued")
                    }
                    Button { store.removeQueuedMessage(message.id) } label: {
                        Image(systemName: "xmark").font(.deck(.footnote, .semibold)).frame(width: 44, height: 44)
                    }
                    .tint(DeckTheme.muted)
                    .accessibilityLabel("Remove queued message").accessibilityIdentifier("remove-queued")
                    .disabled(store.isBusy && index == 0)
                }
                .padding(.leading, 16).padding(.trailing, 2)
                .background(DeckTheme.surface, in: RoundedRectangle(cornerRadius: DeckTheme.groupRadius, style: .continuous))
                .accessibilityElement(children: .contain).accessibilityIdentifier("queued-message")
            }
        }
    }

    private var composerInput: some View {
        let prompt = responseActive ? "Queue a message" : model.map { "Message \(store.fleet.modelTitle($0))" } ?? "Message your model"
        return TextField(prompt, text: $draft, prompt: Text(prompt).foregroundStyle(DeckTheme.muted), axis: .vertical)
            .lineLimit(1...(compactTyping ? 2 : (typeSize.isAccessibilitySize ? 3 : 5)))
            .font(.deck(.body)).foregroundStyle(DeckTheme.text)
            .padding(.vertical, 11)
            .frame(minHeight: 44)
            .focused($inputFocused).accessibilityIdentifier("chat-input")
    }

    /// Said only when it changes what leaves the machines.
    private var composerNote: String? {
        guard let model = store.selectedModel else { return nil }
        if webOn, model.capabilities?.tools == true {
            return store.state?.hasBraveKey == true
                ? "Web is on. Search queries and page requests leave \(guardMachine)."
                : "Web pages are on. Add a Brave key in Connection for search."
        }
        return nil
    }

    private func appendAttachments(_ prepared: [ChatAttachment]) {
        guard model?.capabilities?.vision == true else { return }
        guard attachments.count + prepared.count <= imageLimit else {
            store.errorMessage = "Attach up to four images in one message. Remove an image before adding another."
            return
        }
        if let tooMany = store.imageLimitError(model: store.selectedModelID, carried: store.sentImageCount + store.queuedImageCount,
                                               adding: attachments.count + prepared.count) {
            store.errorMessage = tooMany
            return
        }
        attachments.append(contentsOf: prepared)
    }

    private var hasDraft: Bool { !draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || !attachments.isEmpty }
    private var canSubmit: Bool { store.canSend && !preparingPhotos && hasDraft }
    private var canQueue: Bool { store.canQueue && !preparingPhotos && hasDraft }

    private func send() {
        let submitted = draft
        let photos = attachments.map(\.payload)
        Task {
            if await store.sendMessage(submitted, images: photos), draft == submitted {
                draft = ""; attachments = []; selectedPhotos = []
            }
        }
    }

    private func queueDraft() {
        guard store.queueMessage(draft, images: attachments.map(\.payload)) else { return }
        draft = ""; attachments = []; selectedPhotos = []
    }
}

/// Mirrors RequestProgressView's reading of how far the prompt has been processed.
private func promptPercent(_ progress: PromptProgress?) -> Int? {
    guard let progress, progress.total > 0 else { return nil }
    return Int((Double(progress.processed) / Double(progress.total) * 100).rounded())
}

/// Dims while pressed and keeps its colours when disabled, for controls whose look
/// already says what they do.
private struct TitleButtonStyle: ButtonStyle {
    func makeBody(configuration: Configuration) -> some View {
        configuration.label.opacity(configuration.isPressed ? 0.8 : 1)
    }
}

// MARK: - Instrument panel

/// What the rate dial shows: the needle's state, the reading and its legend.
private struct ChatRate: Equatable {
    var mode: TuningScale.Mode
    var value: Double?
    var estimated: Bool
    var caption: String

    static func waiting(_ caption: String) -> ChatRate {
        ChatRate(mode: .off, value: nil, estimated: false, caption: caption)
    }

    var spoken: String {
        guard mode != .off, let value else { return value == nil && caption == "tokens per second" ? "No reading" : caption }
        let figure = String(format: "%.1f tokens per second", value) + (estimated ? ", estimated" : "")
        return mode == .rest ? "Last reply, " + figure : figure
    }
}

/// Each machine a model runs on: its memory grille under a label, then the readings
/// the machines report. A machine with power control that is not answering shows
/// open cells and a way to wake it instead.
private struct MachineReadings: View {
    @Environment(DeckStore.self) private var store
    let model: DeckModel
    var includeTelemetry = true

    struct Reading: Identifiable {
        let title: String
        let value: String
        var id: String { title }
    }

    var body: some View {
        let fleet = store.fleet
        let ids = fleet.modelMachineIDs(model)
        let machines = ids.compactMap(fleet.machine)
        VStack(alignment: .leading, spacing: 14) {
            ForEach(ids, id: \.self) { id in
                memory(fleet.machine(id), id: id, label: fleet.label(id), paired: ids.count > 1)
            }
            if let resting = machines.first(where: { $0.power != nil && ($0.power?.isChanging == true || !$0.online) }) {
                PowerNote(machine: resting)
            } else if includeTelemetry {
                let items = Self.readings(machines.filter(\.online))
                if !items.isEmpty {
                    FlowRow(spacing: 20, lineSpacing: 4) {
                        ForEach(items) { item in
                            (Text(item.title).foregroundStyle(DeckTheme.muted) + Text(" " + item.value).foregroundStyle(DeckTheme.text))
                                .font(.deck(.footnote)).monospacedDigit()
                        }
                    }
                    .accessibilityElement(children: .combine)
                }
            }
        }
    }

    private func memory(_ machine: FleetMachine?, id: String, label: String, paired: Bool) -> some View {
        let title = (machine?.gpuMemoryLeads == true ? "GPU memory" : "Memory") + (paired ? ", \(label)" : "")
        let reading = machine.flatMap(Fleet.memoryReading)
        let used = reading.map { $0.total - $0.free }
        // The power state says what a machine that is not answering is doing, as it
        // does in Machines; reachability alone never calls a machine asleep.
        let away = machine?.away
        let value: String
        let mode: MemoryGrille.Mode
        if let reading, let used {
            value = MemoryGrille.reading(used: used, total: reading.total)
            mode = .reading
        } else {
            switch away {
            case .waking: value = "Waking up"; mode = .asleep
            case .asleep: value = "Asleep"; mode = .asleep
            case .offline: value = "Offline"; mode = .offline
            case nil: value = "—"; mode = .unknown
            }
        }
        return VStack(alignment: .leading, spacing: 8) {
            InstrumentLabelRow(title: title, value: value).accessibilityHidden(true)
            MemoryGrille(title: title, used: used, total: reading?.total, state: mode)
                .accessibilityIdentifier("memory-grille-\(id)")
        }
    }

    /// One short memory figure per machine, labelled when the model runs on a pair,
    /// or what a machine that is not answering is doing.
    static func memoryItems(fleet: Fleet, model: DeckModel) -> [Reading] {
        let ids = fleet.modelMachineIDs(model)
        return ids.map { Reading(title: ids.count > 1 ? fleet.label($0) : "", value: memoryFigure(fleet.machine($0))) }
    }

    /// "10 of 64 GiB": the grille's reading without its "in use", so it sets beside
    /// the other readings on one line.
    static func memoryFigure(_ machine: FleetMachine?) -> String {
        guard let machine, let reading = Fleet.memoryReading(machine) else {
            switch machine?.away {
            case .waking: return "Waking up"
            case .asleep: return "Asleep"
            case .offline: return "Offline"
            case nil: return "—"
            }
        }
        return String(format: "%.0f of %.0f GiB", reading.total - reading.free, reading.total)
    }

    /// Only what the machines report: GPU load, power and temperature. A pair shows
    /// one figure per member, except power, which adds up when every member reports it.
    static func readings(_ machines: [FleetMachine]) -> [Reading] {
        let telemetry = machines.map(\.telemetry)
        func whole(_ value: Double?) -> String { value.map { String(format: "%.0f", $0) } ?? "—" }
        var items: [Reading] = []
        if telemetry.contains(where: { $0?.gpuUtilization != nil }) {
            items.append(Reading(title: "GPU", value: telemetry.map { $0?.gpuUtilization.map { whole($0) + "%" } ?? "—" }.joined(separator: ", ")))
        }
        let watts = telemetry.compactMap { $0?.powerWatts }
        if watts.count == telemetry.count, !watts.isEmpty {
            items.append(Reading(title: "Power", value: whole(watts.reduce(0, +)) + " W"))
        } else if !watts.isEmpty {
            items.append(Reading(title: "Power", value: telemetry.map { $0?.powerWatts.map { whole($0) + " W" } ?? "—" }.joined(separator: ", ")))
        }
        if telemetry.contains(where: { $0?.temperature != nil }) {
            items.append(Reading(title: "Temperature", value: telemetry.map { whole($0?.temperature) }.joined(separator: ", ") + " °C"))
        }
        return items
    }
}

/// A machine with power control that is asleep, waking or going to sleep.
private struct PowerNote: View {
    @Environment(DeckStore.self) private var store
    let machine: FleetMachine

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(message).font(.deck(.subheadline)).foregroundStyle(DeckTheme.text2)
                .fixedSize(horizontal: false, vertical: true)
            if machine.powerAction == .wake {
                Button("Wake up") { Task { await store.wake(machine: machine.id) } }
                    .buttonStyle(.deckPill)
                    .disabled(!store.isReachable || store.powerRequests.contains(machine.id))
                    .accessibilityIdentifier("chat-wake-\(machine.id)")
            }
        }
    }

    private var message: String {
        if machine.power?.isWaking == true { return "Waking \(machine.label). It answers within about a minute." }
        if machine.power?.isSleeping == true { return "\(machine.label) is going to sleep." }
        if machine.power?.isAsleep == true { return "\(machine.label) is asleep. Wake it to use its models." }
        // The guard believes this machine is awake, so a wake packet would not help.
        return "\(Brand.name) cannot reach \(machine.label). Check that it is awake and on the network."
    }
}

/// The machines this conversation's model runs on, opened from the strip: each
/// machine's name and state, what its lane is doing, its labelled grille and figure,
/// every reading it makes, what it has loaded and its power controls.
private struct ChatMachineDetail: View {
    @Environment(DeckStore.self) private var store
    @Environment(\.dismiss) private var dismiss
    let model: DeckModel

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 16) {
                    let fleet = store.fleet
                    ForEach(fleet.modelMachineIDs(model), id: \.self) { id in
                        if let machine = fleet.machine(id) { MachineDetailBlock(machine: machine) }
                    }
                    Button("Show in Machines") {
                        dismiss()
                        store.selectedTab = .machines
                    }
                    .buttonStyle(.deckPill)
                    .accessibilityIdentifier("chat-open-machines")
                }
                .padding(.horizontal, 16).padding(.top, 4).padding(.bottom, 28)
                .frame(maxWidth: 700, alignment: .leading).frame(maxWidth: .infinity)
            }
            .background(DeckTheme.background)
            .navigationTitle("Machine details").navigationBarTitleDisplayMode(.inline)
            .deckNavigationBar()
            .toolbar { ToolbarItem(placement: .confirmationAction) { Button("Done") { dismiss() } } }
            .accessibilityElement(children: .contain)
            .accessibilityIdentifier("chat-machine-detail")
        }
        .presentationBackground(DeckTheme.background)
    }
}

/// One machine in that sheet, in the form Machines uses: the name row, the memory
/// instrument, dense fact rows and the power action.
private struct MachineDetailBlock: View {
    @Environment(DeckStore.self) private var store
    @Environment(\.dynamicTypeSize) private var typeSize
    let machine: FleetMachine

    private static let operations = [
        "load": "Loading", "unload": "Unloading", "configure": "Updating profile", "remove-profile": "Removing profile",
        "delete-artifact": "Deleting files", "delete-download": "Deleting files", "delete-storage": "Deleting files"
    ]

    var body: some View {
        let facts = self.facts
        let hasFooter = awayNote != nil || machine.power != nil
        DeckGroup {
            VStack(alignment: .leading, spacing: 10) {
                nameRow
                memory
            }
            .frame(maxWidth: DeckTheme.measure, alignment: .leading)
            .padding(.horizontal, 16).padding(.vertical, 14)
            InstrumentRule().padding(.leading, 16)
            ForEach(Array(facts.enumerated()), id: \.element.id) { index, fact in
                DeckFactRow(fact.title, value: fact.value, divider: index < facts.count - 1 || hasFooter)
            }
            if hasFooter { footer }
        }
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("chat-machine-\(machine.id)")
    }

    private var nameRow: some View {
        let name = HStack(alignment: .firstTextBaseline, spacing: 10) {
            StateMark(markForm, label: markLabel).centredOnCapitals(of: .body)
            Text(machine.name).font(.deck(.body, .semibold)).foregroundStyle(DeckTheme.text)
                .fixedSize(horizontal: false, vertical: true)
        }
        .accessibilityElement(children: .combine)
        .accessibilityAddTraits(.isHeader)
        return Group {
            if typeSize.isAccessibilitySize {
                VStack(alignment: .leading, spacing: 6) {
                    name
                    lane
                }
            } else {
                HStack(alignment: .firstTextBaseline, spacing: 12) {
                    name.frame(maxWidth: .infinity, alignment: .leading)
                    lane.layoutPriority(1)
                }
            }
        }
    }

    /// The requests this machine's lane is serving, or the operation holding it.
    @ViewBuilder private var lane: some View {
        if let lane = store.state?.lane(for: [machine.id]), lane.held || lane.activeRequests + lane.queuedRequests > 0 {
            HStack(alignment: .firstTextBaseline, spacing: 6) {
                StateMark(lane.held ? .changing : .live).centredOnCapitals(of: .subheadline)
                Text(lane.held ? (Self.operations[lane.operation ?? ""] ?? "Working")
                     : DeckFormat.count(lane.activeRequests + lane.queuedRequests, "request", "requests"))
                    .font(.deck(.subheadline)).foregroundStyle(DeckTheme.muted).monospacedDigit()
                    .fixedSize(horizontal: false, vertical: true)
            }
            .accessibilityElement(children: .combine)
            .accessibilityIdentifier("chat-lane-activity-\(lane.id)")
        }
    }

    private var memory: some View {
        let reading = Fleet.memoryReading(machine)
        let used = reading.map { $0.total - $0.free }
        let title = machine.gpuMemoryLeads ? "GPU memory" : "Memory"
        return VStack(alignment: .leading, spacing: 8) {
            InstrumentLabelRow(title: title, value: MemoryGrille.reading(used: used, total: reading?.total), style: .subheadline)
                .accessibilityHidden(true)
            MemoryGrille(title: "\(title), \(machine.label)", used: used, total: reading?.total, state: grilleMode, cellSize: 5)
                .accessibilityIdentifier("detail-memory-grille-\(machine.id)")
        }
    }

    @ViewBuilder private var footer: some View {
        VStack(alignment: .leading, spacing: 10) {
            if let away = awayNote {
                Text(away.text).font(.deck(.subheadline))
                    .foregroundStyle(away.warning ? DeckTheme.warn : DeckTheme.muted)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if let power = machine.power {
                if let note = power.note, !power.isChanging {
                    Text(note).font(.deck(.subheadline)).foregroundStyle(DeckTheme.error)
                        .fixedSize(horizontal: false, vertical: true)
                        .accessibilityIdentifier("chat-machine-power-note-\(machine.id)")
                }
                if power.isChanging {
                    Text(power.isSleeping ? "Going to sleep." : "Waking up.")
                        .font(.deck(.subheadline)).foregroundStyle(DeckTheme.muted)
                } else if let action = machine.powerAction {
                    MachinePowerButton(machine: machine, action: action, identifier: "chat-machine-\(action.rawValue)-\(machine.id)")
                }
            }
        }
        .frame(maxWidth: DeckTheme.measure, alignment: .leading)
        .padding(.horizontal, 16).padding(.top, 12).padding(.bottom, 10)
    }

    /// Every reading this machine makes, and the models it is running.
    private var facts: [MachineReadings.Reading] {
        let telemetry = machine.telemetry
        var facts: [MachineReadings.Reading] = []
        if let gpu = telemetry?.gpuUtilization {
            facts.append(MachineReadings.Reading(title: "GPU", value: String(format: "%.0f%%", gpu)))
        }
        if let watts = telemetry?.powerWatts {
            facts.append(MachineReadings.Reading(title: "Power", value: String(format: "%.0f W", watts)))
        }
        if let temperature = telemetry?.temperature {
            facts.append(MachineReadings.Reading(title: "Temperature", value: String(format: "%.0f °C", temperature)))
        }
        if let fabric = telemetry?.fabricMbps {
            facts.append(MachineReadings.Reading(title: "Fabric", value: fabric >= 1000
                ? String(format: "%.0f Gbps", fabric / 1000) : String(format: "%.0f Mbps", fabric)))
        }
        if let disk = machine.disk, disk.online {
            facts.append(MachineReadings.Reading(title: "Disk", value: "\(DeckFormat.bytes(disk.free)) free of \(DeckFormat.bytes(disk.total))"))
        }
        facts.append(MachineReadings.Reading(title: "Loaded", value: loaded.isEmpty ? "No model loaded" : loaded.joined(separator: ", ")))
        return facts
    }

    private var loaded: [String] {
        guard let state = store.state else { return [] }
        let fleet = store.fleet
        return state.models
            .filter { state.running.contains($0.id) && fleet.modelMachineIDs($0).contains(machine.id) }
            .map(fleet.modelTitle)
    }

    private var markForm: StateMark.Form {
        if machine.power?.isChanging == true { return .changing }
        return machine.online ? .live : .idle
    }

    /// Nil while a power change is under way, because the text below the name says it.
    private var markLabel: String? {
        if machine.power?.isChanging == true { return nil }
        return machine.online ? "Online" : machine.power?.isAsleep == true ? "Asleep" : "Offline"
    }

    private var grilleMode: MemoryGrille.Mode {
        if machine.online { return .reading }
        return machine.power?.isAsleep == true || machine.power?.isWaking == true ? .asleep : .offline
    }

    private var awayNote: (text: String, warning: Bool)? {
        guard !machine.online else { return nil }
        guard let power = machine.power else {
            return ("\(Brand.name) cannot reach \(machine.label). Check that it is awake and on the network.", true)
        }
        if power.isAsleep { return ("\(machine.label) is asleep. Wake it to use its models.", false) }
        if power.isWaking { return ("Waking \(machine.label). It answers within about a minute.", false) }
        if power.isSleeping { return nil }
        return ("\(Brand.name) cannot reach \(machine.label). Check that it is awake and on the network.", true)
    }
}

/// Items set in lines that break between items, each line sharing the first text
/// baseline of its items.
private struct FlowRow: Layout {
    var spacing: CGFloat
    var lineSpacing: CGFloat

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        arrange(subviews, in: proposal.width).size
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        let layout = arrange(subviews, in: bounds.width)
        for (subview, frame) in zip(subviews, layout.frames) {
            subview.place(at: CGPoint(x: bounds.minX + frame.minX, y: bounds.minY + frame.minY), proposal: ProposedViewSize(frame.size))
        }
    }

    private func arrange(_ subviews: Subviews, in width: CGFloat?) -> (frames: [CGRect], size: CGSize) {
        let limit = width ?? .infinity
        var frames: [CGRect] = []
        var line: [(index: Int, baseline: CGFloat)] = []
        var x: CGFloat = 0
        var top: CGFloat = 0
        var widest: CGFloat = 0
        func finishLine() {
            let ascent = line.map(\.baseline).max() ?? 0
            let descent = line.map { frames[$0.index].height - $0.baseline }.max() ?? 0
            for item in line { frames[item.index].origin.y = top + ascent - item.baseline }
            top += ascent + descent + lineSpacing
            line = []
            x = 0
        }
        for (index, subview) in subviews.enumerated() {
            let ideal = subview.sizeThatFits(.unspecified)
            let proposal = ProposedViewSize(width: min(ideal.width, limit), height: nil)
            let size = subview.sizeThatFits(proposal)
            if !line.isEmpty, x + spacing + size.width > limit { finishLine() }
            let origin = line.isEmpty ? 0 : x + spacing
            frames.append(CGRect(x: origin, y: 0, width: size.width, height: size.height))
            line.append((index, subview.dimensions(in: proposal)[.firstTextBaseline]))
            x = origin + size.width
            widest = max(widest, x)
        }
        if !line.isEmpty { finishLine() }
        // The proposed width, not the content's, so placement breaks lines exactly as
        // measurement did and a lazy stack never has to measure the row again.
        let proposed = width.flatMap { $0.isFinite ? $0 : nil }
        return (frames, CGSize(width: proposed ?? widest, height: max(0, top - lineSpacing)))
    }
}

// MARK: - Messages

private struct ChatMessageRow: View {
    @Environment(DeckStore.self) private var store
    let message: ChatMessage
    /// The conversation's latest reply also says how much of the context window it used.
    let latestReply: Bool
    /// The last reply of a settled conversation carries Retry beside Copy.
    let offersRetry: Bool

    private var trace: RequestTrace? { message.requestId.flatMap { id in store.traces.first { $0.id == id } } }
    private var running: Bool { message.status == "running" }

    var body: some View {
        Group {
            if message.role == "user" { ownMessage } else { reply }
        }
        .frame(maxWidth: .infinity, alignment: message.role == "user" ? .trailing : .leading)
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("message-\(message.id)")
    }

    private var ownMessage: some View {
        VStack(alignment: .trailing, spacing: 8) {
            photos
            if !message.content.isEmpty {
                // The owner's own words stay verbatim.
                Text(message.content).font(.deck(.body)).foregroundStyle(DeckTheme.text)
                    .textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
                    .padding(.horizontal, 16).padding(.vertical, 11)
                    .background(DeckTheme.raised, in: UnevenRoundedRectangle(
                        topLeadingRadius: DeckTheme.bubbleRadius, bottomLeadingRadius: DeckTheme.bubbleRadius,
                        bottomTrailingRadius: DeckTheme.bubbleTailRadius, topTrailingRadius: DeckTheme.bubbleRadius, style: .continuous))
                    .accessibilityAction(named: "Copy message") { copy() }
            }
        }
        .padding(.leading, 48)
    }

    private var reply: some View {
        VStack(alignment: .leading, spacing: 12) {
            if let reasoning = message.reasoning, !reasoning.isEmpty {
                DisclosureGroup {
                    Text(reasoning).font(.deck(.subheadline)).foregroundStyle(DeckTheme.muted)
                        .textSelection(.enabled).fixedSize(horizontal: false, vertical: true).padding(.top, 6)
                } label: {
                    Text("Reasoning").font(.deck(.footnote, .medium)).foregroundStyle(DeckTheme.muted)
                }
            }
            if running, !message.content.isEmpty {
                HStack(alignment: .center, spacing: 8) {
                    BreathingMark()
                    (Text("Generating · ") + Text(DeckFormat.tokens(outputTokens ?? 0)).foregroundStyle(DeckTheme.text) + Text(" tokens"))
                        .font(.deckMono(.caption)).foregroundStyle(DeckTheme.muted)
                }
                .accessibilityElement(children: .combine)
                .accessibilityIdentifier("reply-generating")
            }
            if !message.content.isEmpty {
                ReplyMarkdown(content: message.content, running: running)
            } else if running {
                Group {
                    if let trace, trace.status != "generating" {
                        RequestProgressView(trace: trace, explainsCounts: false)
                    } else {
                        Text("Waiting for the model…").font(.deck(.subheadline)).foregroundStyle(DeckTheme.muted)
                    }
                }
                .accessibilityElement(children: .contain)
                .accessibilityIdentifier("chat-progress")
            }
            photos
            if let events = message.toolEvents, !events.isEmpty {
                VStack(alignment: .leading, spacing: 2) {
                    ForEach(Array(events.enumerated()), id: \.offset) { index, value in
                        WebToolEventRow(event: WebToolEvent(value, index: index))
                    }
                }
            }
            if let error = message.error, !error.isEmpty {
                Label(error, systemImage: "exclamationmark.circle").font(.deck(.footnote)).foregroundStyle(DeckTheme.error)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if let status = message.status, ["failed", "cancelled"].contains(status) {
                StatusBadge(DeckFormat.status(status), mark: status == "failed" ? .unavailable : .idle,
                            color: status == "failed" ? DeckTheme.error : DeckTheme.muted)
            }
            footer
        }
    }

    @ViewBuilder private var photos: some View {
        if let images = message.images, !images.isEmpty {
            ForEach(Array(images.enumerated()), id: \.offset) { _, value in
                if let url = value.object?["dataUrl"]?.string, url.hasPrefix("data:image/"),
                   let encoded = url.split(separator: ",", maxSplits: 1).last,
                   let bytes = Data(base64Encoded: String(encoded)), let image = UIImage(data: bytes) {
                    Image(uiImage: image).resizable().scaledToFit().frame(maxHeight: 260)
                        .clipShape(RoundedRectangle(cornerRadius: 14, style: .continuous))
                        .accessibilityLabel(value.object?["name"]?.string ?? "Attached photo")
                }
            }
        }
    }

    // MARK: Footer

    /// The reply's own measurements from its trace, and nothing a trace did not
    /// measure. A reply whose trace has aged out of the feed shows none, as on the web.
    @ViewBuilder private var footer: some View {
        let copyable = !message.content.isEmpty && !running
        if hasMeasurements || copyable || offersRetry {
            HStack(alignment: .center, spacing: 4) {
                FlowRow(spacing: 14, lineSpacing: 2) {
                    if let rate = trace?.decodeTps {
                        RateFigure(value: rate, estimated: trace?.decodeTpsEstimated == true, unit: "tok/s")
                            .foregroundStyle(DeckTheme.text)
                    }
                    if let tokens = outputTokens { Text("\(DeckFormat.tokens(tokens)) tok") }
                    if let firstToken = trace?.ttftMs { Text("\(Self.seconds(firstToken)) ttft") }
                    if let use = contextUse {
                        ReadingLine.text("\(LiveMetrics.percent(use.percent)) of \(DeckFormat.tokens(use.total)) context used", .caption)
                    }
                    if let answeredBy { Text(answeredBy).font(.deck(.caption)) }
                }
                .font(.deckMono(.caption)).foregroundStyle(DeckTheme.muted)
                .frame(maxWidth: .infinity, alignment: .leading)
                if offersRetry {
                    Button {
                        Task { _ = await store.sendMessage("", retry: true) }
                    } label: {
                        Image(systemName: "arrow.clockwise").font(.system(size: 15, weight: .regular)).frame(width: 44, height: 44)
                    }
                    .buttonStyle(.borderless)
                    .tint(DeckTheme.muted)
                    .disabled(!store.canSend)
                    .accessibilityLabel("Retry response")
                    .accessibilityIdentifier("retry-response")
                }
                if copyable {
                    Button { copy() } label: {
                        Image(systemName: "doc.on.doc").font(.system(size: 14, weight: .regular)).frame(width: 44, height: 44)
                    }
                    .buttonStyle(.borderless)
                    .tint(DeckTheme.muted)
                    .accessibilityLabel("Copy response")
                }
            }
            .frame(minHeight: 32)
            .accessibilityElement(children: .contain)
            // The stage block above already carries chat-progress in a running row.
            .accessibilityIdentifier(running ? "reply-progress-measurements" : "reply-measurements")
        }
    }

    private var hasMeasurements: Bool {
        trace?.decodeTps != nil || outputTokens != nil || trace?.ttftMs != nil || contextUse != nil || answeredBy != nil
    }

    /// Output counts from the first generated token on; a multi-call reply counts every call.
    private var outputTokens: Int? {
        guard let trace, !["queued", "loading", "processing"].contains(trace.status) else { return nil }
        return trace.totalCompletionTokens ?? LiveMetrics.outputTokens(trace)
    }

    private var contextUse: LiveMetrics.ContextUse? {
        latestReply ? LiveMetrics.contextUse(trace) : nil
    }

    /// Named only when an earlier reply came from another model than the conversation's own.
    private var answeredBy: String? {
        guard let id = message.model, id != store.chat?.model, let model = store.models.first(where: { $0.id == id }) else { return nil }
        return "\(store.fleet.modelTitle(model)) on \(store.fleet.modelMachine(model))"
    }

    /// "0.41s" below a second and "1.9s" below a minute, as the time reads beside a rate.
    private static func seconds(_ milliseconds: Double) -> String {
        guard milliseconds.isFinite else { return "—" }
        let seconds = milliseconds / 1000
        if seconds < 1 { return String(format: "%.2fs", seconds) }
        if seconds < 60 { return String(format: "%.1fs", seconds) }
        return DeckFormat.duration(milliseconds)
    }

    private func copy() {
        UIPasteboard.general.setItems([[UIPasteboard.typeAutomatic: message.content]],
                                      options: [.localOnly: true, .expirationDate: Date().addingTimeInterval(120)])
    }
}

/// Parsing grows with the text, so a running reply over 20,000 characters is
/// parsed again only after 2,000 more characters or 1.5 seconds, as the web
/// client's components/markdown.tsx does. Lengths count UTF-16 units, as there.
enum MarkdownThrottle {
    static func shouldParse(_ content: String, running: Bool, parsed: String, parsedAt: Date, now: Date) -> Bool {
        guard content != parsed else { return false }
        let length = content.utf16.count
        return !running || length <= 20_000 || length - parsed.utf16.count >= 2_000 || now.timeIntervalSince(parsedAt) >= 1.5
    }
}

private struct ReplyMarkdown: View {
    let content: String
    let running: Bool
    @State private var parsed: String
    @State private var parsedAt = Date.distantPast

    init(content: String, running: Bool) {
        self.content = content
        self.running = running
        _parsed = State(initialValue: content)
    }

    var body: some View {
        ParsedReply(content: parsed).equatable()
            .task(id: content) { await follow() }
            .onChange(of: running) { _, _ in update() }
    }

    /// Text the throttle holds back appears once 1.5 seconds have passed, even when
    /// no more arrives by then.
    private func follow() async {
        update()
        guard parsed != content else { return }
        do { try await Task.sleep(for: .seconds(max(0, 1.5 - Date().timeIntervalSince(parsedAt)))) } catch { return }
        update()
    }

    private func update() {
        let now = Date()
        guard MarkdownThrottle.shouldParse(content, running: running, parsed: parsed, parsedAt: parsedAt, now: now) else { return }
        parsed = content
        parsedAt = now
    }
}

/// Compared by its text, so an unchanged reply is not parsed again on every poll.
private struct ParsedReply: View, Equatable {
    let content: String
    var body: some View { MarkdownView(content: content) }
}

/// One web tool call in a reply, read field by field from the guard's event so an
/// unknown tool name or status still shows.
struct WebToolEvent: Identifiable, Equatable {
    struct Source: Equatable {
        var title: String?
        var url: String?
        var description: String?
    }

    var id: String
    var name: String?
    var status: String?
    var query: String?
    var url: String?
    var error: String?
    var resultURL: String?
    var resultTitle: String?
    var text: String?
    var results: [Source]

    init(_ value: JSONValue, index: Int) {
        let fields = value.object ?? [:]
        let arguments = fields["arguments"]?.object ?? [:]
        let result = fields["result"]?.object ?? [:]
        id = fields["id"]?.string ?? "event-\(index)"
        name = fields["name"]?.string ?? fields["tool"]?.string
        status = fields["status"]?.string
        query = arguments["query"]?.string
        url = arguments["url"]?.string
        error = result["error"]?.string
        resultURL = result["url"]?.string
        resultTitle = result["title"]?.string
        text = result["text"]?.string
        results = (result["results"]?.array ?? []).compactMap(\.object).map {
            Source(title: $0["title"]?.string, url: $0["url"]?.string, description: $0["description"]?.string)
        }
    }

    var summary: String {
        (name == "web_search" ? "Search the web" : "Read a web page") + (query.flatMap { $0.isEmpty ? nil : ": " + $0 } ?? "")
    }

    /// Opens only public HTTP(S) addresses that carry no user name or password,
    /// as the web client's sourceUrl allows.
    static func sourceURL(_ value: String?) -> URL? {
        guard let value, let url = URL(string: value), (url.user ?? "").isEmpty, (url.password ?? "").isEmpty else { return nil }
        return Markdown.publicURL(url)
    }
}

/// Mirrors the web client's components/chat-tools.tsx: each call is its own row,
/// opening to the address it read, its error, the search results and an excerpt.
private struct WebToolEventRow: View {
    let event: WebToolEvent

    var body: some View {
        DisclosureGroup {
            VStack(alignment: .leading, spacing: 6) {
                if let url = event.url { WebSourceLink(url: url, title: nil) }
                if let error = event.error, !error.isEmpty {
                    Text(error).font(.deck(.caption)).foregroundStyle(DeckTheme.error).fixedSize(horizontal: false, vertical: true)
                }
                ForEach(Array(event.results.enumerated()), id: \.offset) { _, source in
                    VStack(alignment: .leading, spacing: 0) {
                        WebSourceLink(url: source.url, title: source.title)
                        if let description = source.description, !description.isEmpty {
                            Text(description).font(.deck(.caption)).foregroundStyle(DeckTheme.muted).fixedSize(horizontal: false, vertical: true)
                        }
                    }
                }
                if let url = event.resultURL { WebSourceLink(url: url, title: event.resultTitle) }
                if let text = event.text, !text.isEmpty {
                    Text(text.count > 1_200 ? text.prefix(1_200) + "…" : text)
                        .font(.deck(.caption)).foregroundStyle(DeckTheme.text2)
                        .textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
                }
                if event.status == "cancelled" {
                    Text("The web call was stopped.").font(.deck(.caption)).foregroundStyle(DeckTheme.muted)
                }
            }
            .padding(.top, 4)
        } label: {
            HStack(alignment: .center, spacing: 8) {
                if event.status == "running" {
                    ProgressView().controlSize(.small)
                } else {
                    Image(systemName: "globe").foregroundStyle(DeckTheme.muted).accessibilityHidden(true)
                }
                Text(event.summary).font(.deck(.caption, .medium)).foregroundStyle(DeckTheme.text)
                    .frame(maxWidth: .infinity, alignment: .leading).fixedSize(horizontal: false, vertical: true)
                if let status = statusText {
                    Text(status).font(.deck(.caption)).foregroundStyle(event.status == "failed" ? DeckTheme.error : DeckTheme.muted)
                }
            }
            .frame(minHeight: 44)
        }
        .font(.deck(.caption))
        .accessibilityIdentifier("tool-event-\(event.id)")
    }

    private var statusText: String? {
        guard let status = event.status, !status.isEmpty else { return nil }
        return status == "running" ? "Working…" : DeckFormat.status(status)
    }
}

private struct WebSourceLink: View {
    let url: String?
    let title: String?

    var body: some View {
        let name = title.flatMap { $0.isEmpty ? nil : $0 }
        if let destination = WebToolEvent.sourceURL(url) {
            Link(destination: destination) {
                HStack(alignment: .firstTextBaseline, spacing: 4) {
                    Text(name ?? destination.host() ?? destination.absoluteString)
                        .multilineTextAlignment(.leading).fixedSize(horizontal: false, vertical: true)
                    Image(systemName: "arrow.up.right").font(.deck(.caption2, .semibold)).accessibilityHidden(true)
                }
                .font(.deck(.caption, .medium)).frame(minHeight: 44, alignment: .leading)
            }
            .accessibilityIdentifier("web-source-link")
        } else {
            Text(name ?? "Source unavailable").font(.deck(.caption)).foregroundStyle(DeckTheme.muted)
                .fixedSize(horizontal: false, vertical: true)
        }
    }
}

// MARK: - Sheets

/// A grouped header in sentence case over a sheet's rows.
private struct SheetSectionHeader: View {
    let title: String
    var body: some View {
        Text(title).font(.deck(.footnote, .medium)).foregroundStyle(DeckTheme.muted).textCase(nil)
    }
}

/// Models grouped by the machine that runs them, as the web picker groups them.
private struct ModelPickerSheet: View {
    @Environment(DeckStore.self) private var store
    @Environment(\.dismiss) private var dismiss
    @State private var query = ""

    private var groups: [(machine: String, models: [DeckModel])] {
        let fleet = store.fleet
        let matching = store.models.filter { query.isEmpty || ($0.name + $0.id).localizedCaseInsensitiveContains(query) }
        var order: [String] = []
        var grouped: [String: [DeckModel]] = [:]
        for model in matching {
            let machine = fleet.modelMachine(model)
            if grouped[machine] == nil { order.append(machine) }
            grouped[machine, default: []].append(model)
        }
        return order.map { ($0, grouped[$0] ?? []) }
    }

    var body: some View {
        NavigationStack {
            List {
                ForEach(groups, id: \.machine) { group in
                    Section {
                        ForEach(group.models) { model in
                            Button {
                                store.selectedModelID = model.id
                                dismiss()
                            } label: { row(model) }
                                .disabled(model.available == false)
                                .listRowBackground(DeckTheme.surface)
                        }
                    } header: { SheetSectionHeader(title: group.machine) }
                }
            }
            .listStyle(.insetGrouped)
            .scrollContentBackground(.hidden).background(DeckTheme.background)
            .searchable(text: $query, prompt: "Find a model")
            .navigationTitle("Choose a model").navigationBarTitleDisplayMode(.inline)
            .toolbar { ToolbarItem(placement: .confirmationAction) { Button("Done") { dismiss() } } }
        }
        .presentationBackground(DeckTheme.background)
    }

    private func row(_ model: DeckModel) -> some View {
        let loaded = store.state?.running.contains(model.id) == true
        let facts = [loaded ? "Loaded" : "On disk", libraryEngineName(model.engine), "\(DeckFormat.tokens(model.context)) context",
                     model.capabilities?.vision == true ? "reads images" : nil,
                     model.capabilities?.tools == true ? "uses web tools" : nil]
        return HStack(spacing: 12) {
            VStack(alignment: .leading, spacing: 3) {
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    StateMark(loaded ? .live : .idle).centredOnCapitals(of: .body)
                    Text(store.fleet.modelTitle(model)).font(.deck(.body, .semibold)).foregroundStyle(DeckTheme.text)
                        .fixedSize(horizontal: false, vertical: true)
                }
                Text(facts.compactMap { $0 }.joined(separator: ", "))
                    .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted).fixedSize(horizontal: false, vertical: true)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            if store.selectedModelID == model.id {
                Image(systemName: "checkmark").font(.deck(.body, .semibold)).foregroundStyle(DeckTheme.accent)
                    .accessibilityLabel("Selected")
            }
        }
        .padding(.vertical, 4)
        .contentShape(Rectangle())
    }
}

private struct ChatSettingsView: View {
    @Environment(DeckStore.self) private var store
    @Environment(\.dismiss) private var dismiss
    @State private var system = ""
    @State private var temperature = 0.7
    @State private var topP = 0.95
    @State private var output = "4096"
    @State private var seed = ""
    @State private var effort = ""
    @State private var thinking = "default"
    @State private var web = false
    var body: some View {
        NavigationStack {
            Form {
                Section {
                    VStack(alignment: .leading, spacing: 4) {
                        Text(store.selectedModel.map { "\(store.fleet.modelTitle($0)) on \(store.fleet.modelMachine($0))" } ?? "Model")
                            .font(.deck(.body, .semibold)).foregroundStyle(DeckTheme.text).fixedSize(horizontal: false, vertical: true)
                        Text("Output limits and reasoning effort apply to the next response without reloading the model. New conversations start from the model’s saved defaults.")
                            .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted).fixedSize(horizontal: false, vertical: true)
                    }
                    .padding(.vertical, 4)
                }
                .listRowBackground(DeckTheme.surface)
                Section {
                    TextField("How should the model respond?", text: $system, axis: .vertical)
                        .lineLimit(3...10).accessibilityIdentifier("system-prompt")
                } header: { SheetSectionHeader(title: "Instructions") }
                .listRowBackground(DeckTheme.surface)
                Section {
                    VStack(alignment: .leading, spacing: 4) {
                        LabeledContent("Temperature") {
                            Text(temperature, format: .number.precision(.fractionLength(2))).monospacedDigit().foregroundStyle(DeckTheme.muted)
                        }
                        Slider(value: $temperature, in: 0...2, step: 0.05).accessibilityLabel("Temperature")
                    }
                    VStack(alignment: .leading, spacing: 4) {
                        LabeledContent("Top P") {
                            Text(topP, format: .number.precision(.fractionLength(2))).monospacedDigit().foregroundStyle(DeckTheme.muted)
                        }
                        Slider(value: $topP, in: 0...1, step: 0.05).accessibilityLabel("Top P")
                    }
                    VStack(alignment: .leading, spacing: 6) {
                        LabeledContent("Maximum output tokens") {
                            TextField("Maximum output tokens", text: $output).keyboardType(.numberPad)
                                .multilineTextAlignment(.trailing).monospacedDigit()
                                .accessibilityIdentifier("output-tokens")
                        }
                        if !validOutput {
                            Text("Enter a whole number from 1 to \(maximumOutput.formatted()).")
                                .font(.deck(.footnote)).foregroundStyle(DeckTheme.error).fixedSize(horizontal: false, vertical: true)
                        }
                    }
                    VStack(alignment: .leading, spacing: 6) {
                        LabeledContent("Seed") {
                            TextField("Seed", text: $seed, prompt: Text("Random"))
                                .keyboardType(.numbersAndPunctuation).multilineTextAlignment(.trailing)
                                .monospacedDigit().accessibilityIdentifier("chat-seed")
                        }
                        if !validSeed {
                            Text("Enter a whole number for seed, or leave it blank for random.")
                                .font(.deck(.footnote)).foregroundStyle(DeckTheme.error).fixedSize(horizontal: false, vertical: true)
                        }
                    }
                    if let levels = store.selectedModel?.capabilities?.effortLevels, !levels.isEmpty {
                        Picker("Reasoning effort", selection: $effort) {
                            Text("Model default").tag("")
                            ForEach(levels, id: \.self) { Text($0 == "xhigh" ? "Extra high" : $0.capitalized).tag($0) }
                        }
                    }
                    if store.selectedModel?.capabilities?.thinking == true {
                        Picker("Thinking", selection: $thinking) {
                            Text("Model default").tag("default")
                            Text("On").tag("on")
                            Text("Off").tag("off")
                        }.accessibilityIdentifier("chat-thinking")
                    }
                } header: { SheetSectionHeader(title: "Generation") } footer: {
                    if let model = store.selectedModel {
                        Text("Context window: \(DeckFormat.tokens(model.context)) tokens, shared by prompt and output. Change the runtime window in Library, Model settings.")
                            .font(.deck(.footnote)).foregroundStyle(DeckTheme.faint)
                    }
                }
                .listRowBackground(DeckTheme.surface)
                if store.selectedModel?.capabilities?.tools == true {
                    Section {
                        Toggle("Web tools", isOn: $web).toggleStyle(DeckToggleStyle())
                    } footer: {
                        Text("Allow this conversation to read web pages\(store.state?.hasBraveKey == true ? " and search the web" : "") through \(store.fleet.label("head")).")
                            .font(.deck(.footnote)).foregroundStyle(DeckTheme.faint)
                    }
                    .listRowBackground(DeckTheme.surface)
                }
            }
            .scrollContentBackground(.hidden).background(DeckTheme.background)
            .navigationTitle("Chat settings").navigationBarTitleDisplayMode(.inline)
                .toolbar {
                    ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
                    ToolbarItem(placement: .confirmationAction) { Button("Save") { Task { await save() } }.disabled(store.isBusy || !store.isReachable || !validOutput || !validSeed) }
                    ToolbarItemGroup(placement: .keyboard) { Spacer(); Button("Done") { dismissKeyboard() } }
                }
                .onAppear {
                    // The guard replaces a conversation's options with the keys a save
                    // sends, so the form starts from all of them: the conversation's own
                    // when it uses this model, the model's defaults otherwise, as the
                    // web client reads them.
                    let model = store.selectedModel
                    let values = store.chat.flatMap { $0.model == store.selectedModelID ? $0.parameters : nil }
                        ?? model.map(OpenCodeConfig.defaults(for:))
                    system = store.chat?.parameters.system ?? ""
                    temperature = values?.temperature ?? 0.7
                    topP = values?.top_p ?? 1
                    output = String(values?.max_tokens ?? min(4096, max(128, (model?.context ?? 16_384) / 4)))
                    seed = values?.seed.map(String.init) ?? ""
                    effort = values?.reasoning_effort ?? ""
                    thinking = values?.thinking.map { $0 ? "on" : "off" } ?? "default"
                    web = values?.web ?? false
                }
        }
        .presentationBackground(DeckTheme.background)
    }

    private var maximumOutput: Int { min(32_768, max(1, (store.selectedModel?.context ?? 32_769) - 1)) }

    private var validOutput: Bool {
        guard let value = Int(output) else { return false }
        return value >= 1 && value <= maximumOutput
    }

    private var seedText: String { seed.trimmingCharacters(in: .whitespacesAndNewlines) }
    private var validSeed: Bool { seedText.isEmpty || Int(seedText) != nil }

    private func save() async {
        guard let api = store.api, store.isReachable, let maxOutput = Int(output), validOutput, validSeed else { return }
        if store.chat == nil { await store.startChat(modelID: store.selectedModelID) }
        guard store.api === api, !Task.isCancelled, let id = store.chat?.id else { return }
        var parameters: [String: JSONValue] = ["system": .string(system), "model": .string(store.selectedModelID), "temperature": .number(temperature), "top_p": .number(topP), "max_tokens": .number(Double(maxOutput))]
        if let seedValue = Int(seedText) { parameters["seed"] = .number(Double(seedValue)) }
        if !effort.isEmpty { parameters["reasoning_effort"] = .string(effort) }
        if thinking != "default", store.selectedModel?.capabilities?.thinking == true { parameters["thinking"] = .bool(thinking == "on") }
        if store.selectedModel?.capabilities?.tools == true { parameters["web"] = .bool(web) }
        await store.perform {
            guard store.api === api, store.chat?.id == id, !Task.isCancelled else { return }
            let updated: DeckChat = try await api.request("chats/\(id)/settings", method: "PUT", body: .object(parameters))
            guard store.api === api, store.chat?.id == id, !Task.isCancelled else { return }
            store.chat = updated
        }
        if store.api === api, store.errorMessage == nil { dismiss() }
    }
}
