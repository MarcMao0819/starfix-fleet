import Foundation

public enum TmuxScrollOutcome: Equatable, Sendable {
    case failed
    case alternateIgnored
    case scrolledUp
    case scrolledDown
}

public enum TmuxCopyModeInput: Sendable {
    public enum Key: String, Sendable {
        case enter = "Enter"
        case keypadEnter = "KPEnter"
        case backspace = "BSpace"
        case forwardDelete = "DC"
    }

    case text(String)
    case key(Key, shift: Bool, control: Bool, meta: Bool)

    fileprivate var sendArguments: String {
        switch self {
        case .text(let text):
            // Hex keeps literal UTF-8 bytes, including semicolons and leading dashes,
            // out of the nested tmux command parser.
            return "-H " + text.utf8.map { String($0, radix: 16) }.joined(separator: " ")
        case .key(let key, let shift, let control, let meta):
            return (control ? "C-" : "") + (meta ? "M-" : "") + (shift ? "S-" : "") + key.rawValue
        }
    }
}

public enum TmuxCopyModeInputOutcome: Equatable, Sendable {
    case sent
    case unchanged
    case unconfirmed
}

public struct TmuxLivePaneSnapshot: Equatable, Sendable {
    public let inMode: Bool
    public let alternateOn: Bool
    public let paneHeight: Int
    public let paneWidth: Int
    public let bottomStatusRows: Int
    public let cursorRow: Int?
    public let cursorColumn: Int?
    public let cursorVisible: Bool?
    public let ansiLines: [String]

    public init(
        inMode: Bool,
        alternateOn: Bool,
        paneHeight: Int,
        paneWidth: Int,
        bottomStatusRows: Int,
        ansiLines: [String],
        cursorRow: Int? = nil,
        cursorColumn: Int? = nil,
        cursorVisible: Bool? = nil
    ) {
        self.inMode = inMode
        self.alternateOn = alternateOn
        self.paneHeight = paneHeight
        self.paneWidth = paneWidth
        self.bottomStatusRows = bottomStatusRows
        self.cursorRow = cursorRow
        self.cursorColumn = cursorColumn
        self.cursorVisible = cursorVisible
        self.ansiLines = ansiLines
    }
}

/// One sample of the active pane. Keep the PTY process as well as the pane ID:
/// tmux can respawn a program without changing its pane ID.
public struct TmuxWheelPane: Equatable, Sendable {
    fileprivate static let identity = "#{pane_id}|#{pane_pid}|#{pane_current_command}"
    fileprivate static let modes = "#{alternate_on}|#{pane_in_mode}|#{mouse_any_flag}|#{mouse_button_flag}|#{mouse_standard_flag}|#{mouse_sgr_flag}"
    fileprivate let id: String
    fileprivate let pid: Int
    fileprivate let program: String
    public let rows: Int
    public let alternate: Bool
    public let inMode: Bool
    public let tracksMouse: Bool
    public let canPage: Bool

    fileprivate init?(_ output: String) {
        let fields = output.trimmingCharacters(in: .newlines).components(separatedBy: "|")
        guard fields.count == 10, fields[0].first == "%", fields[0].count > 1,
              fields[0].utf8.dropFirst().allSatisfy({ (48...57).contains($0) }),
              let pid = Int(fields[1]), pid > 0, let rows = Int(fields[9]), rows > 0,
              fields[3...8].allSatisfy({ $0 == "0" || $0 == "1" }) else { return nil }
        id = fields[0]
        self.pid = pid
        program = fields[2]
        self.rows = rows
        alternate = fields[3] == "1"
        inMode = fields[4] == "1"
        tracksMouse = fields[5...7].contains("1")
        canPage = alternate && !inMode && fields[5...8].allSatisfy { $0 == "0" }
            && (program == "codex" || program == "opencode")
    }

    public func isSameTarget(as other: Self) -> Bool {
        id == other.id && pid == other.pid && program == other.program
    }
}

public enum TmuxBridge {
    public static let statusLeftFormat = "[#{session_name}] "
    public static let statusLeftLength = "40"
    public static let statusRightFormat = "#{?#{e|>=:#{client_width},76},\"#{=18:pane_title}\" %H:%M,%H:%M}"
    public static let statusRightLength = "32"

    public static func attachCommand(_ env: FleetEnv, key: String) -> [String] {
        let session = sessionName(env, key: key)
        if let sock = env.tmuxSocket {
            return [env.tmuxPath, "-S", sock, "attach", "-t", "=\(session)"]
        }
        return [env.tmuxPath, "-L", "fleet", "attach", "-t", "=\(session)"]
    }

