import AVFoundation
import UIKit

/// The offline demo's Duet Studio: two projects, one finished with its final video
/// and one upscaling on the Sparks, answering the `studio/*` routes with the
/// server's shapes and refusal texts. Jobs move on the clock; nothing runs.
struct DemoStudio {
    struct Project {
        var name: String
        var edited: Double
        var config: StudioProjectConfig
        var steps: Set<StudioStep>
        var keyframes: Set<Int>
        var rendered: Set<Int>
        var upscaled: Set<Int>
        var seeds: [Int: Int]

        var shotCount: Int { config.shots?.count ?? 0 }
        var seconds: Double { config.shots?.last?.end ?? 0 }
        var hasFinal: Bool { steps.contains(.assemble) }
    }

    struct Job {
        var record: StudioJob
        var plan: [StudioStep]
        var shots: [Int]
        var stepSeconds: Double
        /// The seeded upscale keeps running until it is stopped.
        var endless: Bool
    }

    static let pcID = "dual-5090"
    static let sparkIDs = ["head", "worker"]

    private(set) var projects: [Project]
    private(set) var jobs: [Job]
    private var deepSeekRunning = false
    private var deepSeekAction: StudioDeepSeekAction?
    private var nextJob = 1

    init(now: Double) {
        func plan(_ count: Int, camera: [String]) -> [StudioShotPlan] {
            (0..<count).map { index in
                StudioShotPlan(start: Double(index) * 7.2, end: Double(index + 1) * 7.2, camera: camera[index % camera.count],
                               action: index % 2 == 0 ? "They trade the chorus line, turning to each other on the last word." : nil,
                               motionPrompt: nil)
            }
        }
        let cameras = ["Medium two-shot from the waist up, both facing the camera",
                       "Medium close-up from the chest up, standing shoulder to shoulder, both facing the camera",
                       "Medium-wide shot from the knees up, both facing the camera"]
        let lights = Project(
            name: "harbour-lights", edited: now - 1_900,
            config: StudioProjectConfig(
                song: "song.wav",
                characters: ["left": StudioCharacter(photo: "chars/left.png", describe: "A woman in her thirties with short dark hair and a green bomber jacket.", voice: "", semitones: 0),
                             "right": StudioCharacter(photo: "chars/right.png", describe: "A man in his forties with a grey beard, a denim shirt and round glasses.", voice: "chars/voice_right.wav", semitones: -2)],
                scene: "A wooden pier at dusk, string lights overhead, a vintage condenser microphone on a stand between them.",
                motionPrompt: "Two people sing a slow duet into the microphone, faces toward the camera, clear mouth movements, gentle swaying.",
                videoSize: [1280, 720], keyframeSize: [1792, 1008], keyframeSteps: 40, keyframeCfg: 4, renderSteps: 8, audioCfg: 2,
                shots: plan(6, camera: cameras)),
            steps: [.stems, .split, .voices, .keyframes, .render], keyframes: Set(1...6), rendered: Set(1...6), upscaled: [1, 2],
            seeds: [1: 40_113, 2: 40_114, 3: 52_870, 4: 40_116, 5: 40_117, 6: 61_004])
        let boats = Project(
            name: "paper-boats", edited: now - 86_400 * 2,
            config: StudioProjectConfig(
                song: "song.wav",
                characters: ["left": StudioCharacter(photo: "chars/left.png", describe: "A young man with curly red hair and a yellow raincoat.", voice: "", semitones: 0),
                             "right": StudioCharacter(photo: "chars/right.png", describe: "A woman with long black braids and a white knit sweater.", voice: "", semitones: 0)],
                scene: "Seamless bright orange studio backdrop, a vintage silver condenser microphone hangs from above between them.",
                motionPrompt: "Two people sing a playful pop duet into the hanging microphone, lively hand gestures, slight dancing.",
                videoSize: [1280, 720], keyframeSize: [1792, 1008], keyframeSteps: 40, keyframeCfg: 4, renderSteps: 8, audioCfg: 2,
                shots: plan(4, camera: cameras)),
            steps: Set(StudioStep.allCases), keyframes: Set(1...4), rendered: Set(1...4), upscaled: Set(1...4),
            seeds: [1: 7_001, 2: 7_002, 3: 7_003, 4: 7_004])
        projects = [lights, boats]
        jobs = [Job(record: StudioJob(id: Self.jobID(now - 840, 0), project: "harbour-lights", label: "upscale shots 3,4 on the Sparks",
                                      state: "running", current: "upscale", started: now - 840, steps: ["upscale"], groups: ["sparks"]),
                    plan: [.upscale], shots: [3, 4], stepSeconds: 3, endless: true)]
    }

