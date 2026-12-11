import Darwin
import Foundation
import FleetCore

/// The App owns only this copy. The board retains ownership of the inbox entry.
final class UpdatePushPackage: Sendable {
    private static let limit: off_t = 512 * 1024 * 1024 // Matches the board's push limit.
    private let directory: URL
    let zip: URL
    let isolatedStorage: URL?

    private init(directory: URL, zip: URL, isolatedStorage: URL?) {
        self.directory = directory
        self.zip = zip
        self.isolatedStorage = isolatedStorage
    }

    deinit { discard() }

    func discard() { try? FileManager.default.removeItem(at: directory) }

    static func prepare(_ request: UpdatePushRequest, home: URL) throws -> UpdatePushPackage {
        let path = request.path
        guard path.hasPrefix("/"), !path.hasSuffix("/"), !path.utf8.contains(0),
              !path.split(separator: "/").contains(where: { $0 == "." || $0 == ".." }),
              let name = inboxName(for: request.fingerprint) else { throw Rejected.package }
        let (root, storage) = try Self.storage(for: home)
        let inbox = root.appendingPathComponent("peer-inbox").appendingPathComponent(name)
        let source = URL(fileURLWithPath: path, isDirectory: false)
        guard source.deletingLastPathComponent().path == inbox.path else { throw Rejected.package }

        // Pin both directories while inspecting and opening the file, with no symlink traversal.
        let directoryFlags = O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC
        let base = open(root.path, directoryFlags)
        guard base >= 0 else { throw Rejected.package }
        defer { close(base) }
        let parent = openat(base, "peer-inbox", directoryFlags)
        guard parent >= 0 else { throw Rejected.package }
        defer { close(parent) }
        let upstream = openat(parent, name, directoryFlags)
        guard upstream >= 0 else { throw Rejected.package }
        defer { close(upstream) }
        let filename = source.lastPathComponent
        var entry = stat()
        // fstatat with AT_SYMLINK_NOFOLLOW is lstat relative to the pinned inbox.
        guard fstatat(upstream, filename, &entry, AT_SYMLINK_NOFOLLOW) == 0,
              entry.st_mode & S_IFMT == S_IFREG, entry.st_size > 0, entry.st_size <= limit else { throw Rejected.package }
        let fd = openat(upstream, filename, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC)
        guard fd >= 0 else { throw Rejected.package }
        let input = FileHandle(fileDescriptor: fd, closeOnDealloc: true)
        var opened = stat()
        guard fstat(fd, &opened) == 0, opened.st_mode & S_IFMT == S_IFREG,
              opened.st_dev == entry.st_dev, opened.st_ino == entry.st_ino, opened.st_size == entry.st_size else { throw Rejected.package }

        let files = FileManager.default
        let directory = (storage ?? files.temporaryDirectory).appendingPathComponent("fleet-push-" + UUID().uuidString)
        try files.createDirectory(at: directory, withIntermediateDirectories: false, attributes: [.posixPermissions: 0o700])
        let copy = UpdatePushPackage(directory: directory, zip: directory.appendingPathComponent("package.zip"),
                                     isolatedStorage: storage)
        guard files.createFile(atPath: copy.zip.path, contents: nil, attributes: [.posixPermissions: 0o600]) else { throw Rejected.package }
        try copyBytes(from: input, size: entry.st_size, to: copy.zip)
        let bytes = try Data(contentsOf: copy.zip, options: .alwaysMapped)
        guard UpdateChecksum.matches(bytes, expected: request.sha256) else { throw Rejected.package }
        return copy
    }

    /// A pushed update can use only its own scratch space in an isolated App.
    static func storage(for configuredHome: URL) throws -> (home: URL, scratch: URL?) {
        guard let resolved = realpath(configuredHome.path, nil) else { throw Rejected.package }
        defer { free(resolved) }
        // Match the board's POSIX path spelling, including system aliases such as /tmp.
        let home = URL(fileURLWithPath: String(cString: resolved), isDirectory: true)
        let environment = ProcessInfo.processInfo.environment
        var bases = ["/tmp", "/private/tmp"]
        if let tmp = environment["TMPDIR"], !tmp.isEmpty, let resolved = realpath(tmp, nil) {
            defer { free(resolved) }
            let path = String(cString: resolved)
            if path != "/" { bases.append(path) }
        }
        let folders = "/private/var/folders"
        if home.path == folders || home.path.hasPrefix(folders + "/") {
            let perUser = home.path.dropFirst(folders.count).split(separator: "/").prefix(3)
            bases.append(([folders] + perUser.map(String.init)).joined(separator: "/"))
        }
        let base = bases.filter { home.path == $0 || home.path.hasPrefix($0 + "/") }.max { $0.count < $1.count }
        if let base, home.path != base { return (home, home) }
        if base == nil, environment["FLEET_TEST_ISOLATED"] != "1" { return (home, nil) }
        var marker = stat()
        if base == nil, lstat(home.appendingPathComponent(".starfix-demo").path, &marker) == 0,
           marker.st_mode & S_IFMT == S_IFREG { return (home, home) }
        FileHandle.standardError.write(Data("TEST_ISOLATION_BLOCKED exit=UpdatePushPackage target=package\n".utf8))
        throw Rejected.package
    }

    /// The board uses the full signing key's digest, encoded as hex so it fits in one directory name.
    private static func inboxName(for fingerprint: String) -> String? {
        guard fingerprint.hasPrefix("SHA256:"), fingerprint.utf8.count == 50,
              let digest = Data(base64Encoded: String(fingerprint.dropFirst(7)) + "="), digest.count == 32 else { return nil }
        return "SHA256-" + digest.map { String(format: "%02x", $0) }.joined()
    }

    private static func copyBytes(from input: FileHandle, size: off_t, to zip: URL) throws {
        let output = try FileHandle(forWritingTo: zip)
        defer { try? output.close() }
        var remaining = Int(size)
        while remaining > 0 {
            guard let chunk = try input.read(upToCount: min(remaining, 1024 * 1024)), !chunk.isEmpty else { throw Rejected.package }
            try output.write(contentsOf: chunk)
            remaining -= chunk.count
        }
        guard try input.read(upToCount: 1)?.first == nil else { throw Rejected.package }
    }

    private enum Rejected: Error { case package }
}
