import Foundation

public enum DeliveredFile {
    private static let extensions: Set<String> = ["html", "htm", "pdf", "png", "jpg", "jpeg", "svg", "mp4", "mov"]

    public static func openRoomImage(_ path: String, using opener: (URL) -> Bool) -> Bool {
        open(path, extensions: ["png", "jpg", "jpeg", "gif", "webp"], using: opener)
    }

    /// Check again at click time; the entry may have been replaced since the agent reported it.
    @discardableResult
    public static func open(_ path: String, using opener: (URL) -> Bool) -> Bool {
        open(path, extensions: extensions, using: opener)
    }

    private static func open(_ path: String, extensions: Set<String>, using opener: (URL) -> Bool) -> Bool {
        guard path.hasPrefix("/"), !path.hasPrefix("//"),
              !path.unicodeScalars.contains(where: CharacterSet.controlCharacters.contains) else { return false }
        let entry = URL(fileURLWithPath: path)
        guard extensions.contains(entry.pathExtension.lowercased()) else { return false }
        let file = entry.resolvingSymlinksInPath()
        guard extensions.contains(file.pathExtension.lowercased()),
              (try? file.resourceValues(forKeys: [.isAliasFileKey]).isAliasFile) == false,
              let attributes = try? FileManager.default.attributesOfItem(atPath: file.path),
              attributes[.type] as? FileAttributeType == .typeRegular,
              let mode = attributes[.posixPermissions] as? NSNumber,
              mode.intValue & 0o111 == 0 else { return false }
        return opener(file)
    }
}
