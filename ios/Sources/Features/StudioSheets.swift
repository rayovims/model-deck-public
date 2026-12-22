import SwiftUI

/// Chooses what Duet Studio runs next on a project: the remaining steps, or chosen
/// steps with the shots they apply to and where an upscale runs. A refusal shows
/// here as the studio words it; one for duet.py running outside the studio can be
/// overridden with Run anyway.
struct StudioRunSheet: View {
    @Environment(DeckStore.self) private var store
    @Environment(\.dismiss) private var dismiss
    let detail: StudioProjectDetail

    enum Mode: Hashable { case remaining, chosen }

    @State private var mode: Mode = .remaining
    @State private var chosen: Set<StudioStep> = []
    @State private var everyShot = true
    @State private var shots: Set<Int> = []
    @State private var place = "5090s"
    @State private var starting = false
    @State private var problem: String?
    @State private var outside = false

    private var shotCount: Int { detail.shots?.count ?? detail.project.shots?.count ?? 0 }
    private var remaining: [StudioStep] { StudioStep.allCases.filter { detail.steps?[$0.rawValue] != true } }
    private var steps: [String] { mode == .remaining ? ["remaining"] : StudioStep.allCases.filter(chosen.contains).map(\.rawValue) }
    private var usesShots: Bool { mode == .chosen && chosen.contains { $0.perShot } }
    private var pickedShots: [Int] { usesShots && !everyShot ? shots.sorted() : [] }
    private var canRun: Bool {
        guard !starting, store.isReachable, !steps.isEmpty else { return false }
        if mode == .remaining { return !remaining.isEmpty }
        return !(usesShots && !everyShot && shots.isEmpty)
    }

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    VStack(alignment: .leading, spacing: 6) {
                        if store.isDemo { LibraryDemoLabel() }
                        Text("Duet Studio runs one job at a time on the 5090s and one on the Sparks. A step already done runs again when you choose it.")
                            .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    .listRowBackground(Color.clear)
                    .listRowInsets(EdgeInsets(top: 4, leading: 4, bottom: 4, trailing: 4))
                }
                Section {
                    DeckSegments(selection: $mode, options: [(Mode.remaining, "Remaining steps"), (Mode.chosen, "Choose steps")],
                                 identifier: "studio-run-mode")
                        .listRowBackground(Color.clear)
                        .listRowInsets(EdgeInsets(top: 0, leading: 0, bottom: 0, trailing: 0))
                }
                if mode == .remaining {
                    Section {
                        if remaining.isEmpty {
                            Text("Every step is done. Choose steps to run one again.")
                                .font(.deck(.body)).foregroundStyle(DeckTheme.muted)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                        ForEach(remaining) { step in
                            VStack(alignment: .leading, spacing: 2) {
                                Text(step.title).font(.deck(.body)).foregroundStyle(DeckTheme.text)
                                Text(step.note).font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                                    .fixedSize(horizontal: false, vertical: true)
                            }
                            .padding(.vertical, 2)
                        }
                    } header: {
                        header("Runs in order")
                    }
                    .studioPanel()
                } else {
                    Section {
                        ForEach(StudioStep.allCases) { step in
                            Toggle(isOn: Binding(get: { chosen.contains(step) },
                                                 set: { if $0 { chosen.insert(step) } else { chosen.remove(step) } })) {
                                VStack(alignment: .leading, spacing: 2) {
                                    Text(step.title).font(.deck(.body)).foregroundStyle(DeckTheme.text)
                                    Text((detail.steps?[step.rawValue] == true ? "Done. " : "") + step.note)
                                        .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                                        .fixedSize(horizontal: false, vertical: true)
                                }
                            }
                            .toggleStyle(DeckToggleStyle())
                            .frame(minHeight: 44)
                            .accessibilityIdentifier("studio-run-step-\(step.rawValue)")
                        }
                    } header: {
                        header("Steps")
                    }
                    .studioPanel()
                    if usesShots { shotSection }
                    if chosen.contains(.upscale) {
                        Section {
                            DeckSegments(selection: $place, options: [("5090s", "5090s"), ("sparks", "Sparks"), ("all", "All four")],
                                         identifier: "studio-run-where")
                                .listRowBackground(Color.clear)
                                .listRowInsets(EdgeInsets(top: 0, leading: 0, bottom: 0, trailing: 0))
                        } header: {
                            header("Upscale on")
                        } footer: {
                            Text("All four splits the shots between the 5090s and the free Sparks, whichever finishes first.")
                                .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                        }
                    }
                }
                if let problem {
                    Section {
                        TaskProblemLine(problem).padding(.horizontal, -4)
                        if outside {
                            Button("Run anyway") { Task { await run(force: true) } }
                                .buttonStyle(.deckPill(.quiet))
                                .disabled(starting)
                                .accessibilityIdentifier("studio-run-anyway")
                        }
                    }
                    .studioPanel()
                }
                Section {
                    Button { Task { await run(force: false) } } label: {
                        HStack(spacing: 8) {
                            if starting { ProgressView().tint(DeckTheme.muted) }
                            Text(starting ? "Starting…" : runTitle).fixedSize(horizontal: false, vertical: true)
                        }
                        .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.deckProminent)
                    .disabled(!canRun)
                    .accessibilityIdentifier("studio-start-run")
                    .listRowBackground(Color.clear)
                    .listRowInsets(EdgeInsets(top: 4, leading: 4, bottom: 4, trailing: 4))
                }
            }
            .scrollContentBackground(.hidden)
            .background(DeckTheme.background)
            .navigationTitle("Run \(detail.name)")
            .navigationBarTitleDisplayMode(.inline)
            .deckNavigationBar()
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") { dismiss() }.disabled(starting).accessibilityIdentifier("cancel-studio-run")
                }
            }
            .onChange(of: steps) { _, _ in problem = nil; outside = false }
            .onChange(of: shots) { _, _ in problem = nil; outside = false }
            .onChange(of: place) { _, _ in problem = nil; outside = false }
        }
        .presentationBackground(DeckTheme.background)
        .tint(DeckTheme.accent)
    }

    private var runTitle: String {
        if mode == .remaining { return remaining.isEmpty ? "Nothing left to run" : "Run " + DeckFormat.count(remaining.count, "remaining step", "remaining steps") }
        return chosen.isEmpty ? "Choose a step" : "Run " + DeckFormat.count(chosen.count, "step", "steps")
    }

    private var shotSection: some View {
        Section {
            Toggle(isOn: $everyShot) {
                Text("Every shot").font(.deck(.body)).foregroundStyle(DeckTheme.text)
            }
            .toggleStyle(DeckToggleStyle())
            .accessibilityIdentifier("studio-run-every-shot")
            if !everyShot {
                LazyVGrid(columns: [GridItem(.adaptive(minimum: 48), spacing: 8)], spacing: 8) {
                    ForEach(1...max(1, shotCount), id: \.self) { shot in
                        let picked = shots.contains(shot)
                        Button {
                            if picked { shots.remove(shot) } else { shots.insert(shot) }
                        } label: {
                            Text("\(shot)").font(.deckMono(.subheadline))
                                .foregroundStyle(picked ? DeckTheme.accent : DeckTheme.text)
                                .frame(maxWidth: .infinity, minHeight: 44)
                                .background(picked ? DeckTheme.selection : DeckTheme.raised,
                                            in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                        }
                        .buttonStyle(.plain)
                        .accessibilityLabel("Shot \(shot)")
                        .accessibilityAddTraits(picked ? [.isSelected] : [])
                        .accessibilityIdentifier("studio-run-shot-\(shot)")
                    }
                }
                .padding(.vertical, 6)
            }
        } header: {
            header("Shots")
        } footer: {
            Text("Keyframes, Render and Upscale run for these shots; the other steps cover the whole song.")
                .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
        }
        .studioPanel()
    }

    private func header(_ title: String) -> some View {
        Text(title).font(.deck(.subheadline, .semibold)).foregroundStyle(DeckTheme.text)
            .textCase(nil).accessibilityAddTraits(.isHeader)
    }

    private func run(force: Bool) async {
        guard let api = store.api else { return }
        starting = true
        problem = nil
        defer { starting = false }
        do {
            try await store.studio.run(api, project: detail.name, steps: steps, shots: pickedShots, force: force,
                                       place: mode == .chosen && chosen.contains(.upscale) ? place : nil)
            dismiss()
        } catch let error as DeckAPIError {
            problem = error.message
            outside = error.outside
        } catch {
            problem = error.localizedDescription
            outside = false
        }
    }
}

