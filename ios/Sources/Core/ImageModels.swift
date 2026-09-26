import Foundation

struct ImageIndex: Codable {
    var instances: [ImageInstance]
    var jobs: [ImageJob]
    var storage: [GenerationStorage]? = nil
}
struct ImageInstance: Codable, Identifiable {
    var id: String
    var machine: String
    var name: String
    var online: Bool
    var running: Int?
    var queued: Int?
    var canStart: Bool
    var canStop: Bool
    var problem: String?
    var checkpoints: [String]
    var workflows: [ImageRecipe]
    var devices: [ImageDevice]
    var models: [GenerationModel]? = nil
    var isBusy: Bool { (running ?? 0) > 0 || (queued ?? 0) > 0 }
}
struct ImageRecipe: Codable, Identifiable {
    var id: String
    var name: String
    var fields: [String]
}
struct ImageDevice: Codable {
    var name: String
    var vram_total: Int?
    var vram_free: Int?
    var torch_vram_total: Int?
    var torch_vram_free: Int?
}
struct ImageJob: Codable, Identifiable {
    var id: String
    var instance: String
    var machine: String
    var prompt: String
    var seed: Int
    var workflow: String
    var createdAt: Double
    var status: String
    var error: String?
    var images: [String]
    var kind: String? = nil
    var model: String? = nil
    var media: [GenerationMedia]? = nil
}
struct GenerationModel: Codable, Identifiable {
    var id: String
    var name: String
    var kind: String
    var acceptsImage: Bool
}
struct GenerationMedia: Codable {
    var path: String
    var kind: String
}
struct GenerationStorage: Codable, Identifiable {
    var id: String
    var machine: String
    var name: String
    var checkedAt: Double
    var groups: [StorageReading]
    var problem: String?
}
struct StorageReading: Codable {
    var name: String
    var bytes: Int
    var files: Int
}