    private static func jobID(_ time: Double, _ serial: Int) -> String {
        let format = DateFormatter()
        format.locale = Locale(identifier: "en_US_POSIX")
        format.timeZone = TimeZone(identifier: "UTC")
        format.dateFormat = "yyyyMMdd-HHmmss"
        return format.string(from: Date(timeIntervalSince1970: time)) + (serial > 0 ? "-\(serial)" : "")
    }

    // MARK: Clock

    /// Finishes the steps whose time has passed and marks their files done.
    mutating func advance(_ now: Double) {
        for index in jobs.indices where jobs[index].record.isRunning && !jobs[index].endless {
            let job = jobs[index]
            let passed = Int(max(0, now - (job.record.started ?? now)) / job.stepSeconds)
            guard let project = projects.firstIndex(where: { $0.name == job.record.project }) else { continue }
            for step in job.plan.prefix(passed) { complete(step, shots: job.shots, in: project) }
            if passed >= job.plan.count {
                jobs[index].record.state = "done"
                jobs[index].record.current = nil
                jobs[index].record.exitCode = 0
                jobs[index].record.ended = (job.record.started ?? now) + Double(job.plan.count) * job.stepSeconds
                projects[project].edited = now
            } else {
                jobs[index].record.current = job.plan[passed].rawValue
            }
        }
    }

    private mutating func complete(_ step: StudioStep, shots: [Int], in index: Int) {
        let picked = shots.isEmpty ? Array(1...max(1, projects[index].shotCount)) : shots
        switch step {
        case .keyframes: projects[index].keyframes.formUnion(picked)
        case .render: projects[index].rendered.formUnion(picked)
        case .upscale: projects[index].upscaled.formUnion(picked)
        default: break
        }
        let project = projects[index]
        let all = Set(1...max(1, project.shotCount))
        let done: Bool
        switch step {
        case .keyframes: done = project.keyframes.isSuperset(of: all)
        case .render: done = project.rendered.isSuperset(of: all)
        case .upscale: done = project.upscaled.isSuperset(of: all)
        default: done = true
        }
        if done { projects[index].steps.insert(step) }
    }

    var running: [Job] { jobs.filter { $0.record.isRunning } }

    // MARK: Routes

    mutating func respond(method: String, route: URLComponents, payload: [String: JSONValue], now: Double, pcAwake: Bool) throws -> Data {
        advance(now)
        guard pcAwake else {
            throw DeckAPIError("Duet Studio on Dual 5090 did not answer. Wake the PC in Machines, then refresh.", statusCode: 503, code: "studio_unavailable")
        }
        let segments = route.path.split(separator: "/").map(String.init)
        let query = Dictionary((route.queryItems ?? []).map { ($0.name, $0.value ?? "") }, uniquingKeysWith: { _, last in last })
        switch (method, segments.count, segments.count > 1 ? segments[1] : "") {
        case ("GET", 2, "projects"):
            return try encode(StudioProjectsResponse(projects: projects.map(row), job: jobs.last?.record, problem: nil))
        case ("GET", 3, "projects"):
            return try encode(detail(try project(segments[2])))
        case ("POST", 4, "projects") where segments[3] == "run":
            return try encode(run(try project(segments[2]), payload: payload, now: now))
        case ("GET", 2, "job"):
            return try encode(jobLog(query: query, now: now))
        case ("POST", 3, "job") where segments[2] == "stop":
            return try encode(stop(payload["job"]?.string, now: now))
        case ("GET", 2, "machines"):
            return try encode(machines(now: now, pcAwake: pcAwake))
        case ("POST", 3, "deepseek"):
            return try encode(deepSeek(segments[2], now: now))
        default:
            throw DeckAPIError("This operation is not included in the offline demo.", statusCode: 404, code: "not_found")
        }
    }

