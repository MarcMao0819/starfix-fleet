import Foundation
import Testing
@testable import FleetCore

@Suite("滚轮只翻目标会话")
struct WheelScrollTests {
    @Test("目标会话滚轮上进入回滚、滚到底退出，邻居和全局不变")
    func wheelScrollsOnlyTheTargetSession() throws {
        guard let tmux = installedTmux() else { return }
        let dir = try makeTempDir()
        let sock = dir.appendingPathComponent("wheel.sock").path
        let env = try FleetEnv.load([
            "FLEET_HOME": dir.path,
            "FLEET_SCRIPTS_DIR": repoRoot().appendingPathComponent("scripts").path,
            "FLEET_TMUX": tmux,
            "FLEET_TMUX_SOCKET": sock,
        ])
        func runTmux(_ args: [String]) throws -> (Int32, String) {
            let proc = Process()
            proc.executableURL = URL(fileURLWithPath: tmux)
            proc.arguments = ["-S", sock] + args
            var environment = ProcessInfo.processInfo.environment
            environment.removeValue(forKey: "TMUX")
            environment.removeValue(forKey: "TMUX_PANE")
            environment.removeValue(forKey: "FLEET_TABLE")
            environment.removeValue(forKey: "FLEET_PREFERENCES_SUITE")
            environment["FLEET_HOME"] = dir.path
            proc.environment = environment
            let out = Pipe()
            proc.standardOutput = out
            proc.standardError = FileHandle.nullDevice
            try proc.run()
            let text = String(data: out.fileHandleForReading.readDataToEndOfFile(), encoding: .utf8) ?? ""
            proc.waitUntilExit()
            return (proc.terminationStatus, text)
        }
        defer {
            _ = try? runTmux(["kill-server"])
            try? FileManager.default.removeItem(at: dir)
        }

        #expect(try runTmux(["new-session", "-d", "-s", "target", "-x", "80", "-y", "24"]).0 == 0)
        #expect(try runTmux(["new-session", "-d", "-s", "neighbor", "-x", "80", "-y", "24"]).0 == 0)
        #expect(try runTmux(["send-keys", "-t", "=target:", "seq 1 400", "Enter"]).0 == 0)
        let historyDeadline = Date().addingTimeInterval(3)
        var history = 0
        while Date() < historyDeadline {
            history = Int(try runTmux(["display-message", "-p", "-t", "=target:", "#{history_size}"]).1
                .trimmingCharacters(in: .whitespacesAndNewlines)) ?? 0
            if history >= 100 { break }
            Thread.sleep(forTimeInterval: 0.05)
        }
        #expect(history >= 100)

        let before = try snapshot(runTmux)
        let up = TmuxBridge.scrollArguments(env, key: "target", lines: 4)
        #expect(up.contains("-S"))
        #expect(up.contains("copy-mode"))
        #expect(up.contains("-e"))
        #expect(up.contains("=target:"))
        #expect(up.contains("scroll-up"))
        #expect(!up.contains("-g"))
        #expect(!up.contains("-L"))
        #expect(!up.contains("bind-key"))
        #expect(!up.contains("copy-command"))
        #expect(!up.contains("=neighbor:"))
        let down = TmuxBridge.scrollArguments(env, key: "target", lines: -80)
        #expect(down.contains("scroll-down"))
        #expect(!down.contains("copy-mode"))
        #expect(!down.contains("-g"))
        #expect(!down.contains("bind-key"))
        #expect(!down.contains("copy-command"))

        #expect(TmuxBridge.scroll(env, key: "target", lines: 4))
        let upState = try runTmux(["display-message", "-p", "-t", "=target:", "#{pane_in_mode}|#{scroll_position}"]).1
            .trimmingCharacters(in: .whitespacesAndNewlines)
        let upFields = upState.split(separator: "|").map(String.init)
        let firstPosition = Int(upFields.dropFirst().first ?? "") ?? 0
        #expect(upFields.first == "1")
        #expect(firstPosition > 0)
        #expect(TmuxBridge.scroll(env, key: "target", lines: 4))
        let secondState = try runTmux(["display-message", "-p", "-t", "=target:", "#{pane_in_mode}|#{scroll_position}"]).1
            .trimmingCharacters(in: .whitespacesAndNewlines)
        let secondFields = secondState.split(separator: "|").map(String.init)
        #expect(secondFields.first == "1")
        #expect((Int(secondFields.dropFirst().first ?? "") ?? 0) > firstPosition)
        let afterUp = try snapshot(runTmux)
        #expect(afterUp == before)

        #expect(TmuxBridge.scroll(env, key: "target", lines: -80))
        let downState = try runTmux(["display-message", "-p", "-t", "=target:", "#{pane_in_mode}|#{scroll_position}"]).1
            .trimmingCharacters(in: .whitespacesAndNewlines)
        #expect(downState.hasPrefix("0"))
        let afterDown = try snapshot(runTmux)
        #expect(afterDown == before)
        let neighbor = try runTmux(["display-message", "-p", "-t", "=neighbor:", "#{pane_in_mode}"]).1
            .trimmingCharacters(in: .whitespacesAndNewlines)
        #expect(neighbor == "0")

        let log = dir.appendingPathComponent("pane.log")
        let script = dir.appendingPathComponent("alt.py")
        try """
        import os, sys
        sys.stdout.write("\\033[?1049h")
        sys.stdout.flush()
        fd = os.open(sys.argv[1], os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
        os.write(fd, b"STARTED\\n")
        while True:
            chunk = os.read(0, 1024)
            if not chunk:
                break
            os.write(fd, chunk)
        """.write(to: script, atomically: true, encoding: .utf8)
        #expect(try runTmux(["new-session", "-d", "-s", "alt", "-x", "80", "-y", "24", "/usr/bin/python3", script.path, log.path]).0 == 0)
        let altDeadline = Date().addingTimeInterval(3)
        var altOn = ""
        while Date() < altDeadline {
            altOn = try runTmux(["display-message", "-p", "-t", "=alt:", "#{alternate_on}|#{pane_in_mode}"]).1
                .trimmingCharacters(in: .whitespacesAndNewlines)
            if altOn.hasPrefix("1") { break }
            Thread.sleep(forTimeInterval: 0.05)
        }
        #expect(altOn == "1|0")
        #expect(TmuxBridge.scroll(env, key: "alt", lines: 4))
        let altAfter = try runTmux(["display-message", "-p", "-t", "=alt:", "#{pane_in_mode}|#{scroll_position}"]).1
            .trimmingCharacters(in: .whitespacesAndNewlines)
        let altLog = (try? String(contentsOf: log, encoding: .utf8)) ?? ""
        #expect(altAfter.hasPrefix("0"))
        #expect(altLog == "STARTED\n")
        _ = TmuxBridge.scroll(env, key: "alt", lines: -4)
        let altLogDown = (try? String(contentsOf: log, encoding: .utf8)) ?? ""
        #expect(altLogDown == "STARTED\n")
        let afterAlt = try snapshot(runTmux)
        #expect(afterAlt == before)
    }

