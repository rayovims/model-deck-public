import XCTest
import UIKit
@testable import ModelDeck

/// The fleet helper and the reply renderer, checked against
/// the same rules the web client applies.
final class FleetTests: XCTestCase {
    private func demoFleet() async throws -> Fleet {
        let data = try await DemoBackend().respond("state")
        return Fleet(try JSONDecoder().decode(DeckState.self, from: data))
    }

    private func model(_ name: String, nodes: Int = 1, machine: String? = nil) -> DeckModel {
        DeckModel(id: "fixture", name: name, context: 8192, nodes: nodes, machine: machine, concurrency: 1, format: "GGUF",
                  ttl: 0, memoryGiB: 1, status: "unloaded", engine: "llama.cpp", managed: true)
    }

    func testMemoryFitComparesTheProfileWithTheTightestMachine() async throws {
        let fleet = try await demoFleet()
        func sized(_ gib: Double, nodes: Int = 1, machine: String? = "head") -> DeckModel {
            var model = model("Sized", nodes: nodes, machine: machine)
            model.memoryGiB = gib
            return model
        }
        let free = try XCTUnwrap(Fleet.memoryReading(try XCTUnwrap(fleet.machine("head")))).free
        XCTAssertEqual(fleet.memoryFit(sized(free - 1)), .fits(freeGiB: free))
        func shortfall(_ fit: Fleet.MemoryFit?) -> (gib: Double, machine: String)? {
            if case .short(let gib, let machine)? = fit { return (gib, machine) }
            return nil
        }
        let alone = try XCTUnwrap(shortfall(fleet.memoryFit(sized(free + 12))))
        XCTAssertEqual(alone.gib, 12, accuracy: 0.001)
        XCTAssertEqual(alone.machine, "Spark 1")
        let pair = try XCTUnwrap(shortfall(fleet.memoryFit(sized((free + 5) * 2, nodes: 2))))
        XCTAssertEqual(pair.gib, 5, accuracy: 0.001, "A pair model splits its size across both Sparks")
        XCTAssertEqual(pair.machine, "Spark 1", "The fuller Spark holds the pair back")
        XCTAssertNil(fleet.memoryFit(sized(0)), "A profile without a size makes no claim")
    }

    func testTelemetryWithoutARegistryJoinsTheDisksByRole() async throws {
        let fleet = try await demoFleet()
        XCTAssertEqual(fleet.machines.map(\.id), ["head", "worker", "m3-ultra", "dual-5090"])
        XCTAssertEqual(fleet.machines.map(\.label), ["Spark 1", "Spark 2", "M3 Ultra", "Dual 5090"])
        XCTAssertEqual(fleet.machine("head")?.telemetry?.id, "spark-1", "spark-1 is the guard's name for the head")
        XCTAssertNotNil(fleet.machine("head")?.disk)
        XCTAssertEqual(fleet.machine("m3-ultra")?.kind, .macStudio)
        XCTAssertEqual(fleet.machine("worker")?.standalone, false)
        XCTAssertEqual(fleet.groups.map(\.id), ["spark-pair"], "Two Sparks without a registry form the pair")
        XCTAssertEqual(fleet.machine("worker")?.group, "spark-pair")
        XCTAssertEqual(fleet.sections.map(\.id), ["group-spark-pair", "m3-ultra", "dual-5090"], "A group takes the place of its first member")
    }