    private func encode<T: Encodable>(_ value: T) throws -> Data { try JSONEncoder().encode(value) }

    private func refused(_ message: String) -> DeckAPIError { DeckAPIError(message, statusCode: 409, code: "studio_refused") }

    private func project(_ name: String) throws -> Project {
        guard let found = projects.first(where: { $0.name == name }) else {
            throw DeckAPIError("There is no project named \(name) on Duet Studio.", statusCode: 404, code: "not_found")
        }
        return found
    }

    private func count(_ shots: Set<Int>, of project: Project) -> String { "\(shots.count) of \(project.shotCount) shots" }

    private func status(_ project: Project) -> String {
        if project.hasFinal { return "Final video" }
        if !project.upscaled.isEmpty { return "Upscaled " + count(project.upscaled, of: project) }
        if !project.rendered.isEmpty { return "Rendered " + count(project.rendered, of: project) }
        if !project.keyframes.isEmpty { return "Keyframes " + count(project.keyframes, of: project) }
        if project.steps.contains(.voices) { return "Voices ready" }
        return "Not started"
    }

    private func steps(_ project: Project) -> [String: Bool] {
        Dictionary(uniqueKeysWithValues: StudioStep.allCases.map { ($0.rawValue, project.steps.contains($0)) })
    }

    private static func shotFile(_ shot: Int) -> String { String(format: "shot%02d", shot) }

    private func row(_ project: Project) -> StudioProjectRow {
        StudioProjectRow(name: project.name, edited: project.edited, seconds: project.seconds, shots: project.shotCount,
                         steps: steps(project), rendered: project.rendered.count, upscaled: project.upscaled.count,
                         status: status(project),
                         thumb: project.hasFinal ? "studio/poster/\(project.name)" : "studio/thumb/\(project.name)/keyframes/shot01.png?w=480",
                         final: project.hasFinal ? "\(project.name)_final.mp4" : nil)
    }

    private func detail(_ project: Project) -> StudioProjectDetail {
        let shots = project.config.shots ?? []
        return StudioProjectDetail(
            name: project.name, project: project.config, steps: steps(project),
            keyframes: project.keyframes.sorted().map {
                StudioKeyframe(shot: $0, url: "studio/file/\(project.name)/keyframes/\(Self.shotFile($0)).png", seed: project.seeds[$0])
            },
            shots: shots.enumerated().map { index, plan in
                let shot = index + 1
                return StudioShotState(shot: shot, start: plan.start, end: plan.end,
                                       preview: project.rendered.contains(shot) ? "studio/file/\(project.name)/shots/\(Self.shotFile(shot)).mp4" : nil,
                                       rendered: project.rendered.contains(shot), upscaled: project.upscaled.contains(shot))
            },
            final: project.hasFinal ? "studio/file/\(project.name)/\(project.name)_final.mp4" : nil,
            finalPreview: project.hasFinal ? "studio/poster/\(project.name)" : nil,
            edited: project.edited,
            job: jobs.last { $0.record.project == project.name }?.record)
    }

    private struct RunAnswer: Encodable { var ok = true; var job: StudioJob }

