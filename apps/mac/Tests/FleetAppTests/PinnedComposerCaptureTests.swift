import AppKit
import Foundation
import Testing
@testable import FleetApp
@testable import FleetCore
@testable import SwiftTerm

@Suite("翻历史钉住输入框离屏渲染与中英对照", .serialized)
@MainActor
struct PinnedComposerCaptureTests {
    @Test("中英 Claude 活屏翻历史离屏真渲染：改前输入框被推走，改后钉在底部")
    func offscreenRenderBeforeAndAfterZhAndEn() async throws {
        guard let tmux = findInstalledTmux() else { return }
        _ = NSApplication.shared

        let shotsDirPath = ProcessInfo.processInfo.environment["FLEET_WHEEL_PIN_SHOTS_DIR"]
        let shotsDir = shotsDirPath.flatMap { $0.isEmpty ? nil : URL(fileURLWithPath: $0, isDirectory: true) }
        if let shotsDir {
            try FileManager.default.createDirectory(at: shotsDir, withIntermediateDirectories: true)
        }

        try await runCaptureCase(
            tmux: tmux,
            lang: "zh",
            session: "claude-zh",
            draft: "请把翻历史时的输入框固定在底部，不要跟着聊天一起滚走",
            shotsDir: shotsDir
        )
        try await runCaptureCase(
            tmux: tmux,
            lang: "en",
            session: "claude-en",
            draft: "Pin the composer at the bottom while scrolling through history",
            shotsDir: shotsDir
        )
    }

