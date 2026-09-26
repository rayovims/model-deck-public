import SwiftUI

/// Duet Studio's projects on the studio machine: each with its picture, how far
/// its seven steps have come, its shots, length and last edit, and the job
/// running now. The studio is read only while this screen, or a project pushed
/// on it, is open: every 2 seconds while a job runs, every 10 otherwise.
struct StudioView: View {
    @Environment(DeckStore.self) private var store
    @Environment(\.scenePhase) private var scenePhase
    @State private var path: [String] = []
    @State private var openedArguments = false

    private var studio: StudioMonitor { store.studio }
    private var runningJobs: [StudioRunningJob] { store.state?.studio?.jobs ?? [] }

    var body: some View {
        NavigationStack(path: $path) {
            ScrollView {
                VStack(alignment: .leading, spacing: 22) { content }
                    .padding(.horizontal, 16).padding(.top, 4).padding(.bottom, 40)
                    .frame(maxWidth: 760, alignment: .leading)
                    .frame(maxWidth: .infinity)
            }
            .refreshable { await store.refreshStudio() }
            .background(DeckTheme.background)
            .navigationTitle("Studio")
            .screenChrome {
                ScreenChrome(title: ScreenTitlePill(title: "Studio", detail: detail, live: !runningJobs.isEmpty,
                                                    identifier: "screen-title-studio"))
            }
            .navigationDestination(for: String.self) { name in StudioProjectView(name: name) }
            .task(id: scenePhase) {
                guard scenePhase == .active else { return }
                await store.watchStudio()
            }
            .onAppear(perform: openFromArguments)
        }
    }

    private var detail: String? {
        if !runningJobs.isEmpty { return DeckFormat.count(runningJobs.count, "job running", "jobs running") }
        return studio.projects.map { DeckFormat.count($0.count, "project", "projects") }
    }

    @ViewBuilder private var content: some View {
        if let message = studio.notConfigured {
            EmptyState(title: "Studio not set up",
                       message: message.isEmpty ? "This server has no Duet Studio. Add a studio entry to the server’s config.json to make duet videos here." : message,
                       symbol: "film.stack")
        } else if let projects = studio.projects {
            if let problem = studioProblem { TaskProblemLine(problem) }
            if !runningJobs.isEmpty { running }
            projectList(projects)
            // As on the web, the studio's machines sit under every Studio page, not only a project.
            StudioMachinesSection()
        } else if let problem = studioProblem {
            TaskProblemLine(problem)
            EmptyState(title: "Studio unavailable",
                       message: "\(Brand.name) could not read Duet Studio. Check that the studio machine is awake and Duet Studio is running, then pull to refresh.",
                       symbol: "film.stack")
        } else {
            HStack(spacing: 10) {
                ProgressView().controlSize(.small)
                Text("Reading Duet Studio").font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
            }
            .padding(.horizontal, 4)
        }
    }

    private var studioProblem: String? {
        if let status = store.state?.studio, !status.online, let problem = status.problem, !problem.isEmpty { return problem }
        return studio.problem
    }

    private var running: some View {
        VStack(alignment: .leading, spacing: 8) {
            ScreenSection("Running now", detail: DeckFormat.count(runningJobs.count, "job", "jobs"))
            DeckGroup {
                ForEach(Array(runningJobs.enumerated()), id: \.element.id) { offset, job in
                    NavigationLink(value: job.project) {
                        DeckRow(StudioWords.reading(step: job.step, project: job.project, label: job.label),
                                detail: jobDetail(job), mark: .answering, divider: offset < runningJobs.count - 1)
                    }
                    .buttonStyle(.deckPressedRow)
                    .accessibilityIdentifier("studio-job-\(job.id)")
                }
            }
        }
    }

    private func jobDetail(_ job: StudioRunningJob) -> String {
        let since = job.started.map { ", running " + StudioWords.elapsed((store.state?.serverTime ?? Date().timeIntervalSince1970) - $0) } ?? ""
        return StudioWords.sentence(job.label) + since
    }

