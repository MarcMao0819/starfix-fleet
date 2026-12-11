import Foundation

enum DiagnosticLog {
    static let limit = 200 * 1024

    static func tail(at url: URL) -> String? {
        guard let file = try? FileHandle(forReadingFrom: url) else { return nil }
        defer { try? file.close() }
        do {
            let size = try file.seekToEnd()
            let offset = size > limit ? size - UInt64(limit) : 0
            try file.seek(toOffset: offset == 0 ? 0 : offset - 1)
            var data = try file.read(upToCount: limit + (offset == 0 ? 0 : 1)) ?? Data()
            if offset > 0 {
                guard let newline = data.firstIndex(of: 10) else { return "[redacted]" }
                data = data.suffix(from: data.index(after: newline))
            }
            return filter(String(decoding: data, as: UTF8.self))
        } catch { return nil }
    }

    // stderr can quote a whole conversation or print environment values. Retain diagnostic
    // structure, never arbitrary exception messages, request URLs, source code or continuations.
    static func filter(_ text: String) -> String {
        let startup = [
            "Traceback (most recent call last):", "FLEET_BOARD_PORT 不是端口号，看板没能启动。",
            "端口号不在可用范围内，看板没能启动。", "本机回环地址上的端口打不开，看板没能启动。",
            "缺少环境变量 FLEET_HOME（舰队工作目录）。见 scripts/README-env.md"
        ]
        let frame = #/^\s*File "[^"\n]*\/([a-zA-Z_][a-zA-Z0-9_]{0,60}\.py)", line ([0-9]{1,6})(?:, in .*)?$/#
        let error = #/^(?:[a-z_]+\.)*([A-Z][A-Za-z]{0,45}(?:Error|Exception)|Exception|KeyboardInterrupt):/#
        var lines: [String] = []
        for line in text.split(whereSeparator: \.isNewline) {
            if startup.contains(String(line)) {
                lines.append(String(line))
            } else if let match = line.wholeMatch(of: frame) {
                lines.append("File \(DiagnosticReport.scrub(String(match.1))), line \(match.2)")
            } else if let match = line.prefixMatch(of: error) {
                lines.append("\(match.1): [redacted]")
            } else if lines.last != "[redacted]" {
                lines.append("[redacted]")
            }
        }
        return lines.joined(separator: "\n")
    }
}