    private func runCaptureCase(
        tmux: String,
        lang: String,
        session: String,
        draft: String,
        shotsDir: URL?
    ) async throws {
        let dir = URL(fileURLWithPath: "/tmp")
            .appendingPathComponent("pin-shot-\(lang)-\(ProcessInfo.processInfo.processIdentifier)-\(Int.random(in: 1000...9999))")
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        let sock = dir.appendingPathComponent("shot.sock").path

        func runTmux(_ args: [String]) throws -> (Int32, String) {
            let proc = Process()
            proc.executableURL = URL(fileURLWithPath: tmux)
            proc.arguments = ["-S", sock] + args
            var env = ProcessInfo.processInfo.environment
            env.removeValue(forKey: "TMUX")
            env.removeValue(forKey: "TMUX_PANE")
            env.removeValue(forKey: "FLEET_TABLE")
            env.removeValue(forKey: "FLEET_PREFERENCES_SUITE")
            env["FLEET_HOME"] = dir.path
            proc.environment = env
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

        let readyFile = dir.appendingPathComponent("ready")
        let script = dir.appendingPathComponent("scene.py")
        try Self.sceneScript.write(to: script, atomically: true, encoding: .utf8)
        let (rc, _) = try runTmux([
            "new-session", "-d", "-s", session, "-x", "96", "-y", "29",
            "/usr/bin/python3", script.path, lang, draft, readyFile.path,
        ])
        try #require(rc == 0)
        let (titleRC, _) = try runTmux(["select-pane", "-t", "=\(session):", "-T", "Composer fixture"])
        try #require(titleRC == 0)

        let scriptsDir = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent()
            .deletingLastPathComponent()
            .deletingLastPathComponent()
            .deletingLastPathComponent()
            .deletingLastPathComponent()
            .appendingPathComponent("scripts")
        let fleetEnv = try FleetEnv.load([
            "FLEET_HOME": dir.path,
            "FLEET_SCRIPTS_DIR": scriptsDir.path,
            "FLEET_TMUX": tmux,
            "FLEET_TMUX_SOCKET": sock,
        ])

        let frame = NSRect(x: 0, y: 0, width: 720, height: 480)
        let window = NSWindow(contentRect: frame, styleMask: .titled, backing: .buffered, defer: false)
        let tab = TerminalTab(env: fleetEnv, key: session, name: session, frame: frame)
        tab.language = lang
        window.contentView = tab
        defer {
            tab.closeTab()
            window.contentView = nil
        }

        let term = try #require(tab.terminalView as? TmuxTerminalView)
        term.nativeForegroundColor = NSColor(srgbRed: 0.54, green: 0.54, blue: 0.54, alpha: 1)
        term.nativeBackgroundColor = .black
        term.suspendsRenderingWhenNotVisible = false
        term.pinnedComposerOverlay.reduceMotion = { true }

        // 等待客户端挂上并完成尺寸同步与初始重绘。
        let clock = ContinuousClock()
        let readyDeadline = clock.now + .seconds(5)
        var didShowLiveDraft = false
        while clock.now < readyDeadline {
            let ready = FileManager.default.fileExists(atPath: readyFile.path)
            let clients = (try? runTmux(["list-clients", "-t", "=\(session)"]).1) ?? ""
            if ready && !clients.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                let rows = term.visibleRowsText(0..<max(1, term.terminalDimensions.rows))
                if rows.contains(where: { $0.contains(draft) }) {
                    didShowLiveDraft = true
                    break
                }
            }
            try await yieldAndPump(milliseconds: 30)
        }
        try #require(didShowLiveDraft)

        // 先翻出历史并截下改前画面，再通知控制器显示叠层。
        let outcome = TmuxBridge.scrollWithOutcome(fleetEnv, key: session, lines: 22)
        try #require(outcome == .scrolledUp)

        let historyMarker = lang == "zh" ? "[历史记录" : "[History"
        let scrollDeadline = clock.now + .seconds(8)
        var scrolledPNG: Data?
        while clock.now < scrollDeadline {
            let hostRows = term.visibleRowsText(0..<max(1, term.terminalDimensions.rows))
            if hostRows.contains(where: { $0.contains(historyMarker) }),
               !hostRows.contains(where: { $0.contains(draft) }) {
                refreshSwiftTermSnapshot(term)
                if let candidate = try renderOffscreenPNG(view: tab) {
                    scrolledPNG = candidate
                    break
                }
            }
            try await yieldAndPump(milliseconds: 30)
        }
        let beforePNG = try #require(scrolledPNG, "离屏窗口截图必须包含已绘制的历史文字")
        try #require(!term.pinnedComposerOverlay.isPinnedVisible)
        #expect(beforePNG.count > 2_000)

        // 等到新草稿已画进离屏位图，且合成后的窗口截图与改前不同。
        let controller = try #require(tab.pinnedComposer)
        controller.handleScrollOutcome(outcome)
        let overlay = term.pinnedComposerOverlay
        let renderDeadline = clock.now + .seconds(12)
        var retriedCapture = false
        var updatedPNG: Data?
        while clock.now < renderDeadline {
            if overlay.isPinnedVisible, overlay.renderedPlainLines().contains(where: { $0.contains(draft) }) {
                if let candidate = try renderOffscreenPNG(view: tab), candidate != beforePNG {
                    updatedPNG = candidate
                    break
                }
            } else if !retriedCapture, !controller.isPolling, !controller.isFetchInFlight {
                // 整套测试并行启动时，第一次抓取可能已超时。再从同一真实窗格请求一次。
                retriedCapture = true
                controller.handleScrollOutcome(outcome)
            }
            try await yieldAndPump(milliseconds: 30)
        }
        let hasDraft = overlay.renderedPlainLines().contains(where: { $0.contains(draft) })
        let afterPNG = try #require(
            updatedPNG,
            "\(lang) 离屏截图须含草稿叠层（可见=\(overlay.isPinnedVisible)，草稿=\(hasDraft)，抓屏中=\(controller.isFetchInFlight)）"
        )
        let contents = try #require(overlay.layer?.contents)
        try #require(CFGetTypeID(contents as CFTypeRef) == CGImage.typeID)
        let image = contents as! CGImage
        #expect(image.width == Int(ceil(overlay.bounds.width * window.backingScaleFactor)))
        #expect(afterPNG.count > 2_000)
        #expect(beforePNG != afterPNG)

