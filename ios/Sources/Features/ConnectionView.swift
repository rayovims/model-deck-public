import SwiftUI

struct ConnectionView: View {
    private enum Field: Hashable { case server, ownerKey, hubToken, braveKey }

    @Environment(DeckStore.self) private var store
    @Environment(\.dismiss) private var dismiss
    let isSheet: Bool
    @State private var serverURL = ""
    @State private var token = ""
    @State private var hubToken = ""
    @State private var savingHub = false
    @State private var braveKey = ""
    @State private var savingBrave = false
    @State private var confirmDisconnect = false
    @State private var exportModelID = ""
    @State private var configurationCopied = false
    @State private var launchApp = LaunchCommand.App.claude
    @State private var launchSystem = LaunchCommand.System.unix
    @State private var launchCopied = false
    @FocusState private var focusedField: Field?

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 28) {
                    if !isSheet { brand }
                    if store.isConnected { workspace }
                    if !store.isConnected && store.hasSavedConnection { savedConnection }
                    connectForm
                    if !store.isConnected { demo }
                    if store.isConnected {
                        hubAccess
                        braveSearch
                        launch
                        openCodeExport
                        disconnectGroup
                    }
                }
                .padding(.horizontal, 16)
                .padding(.top, isSheet ? 12 : 16)
                .padding(.bottom, 24)
                .frame(maxWidth: 620)
                .frame(maxWidth: .infinity)
            }
            .scrollDismissesKeyboard(.interactively)
            .background(DeckTheme.background)
            .navigationTitle(isSheet ? "Connection" : "")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                if isSheet { ToolbarItem(placement: .confirmationAction) { Button("Done") { dismiss() } } }
                ToolbarItemGroup(placement: .keyboard) { Spacer(); Button("Done") { focusedField = nil; dismissKeyboard() } }
            }
            .onAppear { serverURL = store.connectionURL }
            .alert(store.isDemo ? "Leave the demo workspace?" : "Disconnect this iPhone?", isPresented: $confirmDisconnect) {
                Button("Cancel", role: .cancel) {}
                Button(store.isDemo ? "Leave demo" : "Disconnect", role: .destructive) { store.disconnect(); dismiss() }
            } message: { Text(store.isDemo ? "Sample changes will reset next time you enter demo." : "The owner key will be removed from this phone. Your server and conversations stay available.") }
        }
    }

    // MARK: Onboarding

    private var brand: some View {
        VStack(alignment: .leading, spacing: 0) {
            // Pull the inline mark's margin toward the title's leading edge.
            BrandMark().frame(width: 48, height: 48, alignment: .leading).padding(.bottom, 18)
            Text(Brand.name).font(.deck(.largeTitle, .bold)).foregroundStyle(DeckTheme.text)
                .fixedSize(horizontal: false, vertical: true)
                .accessibilityAddTraits(.isHeader)
            Text("Connects this iPhone to your private \(Brand.name) server and the machines behind it.")
                .font(.deck(.body)).foregroundStyle(DeckTheme.muted)
                .fixedSize(horizontal: false, vertical: true)
                .padding(.top, 6)
        }
        .padding(.top, 8)
    }

    private var savedConnection: some View {
        VStack(alignment: .leading, spacing: 8) {
            DeckSectionTitle(title: "Reconnect to your workspace").padding(.horizontal, 4)
            DeckGroup {
                VStack(alignment: .leading, spacing: 4) {
                    Text(store.connectionURL).font(.deckMono(.subheadline)).foregroundStyle(DeckTheme.text)
                        .fixedSize(horizontal: false, vertical: true)
                    Text("Your owner key is saved on this phone. You can retry your saved server without entering it again.")
                        .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                        .fixedSize(horizontal: false, vertical: true)
                }
                .padding(.horizontal, 16).padding(.vertical, 12)
                PanelRule()
                Button {
                    Task { await store.retrySavedConnection() }
                } label: {
                    Text(store.isBusy ? "Connecting…" : "Retry saved connection")
                }
                .buttonStyle(PanelActionStyle())
                .disabled(store.isBusy)
                .accessibilityIdentifier("retry-saved-connection")
            }
        }
    }

    private var demo: some View {
        VStack(alignment: .leading, spacing: 4) {
            Button("Explore demo") {
                Task { token = ""; await store.exploreDemo() }
            }
            .buttonStyle(.deckPill(.quiet))
            .accessibilityIdentifier("explore-demo")
            Text("Try chat, model downloads, and live activity with sample data.")
                .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                .fixedSize(horizontal: false, vertical: true)
                .padding(.horizontal, 4)
        }
    }

    // MARK: Server

    private var workspace: some View {
        VStack(alignment: .leading, spacing: 8) {
            DeckSectionTitle(title: "Workspace", detail: workspaceStatus.text, mark: workspaceStatus.mark,
                             detailIdentifier: "workspace-status")
                .padding(.horizontal, 4)
            DeckGroup {
                VStack(alignment: .leading, spacing: 4) {
                    if store.isDemo {
                        Text("Demo workspace").font(.deck(.body, .semibold)).foregroundStyle(DeckTheme.text)
                            .fixedSize(horizontal: false, vertical: true)
                    } else {
                        Text(store.connectionURL).font(.deckMono(.subheadline, .medium)).foregroundStyle(DeckTheme.text)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    Text(store.isDemo ? "Explore every screen with sample data. No requests go to your machines." : "Your owner key stays in this iPhone’s Keychain. Chats and downloads live on your server.")
                        .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                        .fixedSize(horizontal: false, vertical: true)
                }
                .padding(.horizontal, 16).padding(.vertical, 12)
            }
        }
    }

    private var workspaceStatus: (text: String, mark: StateMark.Form) {
        if store.isDemo { return ("Demo", .live) }
        return store.isReachable ? ("Connected", .live) : ("Connection unavailable", .unavailable)
    }

    private var connectForm: some View {
        VStack(alignment: .leading, spacing: 8) {
            if isSheet || store.hasSavedConnection {
                DeckSectionTitle(title: store.isDemo ? "Connect your real workspace" : "Connect to your workspace")
                    .padding(.horizontal, 4)
            }
            DeckGroup {
                FieldRow(label: "Server address") {
                    TextField("Server address", text: $serverURL, prompt: prompt("https://deck.example.com/bridge/model-deck"), axis: .vertical)
                        .keyboardType(.URL).textContentType(.URL)
                        .textInputAutocapitalization(.never).autocorrectionDisabled()
                        .lineLimit(1...4)
                        .focused($focusedField, equals: .server)
                        .accessibilityIdentifier("server-address")
                }
                FieldRow(label: "Owner access key", divider: false) {
                    SecureField("Owner access key", text: $token, prompt: prompt("Paste your \(Brand.name) key"))
                        .textInputAutocapitalization(.never).autocorrectionDisabled()
                        .privacySensitive()
                        .focused($focusedField, equals: .ownerKey)
                        .accessibilityIdentifier("owner-key")
                }
            }
            footer(Text((isSheet ? "Use your private \(Brand.name) server and its dedicated owner access key. " : "")
                        + "The server must use HTTPS. You can connect from outside your home when your private relay is reachable."))
            Button(action: connect) {
                HStack(spacing: 8) {
                    if store.isBusy { ProgressView().tint(DeckTheme.muted) }
                    Text(store.isBusy ? "Connecting…" : "Connect securely")
                        .fixedSize(horizontal: false, vertical: true)
                }
                .frame(maxWidth: .infinity)
            }
            .buttonStyle(.deckProminent)
            .disabled(serverURL.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                      || token.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || store.isBusy)
            .accessibilityIdentifier("connect-server")
            .padding(.top, 8)
        }
    }

    private func connect() {
        focusedField = nil
        Task {
            await store.connect(url: serverURL, token: token)
            if store.isConnected && !store.isDemo && store.errorMessage == nil {
                token = ""
                if isSheet { dismiss() }
            }
        }
    }

    // MARK: Server credentials

    private var hubAccess: some View {
        // An empty field saved over a stored credential removes it on the server.
        let hubSaved = store.state?.hasHubToken == true
        return VStack(alignment: .leading, spacing: 8) {
            DeckSectionTitle(title: "Hugging Face access",
                             detail: hubSaved ? "Read token saved on server" : "Public models only",
                             mark: hubSaved ? .live : .idle, detailIdentifier: "huggingface-status")
                .padding(.horizontal, 4)
            DeckGroup {
                FieldRow(label: "Read token") {
                    SecureField("Hugging Face read token", text: $hubToken, prompt: prompt(hubSaved ? "A token is saved. Enter a replacement." : "hf_…"))
                        .textInputAutocapitalization(.never).autocorrectionDisabled()
                        .privacySensitive()
                        .focused($focusedField, equals: .hubToken)
                        .accessibilityIdentifier("huggingface-token")
                }
                Button("Save read token") {
                    guard let api = store.api else { return }
                    Task {
                        savingHub = true
                        await store.perform {
                            try await api.send("settings/huggingface", method: "PUT", body: .object(["token": .string(hubToken)]))
                            guard store.api === api else { return }
                            hubToken = ""
                            store.notice = "Hugging Face access updated."
                        }
                        savingHub = false
                    }
                }
                .buttonStyle(PanelActionStyle())
                .disabled((hubToken.isEmpty && !hubSaved) || savingHub || store.isBusy || !store.isReachable)
                .accessibilityIdentifier("save-huggingface-token")
            }
            footer(Text("For gated models, accept the repository’s terms on Hugging Face, then save a read token here. "
                        + (hubSaved ? "Leave empty and save to remove the saved token." : "Public models work without a token.")
                        + " Tokens are encrypted on \(store.fleet.label("head"))."))
        }
    }

    private var braveSearch: some View {
        let braveSaved = store.state?.hasBraveKey == true
        return VStack(alignment: .leading, spacing: 8) {
            DeckSectionTitle(title: "Brave Search",
                             detail: braveSaved ? "Search key saved on server" : "Search key needed",
                             mark: braveSaved ? .live : .idle, detailIdentifier: "brave-status")
                .padding(.horizontal, 4)
            DeckGroup {
                FieldRow(label: "Search API key") {
                    SecureField("Brave Search API key", text: $braveKey, prompt: prompt(braveSaved ? "A key is saved. Enter a replacement." : "Paste your Brave Search API key"))
                        .textInputAutocapitalization(.never).autocorrectionDisabled()
                        .privacySensitive()
                        .focused($focusedField, equals: .braveKey)
                        .accessibilityIdentifier("brave-key")
                        .onChange(of: braveKey) { _, value in
                            if value.count > 512 { braveKey = String(value.prefix(512)) }
                        }
                }
                Button("Save search key") {
                    guard let api = store.api else { return }
                    Task {
                        savingBrave = true
                        await store.perform {
                            try await api.send("settings/brave", method: "PUT", body: .object(["key": .string(braveKey)]))
                            guard store.api === api else { return }
                            braveKey = ""
                            store.notice = "Brave Search access updated."
                        }
                        savingBrave = false
                    }
                }
                .buttonStyle(PanelActionStyle())
                .disabled((braveKey.isEmpty && !braveSaved) || savingBrave || store.isBusy || !store.isReachable)
                .accessibilityIdentifier("save-brave-key")
            }
            footer(Text("Save your Brave Search API key to let capable models search the web. Enable Web tools in a conversation’s settings when you want to use it. "
                        + "Encrypted on \(store.fleet.label("head")). The model never sees the key. "
                        + (braveSaved ? "Leave empty and save to remove it." : "Enables web search in chats. Reading a public URL works without a key.")))
        }
    }

    // MARK: Model choice

    private var exportModel: DeckModel? {
        store.models.first { $0.id == exportModelID } ?? store.selectedModel ?? store.models.first
    }

    /// Launch and the OpenCode export share one model, so the entry the export
    /// copies is for the model the launch command runs.
    @ViewBuilder private func modelPicker(identifier: String) -> some View {
        if store.models.isEmpty {
            Text("No models").font(.deck(.body)).foregroundStyle(DeckTheme.muted)
                .frame(minHeight: 44)
        } else {
            let choice = Binding(get: { exportModel?.id ?? "" },
                                 set: { exportModelID = $0; configurationCopied = false; launchCopied = false })
            Picker("Model", selection: choice) {
                ForEach(store.models) { candidate in
                    Text("\(store.fleet.modelTitle(candidate)), \(store.fleet.modelMachine(candidate))").tag(candidate.id)
                }
            }
            .labelsHidden().pickerStyle(.menu)
            .frame(minHeight: 44)
            .layoutPriority(1)
            .accessibilityIdentifier(identifier)
        }
    }

    // MARK: Launch

    private var launchCommand: String? {
        guard let model = exportModel, let origin = LaunchCommand.origin(apiBase: store.state?.apiBase ?? "") else { return nil }
        return LaunchCommand.command(origin: origin, app: launchApp, modelID: model.id, system: launchSystem)
    }

    private var launch: some View {
        let app = Binding(get: { launchApp }, set: { launchApp = $0; launchCopied = false })
        let system = Binding(get: { launchSystem }, set: { launchSystem = $0; launchCopied = false })
        return VStack(alignment: .leading, spacing: 8) {
            DeckSectionTitle(title: "Launch").padding(.horizontal, 4)
            DeckGroup {
                PickerRow(label: "App") {
                    Picker("App", selection: app) {
                        ForEach(LaunchCommand.App.allCases) { Text($0.label).tag($0) }
                    }
                    .labelsHidden().pickerStyle(.menu)
                    .frame(minHeight: 44)
                    .layoutPriority(1)
                    .accessibilityIdentifier("connection-launch-app")
                }
                PanelRule()
                PickerRow(label: "System") {
                    Picker("System", selection: system) {
                        ForEach(LaunchCommand.System.allCases) { Text($0.label).tag($0) }
                    }
                    .labelsHidden().pickerStyle(.menu)
                    .frame(minHeight: 44)
                    .layoutPriority(1)
                    .accessibilityIdentifier("connection-launch-system")
                }
                PanelRule()
                PickerRow(label: "Model") { modelPicker(identifier: "connection-launch-model") }
                PanelRule()
                VStack(alignment: .leading, spacing: 2) {
                    if launchApp.canLaunch(from: launchSystem) {
                        Text(launchSystem == .unix ? "Run on a Mac or Linux computer on your network" : "Run in PowerShell on a Windows computer on your network")
                            .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                            .fixedSize(horizontal: false, vertical: true)
                        Text(launchCommand ?? "—")
                            .font(.deckMono(.footnote)).foregroundStyle(launchCommand == nil ? DeckTheme.muted : DeckTheme.text)
                            .textSelection(.enabled)
                            .fixedSize(horizontal: false, vertical: true)
                    } else {
                        Text("The ChatGPT app setup needs a Mac for now.")
                            .font(.deck(.footnote)).foregroundStyle(DeckTheme.text)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
                .padding(.horizontal, 16).padding(.vertical, 12)
                .accessibilityElement(children: .combine)
                .accessibilityIdentifier("connection-launch-command")
                PanelRule()
                Button {
                    if let launchCommand { copyLaunchCommand(launchCommand) }
                } label: {
                    Label(launchCopied ? "Command copied" : "Copy launch command",
                          systemImage: launchCopied ? "checkmark" : "doc.on.doc")
                }
                .buttonStyle(PanelActionStyle())
                .disabled(launchCommand == nil)
                .accessibilityIdentifier("connection-copy-launch")
            }
            VStack(alignment: .leading, spacing: 6) {
                footer(launchNote(launchApp, system: launchSystem))
                if let model = exportModel {
                    if model.capabilities?.tools != true {
                        footer(Text("This model has no tool calling, so the app can chat with it but not run commands or edit files."))
                            .accessibilityIdentifier("connection-launch-no-tools")
                    }
                    if launchApp.canLaunch(from: launchSystem) {
                        let rerun = mono(LaunchCommand.launch(app: launchApp, modelID: model.id, system: launchSystem))
                        switch launchSystem {
                        case .unix: footer(Text("After the first run, \(rerun) works on its own if \(mono("~/.local/bin")) is on your PATH."))
                        case .windows: footer(Text("After the first run, \(rerun) starts it again without downloading."))
                        }
                    }
                }
            }
        }
    }

    private func launchNote(_ app: LaunchCommand.App, system: LaunchCommand.System) -> Text {
        switch app {
        case .chatgpt where !app.canLaunch(from: system):
            Text("To use this model in the ChatGPT app’s Codex, choose Mac or Linux and run the command on the Mac with ChatGPT.")
        case .chatgpt:
            Text("Adds this model to the ChatGPT app’s Codex model list on that Mac. GPT models keep working, and your ChatGPT login stays on the Mac. Quit and reopen ChatGPT when the command asks. To take it out, run \(mono("model-deck launch chatgpt --restore")).")
        case .claude:
            Text("Starts Claude Code on this model for one session. Your Claude Code settings stay as they are.")
        case .codex:
            Text("Starts the Codex CLI on this model for one session. \(mono("~/.codex/config.toml")) stays as it is.")
        case .opencode:
            Text("Starts OpenCode with this model for one session. Your \(mono("opencode.json")) stays as it is; the OpenCode export below has the entry to keep it.")
        }
    }

    private func mono(_ text: String) -> Text {
        Text(verbatim: text).font(.deckMono(.footnote))
    }

    private func copyLaunchCommand(_ command: String) {
        UIPasteboard.general.string = command
        launchCopied = true
    }

    // MARK: OpenCode export

    private var openCodeExport: some View {
        VStack(alignment: .leading, spacing: 8) {
            DeckSectionTitle(title: "OpenCode export").padding(.horizontal, 4)
            DeckGroup {
                PickerRow(label: "Model") { modelPicker(identifier: "connection-opencode-model") }
                PanelRule()
                VStack(alignment: .leading, spacing: 2) {
                    Text("API base URL").font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                        .fixedSize(horizontal: false, vertical: true)
                    Text((store.state?.apiBase).flatMap { $0.isEmpty ? nil : $0 } ?? "—")
                        .font(.deckMono(.subheadline)).foregroundStyle(DeckTheme.text)
                        .textSelection(.enabled)
                        .fixedSize(horizontal: false, vertical: true)
                }
                .padding(.horizontal, 16).padding(.vertical, 12)
                .accessibilityElement(children: .combine)
                PanelRule()
                Button {
                    if let model = exportModel { copyConfiguration(for: model) }
                } label: {
                    Label(configurationCopied ? "Configuration copied" : "Copy OpenCode configuration",
                          systemImage: configurationCopied ? "checkmark" : "doc.on.doc")
                }
                .buttonStyle(PanelActionStyle())
                .disabled(exportModel == nil)
                .accessibilityIdentifier("connection-copy-opencode")
            }
            footer(Text("Merge it into \(Text(verbatim: "~/.config/opencode/opencode.json").font(.deckMono(.footnote))) for all projects, or \(Text(verbatim: "opencode.json").font(.deckMono(.footnote))) in one project. Restart OpenCode, then choose the model in \(Text(verbatim: "/models").font(.deckMono(.footnote))). Connect an app in Activity shows the whole file."))
        }
    }

    private func copyConfiguration(for model: DeckModel) {
        let configuration = OpenCodeConfig.json(baseURL: store.state?.apiBase ?? "", model: model)
        UIPasteboard.general.setItems([[UIPasteboard.typeAutomatic: configuration]],
                                      options: [.localOnly: true, .expirationDate: Date().addingTimeInterval(120)])
        configurationCopied = true
    }

    // MARK: Disconnect

    private var disconnectGroup: some View {
        DeckGroup {
            Button(store.isDemo ? "Leave demo" : "Disconnect this iPhone", role: .destructive) { confirmDisconnect = true }
                .buttonStyle(PanelActionStyle())
                .accessibilityIdentifier("disconnect")
        }
    }

    // MARK: Pieces

    private func prompt(_ text: String) -> Text {
        Text(text).foregroundStyle(DeckTheme.muted)
    }

    private func footer(_ text: Text) -> some View {
        text.font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
            .fixedSize(horizontal: false, vertical: true)
            .padding(.horizontal, 4)
    }
}

/// A native field inside a grouped panel: its muted label over the field, which
/// keeps a 44-point target. The field's own title is what VoiceOver reads.
private struct FieldRow<Field: View>: View {
    let label: String
    var divider = true
    @ViewBuilder var field: Field

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            Text(label).font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                .fixedSize(horizontal: false, vertical: true)
                .accessibilityHidden(true)
                .padding(.top, 12)
            field
                .font(.deck(.body))
                .frame(minHeight: 44)
        }
        .padding(.horizontal, 16).padding(.bottom, 2)
        .frame(maxWidth: .infinity, alignment: .leading)
        if divider { PanelRule() }
    }
}