    func testRegistryFieldsAndGroupsFromTheGuardWin() {
        let readings = [
            Machine(id: "head", name: "DGX Spark 1", role: "Head", online: true, label: "Rack A", kind: "dgx-spark"),
            Machine(id: "studio-2", name: "Mac Studio M4", role: "Standalone", online: false, kind: "mac-studio", standalone: true)
        ]
        let disks = [Disk(id: "head", name: "DGX Spark 1", online: true, total: 10, free: 5, reserved: 0),
                     Disk(id: "studio-2", name: "Mac Studio M4", online: true, total: 10, free: 5, reserved: 0)]
        let groups = [MachineGroup(id: "lab", name: "Lab pair", label: "Lab", members: ["head", "studio-2"])]
        let fleet = Fleet(machines: readings, disks: disks, groups: groups)
        XCTAssertEqual(fleet.label("head"), "Rack A")
        XCTAssertEqual(fleet.label("studio-2"), "M4", "A machine without a label is named by its short name")
        XCTAssertEqual(fleet.machine("studio-2")?.online, false, "Telemetry outranks the disk's own reading")
        XCTAssertEqual(fleet.groups.map(\.label), ["Lab"])
        XCTAssertEqual(fleet.modelMachine(machine: "head", nodes: 2), "Lab")
        XCTAssertEqual(fleet.modelMachineIDs(machine: "studio-2", nodes: 2), ["head", "studio-2"])
        XCTAssertEqual(fleet.destinationLabel(["head", "studio-2"]), "Lab")
        XCTAssertEqual(Fleet(machines: [], disks: disks, groups: []).groups, [], "An empty registry means no pair")
    }

    func testTitlesDropAMachineSuffixOnlyWhenItRepeatsTheMachine() async throws {
        let fleet = try await demoFleet()
        XCTAssertEqual(fleet.modelTitle(model("Qwen3.8 Flash Next MLX (M3 Ultra)", machine: "m3-ultra")), "Qwen3.8 Flash Next MLX")
        XCTAssertEqual(fleet.modelTitle(model("Qwen3.8 Flash Next MLX (Mac Studio M3 Ultra)", machine: "m3-ultra")), "Qwen3.8 Flash Next MLX")
        XCTAssertEqual(fleet.modelTitle(model("MiniMax M2.5 (Spark pair)", nodes: 2)), "MiniMax M2.5")
        XCTAssertEqual(fleet.modelTitle(model("MiniMax M2.5 (Both Sparks)", nodes: 2)), "MiniMax M2.5")
        XCTAssertEqual(fleet.modelTitle(model("Llama 3 (Q4_K_M)")), "Llama 3 (Q4_K_M)", "Another suffix is part of the name")
        XCTAssertEqual(fleet.modelTitle(model("Qwen (M3 Ultra)")), "Qwen (M3 Ultra)", "A Spark 1 model named after the Mac keeps its name")
        XCTAssertEqual(fleet.modelMachine(model("x", nodes: 2)), "Spark pair")
        XCTAssertEqual(fleet.destinationLabel(["head", "worker"]), "both Sparks")
        XCTAssertEqual(fleet.destinationLabel(["worker", "m3-ultra"]), "Spark 2 and M3 Ultra")
        XCTAssertEqual(fleet.destinationLabel([]), "—")
        XCTAssertEqual(Fleet.empty.label("worker"), "Spark 2")
        XCTAssertEqual(Fleet.empty.modelMachine(machine: nil, nodes: 2), "Spark pair")
    }

