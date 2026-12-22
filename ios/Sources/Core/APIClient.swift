import Foundation

struct DeckAPIError: Error, LocalizedError, Equatable, Sendable {
    var statusCode: Int?
    var message: String
    /// Present only when the guard asks which resident models may be unloaded.
    var memoryChoice: MemoryChoice?
    /// The server's error code, such as `studio_not_configured`.
    var code: String?
    /// Duet Studio refused a run because duet.py already runs outside it; the same
    /// run may be repeated with `force`.
    var outside = false
    var errorDescription: String? { message }

    init(_ message: String, statusCode: Int? = nil, memoryChoice: MemoryChoice? = nil, code: String? = nil, outside: Bool = false) {
        self.message = message
        self.statusCode = statusCode
        self.memoryChoice = memoryChoice
        self.code = code
        self.outside = outside
    }
}

/// A studio file, or the part of it a byte range asked for.
struct DeckMedia: Equatable, Sendable {
    var data: Data
    var contentType: String?
    /// The whole file's length, from Content-Range or the body of a full answer.
    var totalLength: Int?
}

/// Raised when the owner closes the unload chooser instead of picking models.
struct MemoryChoiceCancelled: Error {}

/// The request delegate refuses *every* redirect, including redirects on the same host.
/// This prevents an administrative bearer key from being forwarded to a different route.
final class DeckRedirectBlocker: NSObject, URLSessionTaskDelegate, @unchecked Sendable {
    func urlSession(_ session: URLSession, task: URLSessionTask,
                    willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest,
                    completionHandler: @escaping (URLRequest?) -> Void) {
        completionHandler(nil)
    }
}

final class DeckAPI: @unchecked Sendable {
    private let baseURL: URL?
    private let token: String
    private let session: URLSession?
    private let demo: DemoBackend?
    private let redirectBlocker = DeckRedirectBlocker()
    private let configurationError: DeckAPIError?

    init(baseURL: URL, token: String, session: URLSession = .shared) {
        self.token = token
        self.demo = nil
        do {
            try Self.validateToken(token)
            self.baseURL = try Self.validatedBaseURL(baseURL.absoluteString)
            self.configurationError = nil
        } catch {
            self.baseURL = nil
            self.configurationError = (error as? DeckAPIError) ?? DeckAPIError("Check the connection details.")
        }
        // Even an injected session cannot enable cookies, disk cache or credential storage.
        // Protocol classes are retained for isolated test transports.
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = session.configuration.protocolClasses
        configuration.urlCache = nil
        configuration.httpCookieStorage = nil
        configuration.urlCredentialStorage = nil
        configuration.httpShouldSetCookies = false
        configuration.requestCachePolicy = .reloadIgnoringLocalAndRemoteCacheData
        configuration.timeoutIntervalForRequest = 45
        configuration.timeoutIntervalForResource = 90
        configuration.waitsForConnectivity = false
        self.session = URLSession(configuration: configuration)
    }

    init(demo: DemoBackend) {
        self.demo = demo
        baseURL = nil
        token = ""
        session = nil
        configurationError = nil
    }

    deinit { session?.invalidateAndCancel() }

    static func validatedBaseURL(_ raw: String) throws -> URL {
        let text = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty, text == raw,
              !text.unicodeScalars.contains(where: { CharacterSet.controlCharacters.contains($0) }),
              let parts = URLComponents(string: text),
              parts.scheme?.lowercased() == "https", let host = parts.host, !host.isEmpty,
              parts.user == nil, parts.password == nil, parts.query == nil, parts.fragment == nil,
              parts.port.map({ (1...65_535).contains($0) }) ?? true,
              !text.contains("\\"), !parts.percentEncodedPath.contains("%"),
              !parts.path.split(separator: "/", omittingEmptySubsequences: false).contains(where: { $0 == "." || $0 == ".." }),
              !parts.path.contains("//"), let url = parts.url else {
            throw DeckAPIError("Enter a complete HTTPS \(Brand.name) address without a username, password, query or fragment.")
        }
        return url
    }

    static func validateToken(_ token: String) throws {
        guard !token.isEmpty, token.utf8.count <= 4_096,
              token.unicodeScalars.allSatisfy({ (33...126).contains($0.value) }) else {
            throw DeckAPIError("Enter the owner key only, without spaces or the “Bearer” prefix.")
        }
    }

