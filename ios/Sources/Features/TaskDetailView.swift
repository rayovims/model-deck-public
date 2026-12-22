import SwiftUI

/// One conversation or coding task, read again every 1.5 seconds while it is open,
/// as the web client follows a selected task. An assistant conversation shows its
/// messages, commands and composer; a coding task its steps, guidance, result,
/// review, tests, changes and activity.
struct TaskDetailView: View {
    @Environment(DeckStore.self) private var store
    let taskID: String
    /// Called with the id of the attempt Retry task starts, so the caller can open it.
    let onRetried: (String) -> Void
    @State private var detail: TaskDetail?
    @State private var detailError: String?

    var body: some View {
        Group {
            if let detail {
                if detail.task.isAssistant {
                    AssistantConversationView(detail: detail, problem: detailError, modelTitle: modelTitle(detail.task.coordinator),
                                              onSend: send, onStop: stop)
                } else {
                    CodingTaskView(detail: detail, problem: detailError, modelTitle: modelTitle,
                                   onStop: stop, onRetry: retry, onGuidance: guide)
                }
            } else {
                ScrollView {
                    VStack(alignment: .leading, spacing: 16) {
                        if let detailError {
                            TaskProblemLine(detailError)
                            EmptyState(title: "Task unavailable",
                                       message: "The task service did not return this task. Go back to Tasks and choose another, or retry the connection.",
                                       symbol: "checklist")
                        } else {
                            HStack(spacing: 10) {
                                ProgressView().controlSize(.small)
                                Text("Loading task").font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                            }
                            .padding(.horizontal, 4)
                        }
                    }
                    .padding(.horizontal, 16).padding(.top, 8)
                    .frame(maxWidth: 760, alignment: .leading).frame(maxWidth: .infinity)
                }
            }
        }
        .background(DeckTheme.background)
        .navigationTitle(detail?.task.isAssistant == true ? "Conversation" : "Task")
        .navigationBarTitleDisplayMode(.inline)
        .deckNavigationBar()
        .task(id: taskID) { await follow() }
    }

    private func modelTitle(_ id: String) -> String {
        TaskWords.modelTitle(id, models: store.taskModels, fleet: store.fleet)
    }

    // MARK: Reading

    private func follow() async {
        while !Task.isCancelled {
            await load()
            do { try await Task.sleep(for: .milliseconds(1500)) } catch { return }
        }
    }

    /// One read of the task. The last good detail stays on screen through a
    /// failed read, with the failure above it, as the web client keeps it.
    private func load() async {
        guard let api = store.api else { return }
        do {
            let loaded: TaskDetail = try await api.request("orchestration/tasks/\(taskID)")
            guard api === store.api, !Task.isCancelled else { return }
            detail = loaded
            detailError = nil
        } catch is CancellationError {
        } catch {
            guard api === store.api, !Task.isCancelled else { return }
            detailError = error.localizedDescription
        }
    }

    // MARK: Actions

    /// A post to the task service through the store, which reports a failure the
    /// way every other action does and refreshes afterwards. The detail is read
    /// again at once so the change shows before the next poll.
    private func act(_ path: String, body: JSONValue = .object([:])) async -> JSONValue? {
        guard let api = store.api else { return nil }
        var result: JSONValue?
        await store.perform { result = try await api.request("orchestration/\(path)", method: "POST", body: body) }
        if result != nil { await load() }
        return result
    }

    private func send(_ prompt: String, id: String, wakeSleeping: Bool) async -> Bool {
        await act("tasks", body: .object(["id": .string(id), "conversationId": .string(taskID),
                                          "prompt": .string(prompt), "wakeSleeping": .bool(wakeSleeping)])) != nil
    }

    private func stop() async {
        _ = await act("tasks/\(taskID)/stop")
    }

    private func retry() async {
        if let id = await act("tasks/\(taskID)/retry")?.object?["id"]?.string { onRetried(id) }
    }

    private func guide(_ message: String) async -> Bool {
        await act("tasks/\(taskID)/guidance", body: .object(["message": .string(message)])) != nil
    }
}

