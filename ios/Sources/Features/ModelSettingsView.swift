import SwiftUI

struct ModelSettingsView: View {
    @Environment(DeckStore.self) private var store
    @Environment(\.dismiss) private var dismiss
    let model: DeckModel
    @State private var temperature: String
    @State private var topP: String
    @State private var maxTokens: String
    @State private var seed: String
    @State private var effort: String
    @State private var thinking: String
    @State private var context: String
    @State private var parallel: String
    @State private var images: String
    @State private var ninfer: NInferDraft?
    @State private var validationError: String?
    @State private var saving = false
    @State private var applyingContext = false
    @FocusState private var focusedField: String?

    init(model: DeckModel) {
        self.model = model
        _temperature = State(initialValue: String(model.defaults?.temperature ?? 0.7))
        _topP = State(initialValue: String(model.defaults?.top_p ?? 1))
        _maxTokens = State(initialValue: String(model.defaults?.max_tokens ?? min(4096, max(128, model.context / 4))))
        _seed = State(initialValue: model.defaults?.seed.map(String.init) ?? "")
        _effort = State(initialValue: model.defaults?.reasoning_effort ?? "default")
        _thinking = State(initialValue: model.defaults?.thinking.map { $0 ? "on" : "off" } ?? "default")
        _context = State(initialValue: String(model.context))
        _parallel = State(initialValue: String(max(1, model.concurrency)))
        _images = State(initialValue: String(model.capabilities?.maxImages ?? 4))
        _ninfer = State(initialValue: model.runtimeSettings?.ninfer.map(NInferDraft.init))
    }

    private var maximumOutput: Int { min(32_768, max(1, model.context - 1)) }
    private var contextMaximum: Int { model.capabilities?.contextMax ?? model.context }
    private var machineIDs: [String] { store.fleet.modelMachineIDs(model) }
    private var controlsDisabled: Bool { !store.canManage(on: machineIDs) || saving || applyingContext }
    private var parallelEditable: Bool { model.capabilities?.parallelEditable == true }
    /// NInfer takes up to eight active requests; the other runtimes up to 16.
    private var parallelMaximum: Int { model.capabilities?.parallelMax ?? 16 }
    private var imagesEditable: Bool { model.capabilities?.imagesEditable == true }
    /// The runtime takes context, sequences and the image limit at launch, so any of
    /// them changing is a reload.
    private var runtimeChanged: Bool {
        Int(context) != model.context
            || (parallelEditable && Int(parallel) != max(1, model.concurrency))
            || (imagesEditable && Int(images) != (model.capabilities?.maxImages ?? 4))
            || ninfer.map { (try? $0.settings()) != model.runtimeSettings?.ninfer } == true
    }

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    VStack(alignment: .leading, spacing: 6) {
                        if store.isDemo { LibraryDemoLabel() }
                        Text("\(store.fleet.modelTitle(model)) on \(store.fleet.modelMachine(model))")
                            .font(.deck(.headline))
                            .foregroundStyle(DeckTheme.text)
                            .fixedSize(horizontal: false, vertical: true)
                        Text("Defaults apply to new chats and API requests. Existing chats keep their saved settings, and explicit client settings take priority.")
                            .font(.deck(.footnote))
                            .foregroundStyle(DeckTheme.muted)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    .settingsCanvasRow()
                }

                if let validationError {
                    Section { SettingsErrorMessage(message: validationError) }
                        .settingsPanel()
                }

                Section {
                    SettingsNumberField(title: "Temperature", hint: "0 to 2. Higher values give more varied replies.",
                                        text: $temperature, id: "default-temperature", keyboard: .decimalPad, focus: $focusedField,
                                        adjuster: .slider(0...2, step: 0.05))
                    SettingsNumberField(title: "Top P", hint: "0 to 1. Limits the sampling pool.",
                                        text: $topP, id: "default-top-p", keyboard: .decimalPad, focus: $focusedField,
                                        adjuster: .slider(0...1, step: 0.05))
                    SettingsNumberField(title: "Maximum output tokens", hint: "1 to \(maximumOutput.formatted()). Shares the context window with your prompt.",
                                        text: $maxTokens, id: "default-max-tokens", keyboard: .numberPad, focus: $focusedField)
                    SettingsNumberField(title: "Seed", hint: "Optional whole number. Leave blank for random.",
                                        text: $seed, id: "default-seed", keyboard: .numbersAndPunctuation, focus: $focusedField, prompt: "Random")
                } header: {
                    SettingsHeader("Generation")
                }
                .settingsPanel()
                .disabled(saving || applyingContext)