    func testProfileHostMemoryReadingAndMachineSummary() async throws {
        let fleet = try await demoFleet()
        var artifact = Artifact(id: "a", repo: "demo-lab/mlx", revision: "v", name: "MLX weights", format: "mlx",
                                files: [], total: 1, destinations: ["m3-ultra"], completedAt: 0)
        XCTAssertEqual(fleet.profileMachine(artifact), "m3-ultra", "An MLX profile is built on the Mac that holds the copy")
        artifact.format = "gguf"
        artifact.destinations = ["worker"]
        XCTAssertNil(fleet.profileMachine(artifact), "Every other profile needs the files on Spark 1")
        artifact.destinations = ["worker", "head"]
        XCTAssertEqual(fleet.profileMachine(artifact), "head")
        artifact.destinations = ["dual-5090"]
        XCTAssertEqual(fleet.profileMachine(artifact), "dual-5090", "A GGUF copy only a Windows PC holds gets its profile there")
        artifact.destinations = ["dual-5090", "head"]
        XCTAssertEqual(fleet.profileMachine(artifact), "head", "Spark 1 is preferred when it holds a copy too")
        artifact.destinations = ["m3-ultra"]
        XCTAssertEqual(fleet.profileMachine(artifact), "m3-ultra", "A GGUF copy only a Mac holds gets a llama.cpp profile there")
        XCTAssertEqual(formatLabel("ninfer"), "NInfer")
        artifact.format = "safetensors"
        artifact.destinations = ["dual-5090"]
        XCTAssertNil(fleet.profileMachine(artifact), "A vLLM profile runs only on Spark 1")
        artifact.format = "mlx"
        XCTAssertNil(fleet.profileMachine(artifact), "An MLX profile runs only on a Mac")
        artifact.format = "ninfer"
        artifact.destinations = ["head", "dual-5090"]
        XCTAssertEqual(fleet.profileMachine(artifact), "dual-5090", "An NInfer profile runs only on a Windows PC")
        artifact.destinations = ["head"]
        XCTAssertNil(fleet.profileMachine(artifact))
        let reading = try XCTUnwrap(Fleet.memoryReading(try XCTUnwrap(fleet.machine("m3-ultra"))))
        XCTAssertEqual(reading.free, 231.4, accuracy: 0.01)
        XCTAssertEqual(reading.usedPercent, (1 - 231.4 / 256) * 100, accuracy: 0.01)
        XCTAssertFalse(reading.gpu)
        let pc = try XCTUnwrap(Fleet.memoryReading(try XCTUnwrap(fleet.machine("dual-5090"))))
        XCTAssertEqual(pc.free, 53.8, accuracy: 0.01, "A PC's GPUs lead its reading")
        XCTAssertEqual(pc.total, 63.6, accuracy: 0.01)
        XCTAssertTrue(pc.gpu)
        XCTAssertEqual(fleet.machineSummary("dual-5090"), "52% GPU, 50 °C, 61 W")
        XCTAssertEqual(fleet.machine("dual-5090")?.powerAction, .sleep)
        XCTAssertNil(fleet.machine("m3-ultra")?.powerAction, "A machine without power control offers no power change")
        XCTAssertEqual(fleet.machineSummary("head"), "12% GPU, 51 °C, 138 W")
        XCTAssertEqual(fleet.machineSummary("m3-ultra"), "25 of 256 GiB used", "A Mac reports memory only")
        XCTAssertEqual(fleet.machineSummary("nowhere"), "—")
        let offline = Fleet(DemoBackend(scenario: "offline").initialState())
        XCTAssertEqual(offline.machineSummary("head"), "Offline")
        XCTAssertNil(Fleet.memoryReading(try XCTUnwrap(offline.machine("head"))))
    }

    func testNInferDefaultsFollowTheArtifactAndTheQuietestCard() async throws {
        let fleet = try await demoFleet()
        let pc = fleet.machine("dual-5090")?.telemetry
        XCTAssertEqual(NInferSettings.quietestCard(pc), 1, "A new profile takes the 5090 with the least memory in use")
        XCTAssertNil(NInferSettings.quietestCard(fleet.machine("m3-ultra")?.telemetry))
        let flagship = NInferSettings.defaults(fileName: "qwen3_8_27b_nvfp4.ninfer", device: 1)
        XCTAssertEqual(flagship.speculation, "dflash2")
        XCTAssertEqual(flagship.draftTokens, 7)
        XCTAssertEqual(flagship.kvCapacity, .auto)
        XCTAssertEqual(NInferSettings.modes(fileName: "qwen3_6_35b_a3b.ninfer"), ["none", "mtp", "dflash"])
        XCTAssertEqual(NInferSettings.modes(fileName: "qwen3_6_27b.ninfer"), ["none", "mtp"])
        XCTAssertEqual(NInferSettings.defaults(fileName: "qwen3_6_27b.ninfer").draftTokens, 3)

        var draft = NInferDraft(flagship)
        XCTAssertEqual(try draft.settings(), flagship, "An untouched draft sends the settings it was made from")
        draft.choose(speculation: "mtp")
        XCTAssertEqual(draft.numbers[.draftTokens], "5", "MTP drafts at most five tokens")
        draft.numbers[.prefillChunk] = "64"
        XCTAssertThrowsError(try draft.settings()) { XCTAssertEqual($0.localizedDescription, "Enter a prefill chunk from 128 to 8,192 tokens.") }
        draft.numbers[.prefillChunk] = "2048"
        draft.fixedCapacity = true
        draft.kvCapacity = "100"
        XCTAssertThrowsError(try draft.settings())
        draft.kvCapacity = "65536"
        XCTAssertEqual(try draft.settings().kvCapacity, .tokens(65_536))
    }

