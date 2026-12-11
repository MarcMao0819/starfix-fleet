import Foundation
import Testing
@testable import FleetCore

private func repoRoot() -> URL {
    URL(fileURLWithPath: #filePath)
        .deletingLastPathComponent() // FleetCoreTests dir
        .deletingLastPathComponent() // Tests
        .deletingLastPathComponent() // mac
        .deletingLastPathComponent() // apps
        .deletingLastPathComponent() // repo root
}

private func makeTempDir() throws -> URL {
    let dir = URL(fileURLWithPath: "/tmp")
        .appendingPathComponent("fc-\(ProcessInfo.processInfo.processIdentifier)-\(Int.random(in: 1000...9999))")
    try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
    return dir
}

@Suite("FleetCore 核心库测试")
struct FleetCoreTests {
    @Test("FleetEnv 必填项、默认端口与 tmux 路径校验")
    func fleetEnvValidation() throws {
        #expect(throws: FleetEnvError.missingFleetHome) {
            try FleetEnv.load([:])
        }
        #expect(throws: FleetEnvError.missingScriptsDir) {
            try FleetEnv.load(["FLEET_HOME": "/tmp/fh"])
        }
        #expect(throws: FleetEnvError.tmuxNotFound) {
            try FleetEnv.load([
                "FLEET_HOME": "/tmp/fh",
                "FLEET_SCRIPTS_DIR": "/tmp/sc",
                "FLEET_TMUX": "/nonexistent/tmux-bin",
            ])
        }

        let env = try FleetEnv.load([
            "FLEET_HOME": "/tmp/fh",
            "FLEET_SCRIPTS_DIR": repoRoot().appendingPathComponent("scripts").path,
            "FLEET_TMUX": "/bin/sh",
        ])
        let expectedDefaultPort = try String(contentsOf: env.scriptsDir.appendingPathComponent("fleet-board/default-port"), encoding: .utf8)
            .trimmingCharacters(in: .whitespacesAndNewlines)
        #expect(String(env.boardPort) == expectedDefaultPort)
        #expect(env.tmuxPath == "/bin/sh")
        #expect(env.tmuxSocket == nil)
    }

    @Test("FleetTable 只读 tmux 行并识别模型厂商")
    func fleetTableLoading() throws {
        let dir = try makeTempDir()
        defer { try? FileManager.default.removeItem(at: dir) }

        let env = try FleetEnv.load([
            "FLEET_HOME": dir.path,
            "FLEET_SCRIPTS_DIR": repoRoot().appendingPathComponent("scripts").path,
            "FLEET_TMUX": "/bin/sh",
        ])

        // 文件不存在 -> []
        #expect(FleetTable.load(env) == [])

        // {} -> []
        try "{}".write(to: env.fleetTable, atomically: true, encoding: .utf8)
        #expect(FleetTable.load(env) == [])

        // 两行 tmux + 一行非 tmux
        let sample = """
        {
          "_说明": "样例",
          "captain": {
            "name": "舰长",
            "backend": "tmux",
            "cmd": "claude --resume abc"
          },
          "crew-a": {
            "name": "舰员甲",
            "backend": "tmux",
            "cmd": "codex exec"
          },
          "crew-b": {
            "name": "舰员乙",
            "cmd": "claude"
          }
        }
        """
        try sample.write(to: env.fleetTable, atomically: true, encoding: .utf8)
        let members = FleetTable.load(env)
        #expect(members.count == 2)
        #expect(members.first(where: { $0.key == "captain" })?.vendor == "Claude")
        #expect(members.first(where: { $0.key == "crew-a" })?.vendor == "Codex")
    }

    @Test("AskInbox 追加两行且首次自动建文件")
    func askInboxAppend() throws {
        let dir = try makeTempDir()
        defer { try? FileManager.default.removeItem(at: dir) }

        let inbox = dir.appendingPathComponent("ask-inbox.jsonl")
        let stamp = Date(timeIntervalSince1970: 946684800) // 非端口
        try AskInbox.append(qid: "Q-A", answer: "A", at: stamp, to: inbox)
        try AskInbox.append(qid: "Q-B", answer: "B", at: stamp, to: inbox)

        let content = try String(contentsOf: inbox, encoding: .utf8)
        let lines = content.split(separator: "\n").map(String.init)
        #expect(lines.count == 2)

        let firstObj = try JSONSerialization.jsonObject(with: Data(lines[0].utf8)) as? [String: String]
        #expect(firstObj?["qid"] == "Q-A")
        #expect(firstObj?["answer"] == "A")
        #expect(firstObj?["from"] == "浮窗")
        let ts = firstObj?["ts"] ?? ""
        let regex = try NSRegularExpression(pattern: #"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$"#)
        let match = regex.firstMatch(in: ts, range: NSRange(location: 0, length: ts.utf16.count))
        #expect(match != nil)
    }

    @Test("OwnerChat 含换行和引号可原样读回")
    func ownerChatAppend() throws {
        let dir = try makeTempDir()
        defer { try? FileManager.default.removeItem(at: dir) }

        let chatFile = dir.appendingPathComponent("owner-chat.jsonl")
        let tricky = "第一行\n第二行 \"引号\" 与 '单引号'"
        try OwnerChat.append(from: "负责人", to: "舰长", text: tricky, at: Date(), file: chatFile)

        let content = try String(contentsOf: chatFile, encoding: .utf8)
        let lines = content.split(separator: "\n").map(String.init)
        #expect(lines.count == 1)
        let obj = try JSONSerialization.jsonObject(with: Data(lines[0].utf8)) as? [String: String]
        #expect(obj?["from"] == "负责人")
        #expect(obj?["to"] == "舰长")
        #expect(obj?["text"] == tricky)
    }

    @Test("TmuxBridge 命令拼接与不存在会话探测")
    func tmuxBridgeCommands() throws {
        let dir = try makeTempDir()
        defer { try? FileManager.default.removeItem(at: dir) }

        let envDefault = try FleetEnv.load([
            "FLEET_HOME": dir.path,
            "FLEET_SCRIPTS_DIR": repoRoot().appendingPathComponent("scripts").path,
        ])
        #expect(TmuxBridge.attachCommand(envDefault, key: "captain") == [
            envDefault.tmuxPath, "-L", "fleet", "attach", "-t", "=captain"
        ])

        let sockPath = dir.appendingPathComponent("nonexistent.sock").path
        let envSock = try FleetEnv.load([
            "FLEET_HOME": dir.path,
            "FLEET_SCRIPTS_DIR": repoRoot().appendingPathComponent("scripts").path,
            "FLEET_TMUX_SOCKET": sockPath,
        ])
        #expect(TmuxBridge.attachCommand(envSock, key: "captain") == [
            envSock.tmuxPath, "-S", sockPath, "attach", "-t", "=captain"
        ])
        #expect(TmuxBridge.isAlive(envSock, key: "captain") == false)
        #expect(TmuxBridge.parseRestart("ALIVE member\n") == .alive)
        #expect(TmuxBridge.parseRestart("RESUMED member\n") == .resumed)
        #expect(TmuxBridge.parseRestart("PENDING member no-signal\n") == .pending)
        #expect(TmuxBridge.parseRestart("PROBE member probe-error\n") == .probe)
        #expect(TmuxBridge.parseRestart("UP member\n") == .failed)
        #expect(TmuxBridge.parseRestart("") == .failed)
        let statusArgs = TmuxBridge.statusBarArguments(envSock, key: "captain")
        #expect(statusArgs.contains("status-left-length"))
        #expect(statusArgs.contains("40"))
        #expect(statusArgs.contains("=captain:"))
    }

    @Test("TmuxBridge 状态栏配置在真实 tmux 会话上展开完整会话名")
    func tmuxBridgeConfiguresStatusBarOnLiveSession() throws {
        let dir = try makeTempDir()
        defer { try? FileManager.default.removeItem(at: dir) }
        let sockPath = dir.appendingPathComponent("status.sock").path
        let env = try FleetEnv.load([
            "FLEET_HOME": dir.path,
            "FLEET_SCRIPTS_DIR": repoRoot().appendingPathComponent("scripts").path,
            "FLEET_TMUX_SOCKET": sockPath,
        ])
        try Data(#"{"codex":{"backend":"tmux","session":"crew-00000001"}}"#.utf8).write(to: env.fleetTable)

        func runTmux(_ args: [String]) throws -> String {
            let p = Process()
            p.executableURL = URL(fileURLWithPath: env.tmuxPath)
            p.arguments = ["-S", sockPath] + args
            let out = Pipe()
            p.standardOutput = out
            p.standardError = Pipe()
            try p.run()
            p.waitUntilExit()
            return String(data: out.fileHandleForReading.readDataToEndOfFile(), encoding: .utf8) ?? ""
        }

        _ = try runTmux(["new-session", "-d", "-s", "crew-00000001", "-n", "codex", "/bin/sleep", "30"])
        defer { _ = try? runTmux(["kill-server"]) }

        #expect(TmuxBridge.configureStatusBar(env, key: "codex"))
        let leftLen = try runTmux(["show-options", "-v", "-t", "=crew-00000001:", "status-left-length"]).trimmingCharacters(in: .whitespacesAndNewlines)
        let leftFmt = try runTmux(["show-options", "-v", "-t", "=crew-00000001:", "status-left"]).trimmingCharacters(in: .whitespacesAndNewlines)
        let rightFmt = try runTmux(["show-options", "-v", "-t", "=crew-00000001:", "status-right"]).trimmingCharacters(in: .whitespacesAndNewlines)
        #expect(leftLen == "40")
        #expect(leftFmt == "[#{session_name}]")
        #expect(rightFmt.contains("client_width"))
    }

    @Test("清单没写厂商时按命令认，改写后的命令认不出来就看原来的命令")
    func vendorFollowsTheLaunchCommand() throws {
        let data = Data(#"""
        {
          "plain": {"backend":"iterm","cmd":"agy"},
          "moved": {"backend":"iterm","cmd":"echo ready","original_cmd":"opencode"}
        }
        """#.utf8)
        let members = try FleetTable.decode(data, config: URL(fileURLWithPath: "/tmp/no-such-codex-config.toml")).members
        #expect(members.map(\.vendor) == ["agy", "opencode"])
        #expect(members.map(\.displayVendor) == ["agy", "opencode"])
    }

    @Test("裸 Python 脚本的工作目录不决定终端类型")
    func pythonScriptVendor() {
        #expect(FleetTable.detectVendor(from: #"python3 "/tmp/codex sample/demo-agent.py""#) == "")
        #expect(FleetTable.detectVendor(from: "/usr/bin/python3 '/tmp/claude/codex-helper.py'") == "Codex")
    }

    @Test("Delivery 两步投递：送达记入对话信箱，输入框有草稿时保留原文并给出原因")
    func deliverySendToDemoAgent() async throws {
        let dir = try makeTempDir()
        let scriptsDir = repoRoot().appendingPathComponent("scripts")
        let sockPath = dir.appendingPathComponent("tmux.sock").path
        let demoAgent = scriptsDir.appendingPathComponent("tmux/demo-agent.py").path
        let fleetTmuxSh = scriptsDir.appendingPathComponent("tmux/fleet-tmux.sh").path

        let env = try FleetEnv.load([
            "FLEET_HOME": dir.path,
            "FLEET_SCRIPTS_DIR": scriptsDir.path,
            "FLEET_TMUX_SOCKET": sockPath,
            "FLEET_SEND_WAIT": "2",
        ])

        var inheritedEnv = ProcessInfo.processInfo.environment
        inheritedEnv["FLEET_HOME"] = dir.path
        inheritedEnv["FLEET_TABLE"] = env.fleetTable.path
        inheritedEnv["FLEET_TMUX_SOCKET"] = sockPath
        inheritedEnv["FLEET_TMUX"] = env.tmuxPath
        let tmuxEnv = inheritedEnv

        defer {
            let stop = Process()
            stop.executableURL = URL(fileURLWithPath: "/bin/bash")
            stop.arguments = [fleetTmuxSh, "stop", "--all"]
            stop.environment = tmuxEnv
            try? stop.run()
            stop.waitUntilExit()
            try? FileManager.default.removeItem(at: dir)
        }

        let tableJSON = """
        {
          "captain": {
            "name": "舰长",
            "backend": "tmux",
            "cmd": "python3 \\"\(demoAgent)\\""
          },
          "lead": {
            "name": "第二舰长",
            "role": "captain",
            "backend": "tmux",
            "cmd": "python3 \\"\(demoAgent)\\""
          }
        }
        """
        try tableJSON.write(to: env.fleetTable, atomically: true, encoding: .utf8)

        let start = Process()
        start.executableURL = URL(fileURLWithPath: "/bin/bash")
        start.arguments = [fleetTmuxSh, "up"]
        start.environment = tmuxEnv
        let errPipe = Pipe()
        start.standardError = errPipe
        try start.run()
        start.waitUntilExit()
        if start.terminationStatus != 0 {
            let msg = String(data: errPipe.fileHandleForReading.readDataToEndOfFile(), encoding: .utf8) ?? ""
            Issue.record("fleet-tmux up failed (\(start.terminationStatus)): \(msg)")
            return
        }

        // 等提示符出现
        for _ in 0..<25 {
            let cap = Process()
            cap.executableURL = URL(fileURLWithPath: env.tmuxPath)
            cap.arguments = ["-S", sockPath, "capture-pane", "-p", "-t", "=lead:"]
            let p = Pipe()
            cap.standardOutput = p
            cap.standardError = Pipe()
            try? cap.run()
            cap.waitUntilExit()
            let txt = String(data: p.fileHandleForReading.readDataToEndOfFile(), encoding: .utf8) ?? ""
            if txt.contains("❯") { break }
            try await Task.sleep(nanoseconds: 100_000_000)
        }

        let r1 = await Delivery.send(env, key: "lead", text: "你好")
        #expect(r1 == .delivered)

        let chat1 = try String(contentsOf: env.ownerChat, encoding: .utf8)
        let chatLines1 = chat1.split(separator: "\n").map(String.init)
        #expect(chatLines1.count == 1)
        #expect(chatLines1[0].contains("第二舰长"))

        // 模拟人在打字不回车
        let typing = Process()
        typing.executableURL = URL(fileURLWithPath: env.tmuxPath)
        typing.arguments = ["-S", sockPath, "send-keys", "-l", "-t", "=captain:", "人在打字"]
        try typing.run()
        typing.waitUntilExit()
        try await Task.sleep(nanoseconds: 200_000_000)

        let r2 = await Delivery.send(env, key: "captain", text: "再问一句")
        #expect(r2 == .draftPresent)

        let chat2 = try String(contentsOf: env.ownerChat, encoding: .utf8)
        let chatLines2 = chat2.split(separator: "\n").map(String.init)
        #expect(chatLines2.count == 2)
        #expect(chatLines2[1].contains("（没送到，对方框里有没发出的字）"))
    }

    @Test("FleetTable stat 缓存命中、改写即时失效且遵循动态桌面开关")
    func fleetTableStatCacheInvalidationAndFeatureFlags() throws {
        let dir = try makeTempDir()
        defer { try? FileManager.default.removeItem(at: dir) }

        let env = try FleetEnv.load([
            "FLEET_HOME": dir.path,
            "FLEET_SCRIPTS_DIR": repoRoot().appendingPathComponent("scripts").path,
            "FLEET_TMUX": "/bin/sh",
        ])

        let v1 = """
        {
          "cap": {"name": "主舰长", "role": "captain", "main": true, "backend": "tmux", "vendor": "Claude"},
          "desk": {"name": "桌面舰员", "role": "crew", "backend": "gemini-desktop", "vendor": "Gemini"}
        }
        """
        try v1.write(to: env.fleetTable, atomically: true, encoding: .utf8)
        let first = FleetTable.read(env)
        let second = FleetTable.read(env)
        #expect(first == second)

        let defaults = FeaturePreferences.preferences.defaults
        let priorGemini = fleetFeatures.geminiDesktop.enabled(in: defaults)
        defer { fleetFeatures.geminiDesktop.set(priorGemini, in: defaults) }
        fleetFeatures.geminiDesktop.set(false, in: defaults)
        #expect(!FleetTable.read(env).members.contains { $0.key == "desk" })
        fleetFeatures.geminiDesktop.set(true, in: defaults)
        #expect(FleetTable.read(env).members.contains { $0.key == "desk" })

        let v2 = """
        {
          "cap": {"name": "主舰长改名", "role": "captain", "main": true, "backend": "tmux", "vendor": "Codex"}
        }
        """
        try v2.write(to: env.fleetTable, atomically: true, encoding: .utf8)
        let updated = FleetTable.read(env)
        #expect(updated.members.count == 1)
        #expect(updated.members.first?.name == "主舰长改名")
        #expect(updated.members.first?.vendor == "Codex")
    }

    @Test("LogRedaction 预编译正则打码全部敏感模式")
    func logRedactionPrecompiledPatterns() {
        let userPath = "/" + "Users" + "/" + "alice/project/file.txt"
        let homePath = "/" + "home" + "/" + "bob/work/log.txt"
        let jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0"
        let apiKey = "sk-" + "abcdefgh12345678"
        let secretKV = "token=supersecretvalue"
        let uuidStr = ["deadbeef", "1234", "4567", "89ab", "cdef01234567"].joined(separator: "-")
        let longHex = "0123456789abcdef0123"
        let raw = "\(userPath) \(homePath) \(jwt) \(apiKey) \(secretKV) \(uuidStr) \(longHex)"
        let clean = LogRedaction.redact(raw)
        #expect(!clean.contains("alice"))
        #expect(!clean.contains("bob"))
        #expect(!clean.contains("eyJhbGci"))
        #expect(!clean.contains("abcdefgh"))
        #expect(!clean.contains("supersecret"))
        #expect(!clean.contains("deadbeef"))
        #expect(!clean.contains(longHex))
        #expect(LogRedaction.redact("") == "")
    }
}