    private mutating func run(_ project: Project, payload: [String: JSONValue], now: Double) throws -> RunAnswer {
        let names = payload["steps"]?.array?.compactMap(\.string) ?? []
        let shots = (payload["shots"]?.array ?? []).compactMap { $0.number.map { Int($0) } }
        let place = payload["where"]?.string ?? "5090s"
        guard !names.isEmpty, names.count == Set(names).count else {
            throw DeckAPIError("Choose at least one step to run.", statusCode: 400, code: "invalid_request")
        }
        if let bad = shots.first(where: { !(1...project.shotCount).contains($0) }) {
            throw refused("Shot \(bad) does not exist; this project has shots 1 to \(project.shotCount).")
        }
        let plan: [StudioStep]
        if names == ["remaining"] {
            plan = StudioStep.allCases.filter { !project.steps.contains($0) }
            guard !plan.isEmpty else { throw refused("Every step is already done. Run a single step to redo it.") }
        } else {
            if let unknown = names.first(where: { StudioStep(rawValue: $0) == nil }) {
                throw DeckAPIError("Unknown step \(unknown).", statusCode: 400, code: "invalid_request")
            }
            plan = StudioStep.allCases.filter { names.contains($0.rawValue) }
        }
        let sparks = plan.contains(.upscale) && place != "5090s"
        let groups = sparks ? (plan == [.upscale] && place == "sparks" ? ["sparks"] : ["5090s", "sparks"]) : ["5090s"]
        if let other = running.first(where: { !Set($0.record.groups ?? []).isDisjoint(with: groups) }) {
            let shared = Set(other.record.groups ?? []).intersection(groups).contains("5090s") ? "the 5090s" : "the Sparks"
            throw refused("Another job is using \(shared) (\(other.record.label) on \(other.record.project)). One job runs at a time on the 5090s and one on the Sparks; wait for it to finish or stop it first.")
        }
        let perShot = plan.contains { $0.perShot } && !shots.isEmpty ? " shots " + shots.map(String.init).joined(separator: ",") : ""
        let label = names == ["remaining"] ? "remaining steps: " + plan.map(\.rawValue).joined(separator: ", ")
            : plan.map(\.rawValue).joined(separator: ", ") + perShot + (sparks ? (place == "sparks" ? " on the Sparks" : " on all four") : "")
        let job = Job(record: StudioJob(id: Self.jobID(now, nextJob), project: project.name, label: label, state: "running",
                                        current: plan.first?.rawValue, started: now, steps: plan.map(\.rawValue), groups: groups),
                      plan: plan, shots: shots, stepSeconds: 4, endless: false)
        nextJob += 1
        jobs.append(job)
        return RunAnswer(job: job.record)
    }

    private struct Done: Encodable { var ok = true }

    private mutating func stop(_ id: String?, now: Double) throws -> Done {
        guard let index = jobs.firstIndex(where: { $0.record.id == id }), jobs[index].record.isRunning else {
            throw refused("That job is not running any more. Reload the page to see the current jobs.")
        }
        jobs[index].record.state = "stopped"
        jobs[index].record.ended = now
        jobs[index].record.current = nil
        var note = "Stopped from Duet Studio."
        if jobs[index].record.groups?.contains("5090s") == true {
            note += " A render or keyframe prompt already sent to ComfyUI keeps running there until it finishes; its result is not saved."
        }
        if jobs[index].record.groups?.contains("sparks") == true {
            note += " Upscales this job started on the Sparks are being stopped and their job files deleted."
        }
        jobs[index].record.note = note
        return Done()
    }

    /// The log a job has written by `now`: the command, then a line per step or,
    /// for the seeded upscale, a batch line every three seconds.
    private func lines(_ job: Job, now: Double) -> [String] {
        let started = job.record.started ?? now
        let until = job.record.ended ?? now
        let shots = job.shots.map(String.init).joined(separator: ",")
        if job.endless {
            var lines = ["$ spark_upscale.py \(job.record.project) --shots \(shots) --machines head,worker",
                         "shot 3: Phase 1: encoded 173 frames on Spark 1", "shot 4: Phase 1: encoded 173 frames on Spark 2"]
            let batches = Int(max(0, until - started) / job.stepSeconds)
            lines += (0..<batches).map { "shot \($0 % 2 == 0 ? 3 : 4): Phase 2: batch \($0 / 2 % 16 + 1) of 16" }
            if job.record.state == "stopped" { lines.append("[stopped]") }
            return lines
        }
        var lines: [String] = []
        let passed = Int(max(0, until - started) / job.stepSeconds)
        for (index, step) in job.plan.enumerated() where index <= passed {
            lines.append("$ duet.py \(job.record.project) \(step.rawValue)" + (step.perShot && !shots.isEmpty ? " --shots \(shots)" : ""))
            if index < passed {
                lines.append("\(step.title): done")
                lines.append("[exit code 0 after \(step.rawValue)]")
            } else if job.record.isRunning {
                lines.append("\(step.title): working")
            }
        }
        return lines
    }