    private func snapshot(_ run: ([String]) throws -> (Int32, String)) throws -> Snapshot {
        Snapshot(
            globalMouse: try run(["show-options", "-g", "mouse"]).1,
            neighborMouse: try run(["show-options", "-t", "=neighbor:", "mouse"]).1,
            targetMouse: try run(["show-options", "-t", "=target:", "mouse"]).1,
            rootKeys: try run(["list-keys", "-T", "root"]).1,
            copyCommand: try run(["show-options", "-s", "copy-command"]).1
        )
    }
}

private struct Snapshot: Equatable {
    var globalMouse: String
    var neighborMouse: String
    var targetMouse: String
    var rootKeys: String
    var copyCommand: String
}

private func installedTmux() -> String? {
    let path = ProcessInfo.processInfo.environment["PATH"] ?? ""
    for dir in path.split(separator: ":") where !dir.isEmpty {
        let candidate = URL(fileURLWithPath: String(dir)).appendingPathComponent("tmux").path
        if FileManager.default.isExecutableFile(atPath: candidate) { return candidate }
    }
    for fallback in ["/opt/homebrew/bin/tmux", "/usr/local/bin/tmux"] where FileManager.default.isExecutableFile(atPath: fallback) {
        return fallback
    }
    return nil
}

private func repoRoot() -> URL {
    URL(fileURLWithPath: #filePath)
        .deletingLastPathComponent()
        .deletingLastPathComponent()
        .deletingLastPathComponent()
        .deletingLastPathComponent()
        .deletingLastPathComponent()
}

private func makeTempDir() throws -> URL {
    let dir = URL(fileURLWithPath: "/tmp")
        .appendingPathComponent("wheel-\(ProcessInfo.processInfo.processIdentifier)-\(Int.random(in: 1000...9999))")
    try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
    return dir
}