// MARK: - Assistant conversation

/// Mirrors the web client's components/assistant-conversation.tsx.
private struct AssistantConversationView: View {
    @Environment(DeckStore.self) private var store
    @Environment(\.dynamicTypeSize) private var typeSize
    let detail: TaskDetail
    let problem: String?
    let modelTitle: String
    let onSend: (String, String, Bool) async -> Bool
    let onStop: () async -> Void
    /// The request id of the last accepted message, until the service lists it.
    @State private var submitted = ""
    @State private var requestID = ""
    @State private var wakeSleeping: Bool
    @State private var sending = false
    @FocusState private var inputFocused: Bool

    init(detail: TaskDetail, problem: String?, modelTitle: String,
         onSend: @escaping (String, String, Bool) async -> Bool, onStop: @escaping () async -> Void) {
        self.detail = detail
        self.problem = problem
        self.modelTitle = modelTitle
        self.onSend = onSend
        self.onStop = onStop
        _wakeSleeping = State(initialValue: detail.task.wakeSleeping ?? false)
    }

    private var task: CodingTask { detail.task }
    private var draft: String {
        get { store.open.taskDrafts[detail.task.id] ?? "" }
        nonmutating set { store.open.taskDrafts[detail.task.id] = newValue }
    }
    private var active: Bool { TaskWords.isActive(task.status) }
    private var waiting: Bool { !submitted.isEmpty && !(task.messages ?? []).contains { $0.id == submitted } }
    private var host: String { task.computer.map { store.fleet.label($0.machine) } ?? "Assistant computer" }
    private var commands: [TaskEvent] { detail.events.filter { ["command", "command-result"].contains($0.kind) } }
    private var unavailable: Bool { store.taskIndexError != nil || store.state?.locked == true }
    private var canSend: Bool {
        !draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty && !active && !waiting && !sending
            && !store.isBusy && !unavailable && store.isReachable && TaskLimit.problem(draft, limit: TaskLimit.message) == nil
    }
    private var sleeping: [FleetMachine] {
        TaskWake.sleepingMachines(hosting: [task.coordinator], models: store.taskModels, fleet: store.fleet)
    }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 20) {
                if let problem { TaskProblemLine(problem) }
                heading
                facts
                if let error = task.error, !error.isEmpty { TaskProblemLine(error) }
                if active, let preparation = task.preparation, !preparation.isEmpty {
                    Text(preparation).font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                        .fixedSize(horizontal: false, vertical: true).padding(.horizontal, 4)
                        .accessibilityIdentifier("task-phase")
                }
                messages
                if !commands.isEmpty { commandsDisclosure }
                if task.historyLimited == true {
                    helper("The assistant is using the most recent part of this conversation. Earlier messages remain visible here.")
                }
                helper("Direct access to \(host). Requested file and command changes apply to this computer.")
            }
            .padding(.horizontal, 16).padding(.top, 8).padding(.bottom, 16)
            .frame(maxWidth: 760, alignment: .leading).frame(maxWidth: .infinity)
        }
        .keepsPlace(detail.task.id)
        .scrollDismissesKeyboard(.interactively)
        .safeAreaInset(edge: .bottom, spacing: 0) { composer }
        .onChange(of: wakeSleeping) { _, _ in requestID = "" }
        .onChange(of: draft) { _, _ in requestID = "" }
    }

    private func helper(_ text: String) -> some View {
        Text(text).font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
            .fixedSize(horizontal: false, vertical: true).padding(.horizontal, 4)
    }

    private var heading: some View {
        ViewThatFits(in: .horizontal) {
            HStack(alignment: .top, spacing: 12) {
                titleBlock
                Spacer(minLength: 0)
                stopPill
            }
            VStack(alignment: .leading, spacing: 10) {
                titleBlock
                stopPill
            }
        }
        .padding(.horizontal, 4)
    }

    private var titleBlock: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(task.title).font(.deck(.title3, .semibold)).foregroundStyle(DeckTheme.text)
                .fixedSize(horizontal: false, vertical: true)
            HStack(alignment: .firstTextBaseline, spacing: 7) {
                if active {
                    BreathingMark().centredOnCapitals(of: .footnote)
                } else {
                    StateMark(.idle).centredOnCapitals(of: .footnote)
                }
                Text(active ? "Working" : "Ready to chat").font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
            }
            .accessibilityElement(children: .combine)
            .accessibilityIdentifier("task-status")
        }
    }

    @ViewBuilder private var stopPill: some View {
        if active {
            Button("Stop reply") { Task { await onStop() } }
                .buttonStyle(.deckPill(.quiet))
                .disabled(store.isBusy || task.status == "stopping")
                .accessibilityIdentifier("stop-reply")
        }
    }

    private var facts: some View {
        DeckGroup {
            DeckFactRow("Commands run on", value: "\(host) as \(task.computer?.user ?? "the owner")")
            DeckFactRow("Model", value: modelTitle, divider: task.computer != nil)
            if let computer = task.computer {
                DeckFactRow("Computer", value: "\(computer.hostname), \(computer.platform) \(computer.architecture)", divider: false)
            }
        }
    }

    private var messages: some View {
        VStack(alignment: .leading, spacing: 20) {
            ForEach(task.messages ?? []) { message in
                messageRow(message)
                    .accessibilityElement(children: .contain)
                    .accessibilityIdentifier("task-message-\(message.id)")
            }
        }
    }

    @ViewBuilder private func messageRow(_ message: TaskMessage) -> some View {
        if message.role == "user" {
            // The owner's own words stay verbatim, in the raised bubble chat uses.
            Text(message.content).font(.deck(.body)).foregroundStyle(DeckTheme.text)
                .textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
                .padding(.horizontal, 16).padding(.vertical, 11)
                .background(DeckTheme.raised, in: UnevenRoundedRectangle(
                    topLeadingRadius: DeckTheme.bubbleRadius, bottomLeadingRadius: DeckTheme.bubbleRadius,
                    bottomTrailingRadius: DeckTheme.bubbleTailRadius, topTrailingRadius: DeckTheme.bubbleRadius, style: .continuous))
                .padding(.leading, 48)
                .frame(maxWidth: .infinity, alignment: .trailing)
                .accessibilityLabel("You: \(message.content)")
        } else {
            VStack(alignment: .leading, spacing: 8) {
                HStack(alignment: .center, spacing: 8) {
                    if message.status == "running" { BreathingMark() }
                    Text("Hermes").font(.deck(.footnote, .medium)).foregroundStyle(DeckTheme.muted)
                }
                if message.content.isEmpty {
                    Text(message.status == "running" ? "Thinking and working…" : "No reply was completed.")
                        .font(.deck(.subheadline)).foregroundStyle(DeckTheme.muted)
                        .fixedSize(horizontal: false, vertical: true)
                } else {
                    MarkdownView(content: message.content)
                }
                if ["failed", "cancelled", "interrupted"].contains(message.status) {
                    Text("This reply did not finish.").font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }

    private var commandsDisclosure: some View {
        EvidenceDisclosure(title: "Commands and results",
                           detail: DeckFormat.count(commands.filter { $0.kind == "command" }.count, "command", "commands"),
                           identifier: "assistant-commands") {
            VStack(alignment: .leading, spacing: 12) {
                ForEach(commands) { event in
                    VStack(alignment: .leading, spacing: 6) {
                        Text(event.kind == "command" ? "Command on \(host)" : "Command result")
                            .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                        MonoBox(event.message)
                    }
                }
            }
        }
    }

    // MARK: Composer

    private var composer: some View {
        VStack(alignment: .leading, spacing: 8) {
            wakeRow
            if let problem = TaskLimit.problem(draft, limit: TaskLimit.message) { TaskLengthProblem(problem).padding(.horizontal, 4) }
            if typeSize.isAccessibilitySize {
                input
                    .padding(.horizontal, 16)
                    .glass(RoundedRectangle(cornerRadius: DeckTheme.composerRadius, style: .continuous))
                HStack(alignment: .center, spacing: 4) {
                    Spacer(minLength: 0)
                    dismissKey
                    key
                }
            } else {
                HStack(alignment: .bottom, spacing: 0) {
                    input.padding(.leading, 14).padding(.trailing, 6)
                    dismissKey
                    key
                }
                .padding(4)
                .glass(RoundedRectangle(cornerRadius: DeckTheme.composerRadius, style: .continuous))
            }
        }
        .padding(.horizontal, 16).padding(.top, 8).padding(.bottom, 8)
        .frame(maxWidth: 760).frame(maxWidth: .infinity)
        .background(alignment: .top) {
            // Solid under the controls, with a short fade up into the last rows of the
            // conversation, whatever height the text size gives the controls.
            VStack(spacing: 0) {
                LinearGradient(colors: [DeckTheme.background.opacity(0), DeckTheme.background], startPoint: .top, endPoint: .bottom)
                    .frame(height: 28)
                DeckTheme.background.ignoresSafeArea(edges: .bottom)
            }
            .padding(.top, -28)
            .allowsHitTesting(false)
        }
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("conversation-composer")
    }

    private var wakeRow: some View {
        VStack(alignment: .leading, spacing: 4) {
            Toggle(isOn: $wakeSleeping) {
                Text("Wake sleeping computers if needed").font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
            }
            .toggleStyle(DeckToggleStyle())
            .disabled(store.isBusy || active || waiting)
            .accessibilityIdentifier("wake-sleeping")
            if !sleeping.isEmpty {
                Text(TaskWake.helper(sleeping: sleeping)).font(.deck(.caption)).foregroundStyle(DeckTheme.muted)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .padding(.horizontal, 4)
    }

    private var input: some View {
        TextField("Message your assistant", text: Binding(get: { draft }, set: { draft = $0 }),
                  prompt: Text("Ask a question or describe what to do on \(host)").foregroundStyle(DeckTheme.muted), axis: .vertical)
            .lineLimit(1...(typeSize.isAccessibilitySize ? 3 : 5))
            .font(.deck(.body)).foregroundStyle(DeckTheme.text)
            .padding(.vertical, 11)
            .frame(minHeight: 44)
            .focused($inputFocused)
            .accessibilityIdentifier("conversation-input")
    }

    @ViewBuilder private var dismissKey: some View {
        if inputFocused {
            Button { inputFocused = false } label: {
                Image(systemName: "keyboard.chevron.compact.down").font(.deck(.body))
                    .dynamicTypeSize(...DynamicTypeSize.xxxLarge).frame(width: 44, height: 44)
            }
            .tint(DeckTheme.muted)
            .accessibilityLabel("Dismiss keyboard")
        }
    }

    private var key: some View {
        Button { Task { await send() } } label: {
            if sending || waiting { ProgressView().tint(DeckTheme.muted) }
            else { Label("Send message", systemImage: "arrow.up") }
        }
        .buttonStyle(.deckKey)
        .disabled(!canSend)
        .accessibilityLabel("Send message")
        .accessibilityIdentifier("send-conversation-message")
    }

    private func send() async {
        guard canSend else { return }
        if requestID.isEmpty { requestID = TaskRequestID.make() }
        let id = requestID
        let message = draft
        sending = true
        let accepted = await onSend(message, id, wakeSleeping)
        sending = false
        guard accepted else { return }
        submitted = id
        requestID = ""
        draft = ""
    }
}

// MARK: - Coding task

private struct CodingTaskView: View {
    @Environment(DeckStore.self) private var store
    @Environment(\.dynamicTypeSize) private var typeSize
    let detail: TaskDetail
    let problem: String?
    let modelTitle: (String) -> String
    let onStop: () async -> Void
    let onRetry: () async -> Void
    let onGuidance: (String) async -> Bool
    @State private var sendingGuidance = false
    @State private var copied = false
    @FocusState private var guidanceFocused: Bool

    private var task: CodingTask { detail.task }
    private var guidance: String {
        get { store.open.taskDrafts[detail.task.id] ?? "" }
        nonmutating set { store.open.taskDrafts[detail.task.id] = newValue }
    }
    private var active: Bool { TaskWords.isActive(task.status) }
    private var unavailable: Bool { store.taskIndexError != nil || store.state?.locked == true }
    private var disabled: Bool { store.isBusy || unavailable || !store.isReachable }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 22) {
                if let problem { TaskProblemLine(problem) }
                heading
                Text(task.prompt).font(.deck(.body)).foregroundStyle(DeckTheme.text)
                    .textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
                    .padding(.horizontal, 4)
                    .accessibilityIdentifier("task-prompt")
                if let error = task.error, !error.isEmpty { TaskProblemLine(error) }
                if active {
                    Text(task.preparation.flatMap { $0.isEmpty ? nil : $0 } ?? TaskWords.status(task.phase))
                        .font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                        .fixedSize(horizontal: false, vertical: true).padding(.horizontal, 4)
                        .accessibilityIdentifier("task-phase")
                }
                if !task.steps.isEmpty { steps }
                if active { guidanceForm }
                if let summary = task.summary, !summary.isEmpty {
                    section("Result") { DeckCard { MarkdownView(content: summary) } }
                }
                if let review = task.review {
                    section("Review", detail: review.approved ? "Approved" : "Changes requested") {
                        DeckCard { MarkdownView(content: review.summary) }
                    }
                }
                VStack(alignment: .leading, spacing: 0) {
                    if let test = task.test { tests(test) }
                    if !detail.diff.isEmpty { changes }
                    activity
                }
            }
            .padding(.horizontal, 16).padding(.top, 8).padding(.bottom, 40)
            .frame(maxWidth: 760, alignment: .leading).frame(maxWidth: .infinity)
        }
        .scrollDismissesKeyboard(.interactively)
        .task(id: copied) {
            guard copied else { return }
            try? await Task.sleep(for: .seconds(2))
            copied = false
        }
    }

    private var heading: some View {
        ViewThatFits(in: .horizontal) {
            HStack(alignment: .top, spacing: 12) {
                titleBlock
                Spacer(minLength: 0)
                pill
            }
            VStack(alignment: .leading, spacing: 10) {
                titleBlock
                pill
            }
        }
        .padding(.horizontal, 4)
    }

    private var titleBlock: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(task.title).font(.deck(.title3, .semibold)).foregroundStyle(DeckTheme.text)
                .fixedSize(horizontal: false, vertical: true)
            HStack(alignment: .firstTextBaseline, spacing: 7) {
                if task.status == "running" {
                    BreathingMark().centredOnCapitals(of: .footnote)
                } else {
                    StateMark(TaskWords.mark(task.status)).centredOnCapitals(of: .footnote)
                }
                Text(TaskWords.status(task.status)).font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
            }
            .accessibilityElement(children: .combine)
            .accessibilityIdentifier("task-status")
        }
    }

    @ViewBuilder private var pill: some View {
        if active {
            Button("Stop task") { Task { await onStop() } }
                .buttonStyle(.deckPill(.quiet))
                .disabled(store.isBusy || task.status == "stopping")
                .accessibilityIdentifier("stop-task")
        } else if task.status != "completed" {
            Button("Retry task") { Task { await onRetry() } }
                .buttonStyle(.deckPill)
                .disabled(disabled)
                .accessibilityIdentifier("retry-task")
        }
    }

    private func section<Content: View>(_ title: String, detail: String? = nil, @ViewBuilder content: () -> Content) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            ScreenSection(title) {
                if let detail { Text(detail).font(.deck(.footnote)).foregroundStyle(DeckTheme.muted) }
            }
            content()
        }
    }

    // MARK: Steps and guidance

    private var steps: some View {
        section("Steps", detail: DeckFormat.count(task.steps.count, "step", "steps")) {
            DeckGroup {
                ForEach(Array(task.steps.enumerated()), id: \.element.id) { offset, step in
                    stepRow(step, divider: offset < task.steps.count - 1)
                }
            }
        }
    }

    private func stepRow(_ step: AgentStep, divider: Bool) -> some View {
        VStack(alignment: .leading, spacing: 0) {
            VStack(alignment: .leading, spacing: 4) {
                ViewThatFits(in: .horizontal) {
                    HStack(alignment: .firstTextBaseline, spacing: 12) {
                        stepTitle(step)
                        Spacer(minLength: 0)
                        stepStatus(step)
                    }
                    VStack(alignment: .leading, spacing: 3) {
                        stepTitle(step)
                        stepStatus(step)
                    }
                }
                if let model = step.model {
                    Text(modelTitle(model)).font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                        .fixedSize(horizontal: false, vertical: true)
                }
                if let summary = step.summary, !summary.isEmpty {
                    DisclosureGroup {
                        MarkdownView(content: summary).padding(.top, 8)
                    } label: {
                        Text("Worker report").font(.deck(.footnote, .medium)).foregroundStyle(DeckTheme.muted)
                    }
                    .padding(.top, 4)
                    .accessibilityIdentifier("worker-report-\(step.id)")
                }
                if let error = step.error, !error.isEmpty { TaskProblemLine(error).padding(.horizontal, -4).padding(.top, 2) }
            }
            .padding(.horizontal, 16).padding(.vertical, 12)
            if divider { DeckRule() }
        }
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("step-\(step.id)")
    }

    private func stepTitle(_ step: AgentStep) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            StateMark(TaskWords.mark(step.status)).centredOnCapitals(of: .callout)
            Text(step.title).font(.deck(.callout, .semibold)).foregroundStyle(DeckTheme.text)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    private func stepStatus(_ step: AgentStep) -> some View {
        Text(TaskWords.stepStatus(step.status)).font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
            .fixedSize(horizontal: false, vertical: true)
    }

    private var guidanceForm: some View {
        section("Guidance", detail: "picked up at the next stage") {
            ViewThatFits(in: .horizontal) {
                HStack(alignment: .bottom, spacing: 8) {
                    guidanceInput
                    sendGuidanceButton
                }
                VStack(alignment: .leading, spacing: 8) {
                    guidanceInput
                    sendGuidanceButton
                }
            }
            if let problem = TaskLimit.problem(guidance, limit: TaskLimit.guidance) { TaskLengthProblem(problem).padding(.horizontal, 4) }
        }
    }

    private var guidanceInput: some View {
        TextField("Guidance for the team", text: Binding(get: { guidance }, set: { guidance = $0 }),
                  prompt: Text("Add guidance for the next stage").foregroundStyle(DeckTheme.muted), axis: .vertical)
            .lineLimit(1...4)
            .font(.deck(.body)).foregroundStyle(DeckTheme.text)
            .padding(.horizontal, 16).padding(.vertical, 11)
            .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
            .background(DeckTheme.surface, in: RoundedRectangle(cornerRadius: DeckTheme.groupRadius, style: .continuous))
            .focused($guidanceFocused)
            .accessibilityIdentifier("guidance-input")
    }

    private var sendGuidanceButton: some View {
        Button(sendingGuidance ? "Sending…" : "Send guidance") {
            guidanceFocused = false
            Task { await sendGuidance() }
        }
        .buttonStyle(.deckPill)
        .disabled(disabled || sendingGuidance || guidance.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                  || TaskLimit.problem(guidance, limit: TaskLimit.guidance) != nil)
        .accessibilityIdentifier("send-guidance")
    }

    private func sendGuidance() async {
        let message = guidance.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !message.isEmpty, !sendingGuidance else { return }
        sendingGuidance = true
        let accepted = await onGuidance(message)
        sendingGuidance = false
        if accepted { guidance = "" }
    }

    // MARK: Evidence

    private func tests(_ test: TaskTest) -> some View {
        EvidenceDisclosure(title: test.exitCode == 0 ? "Tests passed" : "Tests failed", expanded: test.exitCode != 0, identifier: "task-tests") {
            VStack(alignment: .leading, spacing: 8) {
                Text(test.command).font(.deckMono(.footnote)).foregroundStyle(DeckTheme.text)
                    .textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
                MonoBox(test.output.isEmpty ? "No output." : test.output)
            }
        }
    }

    private var changes: some View {
        EvidenceDisclosure(title: "Review changes", detail: task.branch, identifier: "task-changes") {
            VStack(alignment: .leading, spacing: 10) {
                MonoBox(detail.diff)
                Button(copied ? "Patch copied" : "Copy patch") {
                    UIPasteboard.general.setItems([[UIPasteboard.typeAutomatic: detail.diff]],
                                                  options: [.localOnly: true, .expirationDate: Date().addingTimeInterval(120)])
                    copied = true
                }
                .buttonStyle(.deckPill)
                .accessibilityIdentifier("copy-patch")
            }
        }
    }

    private var activity: some View {
        EvidenceDisclosure(title: "Activity", detail: DeckFormat.count(detail.events.count, "event", "events"), identifier: "task-activity") {
            VStack(alignment: .leading, spacing: 10) {
                if detail.events.isEmpty {
                    Text("No activity yet.").font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                }
                ForEach(detail.events) { event in
                    if typeSize.isAccessibilitySize {
                        VStack(alignment: .leading, spacing: 2) {
                            eventTime(event)
                            eventMessage(event)
                        }
                    } else {
                        HStack(alignment: .firstTextBaseline, spacing: 12) {
                            eventTime(event).frame(width: 76, alignment: .leading)
                            eventMessage(event)
                        }
                    }
                }
            }
        }
    }

    private func eventTime(_ event: TaskEvent) -> some View {
        Text(DeckFormat.time(event.at)).font(.deckMono(.caption)).foregroundStyle(DeckTheme.muted)
    }

    private func eventMessage(_ event: TaskEvent) -> some View {
        Text(event.message).font(.deck(.footnote)).foregroundStyle(DeckTheme.text)
            .fixedSize(horizontal: false, vertical: true)
    }
}

