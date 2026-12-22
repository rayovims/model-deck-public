import SwiftUI

/// Mirrors the web client's Tasks page (model-deck/components/tasks.tsx): the
/// assistant conversations and coding tasks the orchestration service on Spark 1
/// runs, the projects they belong to, and the forms that start or connect them.
/// A row opens the task's detail; the sheets start a task or add a project.
struct TasksView: View {
    @Environment(DeckStore.self) private var store
    @Environment(\.deckPane) private var pane
    @State private var composing = false
    @State private var addingProject = false
    /// The project the new-task form starts from: the last one chosen or created here.
    @State private var chosenProjectID = ""
    /// A task started from the form, opened once the sheet has gone.
    @State private var started: String?
    @State private var openedArguments = false

    private var index: TaskIndex? { store.taskIndex }
    private var working: Int { index?.tasks.filter { TaskWords.isActive($0.status) }.count ?? 0 }
    private var readyProjects: [TaskProject] { index?.projects.filter { $0.status == "ready" } ?? [] }
    /// The project a new task starts from: the one chosen here, else the service's
    /// default, else the first ready one, as the web client seeds its form.
    private var defaultProject: TaskProject? {
        readyProjects.first { $0.id == chosenProjectID }
            ?? readyProjects.first { $0.id == index?.defaults.project }
            ?? readyProjects.first
    }
    /// Starting and connecting wait while the service cannot be read, the deck is
    /// locked for recovery, or another action runs.
    private var canAct: Bool {
        index != nil && store.taskIndexError == nil && store.state?.locked != true && !store.isBusy && store.isReachable
    }

    var body: some View {
        NavigationStack(path: store.path(\.task, in: pane)) {
            ScrollView {
                VStack(alignment: .leading, spacing: 22) { content }
                    .padding(.horizontal, 16).padding(.top, 16).padding(.bottom, 40)
                    .frame(maxWidth: 760, alignment: .leading)
                    .frame(maxWidth: .infinity)
            }
            .refreshable { await store.refresh() }
            .background(DeckTheme.background)
            // The bar stays hidden under the chrome; the title names the back button of a pushed detail.
            .navigationTitle("Tasks")
            .screenChrome {
                ScreenChrome(title: ScreenTitlePill(title: "Tasks", detail: detail, live: working > 0, identifier: "screen-title-tasks")) {
                    Button { addingProject = true } label: { Label("Add project", systemImage: "plus") }
                        .buttonStyle(.deckGlass)
                        .disabled(!canAct)
                        .accessibilityIdentifier("add-project")
                }
            }
            .navigationDestination(for: String.self) { TaskDestination(id: $0) }
            .sheet(isPresented: $composing, onDismiss: openStarted) {
                NewTaskSheet(projectID: $chosenProjectID, started: $started)
            }
            .sheet(isPresented: $addingProject) {
                AddProjectSheet(chosenProjectID: $chosenProjectID)
            }
            .onAppear(perform: openFromArguments)
        }
    }

    private var detail: String? {
        guard let index else { return nil }
        return working > 0 ? DeckFormat.count(working, "working", "working") : DeckFormat.count(index.tasks.count, "task", "tasks")
    }

    private func openStarted() {
        guard let id = started else { return }
        started = nil
        store.open.task.append(id)
    }