                Section {
                    if let capabilities = model.capabilities, !capabilities.effortLevels.isEmpty {
                        Picker(selection: $effort) {
                            Text("Model default").tag("default")
                            ForEach(capabilities.effortLevels, id: \.self) { level in
                                Text(level == "xhigh" ? "Extra high" : level.capitalized).tag(level)
                            }
                        } label: {
                            Text("Reasoning effort").font(.deck(.body)).foregroundStyle(DeckTheme.text)
                        }
                        .pickerStyle(.menu)
                        .frame(minHeight: 44)
                        .accessibilityIdentifier("reasoning-effort")
                    }
                    if model.capabilities?.thinking == true {
                        Picker(selection: $thinking) {
                            Text("Model default").tag("default")
                            Text("On").tag("on")
                            Text("Off").tag("off")
                        } label: {
                            Text("Thinking").font(.deck(.body)).foregroundStyle(DeckTheme.text)
                        }
                        .pickerStyle(.menu)
                        .frame(minHeight: 44)
                        .accessibilityIdentifier("thinking-control")
                    }
                    if model.capabilities?.effortLevels.isEmpty != false && model.capabilities?.thinking != true {
                        Text("This profile has no verified adjustable reasoning controls.")
                            .font(.deck(.footnote))
                            .foregroundStyle(DeckTheme.muted)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                } header: {
                    SettingsHeader("Reasoning")
                }
                .settingsPanel()
                .disabled(saving || applyingContext)

                Section {
                    Button {
                        focusedField = nil
                        Task { await saveDefaults() }
                    } label: {
                        HStack(spacing: 8) {
                            if saving { ProgressView().tint(DeckTheme.muted) }
                            Text(saving ? "Saving defaults…" : "Save model defaults")
                                .fixedSize(horizontal: false, vertical: true)
                        }
                        .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.deckProminent)
                    .disabled(controlsDisabled)
                    .accessibilityIdentifier("save-model-defaults")
                    .settingsCanvasRow()
                }

                Section {
                    SettingsNumberField(title: "Context window", hint: "Tokens, maximum \(contextMaximum.formatted()). \(contextExplanation)",
                                        text: $context, id: "model-context", keyboard: .numberPad, focus: $focusedField)
                        .disabled(model.capabilities?.contextEditable != true || saving || applyingContext)
                    SettingsNumberField(title: "Parallel requests", hint: parallelExplanation,
                                        text: $parallel, id: "model-parallel", keyboard: .numberPad, focus: $focusedField,
                                        adjuster: .stepper(1...parallelMaximum))
                        .disabled(!parallelEditable || saving || applyingContext)
                    if imagesEditable {
                        SettingsNumberField(title: "Images in one prompt", hint: "1 to 64. The most images one prompt may carry. vLLM takes it at launch, so changing it reloads the model; it costs nothing until a request uses it.",
                                            text: $images, id: "model-images", keyboard: .numberPad, focus: $focusedField,
                                            adjuster: .stepper(1...64))
                            .disabled(saving || applyingContext)
                    }
                    if model.capabilities?.contextEditable == true, ninfer == nil { applyButton }
                } header: {
                    SettingsHeader("Runtime settings")
                } footer: {
                    SettingsFooter("Prompt and output tokens share the context window. Larger windows and more parallel requests need more memory.")
                }
                .settingsPanel()

                if let draft = Binding($ninfer) {
                    NInferSection(draft: draft, machine: store.fleet.machine(model.machine ?? "head")?.telemetry,
                                  modes: model.capabilities?.speculationModes ?? ["none", "mtp"], focus: $focusedField,
                                  disabled: controlsDisabled)
                    if model.capabilities?.contextEditable == true {
                        Section { applyButton }
                            .settingsPanel()
                    }
                }

                if !store.canManage(on: machineIDs) {
                    Section {
                        ModelManagementNotice(machines: machineIDs,
                                              heldMessage: "Settings wait while this machine loads or unloads a model, or during recovery.")
                    }
                    .settingsPanel()
                }
            }
            .scrollContentBackground(.hidden)
            .background(DeckTheme.background)
            .navigationTitle("Model settings")
            .navigationBarTitleDisplayMode(.inline)
            .deckNavigationBar()
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button("Done") { dismiss() }
                        .disabled(saving || applyingContext)
                        .accessibilityIdentifier("close-model-settings")
                }
                ToolbarItemGroup(placement: .keyboard) {
                    Spacer()
                    Button("Done") { focusedField = nil }
                }
            }
            .interactiveDismissDisabled(saving || applyingContext)
        }
        .foregroundStyle(DeckTheme.text)
        .tint(DeckTheme.accent)
        .presentationBackground(DeckTheme.background)
    }

    private var applyButton: some View {
        Button {
            focusedField = nil
            Task { await applyContext() }
        } label: {
            HStack(alignment: .center, spacing: 10) {
                if applyingContext { ProgressView().tint(DeckTheme.muted) }
                Text(model.capabilities?.contextMode == "clone" ? "Create personal profile" : "Apply runtime settings and reload")
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .buttonStyle(.deckPill)
        .disabled(controlsDisabled || !runtimeChanged)
        .accessibilityIdentifier("apply-model-context")
    }

    private var contextExplanation: String {
        let note = model.capabilities?.contextNote ?? ""
        return note.isEmpty ? "This qualified profile uses a fixed context window." : note
    }

    private var parallelExplanation: String {
        guard parallelEditable else {
            return "This qualified profile runs one request at a time. Create a personal profile to run requests side by side."
        }
        return model.engine == "ninfer"
            ? "1 to \(parallelMaximum). Up to eight active requests share the GPU KV pool. Further requests wait in NInfer’s bounded queue; requests that exceed its capacity return an error."
            : "1 to \(parallelMaximum). Requests beyond this number are still accepted and wait inside the runtime for a free sequence. llama.cpp shares the context window across sequences with a unified cache; vLLM and MLX batch them."
    }

    private func saveDefaults() async {
        validationError = nil
        guard let api = store.api, store.canManage(on: machineIDs) else { return }
        guard let temperatureValue = Double(temperature.trimmingCharacters(in: .whitespacesAndNewlines)), temperatureValue.isFinite, (0...2).contains(temperatureValue) else {
            validationError = "Enter a temperature from 0 to 2."
            return
        }
        guard let topPValue = Double(topP.trimmingCharacters(in: .whitespacesAndNewlines)), topPValue.isFinite, (0...1).contains(topPValue) else {
            validationError = "Enter a top P value from 0 to 1."
            return
        }
        guard let output = Int(maxTokens.trimmingCharacters(in: .whitespacesAndNewlines)), (1...maximumOutput).contains(output) else {
            validationError = "Enter a maximum output from 1 to \(maximumOutput.formatted()) tokens."
            return
        }
        let seedText = seed.trimmingCharacters(in: .whitespacesAndNewlines)
        guard seedText.isEmpty || Int(seedText) != nil else {
            validationError = "Enter a whole number for seed, or leave it blank for random."
            return
        }
        var parameters: [String: JSONValue] = ["temperature": .number(temperatureValue), "top_p": .number(topPValue), "max_tokens": .number(Double(output))]
        if let seedValue = Int(seedText) { parameters["seed"] = .number(Double(seedValue)) }
        if effort != "default", model.capabilities?.effortLevels.contains(effort) == true { parameters["reasoning_effort"] = .string(effort) }
        if thinking != "default", model.capabilities?.thinking == true { parameters["thinking"] = .bool(thinking == "on") }
        saving = true
        var succeeded = false
        await store.perform {
            try await api.send("models/settings", method: "PUT", body: .object(["model": .string(model.id), "parameters": .object(parameters)]))
            succeeded = true
        }
        guard api === store.api else { return }
        saving = false
        if succeeded {
            store.notice = "Model defaults saved for new chats and API requests."
            dismiss()
        } else {
            validationError = store.errorMessage ?? "The settings could not be saved. Try again when the server is available."
        }
    }

    private func applyContext() async {
        validationError = nil
        guard let api = store.api, store.canManage(on: machineIDs) else { return }
        guard let value = Int(context.trimmingCharacters(in: .whitespacesAndNewlines)), value >= 512, value <= contextMaximum else {
            validationError = "Enter a context window from 512 to \(contextMaximum.formatted()) tokens."
            return
        }
        var body: [String: JSONValue] = ["model": .string(model.id), "context": .number(Double(value))]
        if parallelEditable {
            guard let sequences = Int(parallel.trimmingCharacters(in: .whitespacesAndNewlines)), (1...parallelMaximum).contains(sequences) else {
                validationError = "Enter from 1 to \(parallelMaximum) parallel requests."
                return
            }
            body["parallel"] = .number(Double(sequences))
        }
        if imagesEditable {
            guard let limit = Int(images.trimmingCharacters(in: .whitespacesAndNewlines)), (1...64).contains(limit) else {
                validationError = "Enter an image limit from 1 to 64 images in one prompt."
                return
            }
            body["maxImages"] = .number(Double(limit))
        }
        if let ninfer {
            do {
                body["ninfer"] = try JSONValue.encoded(ninfer.settings())
            } catch {
                validationError = error.localizedDescription
                return
            }
        }
        applyingContext = true
        var succeeded = false
        await store.perform {
            try await api.send("models/configure", body: .object(body))
            succeeded = true
        }
        guard api === store.api else { return }
        applyingContext = false
        if succeeded {
            store.notice = model.capabilities?.contextMode == "clone" ? "Creating a personal profile. It will appear in Library after verification." : "Applying runtime settings. The model will load with them on its next request."
            dismiss()
        } else {
            validationError = store.errorMessage ?? "The runtime settings could not be changed."
        }
    }
}

struct ConfigureArtifactView: View {
    @Environment(DeckStore.self) private var store
    @Environment(\.dismiss) private var dismiss
    let artifact: Artifact
    @State private var name: String
    @State private var context: String
    @State private var ninfer: NInferDraft
    @State private var cardChosen = false
    @State private var cpu = false
    @State private var memoryFraction = 0.80
    @State private var eager = false
    @State private var images = "4"
    @State private var tuning: Tuning?
    @State private var measuring = false
    @State private var measureRequested = 0
    @State private var error: String?
    @State private var saving = false
    @FocusState private var focusedField: String?

    init(artifact: Artifact) {
        self.artifact = artifact
        _name = State(initialValue: String((artifact.repo.split(separator: "/").last.map(String.init) ?? artifact.name).prefix(100)))
        _context = State(initialValue: artifact.format == "ninfer" ? "131072" : "8192")
        _ninfer = State(initialValue: NInferDraft(.defaults(fileName: artifact.files.first?.name ?? "")))
    }

    private var engine: String { libraryEngine(for: artifact.format) }
    private var runtimeAvailable: Bool { store.state?.engines.contains { $0.id == engine && $0.available } == true }
    /// The machine the guard builds this profile on. The sheet opens only when there is one.
    private var host: String? { store.fleet.profileMachine(artifact) }
    /// What maximum settings are computed for: the head's group, or the head alone.
    private var tuningMachines: String { store.fleet.modelMachine(machine: "head", nodes: 2) }
    private var headerText: String {
        if artifact.format == "ninfer" {
            return "Create a profile from these downloaded files. This NInfer profile runs on \(host.map(store.fleet.label) ?? "a PC with NInfer installed") with two parallel requests; change parallel requests later in Model settings. The server verifies the model before it appears in Library."
        }
        if artifact.format == "mlx" {
            return "Create a profile from these downloaded files. This MLX profile runs on the \(host.map(store.fleet.label) ?? "Mac Studio"). The server verifies the model before it appears in Library."
        }
        if let host, host != "head" {
            return "Create a profile from these downloaded files. This llama.cpp profile runs on \(store.fleet.label(host)). The server verifies the model before it appears in Library."
        }
        return "Create a profile from these downloaded files. llama.cpp and vLLM profiles run on \(store.fleet.label("head")). The server verifies the model before it appears in Library."
    }

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    VStack(alignment: .leading, spacing: 6) {
                        if store.isDemo { LibraryDemoLabel() }
                        Text(artifact.name).font(.deck(.headline)).foregroundStyle(DeckTheme.text)
                            .fixedSize(horizontal: false, vertical: true)
                        Text(headerText)
                            .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    .settingsCanvasRow()
                }
                if let error {
                    Section { SettingsErrorMessage(message: error) }
                        .settingsPanel()
                }
                Section {
                    VStack(alignment: .leading, spacing: 4) {
                        Text("Profile name").font(.deck(.footnote, .medium)).foregroundStyle(DeckTheme.muted)
                        TextField("Profile name", text: $name, axis: .vertical)
                            .font(.deck(.body))
                            .lineLimit(1...4)
                            .focused($focusedField, equals: "name")
                            .frame(minHeight: 44)
                            .accessibilityIdentifier("profile-name")
                        Text("1 to 100 characters").font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                    }
                    .padding(.vertical, 4)
                    LibraryFact("Runtime", value: libraryEngineName(engine))
                        .frame(minHeight: 44)
                    SettingsNumberField(title: "Context window", hint: "512 to 262,144 tokens. The model’s metadata may set a smaller limit.",
                                        text: $context, id: "profile-context", keyboard: .numberPad, focus: $focusedField)
                } header: {
                    SettingsHeader("Profile")
                }
                .settingsPanel()
                if artifact.format == "ninfer" {
                    NInferSection(draft: $ninfer, machine: host.flatMap { store.fleet.machine($0)?.telemetry },
                                  modes: NInferSettings.modes(fileName: artifact.files.first?.name ?? ""), focus: $focusedField,
                                  disabled: saving)
                } else {
                    Section {
                        if artifact.format == "gguf" {
                            VStack(alignment: .leading, spacing: 4) {
                                Toggle(isOn: $cpu) {
                                    Text("CPU diagnostic mode").font(.deck(.body)).foregroundStyle(DeckTheme.text)
                                }
                                .toggleStyle(DeckToggleStyle())
                                .frame(minHeight: 44)
                                .accessibilityIdentifier("profile-cpu")
                                Text("Enable only for a small, explicitly labeled diagnostic model.")
                                    .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                                    .fixedSize(horizontal: false, vertical: true)
                            }
                            .padding(.vertical, 4)
                        } else if artifact.format == "mlx" {
                            Text("MLX profiles use the context you choose and four parallel requests; change parallel requests later in Model settings.")
                                .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                                .fixedSize(horizontal: false, vertical: true)
                        } else {
                            VStack(alignment: .leading, spacing: 8) {
                                LibraryFact("GPU memory fraction", value: memoryFraction.formatted(.number.precision(.fractionLength(2))))
                                Slider(value: $memoryFraction, in: 0.10...0.85, step: 0.05)
                                    .accessibilityLabel("GPU memory fraction")
                                    .accessibilityValue(memoryFraction.formatted(.number.precision(.fractionLength(2))))
                            }
                            .padding(.vertical, 6)
                            VStack(alignment: .leading, spacing: 4) {
                                Toggle(isOn: $eager) {
                                    Text("Eager execution").font(.deck(.body)).foregroundStyle(DeckTheme.text)
                                }
                                .toggleStyle(DeckToggleStyle())
                                .frame(minHeight: 44)
                                Text("Eager execution skips CUDA graph capture and can reduce startup memory use.")
                                    .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                                    .fixedSize(horizontal: false, vertical: true)
                            }
                            .padding(.vertical, 4)
                        }
                    } header: {
                        SettingsHeader("Runtime options")
                    }
                    .settingsPanel()
                }
                if tuning?.limits["maxImages"] != nil {
                    Section {
                        SettingsNumberField(title: "Images in one prompt", hint: "1 to 64. The runtime reserves this at launch; it costs nothing until a request uses it.",
                                            text: $images, id: "profile-images", keyboard: .numberPad, focus: $focusedField,
                                            adjuster: .stepper(1...64))
                    } header: {
                        SettingsHeader("Images")
                    }
                    .settingsPanel()
                }
                if artifact.format != "mlx" && artifact.format != "ninfer" {
                    Section {
                        Button {
                            focusedField = nil
                            measureRequested += 1
                        } label: {
                            HStack(spacing: 10) {
                                if measuring { ProgressView().tint(DeckTheme.muted) }
                                Text(measuring ? "Measuring…" : "Use the maximum \(tuningMachines) holds")
                                    .fixedSize(horizontal: false, vertical: true)
                            }
                        }
                        .buttonStyle(.deckPill)
                        .disabled(measuring || saving || !store.isReachable || host != "head")
                        .accessibilityIdentifier("tune-profile")
                        if let tuning {
                            VStack(alignment: .leading, spacing: 10) {
                                LibraryFact("Context window", value: "\(DeckFormat.tokens(tuning.settings.context)) tokens")
                                LibraryFact("Parallel requests", value: tuning.settings.parallel == 1 ? "1 request at a time" : "\(tuning.settings.parallel) at once")
                                LibraryFact("Cache", value: "\(tuning.facts.kvCacheGiB.formatted(.number.precision(.fractionLength(0...1)))) GiB")
                                LibraryFact("Weights", value: "\(tuning.facts.weightsGiBPerMachine.formatted(.number.precision(.fractionLength(0...1)))) GiB in a \(tuning.facts.runtimeGiB.formatted(.number.precision(.fractionLength(0...1)))) GiB runtime budget")
                                LibraryFact("Machines", value: tuning.machines == 2 ? tuningMachines : store.fleet.label("head"))
                                if tuning.settings.loadFormat == "runai_streamer" {
                                    LibraryFact("Loader", value: "Run:ai streaming loader")
                                }
                                Text(tuning.reviewing
                                     ? "Computed from this checkpoint’s attention shape and the memory the machines report free. Claude is reviewing them now."
                                     : (tuning.note ?? "Computed from this checkpoint’s attention shape and the memory the machines report free."))
                                    .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted).fixedSize(horizontal: false, vertical: true)
                            }
                            .padding(.vertical, 4)
                            .accessibilityElement(children: .contain)
                            .accessibilityIdentifier("tuning-summary")
                        } else if let host, store.fleet.machine(host)?.kind == .macStudio {
                            Text("This llama.cpp profile runs on the \(store.fleet.label(host)) with the context you choose and four parallel requests, holding the weights in unified memory; change parallel requests later in Model settings.")
                                .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted).fixedSize(horizontal: false, vertical: true)
                                .accessibilityIdentifier("profile-host-note")
                        } else if let host, host != "head" {
                            Text("This llama.cpp profile runs on \(store.fleet.label(host)), where llama.cpp keeps as many layers and experts on the GPUs as their memory holds and maps the rest from RAM. Maximum settings are computed for \(tuningMachines) only, so choose context and parallel requests by hand.")
                                .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted).fixedSize(horizontal: false, vertical: true)
                                .accessibilityIdentifier("profile-host-note")
                        } else {
                            Text("New llama.cpp and vLLM profiles run on \(store.fleet.label("head"))\(store.fleet.group(of: "head").map { "; two-machine inference on \($0.label) needs a qualified profile" } ?? ""). Maximum settings read this checkpoint’s attention shape and the memory those machines report free, then ask Claude to review the result. Every value stays inside the limits this runtime accepts.")
                                .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted).fixedSize(horizontal: false, vertical: true)
                        }
                    } header: {
                        SettingsHeader("Maximum settings")
                    }
                    .settingsPanel()
                }
                if !runtimeAvailable {
                    Section {
                        Label("This runtime is not available on the server.", systemImage: "exclamationmark.circle")
                            .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    .settingsPanel()
                }
                if let host, !store.canManage(on: [host]) {
                    Section {
                        ModelManagementNotice(machines: [host],
                                              heldMessage: "A model operation is running on \(store.fleet.label(host)). Wait for it to finish.")
                    }
                    .settingsPanel()
                }
                Section {
                    Button {
                        focusedField = nil
                        Task { await create() }
                    } label: {
                        HStack(spacing: 8) {
                            if saving { ProgressView().tint(DeckTheme.muted) }
                            Text(saving ? "Creating profile…" : "Create profile")
                        }
                        .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.deckProminent)
                    .disabled((host.map { !store.canManage(on: [$0]) } ?? true) || saving || !runtimeAvailable)
                    .accessibilityIdentifier("create-profile")
                    .settingsCanvasRow()
                }
            }
            .disabled(saving)
            .scrollContentBackground(.hidden)
            .background(DeckTheme.background)
            .navigationTitle("Create profile")
            .navigationBarTitleDisplayMode(.inline)
            .deckNavigationBar()
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button("Cancel") { dismiss() }.disabled(saving)
                }
                ToolbarItemGroup(placement: .keyboard) {
                    Spacer()
                    Button("Done") { focusedField = nil }
                }
            }
            .interactiveDismissDisabled(saving)
            .onAppear {
                guard !cardChosen else { return }
                cardChosen = true
                if let card = NInferSettings.quietestCard(host.flatMap { store.fleet.machine($0)?.telemetry }) { ninfer.device = card }
            }
            .task(id: measureRequested) {
                guard measureRequested > 0 else { return }
                await measure()
            }
        }
        .foregroundStyle(DeckTheme.text)
        .tint(DeckTheme.accent)
        .presentationBackground(DeckTheme.background)
    }

    /// The guard measures the checkpoint and the free memory, then Claude reviews the
    /// result. The review outlives one call, so it is collected here.
    private func measure() async {
        guard let api = store.api, !measuring else { return }
        measuring = true
        error = nil
        defer { measuring = false }
        do {
            var result: Tuning = try await api.request("models/tune", method: "POST", body: .object(["artifactId": .string(artifact.id)]))
            guard api === store.api, !Task.isCancelled else { return }
            apply(result)
            // The settings are usable now; Claude's review lands on a later poll.
            measuring = false
            var attempt = 0
            while result.reviewing && attempt < 20 {
                attempt += 1
                try await Task.sleep(for: .seconds(4))
                guard api === store.api, !Task.isCancelled else { return }
                result = try await api.request("models/tune", method: "POST", body: .object(["artifactId": .string(artifact.id)]))
                guard api === store.api, !Task.isCancelled else { return }
                apply(result)
            }
        } catch is CancellationError {
        } catch {
            guard api === store.api, !Task.isCancelled else { return }
            self.error = error.localizedDescription
        }
    }

    private func apply(_ result: Tuning) {
        tuning = result
        context = String(result.settings.context)
        if let fraction = result.settings.memoryFraction { memoryFraction = min(0.85, max(0.10, fraction)) }
        if let limit = result.settings.maxImages { images = String(limit) }
    }

    private func create() async {
        error = nil
        let trimmedName = name.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmedName.isEmpty, trimmedName.count <= 100 else { error = "Enter a profile name from 1 to 100 characters."; return }
        guard let contextValue = Int(context.trimmingCharacters(in: .whitespacesAndNewlines)), (512...262_144).contains(contextValue) else { error = "Enter a context window from 512 to 262,144 tokens."; return }
        guard let api = store.api, let host, store.canManage(on: [host]) else { return }
        var body: [String: JSONValue] = [
            "artifactId": .string(artifact.id), "name": .string(trimmedName), "engine": .string(engine),
            "context": .number(Double(contextValue)), "cpu": .bool(cpu), "memoryFraction": .number(memoryFraction), "eager": .bool(eager)
        ]
        if artifact.format == "ninfer" {
            do {
                body["ninfer"] = try JSONValue.encoded(ninfer.settings())
            } catch {
                self.error = error.localizedDescription
                return
            }
            body["parallel"] = 2
            body["machine"] = .string(host)
        }
        if let measured = tuning {
            body["parallel"] = .number(Double(measured.settings.parallel))
            if let loader = measured.settings.loadFormat { body["loadFormat"] = .string(loader) }
            if measured.limits["maxImages"] != nil {
                guard let limit = Int(images.trimmingCharacters(in: .whitespacesAndNewlines)), (1...64).contains(limit) else {
                    error = "Enter an image limit from 1 to 64 images in one prompt."
                    return
                }
                body["maxImages"] = .number(Double(limit))
            }
        }
        saving = true
        var succeeded = false
        await store.perform {
            try await api.send("models/configure", body: .object(body))
            succeeded = true
        }
        guard api === store.api else { return }
        saving = false
        if succeeded {
            store.notice = "Creating your runtime profile. It will appear in Library after verification."
            dismiss()
        } else {
            error = store.errorMessage ?? "The profile could not be created."
        }
    }
}

