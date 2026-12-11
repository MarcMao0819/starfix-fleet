import Darwin
import Foundation

enum AnswerCopy {
    static let target = "@secretary-file"

    static func append(home: URL, at date: Date, copyID: UUID, retry: Bool, name: String, key: String,
                       question: String, answer: String, outcome: String) throws {
        let format = DateFormatter()
        format.locale = Locale(identifier: "en_US_POSIX")
        format.timeZone = TimeZone(identifier: "Asia/Singapore")
        format.dateFormat = "MMdd"
        let day = format.string(from: date)
        format.dateFormat = "HH:mm"
        let clock = format.string(from: date)

        let folder = home.appendingPathComponent("captain-secretary/inbox-cc")
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        let url = folder.appendingPathComponent("FLEET-ANSWERS-\(day).md")
        let fd = open(url.path, O_RDWR | O_APPEND | O_CREAT | O_CLOEXEC | O_NOFOLLOW, 0o600)
        guard fd >= 0 else { throw CocoaError(.fileWriteUnknown) }
        let file = FileHandle(fileDescriptor: fd, closeOnDealloc: true)
        defer { try? file.close() }
        guard flock(fd, LOCK_EX) == 0 else { throw CocoaError(.fileLocking) }
        defer { flock(fd, LOCK_UN) }

        // A crash after the append but before the owner receipt must not duplicate the copy.
        let marker = "<!-- \(copyID.uuidString) -->\n"
        if retry, let existing = try file.readToEnd(), existing.range(of: Data(marker.utf8)) != nil { return }
        let end = try file.seekToEnd()
        var entry = end == 0 ? "# Fleet 答题抄送 · \(day)\n" : ""
        if end > 0 {
            try file.seek(toOffset: end - 1)
            if try file.read(upToCount: 1) != Data([10]) { entry += "\n" }
        }
        func line(_ s: String) -> String { s.split(whereSeparator: \.isNewline).joined(separator: " ") }
        let label = ["delivered": "送到", "queued": "排队", "failed": "失败", "unconfirmed": "送达未确认"][outcome] ?? outcome
        entry += "- \(clock) · \(line(name))（\(line(key))）· \(line(question)) → \(line(answer)) · \(label) \(marker)"
        try file.write(contentsOf: Data(entry.utf8))
        try file.synchronize()
    }
}