    @ViewBuilder private var content: some View {
        if let index {
            if !index.runtime.ready { TaskProblemLine(index.runtime.detail) }
            if let error = store.taskIndexError { TaskProblemLine(error) }
            let waiting = index.tasks.filter(TaskWords.needsOwner)
            let active = index.tasks.filter { TaskWords.isActive($0.status) }
            let resting = index.tasks.filter { !TaskWords.isActive($0.status) && !TaskWords.needsOwner($0) }
            if !waiting.isEmpty {
                taskGroup("Needs you", detail: DeckFormat.count(waiting.count, "task", "tasks"), tasks: waiting)
            }
            if !active.isEmpty {
                taskGroup("In progress", detail: DeckFormat.count(active.count, "working", "working"), tasks: active)
            }
            if !resting.isEmpty || index.tasks.isEmpty {
                taskGroup(waiting.isEmpty && active.isEmpty ? "Conversations and tasks" : "Earlier",
                          detail: DeckFormat.count(resting.count, "task", "tasks"), tasks: resting,
                          empty: index.tasks.isEmpty ? "Your conversations and tasks will appear here." : nil)
            }
            projects(index)
            if readyProjects.isEmpty {
                EmptyState(title: "No projects connected",
                           message: "Create a general assistant project to chat and use your computer, or connect a repository for coding.",
                           symbol: "folder.badge.plus")
                Button { addingProject = true } label: { Label("Add project", systemImage: "plus").frame(maxWidth: .infinity) }
                    .buttonStyle(.deckProminent)
                    .disabled(!canAct)
                    .accessibilityIdentifier("add-first-project")
            } else {
                Button { composing = true } label: {
                    Label(defaultProject?.isAssistant == true ? "Ask the assistant" : "New coding task", systemImage: "plus")
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(.deckProminent)
                .disabled(!canAct || !index.runtime.ready)
                .accessibilityIdentifier("new-task")
            }
        } else if let error = store.taskIndexError {
            TaskProblemLine(error)
            EmptyState(title: "Task service unavailable",
                       message: "\(Brand.name) could not reach the task service on \(store.fleet.label("head")). Check that it is running, then retry the connection.",
                       symbol: "checklist")
        } else {
            HStack(spacing: 10) {
                ProgressView().controlSize(.small)
                Text("Connecting to the task service").font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
            }
            .padding(.horizontal, 4)
        }
    }

    private func taskGroup(_ title: String, detail: String, tasks: [TaskSummary], empty: String? = nil) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            ScreenSection(title, detail: detail)
            DeckGroup {
                if tasks.isEmpty, let empty {
                    Text(empty)
                        .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                        .fixedSize(horizontal: false, vertical: true)
                        .padding(.horizontal, 16).padding(.vertical, 14)
                }
                ForEach(Array(tasks.enumerated()), id: \.element.id) { offset, task in
                    // A finished conversation is ready for its next message, not for review.
                    let status = task.isAssistant && task.status == "completed" ? "ready" : task.status
                    Button { store.open.task = [task.id] } label: {
                        DeckRow(task.title, detail: TaskWords.status(status), mark: TaskWords.mark(status),
                                divider: offset < tasks.count - 1)
                    }
                    .buttonStyle(.deckPressedRow)
                    .openedRow(pane == .list && store.shownTask == task.id)
                    .accessibilityIdentifier("task-row-\(task.id)")
                }
            }
        }
    }

    private func projects(_ index: TaskIndex) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            ScreenSection("Projects", detail: index.runtime.name)
            DeckGroup {
                if index.projects.isEmpty {
                    Text("No projects yet. Add a general assistant project or connect a repository.")
                        .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                        .fixedSize(horizontal: false, vertical: true)
                        .padding(.horizontal, 16).padding(.vertical, 14)
                }
                ForEach(Array(index.projects.enumerated()), id: \.element.id) { offset, project in
                    DeckRow(project.name, detail: projectDetail(project),
                            mark: project.status == "ready" ? .live : project.status == "failed" ? .unavailable : .changing,
                            divider: offset < index.projects.count - 1, chevron: false)
                        .accessibilityIdentifier("project-row-\(project.id)")
                }
            }
        }
    }

    private func projectDetail(_ project: TaskProject) -> String {
        if project.status == "failed", let error = project.error, !error.isEmpty { return error }
        let what = project.isAssistant
            ? project.computer.map { "Commands on \(store.fleet.label($0.machine)) as \($0.user)" } ?? "General assistant"
            : project.source
        return project.status == "ready" ? what : "\(TaskWords.status(project.status)), \(what)"
    }

    /// Screenshot and test helpers beside the app's `--tab tasks`: `--task <id>` opens
    /// a task's detail, `--new-task [projectId]` the form and `--add-project` the sheet.
    private func openFromArguments() {
        #if DEBUG
        guard !openedArguments else { return }
        openedArguments = true
        let arguments = ProcessInfo.processInfo.arguments
        if let position = arguments.firstIndex(of: "--task"), position + 1 < arguments.count {
            store.open.task = [arguments[position + 1]]
        } else if let position = arguments.firstIndex(of: "--new-task") {
            if position + 1 < arguments.count, !arguments[position + 1].hasPrefix("--") { chosenProjectID = arguments[position + 1] }
            composing = true
        } else if arguments.contains("--add-project") {
            addingProject = true
        }
        #endif
    }
}

