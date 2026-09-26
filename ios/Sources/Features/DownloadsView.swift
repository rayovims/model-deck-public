import SwiftUI

struct DownloadsView: View {
    @Environment(DeckStore.self) private var store
    @Environment(\.dismiss) private var dismiss
    /// Held here by download id, not in the row: a transfer that changes state moves
    /// to another group, and a row-owned question would close with the old row.
    @State private var confirmation: DownloadConfirmation?
    /// Downloads whose request is on its way, so their controls cannot fire twice.
    @State private var working: Set<String> = []

    private var jobs: [DeckDownload] { (store.state?.downloads ?? []).sorted { $0.createdAt > $1.createdAt } }
    private var transferring: [DeckDownload] { jobs.filter { LiveMetrics.activeStatus($0.status) } }
    private var completed: [DeckDownload] { jobs.filter { $0.status == "completed" } }
    private var stopped: [DeckDownload] { jobs.filter { !LiveMetrics.activeStatus($0.status) && $0.status != "completed" } }

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 22) {
                    VStack(alignment: .leading, spacing: 8) {
                        if store.isDemo { LibraryDemoLabel() }
                        Text("Downloads continue on the server when you close the app. Progress is verified against the source checksums.")
                            .font(.deck(.subheadline))
                            .foregroundStyle(DeckTheme.muted)
                            .fixedSize(horizontal: false, vertical: true)
                        if store.state?.locked == true {
                            Label("Transfers pause during recovery. Queued downloads continue when it finishes.", systemImage: "pause.circle")
                                .font(.deck(.footnote))
                                .foregroundStyle(DeckTheme.muted)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                    }
                    .padding(.horizontal, 4)
                    if jobs.isEmpty {
                        EmptyState(title: "No downloads yet", message: "Choose a repository in Discover, then select a format and storage destination.", symbol: "arrow.down.circle")
                        Button {
                            store.selectedTab = .discover
                            dismiss()
                        } label: {
                            Text("Discover models").frame(maxWidth: .infinity)
                        }
                        .buttonStyle(.deckProminent)
                    } else {
                        if !transferring.isEmpty { group("In progress", jobs: transferring) }
                        if !stopped.isEmpty { group("Stopped", jobs: stopped) }
                        if !completed.isEmpty { group("Completed", jobs: completed) }
                    }
                }
                .padding(.horizontal, 16)
                .padding(.top, 8)
                .padding(.bottom, 40)
                .frame(maxWidth: 720, alignment: .leading)
                .frame(maxWidth: .infinity)
            }
            .background(DeckTheme.background)
            .navigationTitle("Downloads")
            .navigationBarTitleDisplayMode(.inline)
            .deckNavigationBar()
            .refreshable { await store.refresh() }
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("Done") { dismiss() }.accessibilityIdentifier("close-downloads")
                }
            }
        }
        .alert(confirmation?.kind == .delete ? "Delete partial download?" : "Cancel download?",
               isPresented: Binding(get: { confirmation != nil }, set: { if !$0 { confirmation = nil } }),
               presenting: confirmation) { asked in
            if asked.kind == .delete {
                Button("Delete partial files", role: .destructive) { Task { await deletePartial(asked.id) } }
                Button("Keep partial files", role: .cancel) { confirmation = nil }
            } else {
                Button("Cancel download", role: .destructive) { Task { await control(asked.id, "cancel") } }
                Button("Keep downloading", role: .cancel) { confirmation = nil }
            }
        } message: { asked in
            Text(asked.kind == .delete
                 ? "Delete partial files for “\(asked.name)” from \(asked.destination). This removes the saved download progress."
                 : "Stop downloading “\(asked.name)” to \(asked.destination). Partial files stay available to resume later.")
        }
        .foregroundStyle(DeckTheme.text)
        .tint(DeckTheme.accent)
        .presentationBackground(DeckTheme.background)
    }

    private func control(_ id: String, _ verb: String) async {
        guard let api = store.api, !working.contains(id) else { return }
        working.insert(id)
        await store.perform { try await api.send("downloads/\(id)/\(verb)", body: .object([:])) }
        guard api === store.api else { return }
        working.remove(id)
        if confirmation?.id == id { confirmation = nil }
    }

    private func deletePartial(_ id: String) async {
        guard let api = store.api, store.canManage, !working.contains(id) else { return }
        working.insert(id)
        await store.perform { try await api.send("downloads/\(id)", method: "DELETE") }
        guard api === store.api else { return }
        working.remove(id)
        if confirmation?.id == id { confirmation = nil }
    }

    private func group(_ title: String, jobs: [DeckDownload]) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            ScreenSection(title, detail: DeckFormat.count(jobs.count, "download", "downloads"))
            DeckGroup {
                ForEach(Array(jobs.enumerated()), id: \.element.id) { index, job in
                    DownloadRow(job: job, divider: index < jobs.count - 1, working: working.contains(job.id),
                                control: { verb in Task { await control(job.id, verb) } },
                                confirm: { kind in
                                    confirmation = DownloadConfirmation(id: job.id, kind: kind, name: job.name,
                                                                        destination: store.fleet.destinationLabel(job.destinations))
                                })
                }
            }
        }
    }
}

