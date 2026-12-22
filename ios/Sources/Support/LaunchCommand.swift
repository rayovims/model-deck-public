import Foundation

/// The one-line command that installs or updates the `model-deck` CLI from the
/// server's LAN gateway and starts an app on a model. The web and Mac clients
/// build the same line; change them together.
enum LaunchCommand {
    enum App: String, CaseIterable, Identifiable {
        case chatgpt, claude, codex, opencode

        var id: String { rawValue }

        var label: String {
            switch self {
            case .chatgpt: "ChatGPT app"
            case .claude: "Claude Code"
            case .codex: "Codex CLI"
            case .opencode: "OpenCode"
            }
        }

        /// The ChatGPT app setup runs a launchd agent, so only a Mac can take it.
        func canLaunch(from system: System) -> Bool {
            self != .chatgpt || system == .unix
        }
    }

    /// Where the command runs: a POSIX shell on a Mac or Linux, or PowerShell 5.1
    /// and later on Windows.
    enum System: String, CaseIterable, Identifiable {
        case unix, windows

        var id: String { rawValue }

        var label: String {
            switch self {
            case .unix: "Mac or Linux"
            case .windows: "Windows"
            }
        }
    }

    /// The gateway that serves the CLI: the API base without its `/v1`, or nil
    /// when the server reports no API base.
    static func origin(apiBase: String) -> String? {
        guard !apiBase.isEmpty else { return nil }
        return apiBase.hasSuffix("/v1") ? String(apiBase.dropLast(3)) : apiBase
    }

    static func command(origin: String, app: App, modelID: String, system: System) -> String? {
        guard app.canLaunch(from: system) else { return nil }
        switch system {
        case .unix:
            return "curl -fsS --create-dirs -o ~/.local/bin/model-deck \(origin)/model-deck/cli && chmod +x ~/.local/bin/model-deck && ~/.local/bin/"
                + launch(app: app, modelID: modelID, system: system)
        case .windows:
            return #"New-Item -ItemType Directory -Force $HOME\.model-deck | Out-Null; Invoke-WebRequest -UseBasicParsing \#(origin)/model-deck/cli -OutFile $HOME\.model-deck\model-deck.py; "#
                + launch(app: app, modelID: modelID, system: system)
        }
    }

    /// The installed CLI's own invocation, which starts the app again without
    /// downloading. On a Mac or Linux it works alone once `~/.local/bin` is on PATH.
    static func launch(app: App, modelID: String, system: System) -> String {
        switch system {
        case .unix: "model-deck launch \(app.rawValue) --model \(word(modelID, for: system))"
        case .windows: #"python $HOME\.model-deck\model-deck.py launch \#(app.rawValue) --model \#(word(modelID, for: system))"#
        }
    }

    private static let plainCharacters = CharacterSet(charactersIn: "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._-")

    private static func word(_ word: String, for system: System) -> String {
        if !word.isEmpty && word.unicodeScalars.allSatisfy(plainCharacters.contains) { return word }
        switch system {
        case .unix: return "'" + word.replacingOccurrences(of: "'", with: #"'\''"#) + "'"
        case .windows: return "'" + word.replacingOccurrences(of: "'", with: "''") + "'"
        }
    }
}
