import Darwin
import Foundation

enum LegacyBundleMigration {
    /// The old installer has already verified the update, backed up Fleet, and relaunched
    /// this signed bundle as Fleet.app. Exchange it with its compatibility link in place.
    static func finishIfNeeded() {
        let app = Bundle.main.bundleURL.resolvingSymlinksInPath()
        guard app.lastPathComponent == "Fleet.app",
              Bundle.main.object(forInfoDictionaryKey: "CFBundleName") as? String == "Starfix" else { return }
        let parent = app.deletingLastPathComponent()
        guard FileManager.default.fileExists(atPath: parent.appendingPathComponent(".fleet-backups.noindex").path)
        else { return }
        do {
            let target = try exchange(in: parent)
            let executable = target.appendingPathComponent("Contents/MacOS/FleetApp").path
            let arguments = [executable] + CommandLine.arguments.dropFirst()
            let pointers = arguments.map { strdup($0) } + [nil]
            defer { pointers.forEach { free($0) } }
            _ = execv(executable, pointers)
            throw POSIXError(.init(rawValue: errno) ?? .EIO)
        } catch {
            NSLog("Starfix could not finish renaming its installed bundle: %@", error.localizedDescription)
        }
    }

    static func exchange(in directory: URL) throws -> URL {
        let fd = open(directory.path, O_RDONLY | O_CLOEXEC)
        guard fd >= 0 else { throw POSIXError(.init(rawValue: errno) ?? .EIO) }
        defer { close(fd) }
        guard flock(fd, LOCK_EX) == 0 else { throw POSIXError(.init(rawValue: errno) ?? .EIO) }

        let fm = FileManager.default
        let legacy = directory.appendingPathComponent("Fleet.app")
        let target = directory.appendingPathComponent("Starfix.app")
        if (try? fm.destinationOfSymbolicLink(atPath: legacy.path)) == target.lastPathComponent {
            return target
        }
        // A self-link here can only be the unfinished preparation step. Any other
        // existing destination belongs to the user and must survive the migration.
        if (try? fm.destinationOfSymbolicLink(atPath: target.path)) != target.lastPathComponent {
            try fm.createSymbolicLink(atPath: target.path, withDestinationPath: target.lastPathComponent)
        }
        guard lchflags(target.path, UInt32(UF_HIDDEN)) == 0,
              renameatx_np(fd, "Fleet.app", fd, "Starfix.app", UInt32(RENAME_SWAP)) == 0 else {
            let error = POSIXError(.init(rawValue: errno) ?? .EIO)
            try? fm.removeItem(at: target)
            throw error
        }
        return target
    }
}