/// A download's readings, shared by Discover and the Downloads sheet: its name
/// over the bytes received, the meter, and where it is going with the rate and
/// the time left while bytes arrive. Anything the download does not report is
/// left out rather than invented.
struct TransferProgress: View {
    @Environment(DeckStore.self) private var store
    @Environment(\.dynamicTypeSize) private var typeSize
    let job: DeckDownload
    /// The state mark before the name, where rows in every state sit together.
    var mark: Bool = false
    /// A muted line under the name, such as the repository.
    var subtitle: String? = nil

    private var stopped: Bool { ["paused", "failed", "cancelled"].contains(job.status) }
    private var fraction: Double { job.total > 0 ? min(1, max(0, Double(job.bytes) / Double(job.total))) : 0 }
    private var rate: String? {
        guard job.status == "downloading", job.speed.isFinite, job.speed > 0 else { return nil }
        return DeckFormat.bytes(Int(min(job.speed, 9_000_000_000_000_000))) + "/s"
    }
    private var timeLeft: String? {
        guard rate != nil, job.total > job.bytes else { return nil }
        return Self.timeLeft(seconds: Double(job.total - job.bytes) / job.speed)
    }
    private var bytes: String { Self.bytesReading(job.bytes, of: job.total) }
    private var form: StateMark.Form {
        switch job.status {
        case "downloading", "completed": return .live
        case "failed": return .unavailable
        case "queued", "paused", "cancelled": return .idle
        default: return .changing
        }
    }
    /// "To Both Sparks · 138.3 MB/s" while bytes arrive, else the destination and
    /// the status word.
    private var route: String {
        let destination = store.fleet.destinationLabel(job.destinations)
        return (job.status == "completed" ? "On " : "To ") + destination + " · " + (rate ?? DeckFormat.status(job.status))
    }
    private var trailing: String? {
        if let timeLeft { return timeLeft }
        if job.status == "completed", let completedAt = job.completedAt { return DeckFormat.recency(completedAt) }
        return nil
    }

