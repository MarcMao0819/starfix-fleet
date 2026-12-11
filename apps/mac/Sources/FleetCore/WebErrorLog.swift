import Foundation

/// 网页报错进系统日志之前：打码、截到 300 字、同一条一分钟一次、每分钟最多 20 条。
public struct WebErrorLog: Sendable {
    private var lastSeen: [String: Date] = [:]
    private var stamps: [Date] = []

    public init() {}

    public mutating func accept(message: String, page: String, file: String, line: Int, now: Date = Date()) -> String? {
        let redacted = LogRedaction.redact(message)
        let cleanPage = Self.clip(LogRedaction.redact(page), max: 40)
        let cleanFile = Self.clip(LogRedaction.redact(LogRedaction.baseName(file)), max: 60)
        let formatted = Self.format(message: redacted, page: cleanPage.isEmpty ? "未知" : cleanPage,
                                    file: cleanFile, line: line)
        let key = "\(redacted)\n\(cleanFile)\n\(line)"
        lastSeen = lastSeen.filter { now.timeIntervalSince($0.value) < 60 }
        if lastSeen[key] != nil { return nil }
        stamps = stamps.filter { now.timeIntervalSince($0) < 60 }
        if stamps.count >= 20 { return nil }
        lastSeen[key] = now
        stamps.append(now)
        return formatted
    }

    public static func pageName(url: URL?, fallback: String?) -> String {
        let fromURL = url?.lastPathComponent ?? ""
        let raw = fromURL.isEmpty ? (fallback ?? "") : fromURL
        let name = LogRedaction.redact(LogRedaction.baseName(raw))
        return name.isEmpty ? "未知" : Self.clip(name, max: 40)
    }

    public static func format(message: String, page: String, file: String, line: Int, limit: Int = 300) -> String {
        let whereText: String
        if file.isEmpty {
            whereText = "未知"
        } else if line > 0 {
            whereText = "\(file):\(line)"
        } else {
            whereText = file
        }
        let prefix = "页面 \(page) 位置 \(whereText) 报错 "
        let room = limit - prefix.count
        if room <= 0 { return String(prefix.prefix(limit)) }
        let body = message.count <= room ? message : String(message.prefix(room))
        return prefix + body
    }

    private static func clip(_ value: String, max: Int) -> String {
        value.count <= max ? value : String(value.prefix(max))
    }
}

public final class WebErrorGate: @unchecked Sendable {
    public static let shared = WebErrorGate()
    private let lock = NSLock()
    private var log = WebErrorLog()

    public func accept(message: String, page: String, file: String, line: Int, now: Date = Date()) -> String? {
        lock.lock()
        defer { lock.unlock() }
        return log.accept(message: message, page: page, file: file, line: line, now: now)
    }
}
