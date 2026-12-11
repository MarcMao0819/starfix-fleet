import Foundation
import Testing
@testable import FleetCore

@Suite("撤回排队的话")
struct DeliveryRecallTests {
    private var scripts: URL {
        URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
            .deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("scripts")
    }

    @Test("命令的输出对上三种结果：撤掉了带回原文，送到了撤不回，别的都带原因")
    func outcomes() {
        #expect(Delivery.recallOutcome("RECALLED say-1-2\n第一行\n第二行\n") == .recalled("第一行\n第二行"))
        #expect(Delivery.recallOutcome("RECALLED say-1-2\n末尾带空行的原文\n\n") == .recalled("末尾带空行的原文\n"))
        #expect(Delivery.recallOutcome("DELIVERED say-1-2 已经送到，撤不回了\n") == .delivered)
        #expect(Delivery.recallOutcome("FAILED say-1-2 对方输入框里有字，没敢动\n") == .failed("对方输入框里有字，没敢动"))
        #expect(Delivery.recallOutcome("UNSUPPORTED q-9 Codex 只能撤回最后排进去的那条，这句后面还排着 1 条，先撤后面的\n")
                == .failed("Codex 只能撤回最后排进去的那条，这句后面还排着 1 条，先撤后面的"))
        #expect(Delivery.recallOutcome("ERR 缺少环境变量 FLEET_HOME\n") == .failed("缺少环境变量 FLEET_HOME"))
        #expect(Delivery.recallOutcome("Traceback (most recent call last):\n") == .failed("没撤回来，这句还在排队"))
        #expect(Delivery.recallOutcome("") == .failed("没撤回来，这句还在排队"))
    }

    @Test("走的就是书记手上那条命令：没有记录的投递号、别家的排队都如实说撤不了")
    func runsTheMemberCommand() async throws {
        let home = FileManager.default.temporaryDirectory.appendingPathComponent("recall-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: home.appendingPathComponent(".send-queue"), withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: home) }
        let env = try FleetEnv.load(["FLEET_HOME": home.path, "FLEET_SCRIPTS_DIR": scripts.path])
        #expect(await Delivery.recall(env, id: "say-0-0") == .failed("没有这个投递号的排队记录"))

        let row: [String: Any] = ["id": "say-7-1", "backend": "tmux", "target": "demo", "socket": "", "cli": "opencode",
                                  "text": "排在别家的话", "source": "client", "at": 1, "status": "queued"]
        try JSONSerialization.data(withJSONObject: row)
            .write(to: home.appendingPathComponent(".send-queue/say-7-1.json"))
        #expect(await Delivery.recall(env, id: "say-7-1") == .failed("这家的排队撤不回"))
    }

    @Test func liveVendorSwitchSyncsDeliveryQueueArgsAndOwnerChatTracking() async throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("n12-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }

        let scripts = dir.appendingPathComponent("scripts")
        try FileManager.default.createDirectory(at: scripts, withIntermediateDirectories: true)
        let argsLog = dir.appendingPathComponent("args.txt")
        let fakeScript = scripts.appendingPathComponent("send-to-tmux.sh")
        try """
        #!/bin/bash
        printf '%s\n' "$*" > "\(argsLog.path)"
        printf 'VENDOR=%s\n' "$FLEET_TARGET_VENDOR" >> "\(argsLog.path)"
        echo "QUEUED cli=codex"
        """.write(to: fakeScript, atomically: true, encoding: .utf8)
        try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: fakeScript.path)

        let tableURL = dir.appendingPathComponent("fleet-table.json")
        try """
        {"cap":{"name":"甲舰长","role":"captain","vendor":"Claude","backend":"tmux","session":"cap"}}
        """.write(to: tableURL, atomically: true, encoding: .utf8)

        let env = FleetEnv(
            fleetHome: dir,
            scriptsDir: scripts,
            askInbox: dir.appendingPathComponent("ask-inbox.jsonl"),
            ownerChat: dir.appendingPathComponent("owner-chat.jsonl"),
            fleetTable: tableURL,
            boardPort: 0,
            tmuxPath: "/usr/bin/true",
            tmuxSocket: nil
        )
        let member = try #require(Delivery.recipient(env, key: "cap"))
        let outcome = await Delivery.sendWithOutcome(
            env, to: member, text: "切换到 Codex 后继续", requestID: "request-switch", liveVendor: "Codex"
        )
        #expect(outcome.result == .queued)
        #expect(outcome.effectiveFamily == "codex")

        let recordedArgs = try String(contentsOf: argsLog, encoding: .utf8)
        #expect(recordedArgs.contains("--codex"))
        #expect(recordedArgs.contains("VENDOR=Codex"))

        let chatLine = try String(contentsOf: env.ownerChat, encoding: .utf8)
        #expect(chatLine.contains("这家不支持插话"))
        #expect(chatLine.contains("request-switch"))
        #expect(chatLine.contains("\"recipientKey\":\"cap\""))

        let sendNowBlocked = await Delivery.send(
            env, to: member, text: "切换到 Codex 后继续", sendQueuedNow: true, liveVendor: "Codex"
        )
        #expect(sendNowBlocked == .failed("QUEUE_CHANGED"))
    }

    @Test func hungSendAndRecallProcessesTerminateOnTimeoutWithoutDeadlocking() async throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("n14-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }

        let scripts = dir.appendingPathComponent("scripts")
        try FileManager.default.createDirectory(at: scripts, withIntermediateDirectories: true)

        let hungSend = scripts.appendingPathComponent("send-to-tmux.sh")
        try "#!/bin/bash\nsleep 10\n".write(to: hungSend, atomically: true, encoding: .utf8)
        try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: hungSend.path)

        let hungRecall = scripts.appendingPathComponent("fleet-member.py")
        try "import time\ntime.sleep(10)\n".write(to: hungRecall, atomically: true, encoding: .utf8)
        try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: hungRecall.path)

        let defaults = FeaturePreferences.preferences.defaults
        let priorCodexDesktop = fleetFeatures.codexDesktop.enabled(in: defaults)
        if !priorCodexDesktop {
            fleetFeatures.codexDesktop.set(true, in: defaults)
        }
        defer {
            if !priorCodexDesktop {
                fleetFeatures.codexDesktop.set(false, in: defaults)
            }
        }
        #expect(fleetFeatures.codexDesktop.enabled(in: defaults))

        let deskSession = UUID().uuidString.lowercased()
        let tableURL = dir.appendingPathComponent("fleet-table.json")
        try """
        {
          "cap":{"name":"甲舰长","role":"captain","vendor":"Claude","backend":"tmux","session":"cap"},
          "desk":{"name":"桌面五哥","role":"captain","vendor":"Codex","backend":"codex-desktop","agent_session":"\(deskSession)"}
        }
        """.write(to: tableURL, atomically: true, encoding: .utf8)

        let env = FleetEnv(
            fleetHome: dir,
            scriptsDir: scripts,
            askInbox: dir.appendingPathComponent("ask-inbox.jsonl"),
            ownerChat: dir.appendingPathComponent("owner-chat.jsonl"),
            fleetTable: tableURL,
            boardPort: 0,
            tmuxPath: "/usr/bin/true",
            tmuxSocket: nil,
            deliveryTimeout: "0.2"
        )
        let member = try #require(Delivery.recipient(env, key: "cap"))
        let sendStart = Date()
        let sendRes = await Delivery.send(env, to: member, text: "测试超时保护", requestID: "req-hung-1")
        #expect(Date().timeIntervalSince(sendStart) < 4.5)
        #expect(sendRes == .unconfirmed)

        let chatText = try String(contentsOf: env.ownerChat, encoding: .utf8)
        #expect(chatText.contains("（未确认送达）测试超时保护"))
        #expect(chatText.contains("\"deliveryId\":\"req-hung-1\""))
        #expect(chatText.contains("\"recipientKey\":\"cap\""))

        let hungDesktop = scripts.appendingPathComponent("send-desktop.py")
        try "import time\ntime.sleep(10)\n".write(to: hungDesktop, atomically: true, encoding: .utf8)
        try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: hungDesktop.path)
        let desktopDir = dir.appendingPathComponent(".codex-desktop-receipts")
        try FileManager.default.createDirectory(at: desktopDir, withIntermediateDirectories: true)
        try "[{\"id\":\"req-desk-1\",\"status\":\"queued\"}]".write(
            to: desktopDir.appendingPathComponent("\(deskSession).json"),
            atomically: true,
            encoding: .utf8
        )
        let deskMember = try #require(Delivery.recipient(env, key: "desk"))
        let deskStart = Date()
        let deskRes = await Delivery.send(env, to: deskMember, text: "桌面已收但恢复慢", requestID: "req-desk-1")
        #expect(Date().timeIntervalSince(deskStart) < 4.5)
        #expect(deskRes == .queued)

        let recallStart = Date()
        let recallRes = await Delivery.recall(env, id: "say-hung-1")
        #expect(Date().timeIntervalSince(recallStart) < 4.5)
        #expect(recallRes == .failed("撤回结果未知，请先查看对方对话"))
    }

    @Test func realSendToTmuxScriptCompletesUnderDefaultBudgetAndFlushesExitTrapOnTimeout() async throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("n14-real-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }

        let fakeTmux = dir.appendingPathComponent("fake-tmux.sh")
        try """
        #!/bin/bash
        sub=""
        while [ $# -gt 0 ]; do
          case "$1" in
            -L|-S|-f) shift 2 ;;
            -u|-V) shift ;;
            *) sub="$1"; shift; break ;;
          esac
        done
        case "$sub" in
          has-session) exit 0 ;;
          display-message)
            fmt="${!#}"
            case "$fmt" in
              *'#{pane_current_command}'*) echo "opencode" ;;
              *'#{pane_tty}'*) echo "/dev/ttys999" ;;
              *'#{pane_in_mode}'*) echo "0" ;;
              *) echo "" ;;
            esac
            exit 0
            ;;
          capture-pane)
            printf '• OpenCode 1.0.0\\n⠋ Working...\\n┃ \\n'
            exit 0
            ;;
          *) exit 0 ;;
        esac
        """.write(to: fakeTmux, atomically: true, encoding: .utf8)
        try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: fakeTmux.path)

        let tableURL = dir.appendingPathComponent("fleet-table.json")
        try """
        {"oc":{"name":"甲舰员","role":"crew","vendor":"OpenCode","backend":"tmux","session":"oc"}}
        """.write(to: tableURL, atomically: true, encoding: .utf8)

        let normalEnv = FleetEnv(
            fleetHome: dir,
            scriptsDir: self.scripts,
            askInbox: dir.appendingPathComponent("ask-inbox.jsonl"),
            ownerChat: dir.appendingPathComponent("owner-chat.jsonl"),
            fleetTable: tableURL,
            boardPort: 0,
            tmuxPath: fakeTmux.path,
            tmuxSocket: dir.appendingPathComponent("tmux.sock").path,
            sendWait: "1"
        )
        let member = try #require(Delivery.recipient(normalEnv, key: "oc"))
        let busyRes = await Delivery.send(normalEnv, to: member, text: "正常走满等待", requestID: "req-real-busy")
        #expect(busyRes == .busy)

        let timeoutEnv = FleetEnv(
            fleetHome: dir,
            scriptsDir: self.scripts,
            askInbox: dir.appendingPathComponent("ask-inbox.jsonl"),
            ownerChat: dir.appendingPathComponent("owner-chat.jsonl"),
            fleetTable: tableURL,
            boardPort: 0,
            tmuxPath: fakeTmux.path,
            tmuxSocket: dir.appendingPathComponent("tmux.sock").path,
            sendWait: "8",
            deliveryTimeout: "0.6"
        )
        let timedOutRes = await Delivery.send(timeoutEnv, to: member, text: "超时仍落终态行", requestID: "req-real-timeout")
        #expect(timedOutRes == .unconfirmed)

        let dispatchLog = try String(contentsOf: dir.appendingPathComponent("dispatch.log"), encoding: .utf8)
        #expect(dispatchLog.contains("busy:WORKING"))
        #expect(dispatchLog.contains("transport-error:read:143"))

        let chatLines = try String(contentsOf: timeoutEnv.ownerChat, encoding: .utf8)
        #expect(chatLines.contains("（未确认送达）超时仍落终态行"))
        #expect(chatLines.contains("\"deliveryId\":\"req-real-timeout\""))
    }

    @Test func repeatedFailureDeduplicatesSameRecipientButKeepsDistinctRecipients() async throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("n18-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }

        let scripts = dir.appendingPathComponent("scripts")
        try FileManager.default.createDirectory(at: scripts, withIntermediateDirectories: true)
        let failScript = scripts.appendingPathComponent("send-to-tmux.sh")
        try "#!/bin/bash\necho \"DRAFT_PRESENT\"\nexit 1\n".write(to: failScript, atomically: true, encoding: .utf8)
        try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: failScript.path)

        let tableURL = dir.appendingPathComponent("fleet-table.json")
        try """
        {
          "cap-a":{"name":"甲舰长","role":"captain","vendor":"Claude","backend":"tmux","session":"cap-a"},
          "cap-b":{"name":"乙舰长","role":"captain","vendor":"Claude","backend":"tmux","session":"cap-b"}
        }
        """.write(to: tableURL, atomically: true, encoding: .utf8)

        let env = FleetEnv(
            fleetHome: dir,
            scriptsDir: scripts,
            askInbox: dir.appendingPathComponent("ask-inbox.jsonl"),
            ownerChat: dir.appendingPathComponent("owner-chat.jsonl"),
            fleetTable: tableURL,
            boardPort: 0,
            tmuxPath: "/usr/bin/true",
            tmuxSocket: nil
        )
        let capA = try #require(Delivery.recipient(env, key: "cap-a"))
        let capB = try #require(Delivery.recipient(env, key: "cap-b"))

        _ = await Delivery.send(env, to: capA, text: "继续")
        _ = await Delivery.send(env, to: capA, text: "继续")
        _ = await Delivery.send(env, to: capB, text: "继续")

        let lines = try String(contentsOf: env.ownerChat, encoding: .utf8)
            .split(separator: "\n", omittingEmptySubsequences: true)
        #expect(lines.count == 2)
        #expect(lines[0].contains("\"to\":\"甲舰长\""))
        #expect(lines[1].contains("\"to\":\"乙舰长\""))
    }
}