    /// Every route is explicitly scoped to the Model Deck guard. Unknown operations fail closed.
    static func validatePath(_ path: String, method: String) throws -> URLComponents {
        guard ["GET", "POST", "PUT", "DELETE"].contains(method),
              !path.isEmpty, path.utf8.count <= 4_096, !path.hasPrefix("/"), !path.contains("\\"),
              !path.unicodeScalars.contains(where: { CharacterSet.controlCharacters.contains($0) }),
              let parts = URLComponents(string: path), parts.scheme == nil, parts.host == nil,
              parts.user == nil, parts.password == nil, parts.fragment == nil,
              !parts.percentEncodedPath.contains("%"),
              !parts.path.split(separator: "/", omittingEmptySubsequences: false).contains(where: { $0 == "." || $0 == ".." || $0.isEmpty }) else {
            throw DeckAPIError("This \(Brand.name) operation is not allowed.")
        }
        let route = parts.path
        let staticRoutes: [String: Set<String>] = [
            "GET": ["state", "chats", "requests", "sessions", "hub/search", "hub/repository", "storage", "orchestration",
                    "studio/projects", "studio/job", "studio/machines", "images"],
            "POST": ["chats", "downloads", "sessions", "models/load", "models/unload", "models/configure", "models/remove-profile", "models/tune", "storage/preview-delete", "storage/delete", "orchestration/tasks", "orchestration/projects", "recovery/resume",
                     "studio/job/stop", "studio/deepseek/start", "studio/deepseek/stop", "images/jobs"],
            "PUT": ["models/settings", "settings/huggingface", "settings/brave"],
            "DELETE": ["requests", "sessions"]
        ]
        var allowed = staticRoutes[method]?.contains(route) == true
        let id = "[a-f0-9]{24}"
        let project = StudioPath.name
        let patterns: [String: [String]] = [
            "GET": ["^images/jobs/\(id)/files/[0-9]{1,2}$", "^chats/\(id)$", "^requests/\(id)$", "^orchestration/tasks/\(id)$",
                    "^studio/projects/\(project)$", "^studio/(file|thumb)/\(project)/\(StudioPath.file)$", "^studio/poster/\(project)$"],
            "POST": ["^images/instances/[a-z0-9][a-z0-9-]{1,63}/(start|stop|free)$", "^chats/\(id)/(messages|stop)$", "^downloads/\(id)/(pause|resume|retry|cancel)$",
                     "^machines/[a-z0-9][a-z0-9-]{1,31}/(wake|sleep)$", "^orchestration/tasks/\(id)/(stop|retry|guidance)$",
                     "^studio/projects/\(project)/run$"],
            "PUT": ["^chats/\(id)/settings$"],
            "DELETE": ["^chats/\(id)$", "^artifacts/\(id)$", "^downloads/\(id)$"]
        ]
        allowed = allowed || (patterns[method] ?? []).contains { route.range(of: $0, options: .regularExpression) != nil }
        guard allowed, route.hasPrefix("studio/") ? route.utf8.count <= 320 : true else {
            throw DeckAPIError("This \(Brand.name) operation is not allowed.")
        }
        if parts.query != nil {
            let thumbnail = route.hasPrefix("studio/thumb/")
            let keys: Set<String> = route == "hub/search" ? ["q", "format"] : route == "requests" ? ["since", "session", "before"]
                : route == "studio/job" ? ["job", "project", "offset"] : thumbnail ? ["w"] : ["repo"]
            guard method == "GET", ["hub/search", "hub/repository", "requests", "studio/job"].contains(route) || thumbnail,
                  let items = parts.queryItems, Set(items.map(\.name)).count == items.count,
                  items.allSatisfy({ keys.contains($0.name) && $0.value != nil &&
                      !($0.value ?? "").unicodeScalars.contains(where: { CharacterSet.controlCharacters.contains($0) }) &&
                      studioQueryValueAllowed($0.name, $0.value ?? "", route: route) }) else {
                throw DeckAPIError("This \(Brand.name) query is not allowed.")
            }
        }
        return parts
    }