struct TaskDestination: View {
    @Environment(DeckStore.self) private var store
    let id: String
    var body: some View {
        TaskDetailView(taskID: id) { retried in store.open.task.append(retried) }
    }
}

extension DeckStore {
    /// The live catalog plus the profiles the task service verified on sleeping
    /// computers, as the web client merges them for the task screens.
    var taskModels: [DeckModel] {
        let live = models
        return live + (taskIndex?.sleepingModels ?? []).filter { model in !live.contains { $0.id == model.id } }
    }
}

/// What went wrong with a task, the service or a request, in the error colour.
struct TaskProblemLine: View {
    let message: String
    init(_ message: String) { self.message = message }
    var body: some View {
        Label(message, systemImage: "exclamationmark.circle")
            .font(.deck(.footnote)).foregroundStyle(DeckTheme.error)
            .fixedSize(horizontal: false, vertical: true)
            .padding(.horizontal, 4)
            .accessibilityIdentifier("task-problem")
    }
}

// MARK: - New task

/// The form that starts an assistant conversation or a coding task, as the web
/// client's task form: the project, the request, the model or team, whether
/// sleeping computers may wake, and one committing button.
private struct NewTaskSheet: View {
    @Environment(DeckStore.self) private var store
    @Environment(\.dismiss) private var dismiss
    @Binding var projectID: String
    @Binding var started: String?
    @State private var coordinator = ""
    @State private var workers: [String] = []
    @State private var prompt = ""
    @State private var wakeSleeping = false
    /// Made once per draft and sent with it, so a retried send never repeats an
    /// accepted request; any change to the draft makes a new one.
    @State private var requestID = ""
    @State private var seeded = false
    @State private var starting = false
    @State private var error: String?
    @FocusState private var promptFocused: Bool