/// An NInfer profile's launch settings, mirroring the web's NInferControls: one
/// RTX 5090, the speculative decoder, the KV cache and the runtime's switches.
private struct NInferSection: View {
    @Binding var draft: NInferDraft
    /// The machine's reading, for its RTX 5090 cards.
    let machine: Machine?
    let modes: [String]
    var focus: FocusState<String?>.Binding
    let disabled: Bool

    private var cards: [MachineGPU] { machine?.gpus?.filter { $0.name.contains("5090") } ?? [] }

    var body: some View {
        Section {
            Text("One RTX 5090 per profile. Context and cached prefixes share one GPU KV pool. Automatic capacity leaves memory for the selected features; a larger context may need a smaller cache format or fewer parallel requests.")
                .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                .fixedSize(horizontal: false, vertical: true)
                .padding(.vertical, 4)
            Picker(selection: $draft.device) {
                if cards.isEmpty {
                    Text("GPU \(draft.device) (machine offline)").tag(draft.device)
                } else {
                    ForEach(cards) { card in
                        Text("GPU \(card.index): \(card.name), \(card.memoryTotalGiB.formatted(.number.precision(.fractionLength(0...1)))) GiB").tag(card.index)
                    }
                }
            } label: {
                Text("GPU").font(.deck(.body)).foregroundStyle(DeckTheme.text)
            }
            .pickerStyle(.menu)
            .frame(minHeight: 44)
            .disabled(disabled || cards.isEmpty)
            .accessibilityIdentifier("ninfer-gpu")
            Picker(selection: Binding(get: { draft.speculation }, set: { draft.choose(speculation: $0) })) {
                ForEach(modes, id: \.self) { mode in
                    Text(NInferSettings.speculationName(mode)).tag(mode)
                }
            } label: {
                Text("Speculative decoding").font(.deck(.body)).foregroundStyle(DeckTheme.text)
            }
            .pickerStyle(.menu)
            .frame(minHeight: 44)
            .accessibilityIdentifier("ninfer-speculation")
            Picker(selection: $draft.kvDtype) {
                ForEach(NInferSettings.kvFormats, id: \.self) { format in
                    Text(format.uppercased()).tag(format)
                }
            } label: {
                Text("KV cache format").font(.deck(.body)).foregroundStyle(DeckTheme.text)
            }
            .pickerStyle(.menu)
            .frame(minHeight: 44)
            .accessibilityIdentifier("ninfer-kv-format")
            Picker(selection: $draft.fixedCapacity) {
                Text("Automatic at load").tag(false)
                Text("Fixed token capacity").tag(true)
            } label: {
                Text("Shared KV capacity").font(.deck(.body)).foregroundStyle(DeckTheme.text)
            }
            .pickerStyle(.menu)
            .frame(minHeight: 44)
            .accessibilityIdentifier("ninfer-kv-capacity-mode")
            if draft.fixedCapacity {
                SettingsNumberField(title: "KV capacity in tokens", hint: "512 to 262,144 tokens, shared by every request and cached prefix.",
                                    text: $draft.kvCapacity, id: "ninfer-kv-capacity", keyboard: .numberPad, focus: focus)
            }
            ForEach(NInferDraft.Number.allCases, id: \.self) { number in
                let range = number.range(speculation: draft.speculation)
                SettingsNumberField(title: number.title, hint: "\(range.lowerBound.formatted()) to \(range.upperBound.formatted()).",
                                    text: Binding(get: { draft.numbers[number] ?? "" }, set: { draft.numbers[number] = $0 }),
                                    id: "ninfer-\(number.rawValue)", keyboard: .numberPad, focus: focus)
                    .disabled(number == .draftTokens && draft.speculation == "none")
            }
            toggle("Image input", isOn: $draft.vision, id: "ninfer-vision")
            toggle("Preserve reasoning in history", isOn: $draft.preserveThinking, id: "ninfer-preserve-thinking")
            toggle("Optimized draft head", isOn: $draft.draftHead, id: "ninfer-draft-head")
                .disabled(draft.speculation == "none")
            toggle("CUDA graphs", isOn: $draft.cudaGraphs, id: "ninfer-cuda-graphs")
            toggle("Reuse cached prefixes", isOn: $draft.prefixReuse, id: "ninfer-prefix-reuse")
        } header: {
            SettingsHeader("NInfer")
        } footer: {
            SettingsFooter("Tools use automatic selection. NInfer does not support forced tools, embeddings, or constrained JSON output. Video input is available through its API; chat attachments are still images.")
        }
        .settingsPanel()
        .disabled(disabled)
    }

