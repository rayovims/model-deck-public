import Foundation

/// Mirrors the web client's OpenCode export (model-deck/lib/model-settings.ts) so
/// both clients hand OpenCode the same provider, limits, sampling defaults and
/// reasoning variants for a model.
enum OpenCodeConfig {
    static func defaults(for model: DeckModel) -> GenerationSettings {
        var values = model.defaults ?? GenerationSettings()
        values.temperature = values.temperature ?? 0.7
        values.top_p = values.top_p ?? 1
        values.max_tokens = values.max_tokens ?? min(4096, max(128, model.context / 4))
        return values
    }

    static func reasoningBody(_ model: DeckModel, effort: String?, thinking: Bool?) -> [String: JSONValue] {
        let capabilities = model.capabilities ?? ModelCapabilities()
        var kwargs: [String: JSONValue] = [:]
        if let effort, capabilities.effortLevels.contains(effort) { kwargs["reasoning_effort"] = .string(effort) }
        if let thinking, capabilities.thinking { kwargs[capabilities.thinkingKey ?? "enable_thinking"] = .bool(thinking) }
        if capabilities.reasoningFormat == "top-level" {
            var body = kwargs
            if let effort = body.removeValue(forKey: "reasoning_effort") { body["reasoningEffort"] = effort }
            return body
        }
        return kwargs.isEmpty ? [:] : ["chat_template_kwargs": .object(kwargs)]
    }

    static func configuration(baseURL: String, model: DeckModel) -> JSONValue {
        let capabilities = model.capabilities ?? ModelCapabilities()
        let defaults = defaults(for: model)
        var variants: [String: JSONValue] = [:]
        for effort in capabilities.effortLevels {
            variants[effort] = .object(reasoningBody(model, effort: effort, thinking: capabilities.thinking ? true : nil))
        }
        if capabilities.thinking {
            variants["thinking"] = .object(reasoningBody(model, effort: defaults.reasoning_effort, thinking: true))
            variants["fast"] = .object(reasoningBody(model, effort: nil, thinking: false))
        }
        var options: [String: JSONValue] = ["temperature": .number(defaults.temperature ?? 0.7), "top_p": .number(defaults.top_p ?? 1)]
        if let seed = defaults.seed { options["seed"] = .number(Double(seed)) }
        for (key, value) in reasoningBody(model, effort: defaults.reasoning_effort, thinking: defaults.thinking) { options[key] = value }
        var profile: [String: JSONValue] = [
            "name": .string(model.name),
            "limit": .object(["context": .number(Double(model.context)), "output": .number(Double(defaults.max_tokens ?? 4096))]),
            "options": .object(options)
        ]
        if capabilities.thinking || !capabilities.effortLevels.isEmpty { profile["reasoning"] = .bool(true) }
        if !variants.isEmpty { profile["variants"] = .object(variants) }
        return .object([
            "$schema": .string("https://opencode.ai/config.json"),
            "model": .string("model-deck/" + model.id),
            "small_model": .string("model-deck/" + model.id),
            "provider": .object(["model-deck": .object([
                "npm": .string("@ai-sdk/openai-compatible"),
                "name": .string("\(Brand.name) LAN"),
                "options": .object(["baseURL": .string(baseURL)]),
                "models": .object([model.id: .object(profile)])
            ])])
        ])
    }

    static func json(baseURL: String, model: DeckModel) -> String {
        pretty(configuration(baseURL: baseURL, model: model))
    }

    /// The model's own entry, to paste inside an existing provider's `models`
    /// object: the object's braces and one level of indentation removed.
    static func modelEntry(baseURL: String, model: DeckModel) -> String {
        guard let models = configuration(baseURL: baseURL, model: model).object?["provider"]?.object?["model-deck"]?.object?["models"] else { return "" }
        let lines = pretty(models).components(separatedBy: "\n")
        return lines.dropFirst().dropLast().map { String($0.dropFirst(2)) }.joined(separator: "\n")
    }

    private static func pretty(_ value: JSONValue) -> String {
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys, .withoutEscapingSlashes]
        guard let data = try? encoder.encode(value) else { return "{}" }
        return String(decoding: data, as: UTF8.self)
    }
}