/// A label and its menu picker on one line inside a grouped panel, stacked at the
/// accessibility sizes so a long choice keeps the full width.
private struct PickerRow<Choice: View>: View {
    @Environment(\.dynamicTypeSize) private var typeSize
    let label: String
    @ViewBuilder var choice: Choice

    var body: some View {
        let layout = typeSize.isAccessibilitySize
            ? AnyLayout(VStackLayout(alignment: .leading, spacing: 0))
            : AnyLayout(HStackLayout(alignment: .center, spacing: 12))
        layout {
            Text(label).font(.deck(.body)).foregroundStyle(DeckTheme.text)
                .fixedSize()
            if !typeSize.isAccessibilitySize { Spacer(minLength: 0) }
            choice
        }
        .padding(.horizontal, 16).padding(.vertical, 4)
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

private struct PanelRule: View {
    var body: some View {
        Divider().overlay(DeckTheme.border).padding(.leading, 16)
    }
}

/// A full-width action row at the foot of a grouped panel: a signal label, or an
/// error label for a destructive action, on a raised ground while pressed.
private struct PanelActionStyle: ButtonStyle {
    @Environment(\.isEnabled) private var isEnabled

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(.deck(.body, .medium))
            .foregroundStyle(ink(configuration.role))
            .fixedSize(horizontal: false, vertical: true)
            .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
            .padding(.horizontal, 16).padding(.vertical, 4)
            .background(configuration.isPressed ? DeckTheme.raised : Color.clear)
            .contentShape(Rectangle())
    }

    private func ink(_ role: ButtonRole?) -> Color {
        guard isEnabled else { return DeckTheme.muted }
        return role == .destructive ? DeckTheme.error : DeckTheme.accent
    }
}

@MainActor func dismissKeyboard() {
    UIApplication.shared.sendAction(#selector(UIResponder.resignFirstResponder), to: nil, from: nil, for: nil)
}