    private var index: TaskIndex? { store.taskIndex }
    private var readyProjects: [TaskProject] { index?.projects.filter { $0.status == "ready" } ?? [] }
    private var project: TaskProject? { readyProjects.first { $0.id == projectID } }
    private var assistant: Bool { project?.isAssistant == true }
    private var eligible: [DeckModel] { store.taskModels.filter(TaskWords.qualifies) }
    private var computerName: String {
        index?.runtime.computer.map { store.fleet.label($0.machine) } ?? "the assistant computer"
    }
    private var chosenModels: [String] { assistant ? [coordinator] : [coordinator] + workers }
    private var sleeping: [FleetMachine] {
        TaskWake.sleepingMachines(hosting: chosenModels, models: store.taskModels, fleet: store.fleet)
    }
    private var minimumLength: Int { assistant ? 1 : 10 }
    private var canStart: Bool {
        guard let index, index.runtime.ready, project != nil, !coordinator.isEmpty, !starting, !store.isBusy, store.isReachable,
              store.taskIndexError == nil, store.state?.locked != true else { return false }
        if !assistant, workers.isEmpty || workers.count > 4 || workers.contains(coordinator) { return false }
        return prompt.trimmingCharacters(in: .whitespacesAndNewlines).count >= minimumLength
            && TaskLimit.problem(prompt, limit: TaskLimit.prompt) == nil
    }

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    VStack(alignment: .leading, spacing: 6) {
                        if store.isDemo { LibraryDemoLabel() }
                        Text((assistant ? "Hermes can chat and run commands directly on \(computerName) under your account. "
                              : "The team works in separate copies and returns changes for review. ")
                             + "Load models on awake computers in Library before starting. Models need tool support and at least 65,536 tokens of context.")
                            .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    .taskCanvasRow()
                }
                if let error {
                    Section { TaskProblemLine(error).padding(.horizontal, -4) }.taskPanel()
                }
                Section {
                    ForEach(index?.projects.filter { $0.status != "ready" } ?? []) { row in
                        VStack(alignment: .leading, spacing: 4) {
                            Text(row.name).font(.deck(.body)).foregroundStyle(DeckTheme.text)
                                .fixedSize(horizontal: false, vertical: true)
                            StatusBadge(TaskWords.status(row.status), mark: row.status == "failed" ? .unavailable : .changing)
                            if let problem = row.error, !problem.isEmpty { TaskProblemLine(problem).padding(.horizontal, -4) }
                        }
                        .padding(.vertical, 4)
                    }
                    Picker(selection: $projectID) {
                        ForEach(readyProjects) { row in Text(row.name).tag(row.id) }
                    } label: {
                        Text("Project").font(.deck(.body)).foregroundStyle(DeckTheme.text)
                    }
                    .pickerStyle(.menu)
                    .frame(minHeight: 44)
                    .accessibilityIdentifier("task-project")
                }
                .taskPanel()
                Section {
                    let placeholder = assistant ? "What computer are you on? Check it with a command." : "Describe the change and how you will know it works."
                    TextField(placeholder, text: $prompt, prompt: Text(placeholder).foregroundStyle(DeckTheme.muted), axis: .vertical)
                        .lineLimit(4...12)
                        .font(.deck(.body)).foregroundStyle(DeckTheme.text)
                        .focused($promptFocused)
                        .accessibilityLabel(assistant ? "What would you like help with?" : "What should the team build or fix?")
                        .accessibilityIdentifier("task-prompt")
                } header: {
                    TaskSectionHeader(assistant ? "What would you like help with?" : "What should the team build or fix?")
                } footer: {
                    if let problem = TaskLimit.problem(prompt, limit: TaskLimit.prompt) {
                        TaskLengthProblem(problem)
                    } else if !assistant {
                        TaskFooter("At least 10 characters, up to 12,000.")
                    }
                }
                .taskPanel()
                Section {
                    if eligible.isEmpty {
                        Text("No model qualifies yet. Load a model with tool support and at least 65,536 tokens of context in Library.")
                            .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                            .fixedSize(horizontal: false, vertical: true)
                    } else {
                        Picker(selection: $coordinator) {
                            ForEach(eligible) { model in Text(title(model.id)).tag(model.id) }
                        } label: {
                            Text(assistant ? "Assistant model" : "Coordinator and reviewer").font(.deck(.body)).foregroundStyle(DeckTheme.text)
                        }
                        .pickerStyle(.menu)
                        .frame(minHeight: 44)
                        .accessibilityIdentifier("task-coordinator")
                    }
                }
                .taskPanel()
                if !assistant {
                    Section {
                        ForEach(eligible.filter { $0.id != coordinator }) { model in workerRow(model) }
                    } header: {
                        TaskSectionHeader("Coding workers")
                    } footer: {
                        TaskFooter("Choose 1 to 4 workers. Independent steps run on them at the same time.")
                    }
                    .taskPanel()
                }
                Section {
                    Toggle(isOn: $wakeSleeping) {
                        Text("Wake sleeping computers if needed").font(.deck(.body)).foregroundStyle(DeckTheme.text)
                    }
                    .toggleStyle(DeckToggleStyle())
                    .accessibilityIdentifier("wake-sleeping")
                } footer: {
                    TaskFooter(TaskWake.helper(sleeping: sleeping))
                }
                .taskPanel()
                Section {
                    Button { promptFocused = false; Task { await start() } } label: {
                        HStack(spacing: 8) {
                            if starting { ProgressView().tint(DeckTheme.muted) }
                            Text(starting ? "Starting…" : assistant ? "Start conversation" : "Start coding task")
                                .fixedSize(horizontal: false, vertical: true)
                        }
                        .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.deckProminent)
                    .disabled(!canStart)
                    .accessibilityIdentifier("start-task")
                    .taskCanvasRow()
                }
            }
            .scrollContentBackground(.hidden)
            .background(DeckTheme.background)
            .navigationTitle(assistant ? "New conversation" : "New task")
            .navigationBarTitleDisplayMode(.inline)
            .deckNavigationBar()
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") { dismiss() }.disabled(starting).accessibilityIdentifier("cancel-task")
                }
                ToolbarItemGroup(placement: .keyboard) { Spacer(); Button("Done") { promptFocused = false } }
            }
            .onAppear(perform: seed)
            .onChange(of: projectID) { _, _ in requestID = "" }
            .onChange(of: coordinator) { _, chosen in
                // The worker list hides the coordinator, so a worker chosen as coordinator could never be unticked.
                workers.removeAll { $0 == chosen }
                requestID = ""
            }
            .onChange(of: workers) { _, _ in requestID = "" }
            .onChange(of: wakeSleeping) { _, _ in requestID = "" }
            .onChange(of: prompt) { _, _ in requestID = "" }
        }
        .presentationBackground(DeckTheme.background)
        .tint(DeckTheme.accent)
    }

    private func title(_ id: String) -> String {
        TaskWords.modelTitle(id, models: store.taskModels, fleet: store.fleet)
    }

    /// The form starts from the service's defaults, as the web form does, and from
    /// the project the owner last chose or created here.
    private func seed() {
        guard !seeded, let index else { return }
        seeded = true
        if project == nil {
            projectID = readyProjects.first { $0.id == index.defaults.project }?.id ?? readyProjects.first?.id ?? ""
        }
        let models = eligible
        coordinator = models.contains { $0.id == index.defaults.coordinator } ? index.defaults.coordinator : models.first?.id ?? ""
        workers = index.defaults.workers.filter { id in id != coordinator && models.contains { $0.id == id } }
        requestID = ""
    }

    private func workerRow(_ model: DeckModel) -> some View {
        let chosen = workers.contains(model.id)
        return Button {
            if chosen { workers.removeAll { $0 == model.id } } else { workers.append(model.id) }
        } label: {
            HStack(alignment: .center, spacing: 12) {
                Text(title(model.id)).font(.deck(.body)).foregroundStyle(DeckTheme.text)
                    .fixedSize(horizontal: false, vertical: true)
                    .frame(maxWidth: .infinity, alignment: .leading)
                Image(systemName: chosen ? "checkmark.circle.fill" : "circle")
                    .font(.deck(.title3)).foregroundStyle(chosen ? DeckTheme.accent : DeckTheme.muted)
                    .accessibilityHidden(true)
            }
            .frame(minHeight: 44)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityAddTraits(chosen ? [.isSelected] : [])
        .accessibilityValue(chosen ? "Selected" : "Not selected")
        .accessibilityIdentifier("worker-\(model.id)")
    }

    private func start() async {
        guard let api = store.api, let project, canStart else { return }
        error = nil
        starting = true
        defer { starting = false }
        if requestID.isEmpty { requestID = TaskRequestID.make() }
        let id = requestID
        let body: JSONValue = .object([
            "id": .string(id), "projectId": .string(project.id), "coordinator": .string(coordinator),
            "workers": .array((assistant ? [] : workers).map(JSONValue.string)),
            "wakeSleeping": .bool(wakeSleeping), "prompt": .string(prompt.trimmingCharacters(in: .whitespacesAndNewlines))
        ])
        var created: CreatedTask?
        await store.perform { created = try await api.request("orchestration/tasks", method: "POST", body: body) }
        guard let created else {
            error = store.errorMessage ?? "The task could not be started. Check the task service in Tasks, then try again."
            return
        }
        requestID = ""
        started = created.id
        dismiss()
    }
}

