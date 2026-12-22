import Foundation
import Security

enum KeychainStore {
    /// Scoped to the bundle id, so a build with another bundle prefix keeps its own key.
    private static let service = (Bundle.main.bundleIdentifier ?? "model-deck") + ".owner-key"
    private static let account = "owner"

    private static var query: [String: Any] {
        [kSecClass as String: kSecClassGenericPassword,
         kSecAttrService as String: service,
         kSecAttrAccount as String: account,
         kSecAttrSynchronizable as String: false]
    }

    static func save(_ token: String) throws {
        try DeckAPI.validateToken(token)
        let attributes: [String: Any] = [
            kSecValueData as String: Data(token.utf8),
            kSecAttrAccessible as String: kSecAttrAccessibleWhenUnlockedThisDeviceOnly
        ]
        let status = SecItemUpdate(query as CFDictionary, attributes as CFDictionary)
        if status == errSecItemNotFound {
            var entry = query
            attributes.forEach { entry[$0.key] = $0.value }
            try check(SecItemAdd(entry as CFDictionary, nil))
        } else { try check(status) }
    }

    static func load() throws -> String? {
        var lookup = query
        lookup[kSecReturnData as String] = true
        lookup[kSecMatchLimit as String] = kSecMatchLimitOne
        var result: CFTypeRef?
        let status = SecItemCopyMatching(lookup as CFDictionary, &result)
        if status == errSecItemNotFound { return nil }
        try check(status)
        guard let data = result as? Data, let token = String(data: data, encoding: .utf8) else {
            throw DeckAPIError("The saved owner key could not be read. Enter it again in Connection.")
        }
        try DeckAPI.validateToken(token)
        return token
    }

    static func delete() throws {
        let status = SecItemDelete(query as CFDictionary)
        if status != errSecItemNotFound { try check(status) }
    }

    private static func check(_ status: OSStatus) throws {
        guard status == errSecSuccess else {
            if status == errSecInteractionNotAllowed {
                throw DeckAPIError("Unlock your iPhone to access the saved owner key.")
            }
            throw DeckAPIError("The owner key could not be saved or read securely. Try again in Connection.")
        }
    }
}