    func testTaskModelTitlesNameAnNInferCard() async throws {
        let fleet = try await demoFleet()
        let state = DemoBackend().initialState()
        XCTAssertEqual(TaskWords.modelTitle("demo-pc-ninfer", models: state.models, fleet: fleet), "Qwen3.8 27B NVFP4, NInfer on Dual 5090 GPU 1")
        XCTAssertEqual(TaskWords.modelTitle("demo-pc-coder", models: state.models, fleet: fleet), "Qwen Coder 30B, Q4_K_M on Dual 5090")
        var named = try XCTUnwrap(state.models.first { $0.id == "demo-pc-ninfer" })
        named.name = "Qwen NInfer GPU 1"
        XCTAssertEqual(TaskWords.modelTitle(named.id, models: [named], fleet: fleet), "Qwen NInfer GPU 1 on Dual 5090", "A name that already says the card is not repeated")
    }

    @MainActor
    func testSleepAndUnloadConfirmationsNameWhatTheyStop() throws {
        var state = DemoBackend().initialState()
        let fleet = Fleet(state)
        let pc = try XCTUnwrap(fleet.machine("dual-5090"))
        XCTAssertNil(MachinePowerButton.sleepWarning(pc, state: state, fleet: fleet), "An idle machine sleeps without asking")
        XCTAssertEqual(MachinePowerButton.sleepWarning(try XCTUnwrap(fleet.machine("head")), state: state, fleet: fleet),
                       "Qwen 3.5 32B is loaded on Spark 1. Putting it to sleep unloads the model.")
        let lane = try XCTUnwrap(state.lanes?.firstIndex { $0.id == "dual-5090" })
        state.lanes?[lane].activeRequests = 2
        state.lanes?[lane].queuedRequests = 1
        XCTAssertEqual(MachinePowerButton.sleepWarning(pc, state: state, fleet: fleet),
                       "3 requests are in flight on Dual 5090. Putting it to sleep cuts off the requests.")
        state.lanes?[lane].activeRequests = 1
        state.lanes?[lane].queuedRequests = 0
        state.running.append("demo-pc-coder")
        XCTAssertEqual(MachinePowerButton.sleepWarning(pc, state: state, fleet: fleet),
                       "Qwen Coder 30B, Q4_K_M is loaded on Dual 5090, and 1 request is in flight. Putting it to sleep unloads the model and cuts off the request.")

        var model = try XCTUnwrap(state.models.first { $0.id == "demo-qwen-32b" })
        XCTAssertEqual(UnloadConfirmation.message(model, state: state, fleet: fleet), "It frees its memory on Spark 1.")
        model.typicalLoadSeconds = 42
        XCTAssertEqual(UnloadConfirmation.message(model, state: state, fleet: fleet),
                       "It frees its memory on Spark 1. Loading it again takes about 42 s.")
        model.typicalLoadSeconds = 150
        XCTAssertEqual(UnloadConfirmation.message(model, state: state, fleet: fleet),
                       "It frees its memory on Spark 1. Loading it again takes about 2m 30s.")
        let pair = try XCTUnwrap(state.models.first { $0.id == "demo-minimax-dual" })
        XCTAssertEqual(UnloadConfirmation.message(pair, state: state, fleet: fleet), "It frees its memory on Spark 1 and Spark 2.")
    }

