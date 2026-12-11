import Darwin
import Foundation

public enum AskInbox {
    private struct Record: Encodable {
        let qid: String
        let answer: String
        let ts: String
        let from: String
    }

    public static func append(qid: String, answer: String, at: Date = Date(), to file: URL) throws {
        let fm = FileManager.default
        let parent = file.deletingLastPathComponent()
        try fm.createDirectory(at: parent, withIntermediateDirectories: true)

        let record = Record(qid: qid, answer: answer, ts: formatLocalTimestamp(at), from: "浮窗")
        let encoded = try JSONEncoder().encode(record)
        var lineData = encoded
        lineData.append(0x0A)

        let fd = Darwin.open(file.path, O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC, 0o644)
        guard fd >= 0 else {
            throw POSIXError(POSIXErrorCode(rawValue: errno) ?? .EIO)
        }
        defer { _ = Darwin.close(fd) }

        try lineData.withUnsafeBytes { raw in
            guard let base = raw.baseAddress else { return }
            var written = 0
            while written < raw.count {
                let count = Darwin.write(fd, base.advanced(by: written), raw.count - written)
                if count < 0 {
                    if errno == EINTR { continue }
                    throw POSIXError(POSIXErrorCode(rawValue: errno) ?? .EIO)
                }
                if count == 0 {
                    throw POSIXError(.EIO)
                }
                written += count
            }
        }
    }

    static func formatLocalTimestamp(_ date: Date) -> String {
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.calendar = Calendar(identifier: .gregorian)
        formatter.dateFormat = "yyyy-MM-dd HH:mm:ss"
        return formatter.string(from: date)
    }
}