        if let shotsDir {
            try beforePNG.write(to: shotsDir.appendingPathComponent("before-\(lang).png"))
            try afterPNG.write(to: shotsDir.appendingPathComponent("after-\(lang).png"))
        }
    }

    /// 触发 SwiftTerm 公开的 `viewDidUnhide` 路径，在离屏截图前准备最新帧。
    private func refreshSwiftTermSnapshot(_ view: TerminalView) {
        view.isHidden = true
        view.isHidden = false
        view.displayIfNeeded()
    }

    private func yieldAndPump(milliseconds: Int) async throws {
        try await Task.sleep(for: .milliseconds(milliseconds))
        pumpRunLoopOnce()
    }

    private func pumpRunLoopOnce() {
        RunLoop.main.run(until: Date(timeIntervalSinceNow: 0.01))
    }

    private func renderOffscreenPNG(view: NSView) throws -> Data? {
        view.layoutSubtreeIfNeeded()
        let rep = try #require(view.bitmapImageRepForCachingDisplay(in: view.bounds))
        view.cacheDisplay(in: view.bounds, to: rep)
        // 终端可能已读到历史行，窗口仍未画出这一帧。只检查远离状态栏和叠层的历史区域。
        for y in stride(from: rep.pixelsHigh / 3, to: rep.pixelsHigh / 2, by: 3) {
            for x in stride(from: rep.pixelsWide / 30, to: rep.pixelsWide / 4, by: 3) {
                if let pixel = rep.colorAt(x: x, y: y)?.usingColorSpace(.deviceRGB),
                   pixel.redComponent * pixel.alphaComponent > 0.1 {
                    return try #require(rep.representation(using: .png, properties: [:]))
                }
            }
        }
        return nil
    }

    private static let sceneScript = """
    import os, select, shutil, signal, sys, termios, tty, unicodedata

    lang, draft, ready_path = sys.argv[1:4]

    def fit_width(text, limit):
        out = []
        w = 0
        for ch in text:
            cw = 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
            if w + cw > limit:
                break
            out.append(ch)
            w += cw
        return "".join(out), w

    def draw_live():
        size = shutil.get_terminal_size((96, 29))
        cols = max(40, size.columns)
        rows = max(14, size.lines)
        inner = cols - 2

        top = "\\033[38;5;242m╭" + ("─" * inner) + "╮\\033[0m"
        prompt_raw = f" ❯ {draft}"
        prompt_fit, pw = fit_width(prompt_raw, inner)
        pad = " " * max(0, inner - pw)
        body = (
            "\\033[38;5;242m│\\033[0m"
            + "\\033[1;34m ❯ \\033[0m"
            + prompt_fit[3:]
            + pad
            + "\\033[38;5;242m│\\033[0m"
        )
        bottom = "\\033[38;5;242m╰" + ("─" * inner) + "╯\\033[0m"
        if lang == "zh":
            footer_text = "  ? 查看快捷键 · 输入框钉在底部（只读叠层）"
        else:
            footer_text = "  ? for shortcuts · composer pinned at bottom (read-only)"
        footer_fit, _ = fit_width(footer_text, cols)
        footer = f"\\033[38;5;244m{footer_fit}\\033[0m"

        buf = ["\\033[?25l"]
        chat_rows = rows - 4
        for idx in range(chat_rows):
            if lang == "zh":
                raw = f"● [当前对话 {idx + 1:02d}] 已核对滚轮路径，等待验证翻历史时底部输入框保持固定。"
            else:
                raw = f"● [Live chat {idx + 1:02d}] Verified scroll path; checking pinned composer below."
            fit, _ = fit_width(raw, cols)
            buf.append(f"\\033[{idx + 1};1H\\033[2K{fit}")
        buf.append(f"\\033[{rows - 3};1H\\033[2K{top}")
        buf.append(f"\\033[{rows - 2};1H\\033[2K{body}")
        buf.append(f"\\033[{rows - 1};1H\\033[2K{bottom}")
        buf.append(f"\\033[{rows};1H\\033[2K{footer}")
        buf.append(f"\\033[{rows - 2};5H")
        sys.stdout.write("".join(buf))
        sys.stdout.flush()

    for i in range(1, 85):
        if lang == "zh":
            line = f"  [历史记录 {i:02d}] 较早对话：向上翻看历史时，底部输入框应当保持固定。"
        else:
            line = f"  [History {i:02d}] Earlier transcript: composer should remain pinned while scrolling up."
        sys.stdout.write(line + "\\r\\n")
    sys.stdout.flush()
    draw_live()

    needs_redraw = False
    def handle_winch(signum, frame):
        global needs_redraw
        needs_redraw = True
    signal.signal(signal.SIGWINCH, handle_winch)

    old = termios.tcgetattr(0)
    tty.setraw(0)
    with open(ready_path, "w") as f:
        f.write("READY\\n")

    try:
        while True:
            if needs_redraw:
                needs_redraw = False
                draw_live()
            try:
                r, _, _ = select.select([0], [], [], 0.05)
            except InterruptedError:
                continue
            if r:
                chunk = os.read(0, 1024)
                if not chunk:
                    break
    finally:
        termios.tcsetattr(0, termios.TCSADRAIN, old)
    """
}

private func findInstalledTmux() -> String? {
    let path = ProcessInfo.processInfo.environment["PATH"] ?? ""
    for dir in path.split(separator: ":") where !dir.isEmpty {
        let candidate = URL(fileURLWithPath: String(dir)).appendingPathComponent("tmux").path
        if FileManager.default.isExecutableFile(atPath: candidate) { return candidate }
    }
    for fallback in ["/opt/homebrew/bin/tmux", "/usr/local/bin/tmux"]
        where FileManager.default.isExecutableFile(atPath: fallback)
    {
        return fallback
    }
    return nil
}