    private func toggle(_ title: String, isOn: Binding<Bool>, id: String) -> some View {
        Toggle(isOn: isOn) {
            Text(title).font(.deck(.body)).foregroundStyle(DeckTheme.text)
        }
        .toggleStyle(DeckToggleStyle())
        .frame(minHeight: 44)
        .accessibilityIdentifier(id)
    }
}

/// A number typed into its row, with a stepper beside it or a slider under it where
/// the range suits one. The text stays the value that is validated and saved.
private struct SettingsNumberField: View {
    enum Adjuster {
        case none
        case stepper(ClosedRange<Int>)
        case slider(ClosedRange<Double>, step: Double)
    }

    @Environment(\.dynamicTypeSize) private var typeSize
    let title: String
    let hint: String
    @Binding var text: String
    let id: String
    let keyboard: UIKeyboardType
    var focus: FocusState<String?>.Binding
    var prompt: String? = nil
    var adjuster: Adjuster = .none

    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            label
            // The value starts at the leading edge, so a tap anywhere in the field puts
            // the caret after it rather than before it.
            if typeSize.isAccessibilitySize {
                field
                stepper
            } else {
                HStack(alignment: .center, spacing: 12) {
                    field
                    stepper
                }
            }
            slider
            Text(hint)
                .font(.deck(.footnote))
                .foregroundStyle(DeckTheme.muted)
                .fixedSize(horizontal: false, vertical: true)
                .padding(.top, 2)
        }
        .padding(.vertical, 6)
    }

    private var trimmed: String { text.trimmingCharacters(in: .whitespacesAndNewlines) }

    private var label: some View {
        Text(title)
            .font(.deck(.footnote, .medium))
            .foregroundStyle(DeckTheme.muted)
            .fixedSize(horizontal: false, vertical: true)
    }

    private var field: some View {
        TextField(title, text: $text, prompt: Text(prompt ?? title).foregroundStyle(DeckTheme.muted))
            .font(.deckMono(.subheadline))
            .foregroundStyle(DeckTheme.text)
            .keyboardType(keyboard)
            .textInputAutocapitalization(.never)
            .autocorrectionDisabled()
            .focused(focus, equals: id)
            .frame(minHeight: 44)
            .accessibilityLabel(title)
            .accessibilityIdentifier(id)
    }

    @ViewBuilder private var stepper: some View {
        if case .stepper(let range) = adjuster {
            Stepper(title, value: Binding(get: { min(range.upperBound, max(range.lowerBound, Int(trimmed) ?? range.lowerBound)) },
                                          set: { text = String($0) }),
                    in: range)
                .labelsHidden()
                .fixedSize(horizontal: true, vertical: false)
        }
    }

    @ViewBuilder private var slider: some View {
        if case .slider(let range, let step) = adjuster {
            Slider(value: Binding(get: { min(range.upperBound, max(range.lowerBound, Double(trimmed) ?? range.lowerBound)) },
                                  set: { text = Self.figure($0, step: step) }),
                   in: range, step: step)
                .accessibilityLabel(title)
                .accessibilityValue(text)
        }
    }

    /// The slider's value on its step, written the way a person types it: "0.35", "1".
    private static func figure(_ value: Double, step: Double) -> String {
        var figure = String(format: "%.2f", (value / step).rounded() * step)
        while figure.hasSuffix("0") { figure.removeLast() }
        if figure.hasSuffix(".") { figure.removeLast() }
        return figure
    }
}

