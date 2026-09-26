import Foundation

/// Mirrors the server's Duet Studio bridge (`studio/*` under the owner API): the
/// duet singing video projects on the studio machine, their jobs, and the GPUs
/// they run on. Every field the studio may leave out decodes as optional.

/// The seven steps of a duet, in the order the pipeline runs them.
enum StudioStep: String, CaseIterable, Identifiable, Sendable {
    case stems, split, voices, keyframes, render, upscale, assemble

    var id: String { rawValue }

    var title: String {
        switch self {
        case .stems: return "Separate vocals"
        case .split: return "Split singers"
        case .voices: return "Swap voices"
        case .keyframes: return "Generate keyframes"
        case .render: return "Render shots"
        case .upscale: return "Upscale shots"
        case .assemble: return "Assemble final video"
        }
    }

    /// The short name under a step's mark in a project row.
    var short: String {
        switch self {
        case .stems: return "Stems"
        case .split: return "Split"
        case .voices: return "Voices"
        case .keyframes: return "Keys"
        case .render: return "Render"
        case .upscale: return "Upscale"
        case .assemble: return "Final"
        }
    }

    /// What the step is doing, as a reading beside the project it runs on.
    var working: String {
        switch self {
        case .stems: return "Separating vocals"
        case .split: return "Splitting singers"
        case .voices: return "Swapping voices"
        case .keyframes: return "Drawing keyframes"
        case .render: return "Rendering"
        case .upscale: return "Upscaling"
        case .assemble: return "Assembling"
        }
    }

    /// How long the studio says the step takes, from Duet Studio's own notes.
    var note: String {
        switch self {
        case .stems, .split, .assemble: return "A minute or two"
        case .voices: return "A few minutes with voice samples, instant without"
        case .keyframes: return "About 3 min per shot"
        case .render: return "About 35 min per 7 s shot, two at a time"
        case .upscale: return "About 20 to 25 min per 7 s shot on a 5090, about 1 h on a Spark"
        }
    }

    /// Keyframes, render and upscale run per shot and take a shot list.
    var perShot: Bool { [.keyframes, .render, .upscale].contains(self) }
}

/// One project on the studio's list.
struct StudioProjectRow: Codable, Identifiable, Equatable, Sendable {
    var name: String
    var edited: Double?
    var seconds: Double?
    var shots: Int?
    var steps: [String: Bool]?
    var rendered: Int?
    var upscaled: Int?
    var status: String?
    var thumb: String?
    var final: String?
    /// Set instead of the rest when the studio could not read the project.
    var error: String?

    var id: String { name }
}

/// A studio job: its public record as Duet Studio keeps it.
struct StudioJob: Codable, Identifiable, Equatable, Sendable {
    var id: String
    var project: String
    var label: String
    /// running, done, failed, stopped or unknown.
    var state: String
    var current: String?
    var started: Double?
    var ended: Double?
    var exitCode: Int?
    var note: String?
    var steps: [String]?
    var groups: [String]?

    enum CodingKeys: String, CodingKey {
        case id, project, label, state, current, started, ended, note, steps, groups
        case exitCode = "exit_code"
    }

    var isRunning: Bool { state == "running" }
}

struct StudioProjectsResponse: Codable, Equatable, Sendable {
    var projects: [StudioProjectRow]
    var job: StudioJob?
    var problem: String?
}

struct StudioCharacter: Codable, Equatable, Sendable {
    var photo: String?
    var describe: String?
    var voice: String?
    var semitones: Double?
}

/// One shot as the project plans it.
struct StudioShotPlan: Codable, Equatable, Sendable {
    var start: Double
    var end: Double
    var camera: String?
    var action: String?
    var motionPrompt: String?

    enum CodingKeys: String, CodingKey {
        case start, end, camera, action
        case motionPrompt = "motion_prompt"
    }
}