// MARK: - Add project

/// Adds a general assistant project or connects a public repository, as the web
/// client's Add a project dialog.
private struct AddProjectSheet: View {
    @Environment(DeckStore.self) private var store
    @Environment(\.dismiss) private var dismiss
    @Binding var chosenProjectID: String
    @State private var kind = "assistant"
    @State private var name = ""
    @State private var source = ""
    @State private var testCommand = ""
    @State private var creating = false
    @State private var error: String?
    @FocusState private var focused: Field?

    private enum Field: Hashable { case name, source, test }

    private var coding: Bool { kind == "coding" }
    private var computerName: String {
        store.taskIndex?.runtime.computer.map { store.fleet.label($0.machine) } ?? "the assistant computer"
    }
    private func trimmed(_ value: String) -> String { value.trimmingCharacters(in: .whitespacesAndNewlines) }
    private var canCreate: Bool {
        guard !creating, !store.isBusy, store.isReachable, store.taskIndexError == nil, store.state?.locked != true,
              !trimmed(name).isEmpty, TaskLimit.problem(name, limit: TaskLimit.projectName) == nil else { return false }
        return !coding || (!trimmed(source).isEmpty && !trimmed(testCommand).isEmpty
                           && TaskLimit.problem(testCommand, limit: TaskLimit.testCommand) == nil)
    }

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    VStack(alignment: .leading, spacing: 6) {
                        if store.isDemo { LibraryDemoLabel() }
                        Text(coding ? "Connect a public GitHub repository. Your team will work in isolated copies."
                             : "Chat with Hermes and run commands on \(computerName). No repository is required.")
                            .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    .taskCanvasRow()
                }
                if let error {
                    Section { TaskProblemLine(error).padding(.horizontal, -4) }.taskPanel()
                }
                Section {
                    DeckSegments(selection: $kind, options: [("assistant", "General assistant"), ("coding", "Coding repository")],
                                 identifier: "project-kind")
                        .listRowInsets(EdgeInsets())
                        .listRowBackground(Color.clear)
                } header: {
                    TaskSectionHeader("Project type")
                }
                Section {
                    TextField("Project name", text: $name)
                        .font(.deck(.body)).foregroundStyle(DeckTheme.text)
                        .focused($focused, equals: .name)
                        .submitLabel(coding ? .next : .done)
                        .onSubmit { focused = coding ? .source : nil }
                        .frame(minHeight: 44)
                        .accessibilityIdentifier("project-name")
                } header: {
                    TaskSectionHeader("Project name")
                } footer: {
                    if let problem = TaskLimit.problem(name, limit: TaskLimit.projectName) { TaskLengthProblem(problem) }
                }
                .taskPanel()
                if coding {
                    Section {
                        TextField("https://github.com/owner/repository", text: $source,
                                  prompt: Text("https://github.com/owner/repository").foregroundStyle(DeckTheme.muted))
                            .font(.deck(.body)).foregroundStyle(DeckTheme.text)
                            .keyboardType(.URL).textInputAutocapitalization(.never).autocorrectionDisabled()
                            .focused($focused, equals: .source)
                            .submitLabel(.next)
                            .onSubmit { focused = .test }
                            .frame(minHeight: 44)
                            .accessibilityLabel("Repository URL")
                            .accessibilityIdentifier("project-source")
                    } header: {
                        TaskSectionHeader("Repository URL")
                    }
                    .taskPanel()
                    Section {
                        TextField("python3 -m unittest discover -s tests", text: $testCommand,
                                  prompt: Text("python3 -m unittest discover -s tests").foregroundStyle(DeckTheme.muted))
                            .font(.deckMono(.subheadline)).foregroundStyle(DeckTheme.text)
                            .textInputAutocapitalization(.never).autocorrectionDisabled()
                            .focused($focused, equals: .test)
                            .submitLabel(.done)
                            .onSubmit { focused = nil }
                            .frame(minHeight: 44)
                            .accessibilityLabel("Test command")
                            .accessibilityIdentifier("project-test-command")
                    } header: {
                        TaskSectionHeader("Test command")
                    } footer: {
                        VStack(alignment: .leading, spacing: 4) {
                            if let problem = TaskLimit.problem(testCommand, limit: TaskLimit.testCommand) { TaskLengthProblem(problem) }
                            TaskFooter("Tools run in a container with Node, Python and Git. The container has no network access; dependencies must be available in the project.")
                        }
                    }
                    .taskPanel()
                } else {
                    Section {
                        Text("Commands have access to the owner account’s files, installed programs and network on \(computerName). Your existing Hermes agent keeps its separate settings and conversations.")
                            .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                            .fixedSize(horizontal: false, vertical: true)
                            .taskCanvasRow()
                    }
                }
                Section {
                    Button { focused = nil; Task { await create() } } label: {
                        HStack(spacing: 8) {
                            if creating { ProgressView().tint(DeckTheme.muted) }
                            Text(creating ? "Creating…" : coding ? "Connect project" : "Create assistant project")
                                .fixedSize(horizontal: false, vertical: true)
                        }
                        .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.deckProminent)
                    .disabled(!canCreate)
                    .accessibilityIdentifier("create-project")
                    .taskCanvasRow()
                }
            }
            .scrollContentBackground(.hidden)
            .background(DeckTheme.background)
            .navigationTitle("Add a project")
            .navigationBarTitleDisplayMode(.inline)
            .deckNavigationBar()
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") { dismiss() }.disabled(creating).accessibilityIdentifier("cancel-project")
                }
                ToolbarItemGroup(placement: .keyboard) { Spacer(); Button("Done") { focused = nil } }
            }
        }
        .presentationBackground(DeckTheme.background)
        .tint(DeckTheme.accent)
    }

    private func create() async {
        guard let api = store.api, canCreate else { return }
        error = nil
        creating = true
        defer { creating = false }
        let body: JSONValue = .object([
            "kind": .string(kind), "name": .string(trimmed(name)),
            "source": .string(coding ? trimmed(source) : ""), "testCommand": .string(coding ? trimmed(testCommand) : "")
        ])
        var created: CreatedTask?
        await store.perform { created = try await api.request("orchestration/projects", method: "POST", body: body) }
        guard let created else {
            error = store.errorMessage ?? "The project could not be added. Check the task service in Tasks, then try again."
            return
        }
        // A new assistant project is what the next conversation starts in, as on the web.
        if !coding { chosenProjectID = created.id }
        dismiss()
    }
}

