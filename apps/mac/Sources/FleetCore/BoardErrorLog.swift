import Darwin
import Foundation

public enum BoardErrorLog {
    public static let maxBytes = 2 * 1024 * 1024
    public static let fileName = "board.log"

    /// 演示和测试用 `STARFIX_LOG_DIR` 指到临时目录，避免写进真的日志目录。
    public static func directory(environment: [String: String] = ProcessInfo.processInfo.environment) -> URL {
        let raw = (environment["STARFIX_LOG_DIR"] ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        if !raw.isEmpty {
            return URL(fileURLWithPath: (raw as NSString).expandingTildeInPath, isDirectory: true)
        }
        return FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Library/Logs/Starfix", isDirectory: true)
    }
}

/// 看板 stderr 经管道进来，按行打码后追加。超过上限就轮转，只留一份旧的。
public final class BoardErrorSink: @unchecked Sendable {
    public let fileURL: URL
    public let limit: Int
    private static let queue = DispatchQueue(label: "starfix.board-log")
    private var handle: FileHandle?
    private var pending = Data()
    private var size = 0
    private var closed = false

    public init(directory: URL, limit: Int = BoardErrorLog.maxBytes) {
        fileURL = directory.appendingPathComponent(BoardErrorLog.fileName)
        self.limit = limit
    }

    public func open() -> Bool {
        var ok = false
        Self.queue.sync {
            ok = openOnQueue()
        }
        return ok
    }

    public func write(_ data: Data) {
        guard !data.isEmpty else { return }
        Self.queue.async { [self] in
            append(data)
        }
    }

    public func close() {
        Self.queue.async { [self] in
            finishOnQueue()
        }
    }

    /// 等已经排上的写入做完。测试用来读文件。
    public func sync() {
        Self.queue.sync {}
    }

    private func openOnQueue() -> Bool {
        let directory = fileURL.deletingLastPathComponent()
        do {
            try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        } catch {
            return false
        }
        let existing = (try? FileManager.default.attributesOfItem(atPath: fileURL.path)[.size] as? NSNumber)?.intValue ?? 0
        if existing > limit, rotateFileOnQueue() {
            size = 0
        } else {
            size = existing
        }
        handle = Self.makeHandle(fileURL)
        return handle != nil
    }

    private func append(_ data: Data) {
        guard !closed else { return }
        pending.append(data)
        while let newline = pending.firstIndex(of: 0x0A) {
            let end = pending.index(after: newline)
            let line = Data(pending[..<end])
            pending.removeSubrange(..<end)
            emit(line)
        }
        if pending.count > 8192 {
            let leftover = pending
            pending.removeAll(keepingCapacity: false)
            emit(leftover)
        }
    }

    private func finishOnQueue() {
        guard !closed else { return }
        closed = true
        if !pending.isEmpty {
            emit(pending)
            pending.removeAll(keepingCapacity: false)
        }
        try? handle?.close()
        handle = nil
    }

    private func emit(_ line: Data) {
        let text = String(decoding: line, as: UTF8.self)
        let out = Data(LogRedaction.redact(text).utf8)
        guard !out.isEmpty else { return }
        if size > 0, size + out.count > limit, rotateFileOnQueue() {
            size = 0
            handle = nil
        }
        if handle == nil { handle = Self.makeHandle(fileURL) }
        writeOut(out)
    }

    private func writeOut(_ out: Data) {
        guard let handle else { return }
        do {
            try handle.write(contentsOf: out)
            size += out.count
        } catch {
            return
        }
    }

    private func rotateFileOnQueue() -> Bool {
        try? handle?.close()
        handle = nil
        let fm = FileManager.default
        let old = fileURL.appendingPathExtension("1")
        if fm.fileExists(atPath: old.path) {
            try? fm.removeItem(at: old)
        }
        do {
            try fm.moveItem(at: fileURL, to: old)
            return true
        } catch {
            return false
        }
    }

    private static func makeHandle(_ url: URL) -> FileHandle? {
        let fd = Darwin.open(url.path, O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC, 0o600)
        guard fd >= 0 else { return nil }
        _ = fchmod(fd, 0o600)
        return FileHandle(fileDescriptor: fd, closeOnDealloc: true)
    }
}