    private func jobLog(query: [String: String], now: Double) throws -> StudioJobResponse {
        let running = self.running
        let chosen = jobs.last { $0.record.id == query["job"] }
            ?? running.last { $0.record.project == query["project"] }
            ?? running.last ?? jobs.last
        guard let chosen else { return StudioJobResponse(job: nil, running: [], log: nil, offset: nil, upscale: nil, now: now) }
        let text = lines(chosen, now: now).map { $0 + "\n" }.joined()
        let bytes = Array(text.utf8)
        var offset = query["job"] == chosen.record.id ? query["offset"].flatMap(Int.init) ?? -1 : -1
        if offset < 0 || offset > bytes.count { offset = max(0, bytes.count - 200_000) }
        let upscale = chosen.record.isRunning && chosen.record.current == "upscale"
            ? chosen.shots.map { StudioUpscaleTail(name: "\(Self.shotFile($0)).log", tail: ["Phase 2: upscaling", "batch \(Int(now) / 7 % 16 + 1) of 16", "4.1 s per frame"]) }
            : []
        return StudioJobResponse(job: chosen.record, running: running.map(\.record),
                                 log: String(decoding: bytes[offset...], as: UTF8.self), offset: bytes.count, upscale: upscale, now: now)
    }

    // MARK: Machines

    private var sparkUpscale: Job? { running.first { $0.record.groups?.contains("sparks") == true } }
    private var gpuJob: Job? { running.first { $0.record.groups?.contains("5090s") == true } }

    var deepSeek: StudioDeepSeek {
        let blocked = sparkUpscale.map { job in
            "Start is not available while Spark 1 upscales \(job.record.project) shot \(job.shots.first.map(String.init) ?? "")."
        } ?? ""
        return StudioDeepSeek(state: deepSeekRunning ? "running" : "stopped", canStart: !deepSeekRunning && blocked.isEmpty,
                              canStop: deepSeekRunning, blocked: blocked, action: deepSeekAction)
    }

    func machines(now: Double, pcAwake: Bool) -> StudioMachinesResponse {
        let studioLine = gpuJob.map { "Duet Studio job: \($0.record.label) on \($0.record.project), step \($0.record.current ?? "starting")" }
        let gpus = (0..<2).map { gpu in
            StudioMachineRow(name: "5090 GPU\(gpu)", where: "PC, RTX 5090", online: pcAwake,
                             load: pcAwake ? (gpuJob == nil ? [3, 0][gpu] : [99, 97][gpu]) : nil,
                             memUsed: pcAwake ? (gpuJob == nil ? [2.1, 0.4][gpu] : [25.4, 24.9][gpu]) : nil, memTotal: pcAwake ? 31.8 : nil,
                             activity: pcAwake ? [studioLine, "ComfyUI :\(8188 + gpu): \(gpuJob == nil ? 0 : 1) running, 0 queued"].compactMap { $0 } : [],
                             problem: pcAwake ? "" : "The PC is not answering. Wake it in Machines.", machine: Self.pcID)
        }
        let sparks = Self.sparkIDs.enumerated().map { index, id in
            var activity: [String] = []
            if let job = sparkUpscale {
                activity.append("Duet Studio job: \(job.record.label) on \(job.record.project)")
                let shot = job.shots[index % job.shots.count]
                activity.append("SeedVR2 upscale \(job.record.project) shot \(shot) (Duet Studio), Phase 2: batch \(Int(now) / 7 % 16 + 1) of 16, \(StudioWords.elapsed(now - (job.record.started ?? now)))")
            }
            activity.append(deepSeekRunning ? "DeepSeek running: serving" : "DeepSeek not running")
            let busy = sparkUpscale != nil || deepSeekRunning
            return StudioMachineRow(name: "Spark \(index + 1)", where: "DGX Spark", online: true, load: busy ? [97, 94][index] : [3, 1][index],
                                    memUsed: busy ? [71.3, 68.8][index] : [12.1, 6.4][index], memTotal: 119.7,
                                    activity: activity, problem: "", machine: id)
        }
        return StudioMachinesResponse(rows: gpus + sparks, deepseek: deepSeek, updated: now - 4, now: now)
    }