    private func projectList(_ projects: [StudioProjectRow]) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            ScreenSection("Projects", detail: DeckFormat.count(projects.count, "project", "projects"))
            DeckGroup {
                if projects.isEmpty {
                    Text("No projects on Duet Studio yet. Create one in Duet Studio on the studio machine; it appears here.")
                        .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                        .fixedSize(horizontal: false, vertical: true)
                        .padding(.horizontal, 16).padding(.vertical, 14)
                }
                ForEach(Array(projects.enumerated()), id: \.element.id) { offset, project in
                    NavigationLink(value: project.name) {
                        StudioProjectRowView(project: project, runningStep: runningJobs.first { $0.project == project.name }?.step)
                    }
                    .buttonStyle(.deckPressedRow)
                    .accessibilityIdentifier("studio-project-\(project.name)")
                    if offset < projects.count - 1 { DeckRule(inset: 112) }
                }
            }
        }
    }

    /// `--studio <name>` opens a project beside `--tab studio`, for screenshots.
    private func openFromArguments() {
        #if DEBUG
        guard !openedArguments else { return }
        openedArguments = true
        let arguments = ProcessInfo.processInfo.arguments
        if let position = arguments.firstIndex(of: "--studio"), position + 1 < arguments.count {
            path = [arguments[position + 1]]
        }
        #endif
    }
}

/// One project: its picture, its name and the studio's status, the seven steps as
/// marks, and its shots, length and last edit.
private struct StudioProjectRowView: View {
    @Environment(\.dynamicTypeSize) private var typeSize
    let project: StudioProjectRow
    let runningStep: String?

    var body: some View {
        HStack(alignment: .top, spacing: 12) {
            StudioImage(path: StudioPath.media(project.thumb))
                .frame(width: typeSize.isAccessibilitySize ? 64 : 84, height: typeSize.isAccessibilitySize ? 36 : 47)
                .clipShape(RoundedRectangle(cornerRadius: 8, style: .continuous))
            VStack(alignment: .leading, spacing: 5) {
                Text(project.name).font(.deck(.callout, .semibold)).foregroundStyle(DeckTheme.text)
                    .fixedSize(horizontal: false, vertical: true)
                if let error = project.error, !error.isEmpty {
                    Text(error).font(.deck(.footnote)).foregroundStyle(DeckTheme.error)
                        .fixedSize(horizontal: false, vertical: true)
                } else {
                    Text(project.status ?? "—").font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                        .fixedSize(horizontal: false, vertical: true)
                    StudioStepMarks(steps: project.steps ?? [:], running: runningStep)
                    ReadingLine.text(meta, .footnote).fixedSize(horizontal: false, vertical: true)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            Image(systemName: "chevron.right").font(.system(size: 13, weight: .medium))
                .foregroundStyle(DeckTheme.muted).accessibilityHidden(true)
                .padding(.top, 4)
        }
        .padding(.horizontal, 16).padding(.vertical, 12)
        .frame(minHeight: 44)
        .contentShape(Rectangle())
        .accessibilityElement(children: .combine)
    }

    private var meta: String {
        let shots = project.shots.map { DeckFormat.count($0, "shot", "shots") } ?? "— shots"
        let edited = project.edited.map { "edited " + DeckFormat.recency($0) } ?? "edited —"
        return [shots, StudioWords.length(project.seconds), edited].joined(separator: ", ")
    }
}

/// The seven steps in order as state marks: solid when done, the signal mark for
/// the step running now, an open ring for one still to do.
struct StudioStepMarks: View {
    let steps: [String: Bool]
    let running: String?

    var body: some View {
        HStack(spacing: 5) {
            ForEach(StudioStep.allCases) { step in
                StateMark(step.rawValue == running ? .answering : steps[step.rawValue] == true ? .live : .idle)
            }
        }
        .frame(minHeight: 12)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(spoken)
    }

    private var spoken: String {
        let done = StudioStep.allCases.filter { steps[$0.rawValue] == true }
        var words = "\(done.count) of 7 steps done"
        if let step = running.flatMap(StudioStep.init(rawValue:)) { words += ", \(step.title.lowercased()) running" }
        return words
    }
}