// MARK: - Form pieces

private struct TaskSectionHeader: View {
    let title: String
    init(_ title: String) { self.title = title }
    var body: some View {
        Text(title)
            .font(.deck(.subheadline, .semibold))
            .foregroundStyle(DeckTheme.text)
            .textCase(nil)
            .fixedSize(horizontal: false, vertical: true)
            .accessibilityAddTraits(.isHeader)
    }
}

/// A field past its limit: how long it is and what to shorten it to, in the error colour.
struct TaskLengthProblem: View {
    let text: String
    init(_ text: String) { self.text = text }
    var body: some View {
        Text(text)
            .font(.deck(.footnote))
            .foregroundStyle(DeckTheme.error)
            .fixedSize(horizontal: false, vertical: true)
            .accessibilityIdentifier("task-length-problem")
    }
}

private struct TaskFooter: View {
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
    /// Rows of a form section sit on the panel ground with hairline separators.
    func taskPanel() -> some View {
        listRowBackground(DeckTheme.surface)
            .listRowSeparatorTint(DeckTheme.border)
    }

    /// A row that sits on the canvas: the sheet's introduction or its main action.
    func taskCanvasRow() -> some View {
        listRowBackground(Color.clear)
            .listRowInsets(EdgeInsets(top: 4, leading: 4, bottom: 4, trailing: 4))
    }
}
