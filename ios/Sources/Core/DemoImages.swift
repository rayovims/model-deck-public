import Foundation

/// Isolated fixture image jobs; never contacts a machine or launches a process.
struct DemoImages {
    var online = true
    var reserved = 8 * 1024 * 1024 * 1024
    var jobs: [ImageJob] = []
    var counter = 1
    static let pixel = Data(base64Encoded: "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/l9sAAAAASUVORK5CYII=")!

    mutating func respond(_ path: String, method: String, payload: [String: JSONValue], locked: Bool) throws -> Data {
        let now = Date().timeIntervalSince1970
        for n in jobs.indices where now - jobs[n].createdAt > 1 && jobs[n].status == "queued" {
            jobs[n].status = "completed"
            let path = "images/jobs/\(jobs[n].id)/files/0"
            jobs[n].media = [GenerationMedia(path: path, kind: jobs[n].kind ?? "image")]
            jobs[n].images = jobs[n].kind == "video" ? [] : [path]
        }
        let active = jobs.contains { $0.status == "queued" }
        if method == "GET" && path == "images" {
            return try JSONEncoder().encode(ImageIndex(instances: [ImageInstance(id: "fixture-comfy", machine: "dual-5090", name: "ComfyUI port 8188", online: online,
                running: online ? (active ? 1 : 0) : nil, queued: online ? 0 : nil, canStart: true, canStop: true,
                problem: online ? nil : "The demo instance is stopped. Start ComfyUI to generate images.",
                checkpoints: online ? ["fixture-sdxl.safetensors"] : [], workflows: [],
                devices: online ? [ImageDevice(name: "Fixture GPU", vram_total: 32 * 1024 * 1024 * 1024, vram_free: 24 * 1024 * 1024 * 1024,
                                               torch_vram_total: reserved, torch_vram_free: 0)] : [],
                models: online ? [GenerationModel(id: "fixture-sd", name: "Fixture SDXL", kind: "image", acceptsImage: false), GenerationModel(id: "fixture-ltx", name: "Fixture LTX 2", kind: "video", acceptsImage: true)] : [])], jobs: jobs,
                storage: [GenerationStorage(id: "fixture-disk", machine: "dual-5090", name: "ComfyUI", checkedAt: now,
                    groups: [StorageReading(name: "Models", bytes: 12 * 1024 * 1024 * 1024, files: 3)], problem: nil)]))
        }
        guard method == "POST", !locked else { throw DeckAPIError("The machines are recovering. Wait for recovery before changing ComfyUI.", statusCode: 409) }
        if path == "images/jobs" {
            guard online, payload["instance"]?.string == "fixture-comfy", (["fixture-sd", "fixture-ltx"].contains(payload["model"]?.string ?? "") || payload["checkpoint"]?.string == "fixture-sdxl.safetensors"),
                  let prompt = payload["prompt"]?.string, !prompt.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
                throw DeckAPIError("Choose an online instance, model and image prompt.", statusCode: 409)
            }
            let job = ImageJob(id: String(format: "%024x", counter), instance: "fixture-comfy", machine: "dual-5090", prompt: prompt,
                               seed: Int(payload["seed"]?.number ?? 42), workflow: "checkpoint", createdAt: now, status: "queued", error: nil, images: [], kind: payload["model"]?.string == "fixture-ltx" ? "video" : "image")
            counter += 1; jobs.insert(job, at: 0)
            return try JSONEncoder().encode(job)
        }
        guard path.hasPrefix("images/instances/fixture-comfy/"), !active else { throw DeckAPIError("The instance has running work. Wait for it to finish.", statusCode: 409) }
        switch path.split(separator: "/").last {
        case "start": online = true
        case "stop": online = false
        case "free": reserved = 0
        default: throw DeckAPIError("Image operation not found.", statusCode: 404)
        }
        return Data("{}".utf8)
    }
}
