import Foundation
import Observation

/// What the Studio screen shows, read from the server's `studio/*` routes only
/// while that screen is open: the projects, the open project's detail and job log,
/// and the studio's machine rows. `state.studio` in the main poll carries the rest.
@Observable @MainActor
final class StudioMonitor {
    struct Log: Equatable {
        var jobID: String?
        var job: StudioJob?
        var text = ""
        var offset: Int?
        var upscale: [StudioUpscaleTail] = []
    }

    /// The log is kept to its last 200,000 characters, as the studio sends it.
    static let logLimit = 200_000

    private(set) var projects: [StudioProjectRow]?
    private(set) var latestJob: StudioJob?
    private(set) var running: [StudioJob] = []
    /// The studio's own problem sentence, or why the last read failed.
    private(set) var problem: String?
    /// Set when the server has no studio configured.
    private(set) var notConfigured: String?
    private(set) var details: [String: StudioProjectDetail] = [:]
    private(set) var detailProblems: [String: String] = [:]
    private(set) var machines: StudioMachinesResponse?
    private(set) var log = Log()
    private(set) var lastRead: Date?
    /// The project whose detail and log the poll reads, while its screen is open.
    var focusedProject: String? {
        didSet { if focusedProject != oldValue { log = Log() } }
    }

    private var generation = UUID()
    private var reading = false
    private var readAgain = false

    var jobRunning: Bool { latestJob?.isRunning == true || running.contains(where: \.isRunning) || log.job?.isRunning == true }
    /// Every 2 seconds while a job runs, every 10 otherwise.
    var pollInterval: Duration { jobRunning ? .seconds(2) : .seconds(10) }

    func reset() {
        generation = UUID()
        projects = nil
        latestJob = nil
        running = []
        problem = nil
        notConfigured = nil
        details = [:]
        detailProblems = [:]
        machines = nil
        log = Log()
        lastRead = nil
        focusedProject = nil
        reading = false
        readAgain = false
    }

    /// A read asked for while one runs follows it, so an action's result is never missed.
    func refresh(_ api: DeckAPI) async {
        if reading { readAgain = true; return }
        repeat {
            readAgain = false
            await readOnce(api)
        } while readAgain && !Task.isCancelled
    }

    private func readOnce(_ api: DeckAPI) async {
        let current = generation
        reading = true
        defer { if generation == current { reading = false } }
        let focus = focusedProject
        async let list = Self.read(StudioProjectsResponse.self, api, "studio/projects")
        async let rows = Self.read(StudioMachinesResponse.self, api, "studio/machines")
        async let opened: Result<StudioProjectDetail, DeckAPIError>? = focus == nil ? nil
            : await Self.read(StudioProjectDetail.self, api, "studio/projects/\(focus ?? "")")
        let (listed, machineRows, detail) = await (list, rows, opened)
        guard generation == current, !Task.isCancelled else { return }
        switch listed {
        case .success(let answer):
            projects = answer.projects
            latestJob = answer.job
            problem = answer.problem.flatMap { $0.isEmpty ? nil : $0 }
            notConfigured = nil
        case .failure(let error):
            if error.code == "studio_not_configured" { notConfigured = error.message } else { problem = error.message }
        }
        if case .success(let answer) = machineRows { machines = answer }
        if let focus, let detail {
            switch detail {
            case .success(let answer):
                details[focus] = answer
                detailProblems[focus] = nil
            case .failure(let error):
                detailProblems[focus] = error.message
            }
        }
        lastRead = Date()
        if let focus, focusedProject == focus { await readLog(api, project: focus, generation: current) }
    }

    /// Follows the open project's job: the whole recent log once, then only what
    /// it has written since, and nothing more once a finished job has been read.
    private func readLog(_ api: DeckAPI, project: String, generation current: UUID) async {
        guard let job = details[project]?.job ?? (latestJob?.project == project ? latestJob : nil) else { return }
        if log.jobID == job.id, log.job?.isRunning == false { return }
        var path = "studio/job?job=\(job.id)&project=\(project)"
        if log.jobID == job.id, let offset = log.offset { path += "&offset=\(offset)" }
        let answer = await Self.read(StudioJobResponse.self, api, path)
        guard generation == current, focusedProject == project, case .success(let read) = answer else { return }
        running = read.running ?? running
        guard let followed = read.job else { return }
        var next = log.jobID == followed.id ? log : Log(jobID: followed.id)
        next.job = followed
        next.text = String((next.text + (read.log ?? "")).suffix(Self.logLimit))
        next.offset = read.offset
        next.upscale = read.upscale ?? []
        log = next
        if followed.id == latestJob?.id { latestJob = followed }
    }

    private static func read<T: Decodable & Sendable>(_ type: T.Type, _ api: DeckAPI, _ path: String) async -> Result<T, DeckAPIError> {
        do { return .success(try await api.request(path)) }
        catch let error as DeckAPIError { return .failure(error) }
        catch { return .failure(DeckAPIError(error.localizedDescription)) }
    }

    // MARK: Actions

    private struct RunAnswer: Decodable { var job: StudioJob? }

    /// Starts the chosen steps. A refusal is thrown as the server's error so the run
    /// sheet can show it and, for a run outside the studio, offer Run anyway.
    func run(_ api: DeckAPI, project: String, steps: [String], shots: [Int], force: Bool, place: String?) async throws {
        var body: [String: JSONValue] = ["steps": .array(steps.map(JSONValue.string)),
                                         "shots": .array(shots.map { .number(Double($0)) }),
                                         "force": .bool(force)]
        if let place { body["where"] = .string(place) }
        let current = generation
        let answer: RunAnswer = try await api.request("studio/projects/\(project)/run", method: "POST", body: .object(body))
        guard generation == current else { return }
        if let job = answer.job {
            latestJob = job
            if focusedProject == project { log = Log(jobID: job.id, job: job) }
        }
        await refresh(api)
    }

    func stop(_ api: DeckAPI, job: String) async throws {
        try await api.send("studio/job/stop", body: .object(["job": .string(job)]))
        await refresh(api)
    }

    private struct Said: Decodable { var message: String? }

    /// Starts or stops DeepSeek on the Sparks and returns the studio's sentence.
    func deepSeek(_ api: DeckAPI, start: Bool) async throws -> String? {
        let answer: Said = try await api.request("studio/deepseek/\(start ? "start" : "stop")", method: "POST", body: .object([:]))
        await refresh(api)
        return answer.message
    }
}

extension DeckStore {
    /// Polls the studio while the screen that calls it is on screen.
    func watchStudio() async {
        while !Task.isCancelled, isConnected, let api {
            await studio.refresh(api)
            do { try await Task.sleep(for: studio.pollInterval) } catch { return }
        }
    }

    func refreshStudio() async {
        guard isConnected, let api else { return }
        await studio.refresh(api)
    }
}