/// project.json as the studio holds it; fields it adds later are ignored here.
struct StudioProjectConfig: Codable, Equatable, Sendable {
    var song: String?
    var characters: [String: StudioCharacter]?
    var scene: String?
    var motionPrompt: String?
    var videoSize: [Int]?
    var keyframeSize: [Int]?
    var keyframeSteps: Int?
    var keyframeCfg: Double?
    var renderSteps: Int?
    var audioCfg: Double?
    var shots: [StudioShotPlan]?

    enum CodingKeys: String, CodingKey {
        case song, characters, scene, shots
        case motionPrompt = "motion_prompt"
        case videoSize = "video_size"
        case keyframeSize = "keyframe_size"
        case keyframeSteps = "keyframe_steps"
        case keyframeCfg = "keyframe_cfg"
        case renderSteps = "render_steps"
        case audioCfg = "audio_cfg"
    }
}

struct StudioKeyframe: Codable, Identifiable, Equatable, Sendable {
    var shot: Int
    var url: String
    var seed: Int?
    var id: Int { shot }
}

/// One shot's files: its preview once rendered, and whether it has been upscaled.
struct StudioShotState: Codable, Identifiable, Equatable, Sendable {
    var shot: Int
    var start: Double
    var end: Double
    var preview: String?
    var rendered: Bool?
    var upscaled: Bool?
    var id: Int { shot }
}

struct StudioProjectDetail: Codable, Equatable, Sendable {
    var name: String
    var project: StudioProjectConfig
    var steps: [String: Bool]?
    var keyframes: [StudioKeyframe]?
    var shots: [StudioShotState]?
    var final: String?
    var finalPreview: String?
    var edited: Double?
    var job: StudioJob?

    enum CodingKeys: String, CodingKey {
        case name, project, steps, keyframes, shots, final, edited, job
        case finalPreview = "final_preview"
    }
}

/// The last lines of one shot's upscale log on a Spark.
struct StudioUpscaleTail: Codable, Equatable, Sendable {
    var name: String
    var tail: [String]
}

struct StudioJobResponse: Codable, Equatable, Sendable {
    var job: StudioJob?
    var running: [StudioJob]?
    var log: String?
    var offset: Int?
    var upscale: [StudioUpscaleTail]?
    var now: Double?
}

struct StudioDeepSeekAction: Codable, Equatable, Sendable {
    var what: String?
    var ok: Bool?
    var message: String?
    var at: Double?
}

/// DeepSeek on the Sparks, which an upscale there has to share memory with.
struct StudioDeepSeek: Codable, Equatable, Sendable {
    /// running, partly, stopped or unknown.
    var state: String
    var canStart: Bool?
    var canStop: Bool?
    var blocked: String?
    var action: StudioDeepSeekAction?

    enum CodingKeys: String, CodingKey {
        case state, blocked, action
        case canStart = "can_start"
        case canStop = "can_stop"
    }
}

/// One GPU or Spark as the studio reads it; memory in GB as it reports it.
struct StudioMachineRow: Codable, Identifiable, Equatable, Sendable {
    var name: String
    var `where`: String?
    var online: Bool
    var load: Double?
    var memUsed: Double?
    var memTotal: Double?
    var activity: [String]?
    var problem: String?
    /// The deck machine id the bridge placed the row on, if it could.
    var machine: String?

    enum CodingKeys: String, CodingKey {
        case name, `where`, online, load, activity, problem, machine
        case memUsed = "mem_used"
        case memTotal = "mem_total"
    }

    var id: String { name }
}

struct StudioMachinesResponse: Codable, Equatable, Sendable {
    var rows: [StudioMachineRow]
    var deepseek: StudioDeepSeek?
    var updated: Double?
    var now: Double?
}

/// A running job as `state.studio` lists it, with the deck machines it uses.
struct StudioRunningJob: Codable, Identifiable, Equatable, Sendable {
    var id: String
    var project: String
    var label: String
    var step: String?
    var steps: [String]?
    var groups: [String]?
    var started: Double?
    var machines: [String]?
}

