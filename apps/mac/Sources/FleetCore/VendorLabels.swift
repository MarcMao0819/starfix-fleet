import CryptoKit
import Foundation

/// The roster, importer and quota reader use the same local resolver. One batch per
/// roster/config change keeps Python off the normal snapshot refresh path.
enum VendorLabels {
    struct Identity: Decodable {
        let label: String
        let seat: String
    }

    private final class Cache: NSCache<NSString, NSDictionary>, @unchecked Sendable {}
    private static let cache: Cache = {
        let cache = Cache()
        cache.countLimit = 4
        return cache
    }()

    static var configURL: URL {
        let home = ProcessInfo.processInfo.environment["CODEX_HOME"].flatMap { $0.isEmpty ? nil : URL(fileURLWithPath: $0) }
            ?? FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".codex")
        return home.appendingPathComponent("config.toml")
    }

    static func resolve(_ rows: [String: [String: String]], config: URL) -> [String: Identity] {
        guard !rows.isEmpty,
              let input = try? JSONSerialization.data(withJSONObject: rows, options: .sortedKeys) else { return [:] }
        let stamp = try? config.resourceValues(forKeys: [.contentModificationDateKey]).contentModificationDate
        let key = "\(config.path)|\(stamp?.timeIntervalSince1970 ?? 0)|\(SHA256.hash(data: input))" as NSString
        if let names = cache.object(forKey: key) as? [String: Identity] { return names }

        let source = URL(fileURLWithPath: #filePath).deletingLastPathComponent()
            .appendingPathComponent("../../../../scripts/vendor_label.py").standardizedFileURL
        let bundled = Bundle.main.resourceURL?.appendingPathComponent("scripts/vendor_label.py")
        guard let script = [bundled, source].compactMap({ $0 }).first(where: {
            FileManager.default.fileExists(atPath: $0.path)
        }) else { return [:] }
        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
        process.arguments = ["-E", "-s", "-B", script.path, config.path]
        let stdin = Pipe(), stdout = Pipe()
        process.standardInput = stdin
        process.standardOutput = stdout
        process.standardError = FileHandle.nullDevice
        do {
            try process.run()
            try stdin.fileHandleForWriting.write(contentsOf: input)
            try stdin.fileHandleForWriting.close()
            let data = stdout.fileHandleForReading.readDataToEndOfFile()
            process.waitUntilExit()
            guard process.terminationStatus == 0 else { return [:] }
            let names = try JSONDecoder().decode([String: Identity].self, from: data)
            cache.setObject(names as NSDictionary, forKey: key)
            return names
        } catch {
            try? stdin.fileHandleForWriting.close()
            return [:]
        }
    }
}