    func testLibraryGroupHeadingsReadTheirMachinesFreeMemory() async throws {
        let fleet = try await demoFleet()
        let pair = ["head", "worker"].compactMap(fleet.machine)
        XCTAssertEqual(libraryMemoryWords(pair), "93 and 118 GiB free of 128 each")
        XCTAssertEqual(libraryMemoryWords([try XCTUnwrap(fleet.machine("dual-5090"))]), "54 GiB GPU memory free of 64")
        XCTAssertEqual(libraryMemoryWords(pair + [try XCTUnwrap(fleet.machine("m3-ultra"))]),
                       "93 of 128 GiB free on Spark 1, 118 of 128 GiB free on Spark 2, 231 of 256 GiB free on M3 Ultra")
        let asleep = Fleet(DemoBackend(scenario: "asleep").initialState())
        XCTAssertEqual(libraryMemoryWords([try XCTUnwrap(asleep.machine("dual-5090"))]), "Dual 5090 is asleep")
        XCTAssertEqual(libraryLoadDuration(42.4), "42 s")
        XCTAssertEqual(libraryLoadDuration(95), "1m 35s")
    }

    @MainActor
    func testMachineRequestRowsCountTodaysRequestsForItsModels() throws {
        var state = DemoBackend().initialState()
        let fleet = Fleet(state)
        let now = Date()
        func trace(_ id: String, _ model: String, _ status: String, _ startedAt: Double, _ rate: Double?) -> RequestTrace {
            RequestTrace(id: id, model: model, source: "personal", status: status, startedAt: startedAt, updatedAt: startedAt, cold: false, decodeTps: rate)
        }
        let today = now.timeIntervalSince1970 - 1
        let traces = [trace("a", "demo-pc-coder", "completed", today, 40), trace("b", "demo-pc-ninfer", "completed", today, 60),
                      trace("c", "demo-pc-coder", "generating", today, 90), trace("d", "demo-qwen-32b", "completed", today, 22),
                      trace("e", "demo-pc-coder", "completed", now.timeIntervalSince1970 - 3 * 86_400, 10)]
        let lane = try XCTUnwrap(state.lanes?.firstIndex { $0.id == "dual-5090" })
        var facts = MachineRequests.facts(machines: ["dual-5090"], lane: state.lanes?[lane], state: state, fleet: fleet, traces: traces, now: now)
        XCTAssertEqual(facts.map(\.value), ["None", "3 requests", "50.0 tok/s"], "Only today's requests to its own models, averaging finished ones")
        state.lanes?[lane].activeRequests = 2
        state.lanes?[lane].queuedRequests = 1
        facts = MachineRequests.facts(machines: ["dual-5090"], lane: state.lanes?[lane], state: state, fleet: fleet, traces: [], now: now)
        XCTAssertEqual(facts.map(\.value), ["2 running, 1 queued", "0 requests", "—"])
    }

    func testARepositorySaysWhereItsCopiesAreOrAreHeading() {
        let state = DemoBackend().initialState()
        let fleet = Fleet(state)
        XCTAssertEqual(repositoryCopyPlace(state, repo: "demo-lab/Qwen-Vision-4B-GGUF", fleet: fleet), "Spark pair")
        XCTAssertEqual(repositoryCopyPlace(state, repo: "demo-lab/Llama-3.3-70B-GGUF", fleet: fleet), "Downloading to Spark pair")
        XCTAssertEqual(repositoryCopyPlace(state, repo: "demo-lab/Qwen-Coder-7B-GGUF", fleet: fleet), "Paused on its way to Spark 1")
        XCTAssertNil(repositoryCopyPlace(state, repo: "demo-lab/Research-Model-Safetensors", fleet: fleet), "A failed download holds no copy")
        XCTAssertEqual(repositoryCopyPlace(state, repo: "demo-lab/Qwen-Coder-30B-GGUF", fleet: fleet), "Dual 5090")
    }