    public static func statusBarArguments(_ env: FleetEnv, key: String) -> [String] {
        let session = sessionName(env, key: key)
        let target = "=\(session):"
        var args = env.tmuxSocket.map { ["-S", $0] } ?? ["-L", "fleet"]
        args += [
            "set-option", "-t", target, "status-left", statusLeftFormat, ";",
            "set-option", "-t", target, "status-left-length", statusLeftLength, ";",
            "set-option", "-t", target, "status-right", statusRightFormat, ";",
            "set-option", "-t", target, "status-right-length", statusRightLength,
        ]
        return args
    }

    @discardableResult
    public static func configureStatusBar(_ env: FleetEnv, key: String) -> Bool {
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: env.tmuxPath)
        proc.arguments = statusBarArguments(env, key: key)
        proc.standardOutput = FileHandle.nullDevice
        proc.standardError = FileHandle.nullDevice
        do {
            try proc.run()
            proc.waitUntilExit()
            return proc.terminationStatus == 0
        } catch {
            return false
        }
    }

    public static func isAlive(_ env: FleetEnv, key: String) -> Bool {
        let session = sessionName(env, key: key)
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: env.tmuxPath)
        if let sock = env.tmuxSocket {
            proc.arguments = ["-S", sock, "has-session", "-t", "=\(session)"]
        } else {
            proc.arguments = ["-L", "fleet", "has-session", "-t", "=\(session)"]
        }
        proc.standardOutput = FileHandle.nullDevice
        proc.standardError = FileHandle.nullDevice
        do {
            try proc.run()
            proc.waitUntilExit()
            return proc.terminationStatus == 0
        } catch {
            return false
        }
    }

    public enum RestartOutcome: String, Equatable, Sendable {
        case alive
        case resumed
        case pending
        case probe
        case failed
    }

    /// The restore script prints one status line. Anything else is a failure, including a probe error.
    public static func parseRestart(_ output: String) -> RestartOutcome {
        let line = output.split(whereSeparator: \.isNewline).first.map(String.init) ?? ""
        if line.hasPrefix("ALIVE") { return .alive }
        if line.hasPrefix("RESUMED") { return .resumed }
        if line.hasPrefix("PENDING") { return .pending }
        if line.hasPrefix("PROBE") { return .probe }
        return .failed
    }

    @discardableResult
    public static func restartSession(_ env: FleetEnv, key: String) -> RestartOutcome {
        let script = env.scriptsDir.appendingPathComponent("tmux/fleet-tmux.sh").path
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: "/bin/bash")
        proc.arguments = [script, "restore", key]
        proc.environment = env.scriptEnvironment
        let out = Pipe()
        proc.standardOutput = out
        proc.standardError = FileHandle.nullDevice
        do {
            try proc.run()
            let text = String(data: out.fileHandleForReading.readDataToEndOfFile(), encoding: .utf8) ?? ""
            proc.waitUntilExit()
            return parseRestart(text)
        } catch {
            return .failed
        }
    }

    /// 普通屏往上是 `copy-mode -e` 再 `scroll-up`，往下是 `scroll-down`。不含全局选项。
    public static func scrollArguments(_ env: FleetEnv, key: String, lines: Int) -> [String] {
        guard lines != 0, lines != Int.min else { return [] }
        return command(env, session: sessionName(env, key: key), lines: lines)
    }

    /// 正数往回滚区翻，负数往下翻。备用屏且不在复制模式时什么都不发。
    /// 会话名只查一次，探测和发送共用。
    @discardableResult
    public static func scroll(_ env: FleetEnv, key: String, lines: Int) -> Bool {
        scrollWithOutcome(env, key: key, lines: lines) != .failed
    }

    /// 滚轮翻页并告知实际结果，供调用方判断是否进入了复制模式或忽略了备用屏。
    @discardableResult
    public static func scrollWithOutcome(_ env: FleetEnv, key: String, lines: Int) -> TmuxScrollOutcome {
        guard lines != 0, lines != Int.min else { return .failed }
        let session = sessionName(env, key: key)
        if lines > 0 {
            guard let state = probe(env, session: session) else { return .failed }
            // 备用屏自己管画面。不进复制模式，也不把滚轮写成方向键。
            if state.alternate && !state.inMode { return .alternateIgnored }
        }
        guard run(env, arguments: command(env, session: session, lines: lines)) else {
            return .failed
        }
        return lines > 0 ? .scrolledUp : .scrolledDown
    }

    public static func wheelPane(_ env: FleetEnv, key: String) -> TmuxWheelPane? {
        let format = "\(TmuxWheelPane.identity)|\(TmuxWheelPane.modes)|#{pane_height}"
        let (status, output) = wheelCommand(env, key: key, command: ["display-message", "-p"], arguments: [format])
        return status == 0 ? TmuxWheelPane(output) : nil
    }

    /// Resolve the session's *current* target inside the server. Only the true
    /// branch can write, and it names the original numeric pane explicitly.
    @discardableResult
    public static func sendWheelPage(_ env: FleetEnv, key: String, pane: TmuxWheelPane, up: Bool) -> Bool {
        guard pane.canPage else { return false }
        let observed = "\(TmuxWheelPane.identity)|\(TmuxWheelPane.modes)"
        let expected = "\(pane.id)|\(pane.pid)|\(pane.program)|1|0|0|0|0|0"
        let args = [
            "#{==:\(observed),\(expected)}",
            "send-keys -t \(pane.id) \(up ? "PageUp" : "PageDown") ; display-message -p sent",
        ]
        let (status, output) = wheelCommand(env, key: key, command: ["if-shell", "-F"], arguments: args)
        return status == 0 && output.trimmingCharacters(in: .newlines) == "sent"
    }

    private static func wheelCommand(
        _ env: FleetEnv, key: String, command: [String], arguments: [String]
    ) -> (Int32, String) {
        let socket = env.tmuxSocket.map { ["-S", $0] } ?? ["-L", "fleet"]
        let session = "=\(sessionName(env, key: key))"
        // if-shell and display-message may fall back to the default target when -t
        // cannot resolve. A failed has-session stops this tmux command group first.
        let strictTarget = ["has-session", "-t", session, ";"]
        return runCapturingWithTimeout(env, arguments: socket + strictTarget + command + ["-t", session + ":"] + arguments,
                                       timeout: 0.1)
    }

    /// Atomically check the target pane, exit ordinary copy mode and send one input.
    /// A live or alternate pane delegates the original input back to the attached client.
    public static func sendAfterCopyMode(
        _ env: FleetEnv, key: String, input: TmuxCopyModeInput
    ) -> TmuxCopyModeInputOutcome {
        let target = "=\(sessionName(env, key: key)):"
        let socket = env.tmuxSocket.map { ["-S", $0] } ?? ["-L", "fleet"]
        let canResume = "#{&&:#{==:#{pane_mode},copy-mode},#{==:#{alternate_on},0}}"
        let probe = socket + ["display-message", "-p", "-t", target, "#{?\(canResume),#{pane_id},}"]
        let (probeStatus, pane) = runCapturingWithTimeout(env, arguments: probe, timeout: defaultCaptureLivePaneTimeout)
        let paneID = pane.trimmingCharacters(in: .whitespacesAndNewlines)
        guard probeStatus == 0, paneID.first == "%", paneID.count > 1,
              paneID.utf8.dropFirst().allSatisfy({ (48...57).contains($0) }) else { return .unchanged }

        // An if-shell target scopes format expansion, but not the commands it runs.
        let args = socket + [
            "if-shell", "-F", "-t", paneID, canResume,
            "send-keys -t \(paneID) -X cancel ; send-keys -t \(paneID) \(input.sendArguments) ; display-message -p sent",
            "display-message -p unchanged",
        ]
        let (status, output) = runCapturingWithTimeout(env, arguments: args, timeout: defaultCaptureLivePaneTimeout)
        guard status == 0 else { return .unconfirmed }
        switch output.trimmingCharacters(in: .whitespacesAndNewlines) {
        case "sent": return .sent
        case "unchanged": return .unchanged
        default: return .unconfirmed
        }
    }

    /// 抓活屏单次子进程默认超时（秒），避免 tmux 挂起时长期卡住 `inFlight` 导致叠层晚撤。
    public static let defaultCaptureLivePaneTimeout: TimeInterval = 2.0

    /// 一次只读 tmux 调用同时读状态（`pane_in_mode`、`alternate_on`、尺寸、状态栏）与活屏带色文本。
    /// 不改任何 tmux 选项，不发任何按键。
    public static func captureLivePaneArguments(_ env: FleetEnv, key: String) -> [String] {
        captureLivePaneCommand(env, session: sessionName(env, key: key))
    }

    public static func captureLivePane(
        _ env: FleetEnv,
        key: String,
        timeout: TimeInterval = defaultCaptureLivePaneTimeout
    ) -> TmuxLivePaneSnapshot? {
        captureLivePane(env, key: key, timeout: timeout, didLaunch: nil)
    }

    static func captureLivePane(
        _ env: FleetEnv,
        key: String,
        timeout: TimeInterval,
        didLaunch: ((Process) -> Void)?
    ) -> TmuxLivePaneSnapshot? {
        let session = sessionName(env, key: key)
        let (rc, out) = runCapturingWithTimeout(
            env,
            arguments: captureLivePaneCommand(env, session: session),
            timeout: timeout,
            didLaunch: didLaunch
        )
        guard rc == 0 else { return nil }
        return parseLivePaneOutput(out)
    }

    public static func parseLivePaneOutput(_ output: String) -> TmuxLivePaneSnapshot? {
        guard let firstNewline = output.firstIndex(of: "\n") else { return nil }
        let header = String(output[..<firstNewline]).trimmingCharacters(in: .newlines)
        let fields = header.split(separator: "|", omittingEmptySubsequences: false).map(String.init)
        guard fields.count >= 6,
              let paneHeight = Int(fields[2]), paneHeight > 0,
              let paneWidth = Int(fields[3]), paneWidth > 0 else {
            return nil
        }
        let inMode = (Int(fields[0]) ?? 0) > 0
        let alternateOn = fields[1] == "1"
        let bottomStatusRows = parseBottomStatusRows(status: fields[4], position: fields[5])

        var body = String(output[output.index(after: firstNewline)...])
        if body.hasSuffix("\n") {
            body.removeLast()
        }
        var lines = body.isEmpty
            ? []
            : body.split(separator: "\n", omittingEmptySubsequences: false).map(String.init)
        // A live cursor can only index a complete, aligned capture of the ordinary screen.
        let cursorRow = fields.count >= 7 && fields[1] == "0" && lines.count == paneHeight
            ? Int(fields[6]).flatMap { (0..<paneHeight).contains($0) ? $0 : nil }
            : nil
        let cursorColumn = cursorRow != nil && fields.count >= 9
            ? Int(fields[8]).flatMap { (0..<paneWidth).contains($0) ? $0 : nil }
            : nil
        let cursorVisible: Bool? = cursorColumn == nil ? nil : ["0": false, "1": true][fields[7]]
        if lines.count > paneHeight {
            lines = Array(lines.suffix(paneHeight))
        }
        return TmuxLivePaneSnapshot(
            inMode: inMode,
            alternateOn: alternateOn,
            paneHeight: paneHeight,
            paneWidth: paneWidth,
            bottomStatusRows: bottomStatusRows,
            ansiLines: lines,
            cursorRow: cursorRow, cursorColumn: cursorColumn, cursorVisible: cursorVisible
        )
    }

    private static func captureLivePaneCommand(_ env: FleetEnv, session: String) -> [String] {
        let target = "=\(session):"
        var args = env.tmuxSocket.map { ["-S", $0] } ?? ["-L", "fleet"]
        args += [
            "display-message", "-p", "-t", target,
            "#{pane_in_mode}|#{alternate_on}|#{pane_height}|#{pane_width}|#{status}|#{status-position}|#{cursor_y}|#{cursor_flag}|#{cursor_x}",
            ";",
            "capture-pane", "-p", "-e", "-t", target, "-S", "0", "-E", "-",
        ]
        return args
    }

    private static func parseBottomStatusRows(status: String, position: String) -> Int {
        guard position == "bottom" else { return 0 }
        switch status {
        case "off", "0", "":
            return 0
        case "on":
            return 1
        default:
            return max(0, Int(status) ?? 0)
        }
    }

    private static func command(_ env: FleetEnv, session: String, lines: Int) -> [String] {
        let target = "=\(session):"
        var args = env.tmuxSocket.map { ["-S", $0] } ?? ["-L", "fleet"]
        let count = String(abs(lines))
        if lines > 0 {
            args += [
                "copy-mode", "-e", "-t", target, ";",
                "send-keys", "-t", target, "-X", "-N", count, "scroll-up",
            ]
        } else {
            args += ["send-keys", "-t", target, "-X", "-N", count, "scroll-down"]
        }
        return args
    }

    private static func probe(_ env: FleetEnv, session: String) -> (alternate: Bool, inMode: Bool)? {
        let target = "=\(session):"
        var args = env.tmuxSocket.map { ["-S", $0] } ?? ["-L", "fleet"]
        args += ["display-message", "-p", "-t", target, "#{alternate_on} #{pane_in_mode}"]
        let (rc, out) = runCapturing(env, arguments: args)
        guard rc == 0 else { return nil }
        let fields = out.split(whereSeparator: { $0 == " " || $0 == "\n" }).map(String.init)
        guard fields.count >= 2 else { return nil }
        let inMode = (Int(fields[1]) ?? 0) > 0
        return (fields[0] == "1", inMode)
    }

    @discardableResult
    private static func run(_ env: FleetEnv, arguments: [String]) -> Bool {
        let proc = makeProcess(env, arguments: arguments)
        proc.standardOutput = FileHandle.nullDevice
        do {
            try proc.run()
            proc.waitUntilExit()
            return proc.terminationStatus == 0
        } catch {
            return false
        }
    }

    private static func runCapturing(_ env: FleetEnv, arguments: [String]) -> (status: Int32, output: String) {
        let proc = makeProcess(env, arguments: arguments)
        let out = Pipe()
        proc.standardOutput = out
        do {
            try proc.run()
            let text = String(data: out.fileHandleForReading.readDataToEndOfFile(), encoding: .utf8) ?? ""
            proc.waitUntilExit()
            return (proc.terminationStatus, text)
        } catch {
            return (1, "")
        }
    }

    /// 专供 `captureLivePane` 使用的带超时子进程捕获：后台排空 stdout 防管道死锁，超时立即终止并返回失败。
    private static func runCapturingWithTimeout(
        _ env: FleetEnv,
        arguments: [String],
        timeout: TimeInterval,
        didLaunch: ((Process) -> Void)? = nil
    ) -> (status: Int32, output: String) {
        let proc = makeProcess(env, arguments: arguments)
        proc.standardInput = FileHandle.nullDevice
        let out = Pipe()
        proc.standardOutput = out

        let exited = DispatchSemaphore(value: 0)
        let readDone = DispatchSemaphore(value: 0)
        proc.terminationHandler = { _ in
            exited.signal()
        }

        do {
            try proc.run()
        } catch {
            proc.terminationHandler = nil
            return (1, "")
        }
        didLaunch?(proc)

        try? out.fileHandleForWriting.close()
        let drain = PipeDrain(out.fileHandleForReading)
        DispatchQueue.global(qos: .userInitiated).async {
            drain.drainToEOF()
            readDone.signal()
        }

        let limit = max(0.01, timeout)
        guard exited.wait(timeout: .now() + limit) == .success else {
            if proc.isRunning {
                proc.terminate()
                if exited.wait(timeout: .now() + 0.15) != .success, proc.isRunning {
                    kill(proc.processIdentifier, SIGKILL)
                    _ = exited.wait(timeout: .now() + 0.15)
                }
            }
            return (1, "")
        }

        guard readDone.wait(timeout: .now() + 0.5) == .success else {
            return (1, "")
        }
        let text = String(data: drain.snapshot(), encoding: .utf8) ?? ""
        return (proc.terminationStatus, text)
    }

    private final class PipeDrain: @unchecked Sendable {
        private let handle: FileHandle
        private let lock = NSLock()
        private var data = Data()

        init(_ handle: FileHandle) {
            self.handle = handle
        }

        func drainToEOF() {
            while true {
                let chunk = handle.availableData
                if chunk.isEmpty { break }
                lock.lock()
                data.append(chunk)
                lock.unlock()
            }
            try? handle.close()
        }

        func snapshot() -> Data {
            lock.lock()
            defer { lock.unlock() }
            return data
        }
    }

    private static func makeProcess(_ env: FleetEnv, arguments: [String]) -> Process {
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: env.tmuxPath)
        proc.arguments = arguments
        var environment = ProcessInfo.processInfo.environment
        environment.removeValue(forKey: "TMUX")
        environment.removeValue(forKey: "TMUX_PANE")
        environment.removeValue(forKey: "FLEET_TABLE")
        environment.removeValue(forKey: "FLEET_PREFERENCES_SUITE")
        proc.environment = environment
        proc.standardError = FileHandle.nullDevice
        return proc
    }

    private static func sessionName(_ env: FleetEnv, key: String) -> String {
        FleetTable.load(env).first { $0.key == key }?.tmuxSession ?? key
    }
}
