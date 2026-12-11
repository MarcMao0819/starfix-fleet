import Foundation
import Testing
@testable import FleetCore

@Suite("舰队成员登记")
struct FleetMembersTests {
    private func temporaryDirectory() throws -> URL {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        return dir
    }

    private func environment(_ dir: URL, scripts: URL? = nil) throws -> FleetEnv {
        let repoScripts = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
            .deletingLastPathComponent().deletingLastPathComponent().appendingPathComponent("scripts")
        return try FleetEnv.load([
            "FLEET_HOME": dir.path,
            "FLEET_SCRIPTS_DIR": (scripts ?? repoScripts).path,
            "FLEET_TMUX": "/bin/sh",
        ])
    }

    private func jsonObject(_ url: URL) throws -> [String: Any] {
        let object = try JSONSerialization.jsonObject(with: Data(contentsOf: url))
        return try #require(object as? [String: Any])
    }

    @Test("旧清单及旧 Member JSON 仍能读，旧舰员默认挂在 captain 下")
    func legacyMembers() throws {
        let table = try FleetTable.decode(Data(#"""
        {
          "_note": "second",
          "legacy": {"name": "旧舰员", "backend": "tmux"},
          "captain": {"name": "旧舰长", "backend": "tmux", "cmd": "claude"}
        }
        """#.utf8))
        #expect(table.captains.map(\.key) == ["captain"])
        #expect(table.mainCaptain?.vendor == "Claude")
        #expect(table.crew(of: "captain").map(\.key) == ["legacy"])
        #expect(table.crew(of: "legacy").isEmpty)

        let legacy = Data(#"{"key":"captain","name":"旧舰长","vendor":"Claude"}"#.utf8)
        let decoded = try JSONDecoder().decode(Member.self, from: legacy)
        #expect(decoded.role == .captain)
        #expect(!decoded.main)
        #expect(try JSONDecoder().decode(Member.self, from: JSONEncoder().encode(decoded)) == decoded)
    }

    @Test("多个舰长按顶层清单顺序，主舰长可设置，成员归属保留")
    func multipleCaptains() throws {
        func table(_ flag: String) throws -> FleetTable {
            let json = """
            {
              "_note": ["second", {"first": "second"}],
              "worker": {"name":"worker","role":"crew","captain":"second","cwd":"crew work","brief":"核对样例"},
              "first": {"name":"second","role":"captain"},
              "second": {"role":"captain","main":\(flag),"backend":"tmux","session":"second-session"},
              "captain": {"role":"crew","captain":"first"}
            }
            """
            return try FleetTable.decode(Data(json.utf8))
        }
        let marked = try table("true")
        #expect(marked.captains.map(\.key) == ["first", "second"])
        #expect(marked.mainCaptain?.key == "second")
        #expect(marked.mainCaptain?.tmuxSession == "second-session")
        #expect(marked.crew(of: "first").map(\.key) == ["captain"])
        let crew = try #require(marked.crew(of: "second").first)
        #expect(crew.key == "worker")
        #expect(crew.cwd == "crew work")
        #expect(crew.brief == "核对样例")
        #expect(try table("false").mainCaptain?.key == "first")
        #expect(try table("1").mainCaptain?.key == "first")
    }

    @Test("登记封装执行真实 Python CLI，并把错误转为 Swift 错误")
    func registrationCLI() async throws {
        let dir = try temporaryDirectory()
        defer { try? FileManager.default.removeItem(at: dir) }
        let env = try environment(dir)
        let service = FleetMembers(env)

        #expect(try await service.list().members.isEmpty)
        try await service.add(key: "first", name: "第一舰长", role: .captain, source: .command("codex"))
        try await service.add(key: "lead", name: "第二舰长", role: .captain, source: .command("claude"), main: true)
        try await service.add(
            key: "worker", name: "舰员", role: .crew, captain: "lead", source: .command("codex"), brief: "核对样例"
        )
        let table = try await service.list()
        #expect(table == FleetTable.read(env))
        #expect(table.mainCaptain?.key == "lead")
        #expect(table.crew(of: "lead").map(\.key) == ["worker"])
        await #expect(throws: FleetMemberError(message: "舰长 lead 名下还有舰员，请先删除或改挂")) {
            try await service.remove("lead")
        }
        try await service.remove("worker")
        try await service.remove("lead")
        #expect(try await service.list().mainCaptain?.key == "first")
    }

    @Test("自动交接保存开、关两个值，旧成员和无效字段视为未设置")
    func autoHandoff() async throws {
        let dir = try temporaryDirectory()
        defer { try? FileManager.default.removeItem(at: dir) }
        let env = try environment(dir)
        let service = FleetMembers(env)
        try #"""
        {
          "lead": {"backend":"tmux","cmd":"claude"},
          "old": {"backend":"iterm","auto_handoff":1}
        }
        """#.write(to: env.fleetTable, atomically: true, encoding: .utf8)
        #expect(FleetTable.read(env).members.allSatisfy { $0.autoHandoff == nil })
        for on in [true, false] {
            try await service.setAutoHandoff("lead", on: on)
            let lead = try #require(try await service.list().members.first)
            #expect(lead.autoHandoff == on)
            let encoded = try JSONEncoder().encode(lead)
            let wire = try JSONSerialization.jsonObject(with: encoded) as? [String: Any]
            #expect(wire?["auto_handoff"] as? Bool == on)
            #expect(try JSONDecoder().decode(Member.self, from: encoded) == lead)
        }
        await #expect(throws: FleetMemberError(message: "找不到已登记成员：missing")) {
            try await service.setAutoHandoff("missing", on: true)
        }
        #expect(FleetTable.read(env).members.map(\.autoHandoff) == [false, nil])
    }

    @Test("原生切换消息只保存布尔开关，会改默认的模型和强度操作不投递")
    func sessionSwitch() async throws {
        let dir = try temporaryDirectory()
        defer { try? FileManager.default.removeItem(at: dir) }
        let env = try environment(dir)
        try #"""
        {
          "lead": {"backend":"tmux","cmd":"claude"},
          "worker": {"backend":"tmux","cmd":"codex"},
          "next": {"backend":"tmux","cmd":"cursor-agent"}
        }
        """#.write(to: env.fleetTable, atomically: true, encoding: .utf8)
        let initial = try Data(contentsOf: env.fleetTable)
        #expect(SessionSwitch(type: "setModel", body: ["key": "lead", "model": false]) == nil)
        #expect(SessionSwitch(type: "setEffort", body: ["key": "lead"]) == nil)
        #expect(SessionSwitch(type: "setAutoHandoff", body: ["key": "lead", "on": 0]) == nil)

        let model = try #require(SessionSwitch(type: "setModel", body: ["key": "lead", "model": "claude-fable-5-2[1m]"]))
        #expect(await model.apply(env) == .failed("Claude Code 换模型会改掉这台电脑上所有新会话的默认，先不开"))
        let effort = try #require(SessionSwitch(type: "setEffort", body: ["key": "lead", "effort": "max"]))
        #expect(await effort.apply(env) == .failed("Claude Code 换推理强度会改掉这台电脑上所有新会话的默认，先不开"))
        for key in ["worker", "next"] {
            let setting = try #require(SessionSwitch(type: "setModel", body: ["key": key, "model": "some-model"]))
            #expect(await setting.apply(env) == .failed("要在它自己的窗口里用 /model 选"))
        }
        #expect(try Data(contentsOf: env.fleetTable) == initial)
        #expect(!FileManager.default.fileExists(atPath: env.ownerChat.path))

        for on in [true, false] {
            let setting = try #require(SessionSwitch(type: "setAutoHandoff", body: ["key": "worker", "on": on]))
            #expect(await setting.apply(env) == .delivered)
            #expect(FleetTable.read(env).members.map(\.autoHandoff) == [nil, on, nil])
        }
        let missing = try #require(SessionSwitch(type: "setAutoHandoff", body: ["key": "missing", "on": true]))
        #expect(await missing.apply(env) == .failed("找不到已登记成员：missing"))
    }

    @Test("认书记会改成员清单，拿掉主舰长标记，第二位书记不写入")
    func setRole() async throws {
        let dir = try temporaryDirectory()
        defer { try? FileManager.default.removeItem(at: dir) }
        let env = try environment(dir)
        try #"""
        {
          "lead": {"name":"主舰长","role":"captain","main":true,"backend":"tmux","cmd":"claude"},
          "aide": {"name":"舰员甲","role":"crew","captain":"lead","backend":"tmux","cmd":"codex"}
        }
        """#.write(to: env.fleetTable, atomically: true, encoding: .utf8)
        #expect(SessionSwitch(type: "setRole", body: ["key": "lead"]) == nil)
        #expect(SessionSwitch(type: "setRole", body: ["key": "lead", "role": "captain"]) == nil)
        #expect(SessionSwitch(type: "setRole", body: ["role": "secretary"]) == nil)

        let change = try #require(SessionSwitch(type: "setRole", body: ["key": "lead", "role": "secretary"]))
        #expect(await change.apply(env) == .delivered)
        let table = FleetTable.read(env)
        let lead = try #require(table.members.first { $0.key == "lead" })
        #expect(lead.role == .secretary)
        #expect(lead.main == false)
        #expect(table.crew(of: "lead").map(\.key) == ["aide"])
        let again = try #require(SessionSwitch(type: "setRole", body: ["key": "lead", "role": "secretary"]))
        #expect(await again.apply(env) == .delivered)

        let second = try #require(SessionSwitch(type: "setRole", body: ["key": "aide", "role": "secretary"]))
        #expect(await second.apply(env) == .failed("已经有书记"))
        #expect(FleetTable.read(env).members.first { $0.key == "aide" }?.role == .crew)
        let missing = try #require(SessionSwitch(type: "setRole", body: ["key": "missing", "role": "secretary"]))
        #expect(await missing.apply(env) == .failed("找不到已登记成员：missing"))
    }

    @Test("改工作文件夹只收存在的目录并存绝对路径，出错时清单不动")
    func setCwd() async throws {
        let dir = try temporaryDirectory()
        defer { try? FileManager.default.removeItem(at: dir) }
        let env = try environment(dir)
        let service = FleetMembers(env)
        let first = dir.appendingPathComponent("first")
        let nested = dir.appendingPathComponent("nested/second")
        try FileManager.default.createDirectory(at: first, withIntermediateDirectories: true)
        try FileManager.default.createDirectory(at: nested, withIntermediateDirectories: true)
        try #"""
        {
          "lead": {"name":"主舰长","role":"captain","backend":"tmux","cmd":"claude"}
        }
        """#.write(to: env.fleetTable, atomically: true, encoding: .utf8)
        try await service.setCwd("lead", cwd: first.path)
        #expect(FleetTable.read(env).members.first?.cwd == first.path)
        try await service.setCwd("lead", cwd: nested.path)
        #expect(FleetTable.read(env).members.first?.cwd == nested.path)
        #expect(FleetTable.read(env).members.first?.role == .captain)
        let parked = try Data(contentsOf: env.fleetTable)
        await #expect(throws: FleetMemberError(message: "工作目录不存在，请重新选择文件夹")) {
            try await service.setCwd("lead", cwd: dir.appendingPathComponent("missing").path)
        }
        await #expect(throws: FleetMemberError(message: "工作目录不存在，请重新选择文件夹")) {
            try await service.setCwd("lead", cwd: "")
        }
        await #expect(throws: FleetMemberError(message: "找不到已登记成员：missing")) {
            try await service.setCwd("missing", cwd: first.path)
        }
        #expect(try Data(contentsOf: env.fleetTable) == parked)
    }

    @Test("交接线只写入 10 到 95 的整数，清空会删掉字段")
    func handoffPercentSwitch() async throws {
        let dir = try temporaryDirectory()
        defer { try? FileManager.default.removeItem(at: dir) }
        let env = try environment(dir)
        let service = FleetMembers(env)
        try #"""
        {
          "lead": {"backend":"tmux","cmd":"claude","name":"舰长","auto_handoff":true},
          "other": {"backend":"iterm","cmd":"codex","handoff_percent":20}
        }
        """#.write(to: env.fleetTable, atomically: true, encoding: .utf8)
        let initial = try Data(contentsOf: env.fleetTable)
        for bad in [9, 96, "40", true, 40.5] as [Any] {
            #expect(SessionSwitch(type: "setHandoffPercent", body: ["key": "lead", "percent": bad]) == nil)
            #expect(SessionSwitch(type: "setTeamHandoffPercent", body: ["percent": bad]) == nil)
        }
        #expect(SessionSwitch(type: "setHandoffPercent", body: ["key": "lead"]) == nil)
        #expect(SessionSwitch(type: "setTeamHandoffPercent", body: ["key": "lead", "percent": 40]) == nil)
        #expect(SessionSwitch(type: "setHandoffPercent", body: ["key": "lead", "percent": NSNumber(value: 40.5)]) == nil)
        #expect(SessionSwitch(type: "setHandoffPercent", body: ["key": "lead", "percent": NSNumber(value: true)]) == nil)
        #expect(try Data(contentsOf: env.fleetTable) == initial)

        let member = try #require(SessionSwitch(type: "setHandoffPercent", body: ["key": "lead", "percent": 40]))
        #expect(await member.apply(env) == .delivered)
        var table = try jsonObject(env.fleetTable)
        var lead = try #require(table["lead"] as? [String: Any])
        #expect(lead["handoff_percent"] as? Int == 40)
        #expect(lead["auto_handoff"] as? Bool == true)
        #expect(lead["name"] as? String == "舰长")
        #expect(lead["cmd"] as? String == "claude")
        #expect(lead.count == 5)
        var other = try #require(table["other"] as? [String: Any])
        #expect(other["handoff_percent"] as? Int == 20)
        #expect(other.count == 3)

        let clear = try #require(SessionSwitch(type: "setHandoffPercent", body: ["key": "lead", "percent": NSNull()]))
        #expect(await clear.apply(env) == .delivered)
        table = try jsonObject(env.fleetTable)
        lead = try #require(table["lead"] as? [String: Any])
        #expect(lead["handoff_percent"] == nil)
        #expect(lead["auto_handoff"] as? Bool == true)
        #expect(lead.count == 4)

        let team = try #require(SessionSwitch(type: "setTeamHandoffPercent", body: ["percent": NSNumber(value: 30)]))
        #expect(await team.apply(env) == .delivered)
        table = try jsonObject(env.fleetTable)
        #expect(table["_handoff_percent"] as? Int == 30)
        #expect(table.count == 3)
        other = try #require(table["other"] as? [String: Any])
        #expect(other["handoff_percent"] as? Int == 20)
        #expect(other.count == 3)

        let teamClear = try #require(SessionSwitch(type: "setTeamHandoffPercent", body: ["percent": NSNull()]))
        #expect(await teamClear.apply(env) == .delivered)
        table = try jsonObject(env.fleetTable)
        #expect(table["_handoff_percent"] == nil)
        #expect(table.count == 2)

        let missing = try #require(SessionSwitch(type: "setHandoffPercent", body: ["key": "missing", "percent": 40]))
        #expect(await missing.apply(env) == .failed("找不到已登记成员：missing"))
        try await service.setHandoffPercent("lead", percent: 40)
        #expect((try jsonObject(env.fleetTable)["lead"] as? [String: Any])?["handoff_percent"] as? Int == 40)
        try await service.setTeamHandoffPercent(nil)
        #expect(try jsonObject(env.fleetTable)["_handoff_percent"] == nil)
    }

    @Test("投递显式舰长及舰员，缺省使用主舰长，未知键不执行脚本")
    func captainDeliveryRouting() async throws {
        let dir = try temporaryDirectory()
        defer { try? FileManager.default.removeItem(at: dir) }
        let env = try environment(dir, scripts: dir)
        try #"""
        {
          "first": {"role":"captain","backend":"tmux"},
          "lead": {"role":"captain","name":"第二舰长","backend":"tmux","session":"existing-tty","main":true},
          "worker": {"role":"crew","backend":"tmux","captain":"lead"}
        }
        """#.write(to: env.fleetTable, atomically: true, encoding: .utf8)
        try #"""
        [ "$1" = '--' ] || exit 3
        printf '%s\n' "$2" "$3" >> "$FLEET_HOME/sends"
        printf 'DELIVERED\n'
        """#.write(to: dir.appendingPathComponent("send-to-tmux.sh"), atomically: true, encoding: .utf8)

        #expect(await Delivery.send(env, key: "lead", text: "显式投给第二舰长") == .delivered)
        #expect(await Delivery.send(env, text: "默认投给主舰长") == .delivered)
        let verbatim = "  原样传递 🛰\n第二行\n"
        #expect(await Delivery.send(env, key: "worker", text: verbatim) == .delivered)
        #expect(await Delivery.send(env, key: "worker", text: "\u{1B}[201~") == .failed("正文含终端控制字符"))
        #expect(await Delivery.send(env, key: "missing", text: "禁止") == .failed("目标不是已登记的成员：missing"))
        let sends = try String(contentsOf: dir.appendingPathComponent("sends"), encoding: .utf8)
        #expect(sends == "existing-tty\n显式投给第二舰长\nexisting-tty\n默认投给主舰长\nworker\n" + verbatim + "\n")
        let chat = try String(contentsOf: env.ownerChat, encoding: .utf8).split(separator: "\n")
        #expect(chat.count == 3)
        #expect(chat.prefix(2).allSatisfy { $0.contains("第二舰长") })
        #expect(TmuxBridge.attachCommand(env, key: "lead").last == "=existing-tty")
    }

    @Test("已排队、等待确认和未知状态分别写入原收件人的对话")
    func terminalDeliveryReceipts() async throws {
        let dir = try temporaryDirectory()
        defer { try? FileManager.default.removeItem(at: dir) }
        let env = try environment(dir, scripts: dir)
        try #"{"lead":{"role":"captain","name":"Lead","backend":"tmux"}}"#
            .write(to: env.fleetTable, atomically: true, encoding: .utf8)
        let script = dir.appendingPathComponent("send-to-tmux.sh")
        let cases: [(String, DeliveryResult, String)] = [
            ("QUEUED", .queued, "已排队，对方这一步做完就看到"),
            ("TARGET_STATE_UNKNOWN", .targetStateUnknown, "看不出对方现在的状态，没敢发"),
            ("TARGET_INTERACTIVE", .targetInteractive, "对方正在确认或选择，未发送"),
            ("SLASH_REJECTED", .slashRejected, "对方不认这个斜杠命令，没发出去"),
            ("SESSION_GONE", .sessionGone, "对方已经退出（会话不在了）"),
            ("SESSION_MISMATCH", .sessionMismatch, "清单里的窗口号对不上，找不到会话"),
            ("CURSOR_TURN", .cursorTurn, "对方这一轮还没跑完，跑完才读得到"),
            ("FOLDED_DRAFT_PRESENT", .foldedDraftPresent, "没送到，对方框里有折叠草稿"),
            ("UNCONFIRMED_NO_BLIND_CR", .unconfirmed, "未确认送达"),
            ("UNEXPECTED_ERR", .failed("UNEXPECTED_ERR"), "没送到"),
            ("COMPOSER_BUSY_ABORT session=probe cli=codex state=DRAFT_PRESENT", .draftPresent, "没送到，对方框里有没发出的字"),
        ]
        for (token, expected, note) in cases {
            try "echo \(token)".write(to: script, atomically: true, encoding: .utf8)
            #expect(await Delivery.send(env, key: "lead", text: "原文") == expected)
            let line = try String(contentsOf: env.ownerChat, encoding: .utf8).split(separator: "\n").last
            #expect(line?.contains("（\(note)）原文") == true)
            #expect(line?.contains("Lead") == true)
        }
        try #"{"codex":{"role":"crew","name":"Codex员","vendor":"Codex","backend":"tmux"}}"#
            .write(to: env.fleetTable, atomically: true, encoding: .utf8)
        try "echo QUEUED".write(to: script, atomically: true, encoding: .utf8)
        let recipient = try #require(Delivery.recipient(env, key: "codex"))
        #expect(await Delivery.send(env, to: recipient, text: "原文", requestID: "remote-queue") == .queued)
        let codexLine = try String(contentsOf: env.ownerChat, encoding: .utf8).split(separator: "\n").last
        #expect(codexLine?.contains("（这家不支持插话，做完这一步才看到）原文") == true)
        let data = Data(try #require(codexLine).utf8)
        let record = try #require(JSONSerialization.jsonObject(with: data) as? [String: String])
        #expect(record["deliveryId"] == "remote-queue")
        #expect(record["recipientKey"] == "codex")
    }

    @Test("日报历史使用原有正文，只有可结算的投递绑定收件人和投递号")
    func reportDeliveryRecords() async throws {
        let dir = try temporaryDirectory()
        defer { try? FileManager.default.removeItem(at: dir) }
        let env = try environment(dir, scripts: dir)
        let body = "【负责人答 日报 sample】选哪边？ → 甲"
        let cases = [
            ("Codex", "tmux", "DELIVERED", DeliveryResult.delivered, "", true),
            ("Codex", "tmux", "QUEUED", .queued, "（这家不支持插话，做完这一步才看到）", true),
            ("Claude", "tmux", "QUEUED", .queued, "（已排队，对方这一步做完就看到）", false),
            ("agy", "tmux", "QUEUED", .queued, "（已排队，对方这一步做完就看到）", false),
            ("Codex", "iterm", "QUEUED", .queued, "（这家不支持插话，做完这一步才看到）", false),
        ]
        for (vendor, backend, token, result, prefix, tracked) in cases {
            let roster = ["scribe": ["name": "Scribe", "vendor": vendor, "backend": backend, "iterm": "TEST-SESSION"]]
            try JSONEncoder().encode(roster).write(to: env.fleetTable)
            let script = backend == "tmux" ? "send-to-tmux.sh" : "send-to-session.sh"
            try "echo \(token)".write(to: dir.appendingPathComponent(script), atomically: true, encoding: .utf8)
            let member = try #require(Delivery.recipient(env, key: "scribe"))
            let id = UUID().uuidString
            #expect(await Delivery.send(env, to: member, text: body, requestID: id) == result)
            let line = try #require(String(contentsOf: env.ownerChat, encoding: .utf8).split(separator: "\n").last)
            let row = try JSONDecoder().decode([String: String].self, from: Data(line.utf8))
            #expect(row["text"] == prefix + body)
            #expect(row["recipientKey"] == (tracked ? "scribe" : nil))
            #expect(row["deliveryId"] == (tracked ? id : nil))
        }
    }

    @Test("插话使用已排队的原窗口，换绑后保留队列")
    func sendNowKeepsOriginalRecipient() async throws {
        let dir = try temporaryDirectory()
        defer { try? FileManager.default.removeItem(at: dir) }
        let env = try environment(dir, scripts: dir)
        let roster = #"{"lead":{"role":"captain","backend":"tmux","cmd":"claude","session":"original"}}"#
        try roster.write(to: env.fleetTable, atomically: true, encoding: .utf8)
        let original = try #require(Delivery.recipient(env, key: "lead"))
        try #"""
        [ "$1" = '--send-now' ] && [ "$3" = original ] && [ "$4" = 'Queue A' ] || exit 3
        echo SEND_NOW_REQUESTED
        """#.write(to: dir.appendingPathComponent("send-to-tmux.sh"), atomically: true, encoding: .utf8)
        #expect(await Delivery.send(env, to: original, text: "Queue A", sendQueuedNow: true) == .delivered)
        #expect(!FileManager.default.fileExists(atPath: env.ownerChat.path))
        try roster.replacingOccurrences(of: "original", with: "replacement")
            .write(to: env.fleetTable, atomically: true, encoding: .utf8)
        #expect(await Delivery.send(env, to: original, text: "Queue A", sendQueuedNow: true) == .failed("QUEUE_CHANGED"))
    }

    @Test("agy 成员支持队列标志与马上插话")
    func agySupportsQueueAndSendNow() async throws {
        let dir = try temporaryDirectory()
        defer { try? FileManager.default.removeItem(at: dir) }
        let env = try environment(dir, scripts: dir)
        let sid = UUID().uuidString
        let roster = #"{"crew":{"role":"crew","backend":"iterm","cmd":"agy","iterm":"\#(sid)"}}"#
        try roster.write(to: env.fleetTable, atomically: true, encoding: .utf8)
        let member = try #require(Delivery.recipient(env, key: "crew"))
        try #"""
        if [ "$FLEET_TARGET_VENDOR" = 'agy' ] && [ "$1" = '--verbatim' ] && [ "$2" = '--queue-ok' ]; then
          echo QUEUED cli=agy
        elif [ "$FLEET_TARGET_VENDOR" = 'agy' ] && [ "$1" = '--verbatim' ] && [ "$2" = '--send-now' ]; then
          echo SEND_NOW_REQUESTED
        else
          exit 3
        fi
        """#.write(to: dir.appendingPathComponent("send-to-session.sh"), atomically: true, encoding: .utf8)
        #expect(await Delivery.send(env, to: member, text: "排队测试") == .queued)
        #expect(await Delivery.send(env, to: member, text: "排队测试", sendQueuedNow: true) == .delivered)
    }

    @Test("启动发送脚本前的失败也各写一行，正常返回只保留脚本的一行")
    func nativeDispatchLog() async throws {
        let dir = try temporaryDirectory()
        defer { try? FileManager.default.removeItem(at: dir) }
        let env = try environment(dir, scripts: dir)
        let key = "log-" + UUID().uuidString
        try "{\"\(key)\":{\"backend\":\"tmux\"}}".write(to: env.fleetTable, atomically: true, encoding: .utf8)
        let script = dir.appendingPathComponent("send-to-tmux.sh")
        try #"""
        printf '%s\t%s\tclient\tdelivered\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$2" >> "${DISPATCH_LOG:-$FLEET_HOME/dispatch.log}"
        echo DELIVERED
        """#.write(to: script, atomically: true, encoding: .utf8)
        #expect(await Delivery.send(env, key: key, text: "OK") == .delivered)
        #expect(await Delivery.send(env, key: key, text: "  ") == .failed("正文没有可投递的文字"))
        let oversized = String(repeating: "x", count: Int(sysconf(_SC_ARG_MAX)) + 1)
        #expect(await Delivery.send(env, key: key, text: oversized) == .messageTooLarge)
        let path = ProcessInfo.processInfo.environment["DISPATCH_LOG"] ?? dir.appendingPathComponent("dispatch.log").path
        let fields = try String(contentsOfFile: path, encoding: .utf8).split(separator: "\n")
            .map { $0.split(separator: "\t") }.filter { $0.count == 4 && $0[1] == key }
        #expect(fields.map { String($0[3]) } == ["delivered", "empty-message", "message-too-large"])
    }

    @Test("长消息原样进入投递脚本，核对失败与系统长度限制分别回报")
    func longMessageDelivery() async throws {
        let dir = try temporaryDirectory()
        defer { try? FileManager.default.removeItem(at: dir) }
        let env = try environment(dir, scripts: dir)
        try #"{"crew":{"role":"crew","backend":"tmux","cmd":"codex"}}"#
            .write(to: env.fleetTable, atomically: true, encoding: .utf8)
        try #"""
        [ "$1" = '--codex' ] || exit 3
        printf '%s' "$4" > "$FLEET_HOME/received"
        echo PASTE_NOT_VERIFIED
        exit 2
        """#.write(to: dir.appendingPathComponent("send-to-tmux.sh"), atomically: true, encoding: .utf8)
        let text = String(repeating: "中文和代码\n", count: 1000)
        #expect(await Delivery.send(env, key: "crew", text: text) == .pasteNotVerified)
        let received = try String(contentsOf: dir.appendingPathComponent("received"), encoding: .utf8)
        #expect(received == text)
        let oversized = String(repeating: "x", count: Int(sysconf(_SC_ARG_MAX)) + 1)
        #expect(await Delivery.send(env, key: "crew", text: oversized) == .messageTooLarge)
    }

    @Test("登记的 iTerm2 舰长和舰员使用完整会话号投递")
    func itermDeliveryRouting() async throws {
        let dir = try temporaryDirectory()
        defer { try? FileManager.default.removeItem(at: dir) }
        let env = try environment(dir, scripts: dir)
        try #"""
        {
          "lead": {"role":"captain","backend":"iterm","iterm":"FIRST-SESSION","cmd":"claude"},
          "worker": {"role":"crew","backend":"iterm","iterm":"SECOND-SESSION","captain":"lead"},
          "invalid": {"role":"crew","backend":"iterm","iterm":"--dry-run","captain":"lead"},
          "pending": {"role":"captain","backend":"tmux","import_token":"pending"}
        }
        """#.write(to: env.fleetTable, atomically: true, encoding: .utf8)
        try #"""
        [ "$1" = '--verbatim' ] || exit 3
        shift
        queue=''
        if [ "$1" = '--queue-ok' ]; then queue='queue '; shift; fi
        [ "$#" -eq 3 ] || exit 3
        case "$2" in *"$3"*) ;; *) exit 3 ;; esac
        printf '%s\n' "$queue$1" "$2" >> "$FLEET_HOME/sends"
        if [ "$1" = 'FIRST-SESSION' ]; then printf 'STEP1_OK\nSTEP2_OK\nDELIVERED attempt=1\n'
        else printf 'UNCONFIRMED_NO_BLIND_CR\n'; exit 1; fi
        """#.write(to: dir.appendingPathComponent("send-to-session.sh"), atomically: true, encoding: .utf8)

        let table = FleetTable.read(env)
        #expect(table.terminalMembers.map(\.backend) == ["iterm", "iterm", "iterm"])
        let lead = try #require(table.mainCaptain)
        #expect(lead.iterm == "FIRST-SESSION")
        #expect(try JSONDecoder().decode(Member.self, from: JSONEncoder().encode(lead)) == lead)
        #expect(await Delivery.send(env, text: "给主舰长") == .delivered)
        #expect(await Delivery.send(env, key: "worker", text: "给舰员") == .unconfirmed)
        #expect(await Delivery.send(env, key: "invalid", text: "不执行") == .failed("成员未配置有效的 iTerm2 会话：invalid"))
        let sends = try String(contentsOf: dir.appendingPathComponent("sends"), encoding: .utf8)
        // Claude Code queues a message sent mid-turn, so it gets --queue-ok; others keep refusing while busy.
        #expect(sends == "queue FIRST-SESSION\n给主舰长\nSECOND-SESSION\n给舰员\n")
    }

    @Test func quotaSelectionSeparatesClaudeSeatsAndUsesRegisteredCursorVendor() throws {
        let data = Data(#"{"a":{"vendor":"claude","seat":"main","cmd":"CC_SEAT=pro claude"},"b":{"vendor":"claude","seat":"pro"},"c":{"cmd":"CC_SEAT=pro claude"},"d":{"vendor":"cursor","backend":"tmux","cmd":"cursor"}}"#.utf8)
        let members = try FleetTable.decode(data).members
        #expect(members.map(\.quotaSeat) == ["Claude","Claude 2","Claude 2","Cursor"])
        #expect(members.last?.displayVendor == "Cursor")
    }

    @Test("Codex 承载的成员按 profile 或型号显示厂商和额度")
    func hostedVendorLabels() throws {
        let dir = try temporaryDirectory()
        defer { try? FileManager.default.removeItem(at: dir) }
        let config = dir.appendingPathComponent("config.toml")
        try """
        [profiles."review seat"]
        model_provider = "zai"
        model = "glm-5.4"
        [profiles.writer]
        model_provider = "minimax"
        """.write(to: config, atomically: true, encoding: .utf8)
        let data = Data(#"""
        {
          "glm": {"cmd":"cd '/tmp/worker a' && exec /usr/bin/codex -p glm","backend":"tmux"},
          "mini": {"vendor":"codex","cmd":"codex --profile=minimax","backend":"tmux"},
          "model": {"cmd":"codex -m MiniMax-M2.5"},
          "alias": {"cmd":"codex --profile 'review seat'"},
          "provider": {"cmd":"codex -p writer"},
          "unknown": {"cmd":"codex --profile custom"},
          "native": {"cmd":"codex"}
        }
        """#.utf8)
        let members = try FleetTable.decode(data, config: config).members
        #expect(members.allSatisfy { $0.vendor == "Codex" })
        #expect(members.map(\.displayVendor) == ["GLM", "MiniMax", "MiniMax M2.5", "GLM 5.4", "MiniMax", "Codex（custom）", "Codex"])
        #expect(members.map(\.quotaSeat) == ["GLM", "MiniMax", "MiniMax", "GLM", "MiniMax", "", "Codex"])
        let exported = try #require(JSONSerialization.jsonObject(with: JSONEncoder().encode(members[0])) as? [String: Any])
        #expect(exported["display_vendor"] as? String == "GLM")
        #expect(exported["vendor"] as? String == "Codex")
        #expect(exported["cmd"] == nil)
    }

    @Test("名册里存的厂商名按标准写法读出，认不得的照旧首字母大写")
    func standardVendorSpelling() throws {
        let dir = try temporaryDirectory()
        defer { try? FileManager.default.removeItem(at: dir) }
        let data = Data(#"""
        {
          "a": {"vendor":"MiniMax","backend":"tmux","cmd":"codex"},
          "b": {"vendor":"minimax","backend":"tmux","cmd":"codex"},
          "c": {"vendor":"GLM","backend":"tmux","cmd":"codex"},
          "d": {"vendor":"glm","backend":"tmux","cmd":"codex"},
          "e": {"vendor":"opencode","backend":"tmux","cmd":"opencode"},
          "f": {"vendor":"codex","backend":"tmux","cmd":"codex"},
          "g": {"vendor":"foo","backend":"tmux","cmd":"sh"},
          "desk": {"vendor":"minimax","backend":"codex-desktop","cmd":"codex"}
        }
        """#.utf8)
        let members = try FleetTable.decode(data, config: dir.appendingPathComponent("config.toml")).members
        #expect(members.map(\.vendor) == ["MiniMax", "MiniMax", "GLM", "GLM", "opencode", "Codex", "Foo", "MiniMax 桌面版"])
        #expect(members.map(\.displayVendor).prefix(7) == ["MiniMax", "MiniMax", "GLM", "GLM", "opencode", "Codex", "Foo"])
        #expect(members.last?.displayVendor == "MiniMax 桌面版")
        #expect(VendorName.standard("cursor-agent") == "Cursor-Agent")
        #expect(VendorName.standard("agy") == "Agy")
    }

    @Test("Codex 厂商和型号同名时只显示一次，保留具体型号和额度归属")
    func codexDisplayVendorDoesNotRepeatBrand() throws {
        let dir = try temporaryDirectory()
        defer { try? FileManager.default.removeItem(at: dir) }
        let data = Data(#"""
        {
          "roster": {"cmd":"codex","model":"Codex","display_vendor":"Codex","backend":"tmux"},
          "launch": {"cmd":"codex -m codex","backend":"tmux"},
          "imported": {"cmd":"codex","display_vendor":"Codex Codex","backend":"iterm"},
          "specific": {"cmd":"codex -m gpt-example-codex","backend":"tmux"}
        }
        """#.utf8)
        let members = try FleetTable.decode(data, config: dir.appendingPathComponent("config.toml")).chatMembers
        #expect(members.map(\.displayVendor) == ["Codex", "Codex", "Codex", "Codex gpt-example-codex"])
        #expect(members.allSatisfy { $0.quotaSeat == "Codex" })
    }

    @Test("Claude、原生 Codex 和由 Codex 承载的 GLM 都用各自的 tmux 投递参数")
    func tmuxClaudeQueuesWhileWorking() async throws {
        let dir = try temporaryDirectory()
        defer { try? FileManager.default.removeItem(at: dir) }
        let env = try environment(dir, scripts: dir)
        try #"""
        {
          "lead": {"role":"captain","backend":"tmux","session":"tty-a","cmd":"claude","main":true},
          "worker": {"role":"crew","backend":"tmux","session":"tty-b","cmd":"codex","captain":"lead"},
          "glm": {"role":"crew","backend":"tmux","session":"tty-g","cmd":"codex -p glm","captain":"lead"}
        }
        """#.write(to: env.fleetTable, atomically: true, encoding: .utf8)
        try #"""
        queue=''
        if [ "$1" = '--queue-ok' ]; then queue='queue '; shift; fi
        if [ "$1" = '--codex' ]; then queue='codex '; shift; fi
        [ "$1" = '--' ] || exit 3
        shift
        printf '%s\n' "$queue$1" "$2" >> "$FLEET_HOME/sends"
        printf 'DELIVERED\n'
        """#.write(to: dir.appendingPathComponent("send-to-tmux.sh"), atomically: true, encoding: .utf8)

        #expect(await Delivery.send(env, text: "给舰长") == .delivered)
        #expect(await Delivery.send(env, key: "worker", text: "给舰员") == .delivered)
        #expect(await Delivery.send(env, key: "glm", text: "给 GLM") == .delivered)
        let sends = try String(contentsOf: dir.appendingPathComponent("sends"), encoding: .utf8)
        #expect(sends == "queue tty-a\n给舰长\ncodex tty-b\n给舰员\ncodex tty-g\n给 GLM\n")
    }

    @Test("监视尚未建立的清单、连续原子替换和原地修改")
    func watchesTableChanges() throws {
        let dir = try temporaryDirectory()
        defer { try? FileManager.default.removeItem(at: dir) }
        let home = dir.appendingPathComponent("fleet")
        let env = try environment(home)
        let first = DispatchSemaphore(value: 0)
        let second = DispatchSemaphore(value: 0)
        let third = DispatchSemaphore(value: 0)
        let fourth = DispatchSemaphore(value: 0)

        let watch = try FleetMembers(env).watch {
            switch try? String(contentsOf: env.fleetTable, encoding: .utf8) {
            case #"{"first":{}}"#: first.signal()
            case #"{"second":{}}"#: second.signal()
            case #"{"third":{}}"#: third.signal()
            case #"{"fourth":{}}"#: fourth.signal()
            default: break
            }
        }
        try withExtendedLifetime(watch) {
            try FileManager.default.createDirectory(at: home, withIntermediateDirectories: true)
            try #"{"first":{}}"#.write(to: env.fleetTable, atomically: true, encoding: .utf8)
            #expect(first.wait(timeout: .now() + 3) == .success)
            try #"{"second":{}}"#.write(to: env.fleetTable, atomically: true, encoding: .utf8)
            #expect(second.wait(timeout: .now() + 3) == .success)
            try #"{"third":{}}"#.write(to: env.fleetTable, atomically: true, encoding: .utf8)
            #expect(third.wait(timeout: .now() + 3) == .success)
            try #"{"fourth":{}}"#.write(to: env.fleetTable, atomically: false, encoding: .utf8)
            #expect(fourth.wait(timeout: .now() + 3) == .success)
        }
    }
}

extension FleetMembersTests {
    @Test("桌面成员和导入项标明执行位置，旧登记保留未知")
    func desktopLocations() throws {
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        for (raw, label) in [("local", "本地"), ("cloud", "云端"), ("unknown", "看不出本地还是云端")] {
            let fields = #""name":"示例","backend":"codex-desktop","execution_location":""# + raw + "\""
            let table = try FleetTable.decode(Data(("{\"key\":{" + fields + "}}").utf8))
            #expect(table.chatMembers.first?.executionLocation?.label == label)
            let entry = try decoder.decode(LocalAgentSession.self, from: Data(("{" + fields + "}").utf8))
            #expect(entry.executionLocation?.label == label)
        }
        let old = try FleetTable.decode(Data(#"{"key":{"backend":"codex-desktop"}}"#.utf8))
        #expect(old.chatMembers.first?.executionLocation == .unknown)
    }

    @Test("新建桌面对话请求带上厂家、工作目录和第一句话")
    func desktopArguments() async throws {
        let dir = try temporaryDirectory()
        defer { try? FileManager.default.removeItem(at: dir) }
        let env = try environment(dir, scripts: dir)
        try """
        import sys, json, pathlib
        pathlib.Path(__file__).with_name("args.json").write_text(json.dumps(sys.argv[1:]))
        print("OK add sample")
        """.write(to: dir.appendingPathComponent("fleet-member.py"), atomically: true, encoding: .utf8)
        try await FleetMembers(env).add(key: "sample", name: "新成员", role: .crew, captain: "lead",
            source: .desktop("codex"), cwd: dir.path, brief: "第一句", start: true)
        let raw = try Data(contentsOf: dir.appendingPathComponent("args.json"))
        #expect(try JSONDecoder().decode([String].self, from: raw) == [
            "add", "--key=sample", "--name=新成员", "--role=crew", "--desktop=codex",
            "--captain=lead", "--cwd=" + dir.path, "--brief=第一句", "--start"
        ])
    }

    @Test("未确认云端发送时不启动投递程序")
    func cloudConfirmation() async throws {
        let dir = try temporaryDirectory()
        defer { try? FileManager.default.removeItem(at: dir) }
        let env = try environment(dir, scripts: dir)
        let row = Member(key: "demo", name: "示例", vendor: "Codex", backend: "codex-desktop",
                         agentSession: UUID().uuidString, executionLocation: .cloud)
        #expect(await Delivery.send(env, to: row, text: "测试") == .failed("这是云端对话，内容会发到厂商的云上，请先确认"))
    }

    @Test("Gemini 桌面成员支持开关过滤、新建参数与本地 MCP 队列投递")
    func geminiDesktopRoutingAndFeatureGate() async throws {
        let dir = try temporaryDirectory()
        defer { try? FileManager.default.removeItem(at: dir) }
        let suite = "gemini-desktop-test-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }

        let rawTable = Data(#"""
        {
          "gem": {
            "role": "captain",
            "name": "Gemini 舰长",
            "backend": "gemini-desktop",
            "agent_session": "c_0000000000000001",
            "execution_location": "local"
          }
        }
        """#.utf8)
        let decoded = try FleetTable.decode(rawTable)
        let member = try #require(decoded.chatMembers.first)
        #expect(member.vendor == "Gemini 桌面版")
        #expect(member.displayVendor == "Gemini 桌面版")
        #expect(member.executionLocation == DesktopLocation.local)
        #expect(decoded.terminalMembers.isEmpty)
        #expect(FleetTable.detectVendor(from: "gemini-desktop") == "Gemini")

        #expect(fleetFeatures.geminiDesktop.enabled(in: defaults) == true)
        fleetFeatures.geminiDesktop.set(false, in: defaults)
        #expect(fleetFeatures.geminiDesktop.enabled(in: defaults) == false)
        fleetFeatures.geminiDesktop.set(true, in: defaults)

        let env = try environment(dir, scripts: dir)
        try rawTable.write(to: env.fleetTable)
        try """
        import json, pathlib, sys
        pathlib.Path(__file__).with_name("sent-gemini.json").write_text(json.dumps(sys.argv[1:]))
        print("QUEUED")
        """.write(to: dir.appendingPathComponent("send-desktop.py"), atomically: true, encoding: .utf8)

        let result = await Delivery.send(env, to: member, text: "同步本地 MCP 队列", requestID: "req-gm-1")
        #expect(result == .queued)
        let sent = try JSONDecoder().decode([String].self, from: Data(contentsOf: dir.appendingPathComponent("sent-gemini.json")))
        #expect(sent == ["gemini", "c_0000000000000001", "同步本地 MCP 队列", "req-gm-1"])
        let chat = try String(contentsOf: env.ownerChat, encoding: .utf8)
        #expect(chat.contains("（已排队，这轮做完再给他）同步本地 MCP 队列"))
    }
}