    private struct Message: Encodable { var ok = true; var message: String }

    private mutating func deepSeek(_ action: String, now: Double) throws -> Message {
        switch action {
        case "start":
            if let job = sparkUpscale {
                throw refused("A Duet Studio upscale is running on the Sparks (\(job.record.label) on \(job.record.project)). DeepSeek needs about 100 GB on each Spark and cannot run alongside it. Wait for the job to finish, then start DeepSeek.")
            }
            guard !deepSeekRunning else { throw refused("DeepSeek is already running on both Sparks.") }
            deepSeekRunning = true
        case "stop":
            guard deepSeekRunning else { throw refused("DeepSeek is not running on either Spark; there is nothing to stop.") }
            deepSeekRunning = false
        default:
            throw DeckAPIError("This operation is not included in the offline demo.", statusCode: 404, code: "not_found")
        }
        let message = action == "start" ? "DeepSeek is starting on both Sparks." : "DeepSeek stopped on both Sparks."
        deepSeekAction = StudioDeepSeekAction(what: action, ok: true, message: message, at: now)
        return Message(message: message)
    }

    /// `state.studio` as the server reports it, and the activity lines it adds to the machines.
    func status(now: Double, pcAwake: Bool) -> StudioStatus {
        StudioStatus(online: pcAwake, problem: pcAwake ? "" : "Duet Studio on Dual 5090 did not answer. Wake the PC in Machines, then refresh.",
                     updated: now - 4, machine: Self.pcID,
                     jobs: running.map { job in
                         StudioRunningJob(id: job.record.id, project: job.record.project, label: job.record.label, step: job.record.current,
                                          steps: job.record.steps, groups: job.record.groups, started: job.record.started,
                                          machines: job.record.groups?.contains("sparks") == true ? Self.sparkIDs : [Self.pcID])
                     },
                     deepseek: deepSeek)
    }

    /// Each studio row's activity, by deck machine id; a GPU row's lines carry its name.
    func activity(now: Double, pcAwake: Bool) -> [String: [String]] {
        var lines: [String: [String]] = [:]
        for row in machines(now: now, pcAwake: pcAwake).rows {
            guard let machine = row.machine else { continue }
            let prefix = machine == Self.pcID ? row.name + ": " : ""
            lines[machine, default: []] += (row.activity ?? []).map { prefix + $0 }
        }
        return lines
    }

    func hasProject(_ name: String) -> Bool { projects.contains { $0.name == name } }
}

/// The demo's pictures and clips, drawn on the device: flat grounds and two plain
/// figures, labelled with what they stand for, so nothing reads as a real render.
enum DemoStudioMedia {
    private static let grounds: [UIColor] = [UIColor(red: 0.42, green: 0.30, blue: 0.22, alpha: 1),
                                             UIColor(red: 0.24, green: 0.30, blue: 0.34, alpha: 1),
                                             UIColor(red: 0.50, green: 0.36, blue: 0.18, alpha: 1),
                                             UIColor(red: 0.28, green: 0.26, blue: 0.32, alpha: 1)]

    static func image(caption: String, tone: Int, singers: Int = 2, size: CGSize = CGSize(width: 480, height: 270)) -> Data {
        let format = UIGraphicsImageRendererFormat()
        format.scale = 1
        return UIGraphicsImageRenderer(size: size, format: format).jpegData(withCompressionQuality: 0.8) { context in
            draw(in: context.cgContext, size: size, tone: tone, singers: singers, sway: 0)
            let attributes: [NSAttributedString.Key: Any] = [.font: UIFont.systemFont(ofSize: size.height * 0.07, weight: .medium),
                                                             .foregroundColor: UIColor(white: 0.93, alpha: 0.9)]
            (caption as NSString).draw(at: CGPoint(x: size.height * 0.06, y: size.height * 0.86), withAttributes: attributes)
        }
    }