/// `state.studio`: whether the studio answers and what it is running.
struct StudioStatus: Codable, Equatable, Sendable {
    var online: Bool
    var problem: String?
    var updated: Double?
    var machine: String?
    var jobs: [StudioRunningJob]?
    var deepseek: StudioDeepSeek?
}

/// The studio's words for a job: "Rendering jensen-lisa shots 1,2" from its step
/// and the shots its label names.
enum StudioWords {
    static func reading(step: String?, project: String, label: String) -> String {
        let doing = step.flatMap(StudioStep.init(rawValue:))?.working ?? "Running"
        return [doing, project, shots(in: label)].compactMap { $0 }.joined(separator: " ")
    }

    /// "shot 3" or "shots 1,2" when the label names them.
    static func shots(in label: String) -> String? {
        guard let range = label.range(of: #"shots [0-9]+(,[0-9]+)*"#, options: .regularExpression) else { return nil }
        let numbers = label[range].dropFirst("shots ".count)
        return (numbers.contains(",") ? "shots " : "shot ") + numbers
    }

    /// A label that starts mid-sentence ("render shots 1,2"), capitalised to stand alone.
    static func sentence(_ value: String) -> String {
        value.prefix(1).uppercased() + value.dropFirst()
    }

    /// "1:04.2" for a time in the song.
    static func clock(_ seconds: Double) -> String {
        guard seconds.isFinite, seconds >= 0 else { return "—" }
        let minutes = Int(seconds) / 60
        return String(format: "%d:%04.1f", minutes, seconds - Double(minutes * 60))
    }

    /// "3 min 07 s" for a song's length.
    static func length(_ seconds: Double?) -> String {
        guard let seconds, seconds.isFinite, seconds >= 0 else { return "—" }
        let whole = Int(seconds.rounded())
        return whole < 60 ? "\(whole) s" : String(format: "%d min %02d s", whole / 60, whole % 60)
    }

    /// How long a job has run: "12 min", "1 h 04 min".
    static func elapsed(_ seconds: Double) -> String {
        let minutes = max(0, Int(seconds / 60))
        if minutes < 1 { return "under a minute" }
        return minutes < 60 ? "\(minutes) min" : String(format: "%d h %02d min", minutes / 60, minutes % 60)
    }
}

/// The studio's media links are paths under the owner API root. They are read only
/// through the scoped client, so a link from the server can never name another host.
enum StudioPath {
    static let name = #"[A-Za-z0-9][A-Za-z0-9_-]{0,47}"#
    /// Project-relative file paths: segments of letters, digits, dot, dash and underscore.
    static let file = #"[A-Za-z0-9._-]+(/[A-Za-z0-9._-]+)*"#

    static func validName(_ value: String) -> Bool {
        value.range(of: "^\(name)$", options: .regularExpression) != nil
    }

    /// A media link from the studio, as the client requests it, or nil when it is
    /// not one of the studio's file, thumbnail or poster routes.
    static func media(_ link: String?) -> String? {
        guard var path = link?.trimmingCharacters(in: .whitespaces), !path.isEmpty else { return nil }
        while path.hasPrefix("/") { path.removeFirst() }
        if path.hasPrefix("bridge/model-deck/") { path.removeFirst("bridge/model-deck/".count) }
        if path.hasPrefix("bridge/ownlight/") { path.removeFirst("bridge/ownlight/".count) }
        guard (try? DeckAPI.validatePath(path, method: "GET")) != nil,
              ["studio/file/", "studio/thumb/", "studio/poster/"].contains(where: path.hasPrefix) else { return nil }
        return path
    }

    /// A thumbnail of a project image, such as a singer's photo at `chars/left.png`.
    static func thumbnail(project: String, file: String?, width: Int = 480) -> String? {
        guard let file, validName(project) else { return nil }
        return media("studio/thumb/\(project)/\(file)?w=\(width)")
    }
}