/// One shot: its keyframe, its rendered preview, when it plays in the song and
/// what the camera and the singers do.
struct StudioShotSheet: View {
    @Environment(\.dismiss) private var dismiss
    let detail: StudioProjectDetail
    let shot: Int

    private var state: StudioShotState? { detail.shots?.first { $0.shot == shot } }
    private var plan: StudioShotPlan? {
        guard let plans = detail.project.shots, shot >= 1, shot <= plans.count else { return nil }
        return plans[shot - 1]
    }
    private var keyframe: StudioKeyframe? { detail.keyframes?.first { $0.shot == shot } }

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 22) {
                    VStack(alignment: .leading, spacing: 8) {
                        ScreenSection("Keyframe", detail: keyframe?.seed.map { "seed \($0)" } ?? "—")
                        StudioImage(path: StudioPath.media(keyframe?.url), contentMode: .fit)
                            .aspectRatio(16 / 9, contentMode: .fit)
                            .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
                    }
                    VStack(alignment: .leading, spacing: 8) {
                        ScreenSection("Preview", detail: state?.upscaled == true ? "upscaled" : state?.rendered == true ? "rendered" : "not rendered")
                        if state?.preview != nil {
                            StudioVideo(path: StudioPath.media(state?.preview), poster: StudioPath.media(keyframe?.url),
                                        title: "shot \(shot)", identifier: "studio-play-shot")
                        } else {
                            Text("This shot has no preview yet. Run Render shots for it.")
                                .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                                .fixedSize(horizontal: false, vertical: true)
                                .padding(.horizontal, 4)
                        }
                    }
                    DeckGroup {
                        DeckFactRow("Plays", value: state.map { "\(StudioWords.clock($0.start)) to \(StudioWords.clock($0.end))" } ?? "—")
                        DeckFactRow("Camera", value: plan?.camera ?? "—")
                        DeckFactRow("Action", value: plan?.action ?? "—")
                        DeckFactRow("Motion", value: plan?.motionPrompt ?? "Project motion prompt", divider: false)
                    }
                }
                .padding(.horizontal, 16).padding(.top, 8).padding(.bottom, 32)
                .frame(maxWidth: 700, alignment: .leading)
                .frame(maxWidth: .infinity)
            }
            .background(DeckTheme.background)
            .navigationTitle("Shot \(shot)")
            .navigationBarTitleDisplayMode(.inline)
            .deckNavigationBar()
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("Done") { dismiss() }.accessibilityIdentifier("close-studio-shot")
                }
            }
        }
        .presentationBackground(DeckTheme.background)
        .tint(DeckTheme.accent)
    }
}

private extension View {
    func studioPanel() -> some View {
        listRowBackground(DeckTheme.surface).listRowSeparatorTint(DeckTheme.border)
    }
}
