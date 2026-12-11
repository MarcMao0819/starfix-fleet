import Foundation
import Testing
@testable import FleetApp

@Suite("换包日志")
struct UpdateInstallLogTests {
    @Test("脚本的标准输出和标准错误都进日志")
    func scriptOutputReachesTheLog() throws {
        let fixture = try Fixture()
        defer { fixture.remove() }
        let arguments = ["--source", fixture.root.appendingPathComponent("Starfix.app").path, "--target-dir", fixture.root.path]
        let script = try fixture.writeScript(recordingArgumentsAt: fixture.root.appendingPathComponent("args.txt"))
        try DetachedShell.run(
            script: script,
            arguments: arguments,
            fromVersion: "4/aaaa111",
            toVersion: "9/bbbb222",
            logDirectory: fixture.logs,
            now: fixture.now
        )
        let log = fixture.logs.appendingPathComponent(fixture.logName)
        fixture.waitUntil {
            let text = (try? String(contentsOf: log, encoding: .utf8)) ?? ""
            return fixture.doneExists && text.contains("from-stdout") && text.contains("from-stderr")
        }
        let text = try String(contentsOf: log, encoding: .utf8)
        let first = String(text.split(separator: "\n", maxSplits: 1, omittingEmptySubsequences: false)[0])
        let when = String(format: "%04d-%02d-%02d %02d:%02d:%02d +0800 Asia/Singapore", 2000, 1, 1, 8, 0, 0)
        #expect(first == "\(when) 从 4/aaaa111 换到 9/bbbb222 脚本 \(script.path) 参数 --source \(arguments[1]) --target-dir \(arguments[3])")
        #expect(text.contains("from-stdout"))
        #expect(text.contains("from-stderr"))
        #expect(try String(contentsOf: fixture.root.appendingPathComponent("args.txt"), encoding: .utf8) == arguments.joined(separator: "\n") + "\n")
    }

    @Test("换包日志记下弹框时的版本和点确定时的版本")
    func recordsOfferedAndChosenVersions() throws {
        let fixture = try Fixture()
        defer { fixture.remove() }
        let note = "弹框时是 485，点确定时最新是 489，装 489"
        let script = try fixture.writeScript()
        try DetachedShell.run(
            script: script,
            arguments: ["--source", "app"],
            fromVersion: "480/local000",
            toVersion: "489/later222",
            logDirectory: fixture.logs,
            now: fixture.now,
            note: note
        )
        let log = fixture.logs.appendingPathComponent(fixture.logName)
        fixture.waitUntil {
            let text = (try? String(contentsOf: log, encoding: .utf8)) ?? ""
            return text.contains("from-stdout") && text.contains(note)
        }
        let text = try String(contentsOf: log, encoding: .utf8)
        let lines = text.split(separator: "\n", omittingEmptySubsequences: false).map(String.init)
        let when = String(format: "%04d-%02d-%02d %02d:%02d:%02d +0800 Asia/Singapore", 2000, 1, 1, 8, 0, 0)
        #expect(lines[0] == "\(when) 从 480/local000 换到 489/later222 脚本 \(script.path) 参数 --source app")
        #expect(lines[1] == note)
    }

    @Test("日志目录不可写时照样起脚本")
    func unwritableLogDirectoryStillStartsTheScript() throws {
        let fixture = try Fixture()
        defer { fixture.remove() }
        try FileManager.default.setAttributes([.posixPermissions: 0o555], ofItemAtPath: fixture.logs.path)
        let script = try fixture.writeScript()
        try DetachedShell.run(
            script: script,
            arguments: ["--source", "app"],
            fromVersion: "4/aaaa111",
            toVersion: "9/bbbb222",
            logDirectory: fixture.logs,
            now: fixture.now
        )
        fixture.waitUntil { fixture.doneExists }
        #expect(fixture.doneExists)
        #expect(fixture.installLogs().isEmpty)
    }