    /// The studio's query values are ids, names and whole numbers, never free text.
    private static func studioQueryValueAllowed(_ name: String, _ value: String, route: String) -> Bool {
        guard route.hasPrefix("studio/") else { return true }
        let pattern: String
        switch name {
        case "job": pattern = "^[A-Za-z0-9-]{1,40}$"
        case "project": pattern = "^\(StudioPath.name)$"
        case "offset": pattern = "^[0-9]{1,12}$"
        case "w": pattern = "^[0-9]{2,4}$"
        default: return false
        }
        return value.range(of: pattern, options: .regularExpression) != nil
    }

    func request<T: Decodable>(_ path: String, method: String = "GET", body: JSONValue? = nil) async throws -> T {
        let data = try await perform(path, method: method, body: body)
        do { return try JSONDecoder().decode(T.self, from: data) }
        catch { throw DeckAPIError("The server returned data this version of \(Brand.name) could not read. Refresh or update the app.") }
    }

    func send(_ path: String, method: String = "POST", body: JSONValue? = nil) async throws {
        _ = try await perform(path, method: method, body: body)
    }

    /// A studio image or video, whole or the bytes `range` names, through the same
    /// scoped session and key as every other request.
    func media(_ path: String, range: ClosedRange<Int>? = nil) async throws -> DeckMedia {
        guard ["studio/file/", "studio/thumb/", "studio/poster/", "images/jobs/"].contains(where: path.hasPrefix) else {
            throw DeckAPIError("This \(Brand.name) operation is not allowed.")
        }
        if let range, range.lowerBound < 0 || range.count > 16 * 1_024 * 1_024 {
            throw DeckAPIError("This \(Brand.name) operation is not allowed.")
        }
        if let demo {
            _ = try Self.validatePath(path, method: "GET")
            return try await demo.respondMedia(path, range: range)
        }
        let (data, response) = try await transfer(path, method: "GET", body: nil, range: range, accept: "*/*")
        let type = response?.value(forHTTPHeaderField: "Content-Type")
        // A server that ignores Range answers 200 with the whole file; the range is cut from it.
        guard let range, response?.statusCode == 206 else {
            let part = range.map { data.subdata(in: min($0.lowerBound, data.count)..<min($0.upperBound + 1, data.count)) } ?? data
            return DeckMedia(data: part, contentType: type, totalLength: data.count)
        }
        let total = response?.value(forHTTPHeaderField: "Content-Range").flatMap { $0.split(separator: "/").last }.flatMap { Int($0) }
        return DeckMedia(data: data.prefix(range.count), contentType: type, totalLength: total)
    }

    private func perform(_ path: String, method: String, body: JSONValue?) async throws -> Data {
        try await transfer(path, method: method, body: body, range: nil, accept: "application/json").data
    }