// MARK: - Pieces

/// A command, its output, test output or a diff: mono on the recessed ground, and
/// wrapped rather than scrolled sideways, as replies wrap their code.
private struct MonoBox: View {
    let text: String
    init(_ text: String) { self.text = text }
    var body: some View {
        Text(text).font(.deckMono(.footnote)).foregroundStyle(DeckTheme.text2)
            .textSelection(.enabled)
            .fixedSize(horizontal: false, vertical: true)
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(12)
            .background(DeckTheme.hole, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
    }
}

/// Evidence folded under a hairline, as the web's task details: tests, changes,
/// activity and commands. Failed tests start open.
private struct EvidenceDisclosure<Content: View>: View {
    let title: String
    var detail: String?
    let identifier: String
    @State private var expanded: Bool
    private let content: () -> Content

    init(title: String, detail: String? = nil, expanded: Bool = false, identifier: String, @ViewBuilder content: @escaping () -> Content) {
        self.title = title
        self.detail = detail
        self.identifier = identifier
        _expanded = State(initialValue: expanded)
        self.content = content
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            DeckRule(inset: 0)
            DisclosureGroup(isExpanded: $expanded) {
                content().padding(.top, 10).padding(.bottom, 4)
            } label: {
                HStack(alignment: .firstTextBaseline, spacing: 10) {
                    Text(title).font(.deck(.subheadline, .semibold)).foregroundStyle(DeckTheme.text)
                        .fixedSize(horizontal: false, vertical: true)
                    if let detail, !detail.isEmpty {
                        Text(detail).font(.deck(.footnote)).foregroundStyle(DeckTheme.muted).lineLimit(1)
                    }
                }
                .frame(minHeight: 28)
            }
            .padding(.horizontal, 4).padding(.vertical, 10)
            // On the group itself: XCUITest then sees one element for the row, though
            // SwiftUI also stamps the identifier on what the group reveals.
            .accessibilityIdentifier(identifier)
        }
    }
}
