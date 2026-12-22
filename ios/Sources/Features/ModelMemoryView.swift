import SwiftUI

/// Mirrors the web client's unload chooser (model-deck/components/model-memory.tsx).
/// A load or a message that needs memory resident models hold comes back as a plan;
/// the owner picks what may go and the same call is retried with that choice.
@Observable @MainActor
final class ModelMemoryChooser {
    private(set) var plan: MemoryChoice?
    var selected: Set<String> = []
    private(set) var retrying = false
    private var pending: CheckedContinuation<Bool, Never>?

    var isAsking: Bool { plan != nil }

    func run<T: Decodable>(_ api: DeckAPI, path: String, body: [String: JSONValue]) async throws -> T {
        var choice: JSONValue?
        while true {
            var payload = body
            if let choice { payload["unloadChoice"] = choice }
            do {
                let reply: T = try await api.request(path, method: "POST", body: .object(payload))
                retrying = false
                return reply
            } catch let failure as DeckAPIError {
                retrying = false
                guard let plan = failure.memoryChoice else { throw failure }
                guard pending == nil else { throw DeckAPIError("Finish the open model selection first.") }
                selected = []
                self.plan = plan
                let proceed = await withCheckedContinuation { (continuation: CheckedContinuation<Bool, Never>) in
                    pending = continuation
                }
                guard proceed else { throw MemoryChoiceCancelled() }
                retrying = true
                choice = .object(["token": .string(plan.token),
                                  "models": .array(selected.sorted().map(JSONValue.string))])
            }
        }
    }

    func run(_ api: DeckAPI, path: String, body: [String: JSONValue]) async throws {
        let _: JSONValue = try await run(api, path: path, body: body)
    }

    /// `true` unloads the selected models and retries; `false` cancels the operation.
    /// Dismissing the sheet counts as a cancel, so this resumes at most once.
    func answer(_ proceed: Bool) {
        guard let continuation = pending else { return }
        pending = nil
        plan = nil
        continuation.resume(returning: proceed)
    }

    /// Releases a caller that is still waiting, for a workspace that goes away
    /// while the question is open.
    func cancelPending() { answer(false) }
}

extension View {
    func modelMemorySheet(_ chooser: ModelMemoryChooser) -> some View {
        sheet(isPresented: Binding(get: { chooser.isAsking }, set: { if !$0 { chooser.answer(false) } })) {
            ModelMemorySheet(chooser: chooser)
        }
    }
}

struct ModelMemorySheet: View {
    @Environment(DeckStore.self) private var store
    @Bindable var chooser: ModelMemoryChooser

    init(chooser: ModelMemoryChooser) { self.chooser = chooser }

    var body: some View {
        NavigationStack {
            ScrollView {
                if let plan = chooser.plan {
                    VStack(alignment: .leading, spacing: 24) {
                        VStack(alignment: .leading, spacing: 8) {
                            if store.isDemo { LibraryDemoLabel() }
                            Text("\(plan.name) needs more memory. Choose which loaded models can be unloaded to make room.")
                                .font(.deck(.body))
                                .foregroundStyle(DeckTheme.text)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                        .padding(.horizontal, 4)

                        LibraryShelf(title: "Memory needed") {
                            DeckFactRow("Estimated load requirement",
                                           value: "\(plan.requiredGiB.formatted(.number.precision(.fractionLength(1)))) GiB per machine",
                                           divider: !plan.machines.isEmpty)
                            ForEach(Array(plan.machines.enumerated()), id: \.element.name) { index, machine in
                                DeckFactRow(machine.name,
                                               value: "\(machine.availableGiB.formatted(.number.precision(.fractionLength(1)))) GiB available, \(machine.neededGiB.formatted(.number.precision(.fractionLength(1)))) GiB more needed",
                                               divider: index < plan.machines.count - 1)
                            }
                        }

                        VStack(alignment: .leading, spacing: 8) {
                            LibraryShelf(title: "Loaded models", detail: chooser.selected.isEmpty ? "None chosen" : DeckFormat.count(chooser.selected.count, "chosen", "chosen")) {
                                ForEach(Array(plan.models.enumerated()), id: \.element.id) { index, candidate in
                                    let chosen = chooser.selected.contains(candidate.id)
                                    Button {
                                        if chosen { chooser.selected.remove(candidate.id) }
                                        else { chooser.selected.insert(candidate.id) }
                                    } label: {
                                        DeckRow(candidate.name,
                                                detail: "\(store.fleet.modelMachine(machine: candidate.machine, nodes: candidate.nodes)) · about \(candidate.estimatedGiB.formatted(.number.precision(.fractionLength(0...1)))) GiB",
                                                mark: .live,
                                                divider: index < plan.models.count - 1, chevron: false, trailing: {
                                            Image(systemName: chosen ? "checkmark.circle.fill" : "circle")
                                                .font(.system(size: 22, weight: .regular))
                                                .foregroundStyle(chosen ? DeckTheme.accent : DeckTheme.muted)
                                                .accessibilityHidden(true)
                                        })
                                        .background(chosen ? DeckTheme.selection : Color.clear)
                                    }
                                    .buttonStyle(.plain)
                                    .accessibilityLabel("Unload \(candidate.name)")
                                    .accessibilityAddTraits(chosen ? .isSelected : [])
                                    .accessibilityIdentifier("unload-candidate-\(candidate.id)")
                                }
                            }
                            Text("Only selected models will be unloaded, as needed. Memory is checked again before loading. If it is still insufficient, you can choose additional models. Downloaded files are kept.")
                                .font(.deck(.footnote))
                                .foregroundStyle(DeckTheme.muted)
                                .fixedSize(horizontal: false, vertical: true)
                                .padding(.horizontal, 4)
                        }

                        Button {
                            chooser.answer(true)
                        } label: {
                            Text("Unload selected and continue")
                                .frame(maxWidth: .infinity)
                        }
                        .buttonStyle(.deckProminent)
                        .disabled(chooser.selected.isEmpty)
                        .accessibilityIdentifier("confirm-unload")
                    }
                    .padding(.horizontal, 16)
                    .padding(.vertical, 16)
                    .frame(maxWidth: 700, alignment: .leading)
                    .frame(maxWidth: .infinity)
                }
            }
            .background(DeckTheme.background)
            .navigationTitle("Choose models to unload")
            .navigationBarTitleDisplayMode(.inline)
            .deckNavigationBar()
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") { chooser.answer(false) }
                        .disabled(chooser.retrying)
                        .accessibilityIdentifier("cancel-unload")
                }
            }
            .interactiveDismissDisabled(chooser.retrying)
        }
        .foregroundStyle(DeckTheme.text)
        .tint(DeckTheme.accent)
        .presentationBackground(DeckTheme.background)
    }
}