    private func transfer(_ path: String, method: String, body: JSONValue?, range: ClosedRange<Int>?,
                          accept: String) async throws -> (data: Data, response: HTTPURLResponse?) {
        try Task.checkCancellation()
        let route = try Self.validatePath(path, method: method)
        guard !(body != nil && ["GET", "DELETE"].contains(method)) else {
            throw DeckAPIError("This request cannot include a body.")
        }
        if let configurationError { throw configurationError }
        if let demo { return (try await demo.respond(path, method: method, body: body), nil) }
        guard let baseURL, let session, var destination = URLComponents(url: baseURL, resolvingAgainstBaseURL: false) else {
            throw DeckAPIError("Add your \(Brand.name) connection to continue.")
        }
        destination.percentEncodedPath = baseURL.path.trimmingCharacters(in: CharacterSet(charactersIn: "/")).isEmpty
            ? "/" + route.percentEncodedPath
            : baseURL.path.trimmingCharacters(in: CharacterSet(charactersIn: "/")).withLeadingSlash + "/" + route.percentEncodedPath
        destination.percentEncodedQuery = route.percentEncodedQuery
        guard let url = destination.url else { throw DeckAPIError("Check the \(Brand.name) address.") }
        var request = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalAndRemoteCacheData, timeoutInterval: 45)
        request.httpMethod = method
        request.setValue("Bearer " + token, forHTTPHeaderField: "Authorization")
        request.setValue(accept, forHTTPHeaderField: "Accept")
        if let range { request.setValue("bytes=\(range.lowerBound)-\(range.upperBound)", forHTTPHeaderField: "Range") }
        request.setValue("no-store, no-cache", forHTTPHeaderField: "Cache-Control")
        request.setValue("no-cache", forHTTPHeaderField: "Pragma")
        request.httpShouldHandleCookies = false
        if let body {
            do { request.httpBody = try JSONEncoder().encode(body) }
            catch { throw DeckAPIError("The request contains a value that cannot be sent.") }
            guard (request.httpBody?.count ?? 0) <= 8 * 1_024 * 1_024 else {
                throw DeckAPIError("The request is too large. Shorten the message or remove attachments.")
            }
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        }
        let data: Data
        let response: URLResponse
        do {
            (data, response) = try await session.data(for: request, delegate: redirectBlocker)
        } catch is CancellationError { throw CancellationError() }
        catch let error as URLError {
            if error.code == .cancelled { throw CancellationError() }
            switch error.code {
            case .notConnectedToInternet, .networkConnectionLost:
                throw DeckAPIError("Connection lost. Check your network, then refresh. Your saved chats remain on the server.")
            case .timedOut:
                throw DeckAPIError("The server took too long to respond. Refresh to check whether the operation completed before trying again.")
            case .serverCertificateUntrusted, .serverCertificateHasBadDate, .serverCertificateHasUnknownRoot, .serverCertificateNotYetValid, .secureConnectionFailed:
                throw DeckAPIError("A secure connection could not be verified. Check the HTTPS address and its certificate.")
            default:
                throw DeckAPIError("Could not reach \(Brand.name). Check the server address and your network, then refresh.")
            }
        } catch {
            throw DeckAPIError("Could not reach \(Brand.name). Check the connection and refresh.")
        }
        try Task.checkCancellation()
        guard let http = response as? HTTPURLResponse else { throw DeckAPIError("The server returned an unexpected response.") }
        guard (200...299).contains(http.statusCode) else {
            if (300...399).contains(http.statusCode) {
                throw DeckAPIError("The server redirected this request. Use the final HTTPS \(Brand.name) address in Connection.", statusCode: http.statusCode)
            }
            let envelope = (try? JSONDecoder().decode(JSONValue.self, from: data))?.object?["error"]?.object
            throw DeckAPIError(Self.message(from: data, status: http.statusCode, token: token), statusCode: http.statusCode,
                               memoryChoice: http.statusCode == 409 ? Self.memoryChoice(from: data) : nil,
                               code: envelope?["code"]?.string, outside: envelope?["outside"]?.bool == true)
        }
        guard data.count <= 16 * 1_024 * 1_024 else { throw DeckAPIError("The response is too large to display. Open a smaller conversation.") }
        return (data, http)
    }

    /// Only the guard's structured, bounded unload plan is forwarded, and only on
    /// the one status code that asks for a choice.
    private static func memoryChoice(from data: Data) -> MemoryChoice? {
        guard let value = try? JSONDecoder().decode(JSONValue.self, from: data),
              let error = value.object?["error"]?.object,
              error["code"]?.string == "unload_required" else { return nil }
        return MemoryChoice.validated(error["memoryChoice"])
    }

    private static func message(from data: Data, status: Int, token: String) -> String {
        if status == 401 || status == 403 { return "The owner key was not accepted (HTTP \(status)). Update it in Connection." }
        if let value = try? JSONDecoder().decode(JSONValue.self, from: data), let object = value.object,
           let text = object["error"]?.object?["message"]?.string ?? object["error"]?.string ?? object["detail"]?.string ?? object["message"]?.string,
           !text.isEmpty {
            let redacted = text.replacingOccurrences(of: token, with: "[redacted]")
            return String(redacted.filter { !$0.isNewline && !$0.isASCIIControl }.prefix(500))
        }
        switch status {
        case 404: return "This \(Brand.name) operation was not found (HTTP 404). Check the server address or update the app."
        case 409: return "The fleet is busy or reserved. Refresh its status before trying again."
        case 429: return "The server is receiving too many requests. Wait a moment, then refresh."
        case 500...599: return "\(Brand.name) is temporarily unavailable (HTTP \(status)). Try refreshing shortly."
        default: return "The request could not be completed (HTTP \(status)). Refresh and check the current status."
        }
    }
}

private extension String { var withLeadingSlash: String { "/" + self } }
private extension Character {
    var isASCIIControl: Bool { unicodeScalars.contains { $0.value < 32 || $0.value == 127 } }
}