    private static func draw(in context: CGContext, size: CGSize, tone: Int, singers: Int, sway: CGFloat) {
        context.setFillColor(grounds[abs(tone) % grounds.count].cgColor)
        context.fill(CGRect(origin: .zero, size: size))
        context.setFillColor(UIColor(white: 0.9, alpha: 0.85).cgColor)
        let unit = size.height / 10
        for index in 0..<singers {
            let centre = singers == 1 ? size.width / 2 : size.width * (index == 0 ? 0.36 : 0.64)
            let x = centre + sway * unit * (index == 0 ? 1 : -1)
            context.fillEllipse(in: CGRect(x: x - unit * 0.9, y: unit * 2.2, width: unit * 1.8, height: unit * 1.8))
            context.fill(CGRect(x: x - unit * 1.4, y: unit * 4.4, width: unit * 2.8, height: unit * 5.6))
        }
    }

    /// A two-second clip whose figures sway, encoded as H.264 in an MP4.
    static func video(tone: Int) async throws -> Data {
        let url = FileManager.default.temporaryDirectory.appendingPathComponent("demo-studio-\(UUID().uuidString).mp4")
        defer { try? FileManager.default.removeItem(at: url) }
        let size = CGSize(width: 320, height: 180)
        let writer = try AVAssetWriter(outputURL: url, fileType: .mp4)
        let input = AVAssetWriterInput(mediaType: .video, outputSettings: [AVVideoCodecKey: AVVideoCodecType.h264,
                                                                          AVVideoWidthKey: Int(size.width), AVVideoHeightKey: Int(size.height)])
        input.expectsMediaDataInRealTime = false
        let adaptor = AVAssetWriterInputPixelBufferAdaptor(assetWriterInput: input, sourcePixelBufferAttributes: [
            kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32BGRA,
            kCVPixelBufferWidthKey as String: Int(size.width), kCVPixelBufferHeightKey as String: Int(size.height)])
        writer.add(input)
        guard writer.startWriting() else { throw DeckAPIError("The demo could not make its preview clip.") }
        writer.startSession(atSourceTime: .zero)
        let frames = 24
        for frame in 0..<frames {
            while !input.isReadyForMoreMediaData { try await Task.sleep(for: .milliseconds(5)) }
            guard let pool = adaptor.pixelBufferPool else { throw DeckAPIError("The demo could not make its preview clip.") }
            var made: CVPixelBuffer?
            CVPixelBufferPoolCreatePixelBuffer(nil, pool, &made)
            guard let buffer = made else { throw DeckAPIError("The demo could not make its preview clip.") }
            CVPixelBufferLockBaseAddress(buffer, [])
            if let context = CGContext(data: CVPixelBufferGetBaseAddress(buffer), width: Int(size.width), height: Int(size.height),
                                       bitsPerComponent: 8, bytesPerRow: CVPixelBufferGetBytesPerRow(buffer),
                                       space: CGColorSpaceCreateDeviceRGB(),
                                       bitmapInfo: CGImageAlphaInfo.premultipliedFirst.rawValue | CGBitmapInfo.byteOrder32Little.rawValue) {
                // A bitmap context starts at the bottom left; the figures are drawn from the top.
                context.translateBy(x: 0, y: size.height)
                context.scaleBy(x: 1, y: -1)
                draw(in: context, size: size, tone: tone, singers: 2, sway: sin(CGFloat(frame) / CGFloat(frames) * 2 * .pi) * 0.3)
            }
            CVPixelBufferUnlockBaseAddress(buffer, [])
            adaptor.append(buffer, withPresentationTime: CMTime(value: CMTimeValue(frame), timescale: 12))
        }
        input.markAsFinished()
        await writer.finishWriting()
        guard writer.status == .completed else { throw DeckAPIError("The demo could not make its preview clip.") }
        return try Data(contentsOf: url)
    }
}
