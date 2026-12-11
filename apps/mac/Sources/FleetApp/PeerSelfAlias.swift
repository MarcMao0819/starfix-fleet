import Foundation
import SystemConfiguration

/// The outward name other fleets see in this Mac's messages.
/// Kept in `$FLEET_HOME/peers/self.json` as `{"alias": "<name>"}`; the name of a remote host card stays on this Mac.
enum PeerSelfAlias {
    static let maximumLength = 40
    /// What `header_name` falls back to when there is no usable name at all.
    static let fallback = "同事"

    enum Problem: Error, Equatable {
        case empty, tooLong, control, brackets
    }

    static func file(home: URL) -> URL {
        home.appendingPathComponent("peers/self.json")
    }

    /// C0, DEL and C1, the control characters the board scripts refuse in a sender name.
    static func isControl(_ scalar: Unicode.Scalar) -> Bool {
        scalar.value < 0x20 || (0x7F...0x9F).contains(scalar.value)
    }

    /// The trimmed name, or why it cannot be used: 1–40 characters (counted as the scripts count them),
    /// no control characters, no「【」「】」.
    static func check(_ raw: String) -> Result<String, Problem> {
        let name = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        if name.isEmpty { return .failure(.empty) }
        if name.unicodeScalars.contains(where: isControl) { return .failure(.control) }
        if name.contains("【") || name.contains("】") { return .failure(.brackets) }
        if name.unicodeScalars.count > maximumLength { return .failure(.tooLong) }
        return .success(name)
    }

    /// The saved name; nil when the file is missing, unreadable or holds a name the scripts would not use.
    static func read(home: URL) -> String? {
        guard let data = try? Data(contentsOf: file(home: home)),
              let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let alias = object["alias"] as? String, case .success(let name) = check(alias) else { return nil }
        return name
    }

    /// Writes `{"alias": "<name>"}` through a temporary file and a rename: folder 0700, file 0600.
    static func write(_ name: String, home: URL) throws {
        let target = file(home: home)
        let folder = target.deletingLastPathComponent()
        let manager = FileManager.default
        try manager.createDirectory(at: folder, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
        try manager.setAttributes([.posixPermissions: 0o700], ofItemAtPath: folder.path)
        let data = try JSONSerialization.data(withJSONObject: ["alias": name], options: [.withoutEscapingSlashes])
        let temporary = folder.appendingPathComponent(".self.json.\(UUID().uuidString).tmp")
        guard manager.createFile(atPath: temporary.path, contents: nil, attributes: [.posixPermissions: 0o600]) else {
            throw CocoaError(.fileWriteUnknown)
        }
        do {
            let handle = try FileHandle(forWritingTo: temporary)
            defer { try? handle.close() }
            try handle.write(contentsOf: data)
            try handle.synchronize()
            guard rename(temporary.path, target.path) == 0 else { throw CocoaError(.fileWriteUnknown) }
        } catch {
            try? manager.removeItem(at: temporary)
            throw error
        }
    }

    /// The same value `scutil --get ComputerName` prints; nil when it is not set.
    @TaskLocal static var computerName: @MainActor @Sendable () -> String? = {
        guard let name = SCDynamicStoreCopyComputerName(nil, nil) as String?, !name.isEmpty else { return nil }
        return name
    }

    /// Read for each announce and send, so the next message picks up a newly saved alias.
    static func outgoing(home: URL) -> String {
        read(home: home) ?? fallback
    }
}
