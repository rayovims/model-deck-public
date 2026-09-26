import Foundation

/// Mirrors the web client's components/ninfer-controls.tsx and the guard's
/// deck_ninfer.py bounds. Change them together.
extension NInferSettings {
    static let kvFormats = ["bf16", "int8", "fp8", "nvfp4", "k8v4"]

    /// The companion draft an official artifact carries: the Qwen3.8 27B NVFP4
    /// artifact ships DFlash2, the 35B-A3B DFlash, every other one only MTP.
    static func draft(fileName: String) -> String {
        let name = fileName.lowercased()
        return name.contains("3_8_27b_nvfp4") ? "dflash2" : name.contains("35b_a3b") ? "dflash" : "mtp"
    }

    /// The speculative decoders a new profile may choose before the guard reports its own.
    static func modes(fileName: String) -> [String] {
        let draft = draft(fileName: fileName)
        return ["none", "mtp"] + (draft == "mtp" ? [] : [draft])
    }

    static func defaults(fileName: String, device: Int = 0) -> NInferSettings {
        let draft = draft(fileName: fileName)
        return NInferSettings(device: device, speculation: draft, draftTokens: draft == "mtp" ? 3 : 7, kvDtype: "fp8",
                              kvCapacity: .auto, prefillChunk: 1024, hostKvMiB: 8192, deviceStateSlots: 1, hostStateSlots: 8,
                              vision: true, preserveThinking: true, cudaGraphs: true, prefixReuse: true, draftHead: true)
    }

    /// A new profile takes the RTX 5090 with the least memory in use.
    static func quietestCard(_ machine: Machine?) -> Int? {
        machine?.gpus?.filter { $0.name.contains("5090") }.min { $0.memoryUsedGiB < $1.memoryUsedGiB }?.index
    }

    static func speculationName(_ mode: String) -> String {
        ["none": "Off", "mtp": "MTP", "dflash2": "DFlash2"][mode] ?? "DFlash"
    }
}

/// The NInfer settings as a form holds them: numbers stay the text the owner
/// typed until they are checked against the guard's bounds.
struct NInferDraft: Equatable {
    enum Number: String, CaseIterable {
        case draftTokens, prefillChunk, hostKvMiB, deviceStateSlots, hostStateSlots

        var title: String {
            switch self {
            case .draftTokens: return "Draft tokens"
            case .prefillChunk: return "Prefill chunk in tokens"
            case .hostKvMiB: return "Host KV cache in MiB"
            case .deviceStateSlots: return "GPU checkpoint slots"
            case .hostStateSlots: return "Host checkpoint slots"
            }
        }

        func problem(_ range: ClosedRange<Int>) -> String {
            let low = range.lowerBound.formatted(), high = range.upperBound.formatted()
            switch self {
            case .draftTokens: return "Enter from \(low) to \(high) draft tokens."
            case .prefillChunk: return "Enter a prefill chunk from \(low) to \(high) tokens."
            case .hostKvMiB: return "Enter a host KV cache from \(low) to \(high) MiB."
            case .deviceStateSlots: return "Enter from \(low) to \(high) GPU checkpoint slots."
            case .hostStateSlots: return "Enter from \(low) to \(high) host checkpoint slots."
            }
        }

        func range(speculation: String) -> ClosedRange<Int> {
            switch self {
            case .draftTokens: return 1...(speculation == "mtp" ? 5 : 15)
            case .prefillChunk: return 128...8192
            case .hostKvMiB: return 0...32_768
            case .deviceStateSlots: return 0...8
            case .hostStateSlots: return 0...32
            }
        }
    }

    static let capacityRange = 512...262_144

    var device: Int
    var speculation: String
    var kvDtype: String
    var fixedCapacity: Bool
    var kvCapacity: String
    var numbers: [Number: String]
    var vision: Bool
    var preserveThinking: Bool
    var cudaGraphs: Bool
    var prefixReuse: Bool
    var draftHead: Bool

    init(_ settings: NInferSettings) {
        device = settings.device
        speculation = settings.speculation
        kvDtype = settings.kvDtype
        if case .tokens(let tokens) = settings.kvCapacity {
            fixedCapacity = true
            kvCapacity = String(tokens)
        } else {
            fixedCapacity = false
            kvCapacity = "131072"
        }
        numbers = [.draftTokens: String(settings.draftTokens), .prefillChunk: String(settings.prefillChunk),
                   .hostKvMiB: String(settings.hostKvMiB), .deviceStateSlots: String(settings.deviceStateSlots),
                   .hostStateSlots: String(settings.hostStateSlots)]
        vision = settings.vision
        preserveThinking = settings.preserveThinking
        cudaGraphs = settings.cudaGraphs
        prefixReuse = settings.prefixReuse
        draftHead = settings.draftHead
    }

    /// MTP drafts at most five tokens, so choosing it lowers a longer draft.
    mutating func choose(speculation mode: String) {
        speculation = mode
        if mode == "mtp", let draft = Int(numbers[.draftTokens] ?? ""), draft > 5 { numbers[.draftTokens] = "5" }
    }

    private func value(_ number: Number) throws -> Int {
        let range = number.range(speculation: speculation)
        guard let value = Int((numbers[number] ?? "").trimmingCharacters(in: .whitespacesAndNewlines)), range.contains(value) else {
            throw DeckAPIError(number.problem(range))
        }
        return value
    }

    /// The settings to send, or the first value outside the guard's bounds.
    func settings() throws -> NInferSettings {
        var capacity = NInferSettings.KVCapacity.auto
        if fixedCapacity {
            guard let tokens = Int(kvCapacity.trimmingCharacters(in: .whitespacesAndNewlines)), Self.capacityRange.contains(tokens) else {
                throw DeckAPIError("Enter a KV capacity from 512 to 262,144 tokens, or choose automatic capacity.")
            }
            capacity = .tokens(tokens)
        }
        return NInferSettings(device: device, speculation: speculation, draftTokens: try value(.draftTokens), kvDtype: kvDtype,
                              kvCapacity: capacity, prefillChunk: try value(.prefillChunk), hostKvMiB: try value(.hostKvMiB),
                              deviceStateSlots: try value(.deviceStateSlots), hostStateSlots: try value(.hostStateSlots),
                              vision: vision, preserveThinking: preserveThinking, cudaGraphs: cudaGraphs,
                              prefixReuse: prefixReuse, draftHead: draftHead)
    }
}
