import Foundation

/// Pictures and files pasted or dropped into the client. Agents run in terminals and read files by path,
/// so each one is saved under the fleet folder and its path goes into the message.
public enum Attachments {
    public static let limit = 25 * 1024 * 1024

    public enum SaveError: Error, Equatable {
        case empty
        case tooLarge
    }

    public static func directory(_ env: FleetEnv, now: Date = Date()) -> URL {
        let day = DateFormatter()
        day.locale = Locale(identifier: "en_US_POSIX")
        day.dateFormat = "yyyy-MM-dd"
        return env.fleetHome.appendingPathComponent("attachments/\(day.string(from: now))", isDirectory: true)
    }

    /// A safe file name: no path parts or control characters, and an extension that matches the type.
    public static func fileName(_ name: String, mime: String) -> String {
        let base = (name as NSString).lastPathComponent
        let kept = base.unicodeScalars.filter { scalar in
            !CharacterSet.controlCharacters.contains(scalar) && !"/\\:*?\"<>| ".unicodeScalars.contains(scalar)
        }
        var clean = String(String.UnicodeScalarView(kept)).trimmingCharacters(in: CharacterSet(charactersIn: "."))
        if clean.isEmpty { clean = mime.hasPrefix("image/") ? "图片" : "附件" }
        if clean.count > 80 { clean = String(clean.suffix(80)) }
        if (clean as NSString).pathExtension.isEmpty {
            let ext = ["image/png": "png", "image/jpeg": "jpg", "image/gif": "gif", "image/webp": "webp",
                       "image/heic": "heic", "application/pdf": "pdf", "text/plain": "txt"][mime]
            if let ext { clean += ".\(ext)" }
        }
        return clean
    }

    /// Saves without overwriting: a second file with the same name gets -2, -3, …
    public static func save(_ data: Data, name: String, mime: String, env: FleetEnv, now: Date = Date()) throws -> URL {
        guard !data.isEmpty else { throw SaveError.empty }
        guard data.count <= limit else { throw SaveError.tooLarge }
        let folder = directory(env, now: now)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        let file = fileName(name, mime: mime)
        let stem = (file as NSString).deletingPathExtension
        let ext = (file as NSString).pathExtension
        for index in 1...999 {
            let candidate = index == 1 ? file : "\(stem)-\(index)" + (ext.isEmpty ? "" : ".\(ext)")
            let url = folder.appendingPathComponent(candidate)
            do {
                try data.write(to: url, options: .withoutOverwriting)
                return url
            } catch CocoaError.fileWriteFileExists {
                continue
            }
        }
        throw CocoaError(.fileWriteFileExists)
    }
}