    func testALinuxPCCanBeTheHeadAndRunsTheProfilesItsCopiesAllow() throws {
        let kind = try JSONDecoder().decode(Machine.self, from: Data("""
        {"id":"head","name":"Workshop PC","role":"Head","online":false,"label":"Workshop","kind":"linux-pc"}
        """.utf8))
        let fleet = Fleet(machines: [kind, Machine(id: "render", name: "Render box", role: "Standalone", online: true,
                                                   label: "Render", kind: "linux-pc")], disks: [], groups: [])
        let head = try XCTUnwrap(fleet.machine("head"))
        XCTAssertEqual(head.kind, .linuxPC)
        XCTAssertEqual(head.kind.label, "Linux PC")
        XCTAssertEqual(fleet.label("head"), "Workshop")
        XCTAssertTrue(head.gpuMemoryLeads, "Its graphics memory leads, as on a Windows PC")
        var artifact = try XCTUnwrap(DemoBackend().initialState().artifacts.first { $0.format == "gguf" })
        artifact.destinations = ["render"]
        XCTAssertEqual(fleet.profileMachine(artifact), "render")
    }

    func testAWindowsPCIsInferredFromItsNameAndKeepsItsPowerState() {
        func pc(_ power: MachinePower?) -> Fleet {
            Fleet(machines: [Machine(id: "dual-5090", name: "Dual RTX 5090 desktop", role: "Standalone", online: false,
                                     power: power, memoryTotalGiB: 121, memoryAvailableGiB: 100)],
                  disks: [Disk(id: "dual-5090", name: "Dual RTX 5090 desktop", online: false, total: 10, free: 5, reserved: 0)],
                  groups: nil)
        }
        let asleep = pc(MachinePower(control: true, state: "asleep", since: 0))
        let machine = asleep.machines.first
        XCTAssertEqual(machine?.label, "Dual RTX 5090 desktop", "Without a registry label the PC keeps its full name")
        XCTAssertEqual(machine?.kind, .windowsPC)
        XCTAssertEqual(machine?.kind.label, "Windows PC")
        XCTAssertEqual(machine?.online, false)
        XCTAssertEqual(machine?.telemetry?.power?.state, "asleep")
        XCTAssertEqual(asleep.machineSummary("dual-5090"), "Asleep")
        XCTAssertEqual(machine?.powerAction, .wake)
        let waking = pc(MachinePower(control: true, state: "waking", since: 0))
        XCTAssertEqual(waking.machineSummary("dual-5090"), "Waking up")
        XCTAssertNil(waking.machines.first?.powerAction, "Nothing is offered while the machine wakes")
        let unknown = pc(MachinePower(state: "hibernating"))
        XCTAssertEqual(unknown.machineSummary("dual-5090"), "Offline", "An unknown power state is shown by online")
        XCTAssertEqual(unknown.machines.first?.powerAction, .wake)
        XCTAssertEqual(pc(nil).machineSummary("dual-5090"), "Offline")
        XCTAssertNil(pc(nil).machines.first?.powerAction)
        let rack = Fleet(machines: [Machine(id: "rack", name: "Rack node", role: "Standalone", online: true, kind: "rack-server")],
                         disks: [], groups: nil)
        XCTAssertEqual(rack.machines.first?.kind, .machine, "An unknown kind falls back to the name")
    }

    func testTheLaneServingEveryMachine() {
        var state = DemoBackend().initialState()
        state.lanes = [
            Lane(id: "head", machines: ["head", "worker"], activeRequests: 2, queuedRequests: 0, held: false),
            Lane(id: "m3-ultra", machines: ["m3-ultra"], activeRequests: 0, queuedRequests: 0, held: true, operation: "load", model: "demo-mlx-qwen"),
            Lane(id: "dual-5090", machines: ["dual-5090"], activeRequests: 0, queuedRequests: 0, held: false)
        ]
        XCTAssertEqual(state.lane(for: ["head", "worker"])?.id, "head", "The pair shares one lane")
        XCTAssertEqual(state.lane(for: ["worker"])?.id, "head", "A member finds its group's lane")
        XCTAssertEqual(state.lane(for: ["dual-5090"])?.id, "dual-5090", "A standalone machine is its own lane")
        XCTAssertNil(state.lane(for: ["head", "m3-ultra"]), "No lane serves two separate machines")
        XCTAssertTrue(state.laneHeld(["m3-ultra"]))
        XCTAssertFalse(state.laneHeld(["head"]), "Requests never hold a lane")
        state.lanes = nil
        XCTAssertNil(state.lane(for: ["head"]))
        XCTAssertFalse(state.laneHeld(["m3-ultra"]), "A guard without lanes holds nothing")
    }

