import Foundation

/// 日志里只留报错本身。令牌、长十六进制、家目录用户名先打掉，再往下写。
public enum LogRedaction {
    private static let compiledPatterns: [NSRegularExpression] = [
        #"/Users/[^/\s]+"#,
        #"/home/[^/\s]+"#,
        #"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"#,
        #"(?i)\b(?:sk|pk|rk|gh|xox[baprs])-[A-Za-z0-9_-]{8,}"#,
        #"(?i)\b(?:bearer|token|secret|api[_-]?key|password|session)\s*[:=]\s*\S+"#,
        #"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"#,
        #"\b[0-9a-fA-F]{16,}\b"#,
    ].map { try! NSRegularExpression(pattern: $0) }

    public static func redact(_ text: String) -> String {
        guard !text.isEmpty else { return text }
        var value = text
        for regex in compiledPatterns {
            let range = NSRange(value.startIndex..<value.endIndex, in: value)
            value = regex.stringByReplacingMatches(in: value, range: range, withTemplate: "****")
        }
        return value
    }

    /// 只留最后一段文件名，不把整段路径写进日志。
    public static func baseName(_ raw: String) -> String {
        var text = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        if let cut = text.firstIndex(of: "?") { text = String(text[..<cut]) }
        if let cut = text.firstIndex(of: "#") { text = String(text[..<cut]) }
        text = text.replacingOccurrences(of: "\\", with: "/")
        return text.split(separator: "/").last.map(String.init) ?? ""
    }
}