    var body: some View {
        let layout = typeSize.isAccessibilitySize
            ? AnyLayout(VStackLayout(alignment: .leading, spacing: 4))
            : AnyLayout(HStackLayout(alignment: .firstTextBaseline, spacing: 12))
        VStack(alignment: .leading, spacing: 8) {
            VStack(alignment: .leading, spacing: 3) {
                layout {
                    HStack(alignment: .firstTextBaseline, spacing: 8) {
                        if mark { StateMark(form).centredOnCapitals(of: .callout) }
                        Text(job.name).font(.deck(.callout, .semibold)).foregroundStyle(DeckTheme.text)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    Text(bytes).font(.deckMono(.caption)).foregroundStyle(DeckTheme.muted)
                        .fixedSize(horizontal: false, vertical: true)
                }
                if let subtitle {
                    Text(subtitle).font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            DeckMeter(fraction: fraction, color: stopped ? DeckTheme.muted : DeckTheme.text, live: rate != nil)
            layout {
                Text(route).font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                    .fixedSize(horizontal: false, vertical: true)
                    .frame(maxWidth: .infinity, alignment: .leading)
                if let trailing {
                    Text(trailing).font(.deckMono(.caption)).foregroundStyle(DeckTheme.muted)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(job.name)
        .accessibilityValue([DeckFormat.status(job.status), subtitle, bytes, "\(Int(fraction * 100)) percent",
                             rate.map { $0.replacingOccurrences(of: "/s", with: " per second") }, timeLeft]
            .compactMap { $0 }.joined(separator: ", "))
    }

    /// "17 of 42 GB" while the readings share a unit, else each in full.
    static func bytesReading(_ bytes: Int, of total: Int) -> String {
        let unit = ByteCountFormatter()
        unit.countStyle = .binary
        unit.includesCount = false
        guard unit.string(fromByteCount: Int64(bytes)) == unit.string(fromByteCount: Int64(total)) else {
            return "\(DeckFormat.bytes(bytes)) of \(DeckFormat.bytes(total))"
        }
        let count = ByteCountFormatter()
        count.countStyle = .binary
        count.includesUnit = false
        return "\(count.string(fromByteCount: Int64(bytes))) of \(DeckFormat.bytes(total))"
    }

    /// "3 min left" from the bytes still to come at the current rate.
    static func timeLeft(seconds: Double) -> String {
        guard seconds.isFinite else { return "—" }
        if seconds < 60 { return "\(max(1, Int(seconds.rounded()))) s left" }
        if seconds < 3_600 { return "\(max(1, Int((seconds / 60).rounded()))) min left" }
        let hours = Int(seconds / 3_600)
        let minutes = Int((seconds - Double(hours) * 3_600) / 60)
        return "\(hours) h \(minutes) min left"
    }
}

/// One transfer in the sheet: its readings, each machine's share of a two-machine
/// copy, what went wrong, and the controls that apply to its state.
private struct DownloadConfirmation: Identifiable, Equatable {
    enum Kind { case cancel, delete }
    /// The download's id, which survives the row moving between groups.
    let id: String
    let kind: Kind
    let name: String
    let destination: String
}

private struct DownloadRow: View {
    @Environment(DeckStore.self) private var store
    let job: DeckDownload
    let divider: Bool
    let working: Bool
    let control: (String) -> Void
    let confirm: (DownloadConfirmation.Kind) -> Void
    private var canControl: Bool { store.isConnected && store.isReachable && store.state?.online == true && !store.isBusy && !working }
    private var isTransferring: Bool { ["queued", "downloading", "verifying"].contains(job.status) }
    private var isStopped: Bool { ["paused", "failed", "cancelled"].contains(job.status) }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            VStack(alignment: .leading, spacing: 10) {
                TransferProgress(job: job, mark: true, subtitle: job.repo)
                if job.destinations.count > 1 {
                    VStack(alignment: .leading, spacing: 6) {
                        ForEach(job.destinations, id: \.self) { destination in
                            let target = job.targets[destination]
                            HStack(alignment: .firstTextBaseline, spacing: 12) {
                                Text(store.fleet.label(destination)).font(.deck(.footnote)).foregroundStyle(DeckTheme.muted)
                                Spacer(minLength: 0)
                                Text(target.map { "\(DeckFormat.status($0.status)) · \(DeckFormat.bytes($0.bytes))" } ?? "Waiting")
                                    .font(.deckMono(.caption)).foregroundStyle(DeckTheme.muted)
                                    .multilineTextAlignment(.trailing)
                            }
                            .accessibilityElement(children: .combine)
                        }
                    }
                }
                if let error = job.error, !error.isEmpty {
                    Label(error, systemImage: "exclamationmark.circle")
                        .font(.deck(.footnote))
                        .foregroundStyle(DeckTheme.error)
                        .fixedSize(horizontal: false, vertical: true)
                }
                if isStopped {
                    Text("Partial files are kept so the transfer can resume.")
                        .font(.deck(.footnote))
                        .foregroundStyle(DeckTheme.muted)
                        .fixedSize(horizontal: false, vertical: true)
                }
                if isTransferring {
                    ViewThatFits(in: .horizontal) {
                        HStack(spacing: 8) { transferControls }
                        VStack(alignment: .leading, spacing: 0) { transferControls }
                    }
                } else if isStopped {
                    ViewThatFits(in: .horizontal) {
                        HStack(spacing: 8) { stoppedControls }
                        VStack(alignment: .leading, spacing: 0) { stoppedControls }
                    }
                } else if job.status == "completed" {
                    Label("Checksum verified, available in Library", systemImage: "checkmark.shield")
                        .font(.deck(.footnote))
                        .foregroundStyle(DeckTheme.ready)
                        .fixedSize(horizontal: false, vertical: true)
                } else if ["pausing", "cancelling"].contains(job.status) {
                    HStack(spacing: 10) {
                        ProgressView().tint(DeckTheme.muted)
                        Text(job.status == "pausing" ? "Finishing the pause…" : "Stopping the download…")
                            .font(.deck(.footnote))
                            .foregroundStyle(DeckTheme.muted)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
            }
            .padding(.horizontal, 16)
            .padding(.vertical, 12)
            if divider { DeckRule() }
        }
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("download-row-\(job.id)")
    }

    @ViewBuilder private var transferControls: some View {
        Button("Pause") { control("pause") }
            .buttonStyle(.deckPill(.quiet))
            .disabled(!canControl)
            .accessibilityIdentifier("pause-download-\(job.id)")
        Button("Cancel", role: .destructive) { confirm(.cancel) }
            .buttonStyle(.deckPill(.destructive))
            .disabled(!canControl)
            .accessibilityIdentifier("cancel-download-\(job.id)")
    }

    @ViewBuilder private var stoppedControls: some View {
        if job.status == "failed" {
            Button("Retry download") { control("retry") }
                .buttonStyle(.deckPill)
                .disabled(!canControl)
                .accessibilityIdentifier("retry-download-\(job.id)")
        } else {
            Button("Resume") { control("resume") }
                .buttonStyle(.deckPill)
                .disabled(!canControl)
                .accessibilityIdentifier("resume-download-\(job.id)")
        }
        Button("Delete partial files", role: .destructive) { confirm(.delete) }
            .buttonStyle(.deckPill(.destructive))
            .disabled(!store.canManage || working)
            .accessibilityIdentifier("delete-download-\(job.id)")
    }
}