    func testTheRegistryDraftChecksTheEntryTheWayTheGuardDoes() async throws {
        XCTAssertEqual(MachineRegistryDraft.machineID("Mac Studio M4!"), "mac-studio-m4")
        XCTAssertEqual(MachineRegistryDraft.swapURLError("http://host:9293"), "")
        XCTAssertEqual(MachineRegistryDraft.swapURLError("HTTPS://10.0.0.5:9293/"), "")
        XCTAssertEqual(MachineRegistryDraft.swapURLError("http://[fe80::1%en0]:9293"), "")
        XCTAssertTrue(MachineRegistryDraft.swapURLError("host:9293").hasPrefix("Start the llama-swap URL"))
        XCTAssertTrue(MachineRegistryDraft.swapURLError("http://user:pw@host:9293").hasPrefix("Remove the user name"))
        XCTAssertTrue(MachineRegistryDraft.swapURLError("http://host").hasPrefix("Add the port"))
        XCTAssertTrue(MachineRegistryDraft.swapURLError("http://host:99999").hasPrefix("Add the port"))
        XCTAssertTrue(MachineRegistryDraft.swapURLError("http://host:9293/v1").hasPrefix("Remove /v1"))
        let fleet = try await demoFleet()
        var draft = MachineRegistryDraft(name: "Mac Studio M4", label: "M3 Ultra", ssh: "owner@studio",
                                         swapURL: "http://studio:9293", python: "/Users/owner/mlx/.venv/bin/python")
        XCTAssertTrue(draft.errors(fleet: fleet)["label"]?.contains("already uses this label") == true)
        draft.label = "Both"
        XCTAssertTrue(draft.errors(fleet: fleet)["label"]?.contains("reserved") == true)
        draft.label = "M4"
        XCTAssertTrue(draft.errors(fleet: fleet).values.allSatisfy(\.isEmpty), "\(draft.errors(fleet: fleet))")
        XCTAssertTrue(draft.entry.contains("\"id\" : \"m4\""), draft.entry)
        XCTAssertTrue(draft.entry.contains("\"home\" : \"/Users/owner\""))
        XCTAssertTrue(draft.entry.contains("\"kind\" : \"mac-studio\""))
        draft.python = "/Users/owner/../python"
        XCTAssertTrue(draft.errors(fleet: fleet)["python"]?.contains("..") == true)
        draft.ssh = "-bad@host"
        XCTAssertFalse(draft.errors(fleet: fleet)["ssh"]?.isEmpty ?? true)
        for key in ["home", "models", "mac", "broadcast"] {
            XCTAssertEqual(draft.errors(fleet: fleet)[key], "", "A Mac entry has no \(key) to check")
        }

        var pc = MachineRegistryDraft(name: "Mac Studio M4 Max", label: "M4 Max", ssh: "owner@mac-studio.local",
                                      swapURL: "http://mac-studio.local:9293",
                                      python: "C:/Users/owner/AppData/Local/Programs/Python/Python312/python.exe",
                                      kind: .windowsPC, home: "C:\\Users\\owner")
        XCTAssertTrue(pc.errors(fleet: fleet)["home"]?.contains("absolute Windows path with forward slashes") == true,
                      "\(pc.errors(fleet: fleet))")
        pc.home = "C:/Users/owner"
        pc.models = "D:/model-deck/models"
        pc.mac = "00-00-5E-00-53-01"
        pc.broadcast = "192.168.1.255"
        XCTAssertTrue(pc.errors(fleet: fleet).values.allSatisfy(\.isEmpty), "\(pc.errors(fleet: fleet))")
        XCTAssertTrue(pc.entry.contains("\"kind\" : \"windows-pc\""), pc.entry)
        XCTAssertTrue(pc.entry.contains("\"mac\" : \"00:00:5e:00:53:01\""), "The MAC address is written the way the guard stores it")
        XCTAssertTrue(pc.entry.contains("\"models\" : \"D:/model-deck/models\""), pc.entry)
        pc.mac = "00:00:5e"
        XCTAssertTrue(pc.errors(fleet: fleet)["mac"]?.contains("six hex pairs") == true)
        pc.broadcast = "192.168.1.256"
        XCTAssertFalse(pc.errors(fleet: fleet)["broadcast"]?.isEmpty ?? true)
        XCTAssertTrue(MachineRegistryDraft.swapURLError("http://:9293").hasPrefix("Enter the machine’s host name"))
    }