private struct SettingsHeader: View {
    let title: String
    init(_ title: String) { self.title = title }
    var body: some View {
        Text(title)
            .font(.deck(.subheadline, .semibold))
            .foregroundStyle(DeckTheme.text)
            .textCase(nil)
            .accessibilityAddTraits(.isHeader)
    }
}

private struct SettingsFooter: View {
    let text: String
    init(_ text: String) { self.text = text }
    var body: some View {
        Text(text)
            .font(.deck(.footnote))
            .foregroundStyle(DeckTheme.muted)
            .fixedSize(horizontal: false, vertical: true)
    }
}

private extension View {
    /// Rows of a settings section sit on the panel ground with hairline separators.
    func settingsPanel() -> some View {
        listRowBackground(DeckTheme.surface)
            .listRowSeparatorTint(DeckTheme.border)
    }

    /// A row that sits on the canvas: the sheet's introduction or its main action.
    func settingsCanvasRow() -> some View {
        listRowBackground(Color.clear)
            .listRowInsets(EdgeInsets(top: 4, leading: 4, bottom: 4, trailing: 4))
    }
}

private struct SettingsErrorMessage: View {
    let message: String
    var body: some View {
        Label(message, systemImage: "exclamationmark.circle")
            .font(.deck(.subheadline))
            .foregroundStyle(DeckTheme.error)
            .fixedSize(horizontal: false, vertical: true)
            .accessibilityIdentifier("settings-error")
    }
}
