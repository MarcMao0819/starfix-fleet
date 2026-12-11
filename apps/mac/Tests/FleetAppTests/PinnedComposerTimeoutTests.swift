import AppKit
import Foundation
import os
import Testing
@testable import FleetApp
@testable import FleetCore

@Suite("翻历史钉住输入框超时撤层", .serialized)
@MainActor
struct PinnedComposerTimeoutTests {
    private struct SlowCaptureObservation: Sendable {
        let elapsed: Duration
        let pid: pid_t?
        let processExited: Bool
    }

    @Test("抓活屏慢进程超时后终止进程、撤掉叠层、清 inFlight 且可恢复")
    func slowCaptureTimesOutDismissesOverlayClearsInFlightAndRecovers() async throws {
        _ = NSApplication.shared

        let dir = URL(fileURLWithPath: "/tmp")
            .appendingPathComponent("pin-timeout-app-\(ProcessInfo.processInfo.processIdentifier)-\(Int.random(in: 1000...9999))")
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        let hangFlag = dir.appendingPathComponent("hang.flag")
        let launchedProcess = OSAllocatedUnfairLock<Process?>(initialState: nil)
        defer {
            if let process = launchedProcess.withLock({ $0 }), process.isRunning {
                process.terminate()
            }
            try? FileManager.default.removeItem(at: dir)
        }

        let top = "╭" + String(repeating: "─", count: 74) + "╮"
        let body = "│ ❯ draft-timeout-check" + String(repeating: " ", count: 52) + "│"
        let bottom = "╰" + String(repeating: "─", count: 74) + "╯"
        let footer = "  ? for shortcuts"
        let chatLines = (1...20).map { "Conversation row \($0)" }
        let livePayload = (["1|0|24|76|off|bottom"] + chatLines + [top, body, bottom, footer]).joined(separator: "\n") + "\n"
        let liveSnapshot = try #require(TmuxBridge.parseLivePaneOutput(livePayload))

        let fakeTmux = dir.appendingPathComponent("fake-tmux.sh")
        let script = """
        #!/bin/sh
        exec /bin/sleep 30
        """
        try script.write(to: fakeTmux, atomically: true, encoding: .utf8)
        try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: fakeTmux.path)

        let env = try FleetEnv.load([
            "FLEET_HOME": dir.path,
            "FLEET_SCRIPTS_DIR": dir.path,
            "FLEET_TMUX": fakeTmux.path,
            "FLEET_TMUX_SOCKET": dir.appendingPathComponent("iso.sock").path,
        ])

        let frame = NSRect(x: 0, y: 0, width: 640, height: 400)
        let window = NSWindow(contentRect: frame, styleMask: .titled, backing: .buffered, defer: false)
        let terminal = TmuxTerminalView(frame: frame, usesAgentNewline: false)
        let overlay = terminal.pinnedComposerOverlay
        overlay.reduceMotion = { true }
        window.contentView = terminal
        let slowCapture = OSAllocatedUnfairLock<SlowCaptureObservation?>(initialState: nil)
        let controller = PinnedComposerController(
            terminal: terminal,
            label: "starfix.pinned-composer.timeout-test",
            pollInterval: 0.08
        ) {
            if FileManager.default.fileExists(atPath: hangFlag.path) {
                let clock = ContinuousClock()
                let captureStart = clock.now
                // Observe the actual child even if it has not been scheduled to run its script yet.
                let snapshot = TmuxBridge.captureLivePane(env, key: "demo", timeout: 0.45) { process in
                    launchedProcess.withLock { $0 = process }
                }
                let elapsed = clock.now - captureStart
                let pid = launchedProcess.withLock { $0?.processIdentifier }
                let processExited = pid.map { kill($0, 0) == -1 && errno == ESRCH } ?? false
                slowCapture.withLock { $0 = SlowCaptureObservation(elapsed: elapsed, pid: pid, processExited: processExited) }
                return snapshot
            }
            return liveSnapshot
        }
        defer {
            controller.stop()
            window.contentView = nil
        }

        // 1. 正常抓活屏：叠层出现并开始低频轮询。
        controller.handleScrollOutcome(.scrolledUp)
        try await waitForMainActor {
            overlay.isPinnedVisible && controller.isPolling && !controller.isFetchInFlight
        }
        try #require(overlay.isPinnedVisible)
        #expect(controller.isPolling)
        #expect(!controller.isFetchInFlight)

        // 2. 后台记录抓活屏耗时和进程退出，主线程等控制器应用结果。
        try "1".write(to: hangFlag, atomically: true, encoding: .utf8)
        try await waitForMainActor {
            !overlay.isPinnedVisible && !controller.isPolling && !controller.isFetchInFlight
        }
        #expect(!overlay.isPinnedVisible)
        #expect(overlay.isHidden)
        #expect(!controller.isPolling)
        #expect(!controller.isFetchInFlight)

        let observation = try #require(slowCapture.withLock { $0 })
        #expect(observation.elapsed < .seconds(2))
        try #require(observation.pid != nil)
        #expect(observation.processExited)

        // 3. 恢复快速响应后再次上滚：因 inFlight 已清空，叠层可以正常再次出现。
        try FileManager.default.removeItem(at: hangFlag)
        controller.handleScrollOutcome(.scrolledUp)
        try await waitForMainActor {
            overlay.isPinnedVisible && controller.isPolling && !controller.isFetchInFlight
        }
        #expect(overlay.isPinnedVisible)
    }

    private func waitForMainActor(_ condition: @MainActor () -> Bool) async throws {
        let clock = ContinuousClock()
        let deadline = clock.now + .seconds(10)
        while !condition(), clock.now < deadline {
            try await Task.sleep(for: .milliseconds(20))
        }
        #expect(condition())
    }
}