    // MARK: Markdown

    func testFencesTablesListsQuotesAndHeadingsParse() {
        let text = """
        # Title

        Some *text* here.

        | A | B |
        | --- | --- |
        | 1 | 2 \\| 3 |
        | only |

        - [x] done
        - [ ] todo
        1. first
        2. second
          continued

        ```swift
        let x = 1
        ```
        > quoted
        > words

        ---
        """
        let blocks = Markdown.parse(text)
        XCTAssertEqual(blocks[0], .heading(level: 1, text: "Title"))
        XCTAssertEqual(blocks[1], .paragraph("Some *text* here."))
        XCTAssertEqual(blocks[2], .table(header: ["A", "B"], rows: [["1", "2 | 3"], ["only", ""]]))
        guard case .list(let items) = blocks[3] else { return XCTFail("Expected a list, got \(blocks[3])") }
        XCTAssertEqual(items.map(\.text), ["done", "todo", "first", "second continued"])
        XCTAssertEqual(items.map(\.task), [true, false, nil, nil])
        XCTAssertEqual(items.map(\.number), [nil, nil, 1, 2])
        XCTAssertEqual(blocks[4], .code(language: "swift", source: "let x = 1"))
        XCTAssertEqual(blocks[5], .quote("quoted words"))
        XCTAssertEqual(blocks[6], .rule)
        XCTAssertEqual(blocks.count, 7)
    }

    func testAnUnclosedFenceWhileStreamingKeepsItsCodeAndHTMLStaysText() {
        XCTAssertEqual(Markdown.parse("Start\n\n```python\nprint(1)"), [.paragraph("Start"), .code(language: "python", source: "print(1)")])
        XCTAssertEqual(Markdown.parse("<b>bold</b> text\nmore"), [.paragraph("<b>bold</b> text more")])
        XCTAssertTrue(String(Markdown.inline("<b>bold</b> text").characters).contains("bold"))
        XCTAssertEqual(Markdown.parse("~40 GB to ~80 GB"), [.paragraph("~40 GB to ~80 GB")])
    }

    func testInlineLinksAreKeptOnlyForPublicAddressesAndImagesBecomeLinks() {
        let kept = Markdown.inline("See [docs](https://example.com/a), [file](file:///etc/passwd) and ![alt](https://img.example/x.png).")
        XCTAssertEqual(kept.runs.compactMap(\.link).map(\.absoluteString), ["https://example.com/a", "https://img.example/x.png"])
        XCTAssertTrue(kept.runs.allSatisfy { $0.imageURL == nil }, "Images never load in a reply")
        XCTAssertEqual(String(kept.characters), "See docs, file and alt.")
        XCTAssertNil(Markdown.publicURL(URL(string: "javascript:alert(1)")!))
        XCTAssertNil(Markdown.publicURL(URL(string: "https:///nohost")!))
        XCTAssertNil(Markdown.publicURL(URL(string: "https://bank.example@evil.example/")!), "A username disguises the real host")
        XCTAssertNil(Markdown.publicURL(URL(string: "https://user:secret@example.com/")!))
    }
}
