import Foundation
import Testing
@testable import FleetCore

@Suite("发送前的诊断包")
struct DiagnosticReportTests {
    @Test("合成报告只留许可字段，聊天、密钥和环境值均不会进入发送内容")
    func privacy() throws {
        let fm = FileManager.default
        let root = fm.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? fm.removeItem(at: root) }
        let secret = "private-conversation-canary"
        let token = "ghp_" + String(repeating: "Q", count: 24)
        let codexHome = root.appendingPathComponent("private-environment-canary")
        let sessions = codexHome.appendingPathComponent("sessions/group")
        try fm.createDirectory(at: sessions, withIntermediateDirectories: true)
        try Data(secret.utf8).write(to: sessions.appendingPathComponent(secret + ".jsonl"))
        let binary = root.appendingPathComponent(token)
        try Data("#!/bin/sh\ntest \"$1\" = --version || exit 1\necho 'codex-cli 7.8.9 \(secret)'\n".utf8).write(to: binary)
        try fm.setAttributes([.posixPermissions: 0o700], ofItemAtPath: binary.path)
        let roster: [String: Any] = [
            token: ["backend": "tmux", "cmd": "codex", "brief": secret, "agent_session": secret, "env_file": secret],
            "reader": ["backend": "iterm", "vendor": "Claude", "opening_message": secret, "name": secret],
            "desk": ["backend": "cursor-desktop"],
            "_internal": ["vendor": secret], "pending": ["import_token": secret]
        ]
        try JSONSerialization.data(withJSONObject: roster).write(to: root.appendingPathComponent("fleet-table.json"))
        let log = root.appendingPathComponent("board.log")
        try Data("""
        Traceback (most recent call last):
          File "/sessions/\(secret)/server.py", line 73, in \(secret)
            print("\(secret)")
        ValueError: \(secret) \(token)
        \(secret)
        """.utf8).write(to: log)
        let report = DiagnosticReport.collect(fleetHome: root.path, home: root,
                                              environment: ["CODEX_HOME": codexHome.path, "SECRET": secret],
                                              programs: [(.codex, binary.path)], computer: "Test " + token, log: log)
        let data = try JSONEncoder().encode(report)
        let wire = String(decoding: data, as: UTF8.self)
        for forbidden in [secret, "private-environment-canary", token, "opening_message", "env_file", "agent_session", "import_token"] {
            #expect(!wire.contains(forbidden))
        }
        #expect(report.codexHomeExists)
        #expect(report.stores.first { $0.program == "codex" }?.fileCount == 1)
        #expect(report.stores.first { $0.program == "claude" }?.exists == false)
        #expect(report.tools.first?.version == "7.8.9")
        #expect(report.tools.first?.path == "~/****")
        let members = try #require(report.members)
        #expect(members.count == 3)
        #expect(members.contains { $0.key == "****" && $0.vendor == "Codex" && $0.backend == "tmux" && $0.hasSession })
        #expect(members.contains { $0.key == "reader" && $0.backend == "iTerm2" && !$0.hasSession })
        #expect(members.contains { $0.key == "desk" && $0.backend == "other" })
        #expect(report.boardLog?.contains("File server.py, line 73") == true)
        #expect(report.boardLog?.contains("ValueError: [redacted]") == true)
    }

    @Test("脱敏涵盖密钥前缀、授权头、长十六进制和环境赋值")
    func secretForms() {
        for raw in ["sk-example-only", "ghp_example", "github_pat_example", "Bearer private-value",
                    "MY_ENV='multi word value'", "abcdefabcdefabcdefabcdef", "eyJexample.payload.signature"] {
            #expect(DiagnosticReport.scrub(raw) == "****")
        }
    }

    @Test("只取日志尾部，截断行和无标记的自由文本均隐去")
    func boundedTail() throws {
        let file = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: file) }
        let log = "Traceback (most recent call last):\n" + String(repeating: "x", count: DiagnosticLog.limit)
            + "\nTypeError: a private sentence\n"
        try Data(log.utf8).write(to: file)
        #expect(DiagnosticLog.tail(at: file) == "TypeError: [redacted]")
    }

    @Test("各家只清点会话存档文件，区分主目录和空会话目录")
    func counts() throws {
        let fm = FileManager.default
        let home = fm.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? fm.removeItem(at: home) }
        let files = [".claude/projects/p/session.jsonl", ".cursor/projects/p/agent-transcripts/s/s.jsonl",
                     ".cursor/projects/p/notes.jsonl", ".gemini/antigravity-cli/conversations/s.db",
                     ".local/share/opencode/opencode.db", ".local/share/opencode/opencode.db-wal"]
        for path in files {
            let file = home.appendingPathComponent(path)
            try fm.createDirectory(at: file.deletingLastPathComponent(), withIntermediateDirectories: true)
            try Data("unread chat contents".utf8).write(to: file)
        }
        try fm.createDirectory(at: home.appendingPathComponent(".codex/sessions"), withIntermediateDirectories: true)
        let counts = DiagnosticReport.inventory(home: home, environment: [:])
        #expect(counts.count == 5)
        for item in counts {
            #expect(item.exists)
            #expect(item.fileCount == (item.program == "codex" ? 0 : 1))
        }
    }

    @Test("无响应的版本探测按时退出")
    func versionTimeout() throws {
        let file = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: file) }
        try Data("#!/bin/sh\nexec /bin/sleep 10\n".utf8).write(to: file)
        try FileManager.default.setAttributes([.posixPermissions: 0o700], ofItemAtPath: file.path)
        let start = ContinuousClock.now
        #expect(DiagnosticReport.toolVersion(file.path, timeout: 0.1) == nil)
        #expect(start.duration(to: .now) < .seconds(3))
    }
}
