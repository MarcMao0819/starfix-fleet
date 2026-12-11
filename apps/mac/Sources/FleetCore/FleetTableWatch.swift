import Darwin
import Foundation

public final class FleetTableWatch: @unchecked Sendable {
    private struct Identity: Equatable {
        let device: dev_t
        let inode: ino_t
    }

    private struct Observation {
        let identity: Identity
        let source: any DispatchSourceFileSystemObject
    }

    private let file: URL
    private let onChange: @Sendable () -> Void
    private let queue = DispatchQueue(label: "FleetTableWatch")
    // The two observations are confined to queue.
    private var directoryObservation: Observation?
    private var fileObservation: Observation?

    public init(file: URL, onChange: @escaping @Sendable () -> Void) throws {
        self.file = file.standardizedFileURL
        self.onChange = onChange
        try queue.sync {
            try updateDirectoryObservation()
            updateFileObservation()
        }
    }

    deinit {
        directoryObservation?.source.cancel()
        fileObservation?.source.cancel()
    }

    private func updateDirectoryObservation() throws {
        // A first registration can create the fleet directory itself.
        var parent = file.deletingLastPathComponent()
        while true {
            let fd = open(parent.path, O_EVTONLY | O_CLOEXEC)
            if fd >= 0 {
                if let identity = identity(of: fd), identity != directoryObservation?.identity {
                    directoryObservation?.source.cancel()
                    directoryObservation = observe(fd, identity: identity, events: [.write, .rename, .delete, .revoke]) {
                        [weak self] in
                        guard let self else { return }
                        try? self.updateDirectoryObservation()
                        if self.updateFileObservation() { self.onChange() }
                    }
                } else {
                    close(fd)
                }
                return
            }
            let failure = errno
            let ancestor = parent.deletingLastPathComponent()
            guard failure == ENOENT, ancestor != parent else {
                throw POSIXError(POSIXErrorCode(rawValue: failure) ?? .EIO)
            }
            parent = ancestor
        }
    }

    @discardableResult
    private func updateFileObservation() -> Bool {
        let fd = open(file.path, O_EVTONLY | O_CLOEXEC)
        let previous = fileObservation?.identity
        guard fd >= 0 else {
            fileObservation?.source.cancel()
            fileObservation = nil
            return previous != nil
        }
        guard let identity = identity(of: fd), identity != previous else {
            close(fd)
            return false
        }

        fileObservation?.source.cancel()
        fileObservation = observe(fd, identity: identity, events: [.write, .extend, .rename, .delete, .revoke]) {
            [weak self] in
            guard let self, self.fileObservation?.identity == identity else { return }
            _ = self.updateFileObservation()
            self.onChange()
        }
        return true
    }

    private func identity(of fd: Int32) -> Identity? {
        var info = stat()
        guard fstat(fd, &info) == 0 else { return nil }
        return Identity(device: info.st_dev, inode: info.st_ino)
    }

    private func observe(
        _ fd: Int32, identity: Identity, events: DispatchSource.FileSystemEvent,
        handler: @escaping @Sendable () -> Void
    ) -> Observation {
        let source = DispatchSource.makeFileSystemObjectSource(fileDescriptor: fd, eventMask: events, queue: queue)
        source.setEventHandler(handler: handler)
        source.setCancelHandler { close(fd) }
        source.resume()
        return Observation(identity: identity, source: source)
    }
}