    @Test("只留最近十份换包日志")
    func onlyTheNewestTenLogsRemain() throws {
        let fixture = try Fixture()
        defer { fixture.remove() }
        let fm = FileManager.default
        for index in 1...12 {
            let name = String(format: "install-20200101-%06d.log", index)
            try Data("old\n".utf8).write(to: fixture.logs.appendingPathComponent(name))
        }
        try Data("keep\n".utf8).write(to: fixture.logs.appendingPathComponent("keep.txt"))
        try Data("note\n".utf8).write(to: fixture.logs.appendingPathComponent("install-note.txt"))
        try Data("other\n".utf8).write(to: fixture.logs.appendingPathComponent("other-20200101-000001.log"))
        let script = try fixture.writeScript()
        try DetachedShell.run(
            script: script,
            arguments: ["--source", "app"],
            fromVersion: "4/aaaa111",
            toVersion: "9/bbbb222",
            logDirectory: fixture.logs,
            now: fixture.now
        )
        let log = fixture.logs.appendingPathComponent(fixture.logName)
        fixture.waitUntil {
            let text = (try? String(contentsOf: log, encoding: .utf8)) ?? ""
            return text.contains("from-stdout") && text.contains("from-stderr")
        }
        let names = Set(fixture.installLogs().map(\.lastPathComponent))
        #expect(names.count == 10)
        #expect(names.contains(fixture.logName))
        for index in 4...12 {
            #expect(names.contains(String(format: "install-20200101-%06d.log", index)))
        }
        for index in 1...3 {
            #expect(!names.contains(String(format: "install-20200101-%06d.log", index)))
        }
        #expect(fm.fileExists(atPath: fixture.logs.appendingPathComponent("keep.txt").path))
        #expect(fm.fileExists(atPath: fixture.logs.appendingPathComponent("install-note.txt").path))
        #expect(fm.fileExists(atPath: fixture.logs.appendingPathComponent("other-20200101-000001.log").path))
    }
}

private struct Fixture {
    let root: URL
    let logs: URL
    let now: Date
    /// 固定时钟用秒数。新加坡时间比 UTC 早八小时，文件名按这个钟现算。
    let logName = String(format: "install-%04d%02d%02d-%02d%02d%02d.log", 2000, 1, 1, 8, 0, 0)

    init() throws {
        let fm = FileManager.default
        root = fm.temporaryDirectory.appendingPathComponent("install-log-\(UUID().uuidString)")
        logs = root.appendingPathComponent("logs")
        try fm.createDirectory(at: logs, withIntermediateDirectories: true)
        now = Date(timeIntervalSince1970: 946684800) // 非端口
    }

    var doneExists: Bool {
        FileManager.default.fileExists(atPath: root.appendingPathComponent("done").path)
    }

    func writeScript(recordingArgumentsAt argsFile: URL? = nil) throws -> URL {
        let script = root.appendingPathComponent("fake-install.sh")
        let record = argsFile.map { "printf '%s\\n' \"$@\" > \(bashQuote($0.path))\n" } ?? ""
        let body = """
        #!/bin/bash
        printf '%s\\n' from-stdout
        printf '%s\\n' from-stderr >&2
        \(record)touch \(bashQuote(root.appendingPathComponent("done").path))

        """
        try Data(body.utf8).write(to: script)
        try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: script.path)
        return script
    }

    func installLogs() -> [URL] {
        let items = (try? FileManager.default.contentsOfDirectory(at: logs, includingPropertiesForKeys: nil)) ?? []
        return items.filter { $0.lastPathComponent.hasPrefix("install-") && $0.pathExtension == "log" }
    }

    func waitUntil(timeout: TimeInterval = 5, _ ready: () -> Bool) {
        let end = Date().addingTimeInterval(timeout)
        while Date() < end {
            if ready() { return }
            Thread.sleep(forTimeInterval: 0.05)
        }
    }

    func remove() {
        try? FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: logs.path)
        try? FileManager.default.removeItem(at: root)
    }

    private func bashQuote(_ text: String) -> String {
        "'" + text.replacingOccurrences(of: "'", with: "'\\''") + "'"
    }
}
