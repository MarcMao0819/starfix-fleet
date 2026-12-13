import Darwin
import Foundation
import Testing
@testable import FleetCore

struct OwnerRoomDeliveryTests {
    @Test("聊天室和直投经投递脚本验明来源，只有聊天室保留负责人抬头",
          arguments: ["tmux", "iterm", "codex-desktop"])
    func roomAttributionAtSender(backend: String) async throws {
        let home = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: home, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: home) }
        let env = try FleetEnv.load(["FLEET_HOME": home.path, "FLEET_SCRIPTS_DIR": home.path, "FLEET_TMUX": "/usr/bin/false"])
        let lead = Member(key: "lead", name: "舰长", vendor: "Codex", backend: backend,
                          iterm: "sample-tab", agentSession: "sample-chat", executionLocation: .local)

        // 只运行三个入口共用的抬头校验，结果落在临时目录，不接终端或桌面。
        let headers = URL(fileURLWithPath: #filePath).deletingLastPathComponent()
            .appendingPathComponent("../../../../scripts/lib/delivery_headers.py").standardizedFileURL
        try FileManager.default.copyItem(at: headers, to: home.appendingPathComponent("delivery_headers.py"))
        try #"""
        import os, pathlib, sys
        from delivery_headers import attribute
        body, _ = attribute(sys.argv[-2])
        pathlib.Path(__file__).with_name(os.environ["FLEET_DELIVERY_ID"]).write_text(body)
        print("DELIVERED")
        """#.write(to: home.appendingPathComponent("send-desktop.py"), atomically: true, encoding: .utf8)
        for file in ["send-to-tmux.sh", "send-to-session.sh"] {
            try #"exec /usr/bin/python3 "$FLEET_HOME/send-desktop.py" "$@""#
                .write(to: home.appendingPathComponent(file), atomically: true, encoding: .utf8)
        }
        let template = "local-say.py --room --from lead - --re {re}"
        let result = await Delivery.sendWithOutcome(env, to: lead, text: "第一行\n第二行", requestID: "room-id",
                                                    roomTemplate: template)
        #expect(result.result == .delivered)
        let room = try String(contentsOf: home.appendingPathComponent("room-id"), encoding: .utf8)
        #expect(room.hasPrefix("【负责人·聊天室】\n第一行\n第二行\n回话"))
        #expect(room.hasSuffix("local-say.py --room --from lead - --re room-id"))

        let forwarded = "【负责人·聊天室】\n引用原话"
        #expect(await Delivery.send(env, to: lead, text: forwarded, requestID: "direct-id") == .delivered)
        let direct = try String(contentsOf: home.appendingPathComponent("direct-id"), encoding: .utf8)
        #expect(direct == "【转述·聊天室】\n引用原话")
    }

    @Test func roomDeliveryWrapsTheTerminalBodyAndRecordsTheOriginalEvenWhenUntracked() async throws {
        let home = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: home, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: home) }
        let env = try FleetEnv.load(["FLEET_HOME":home.path, "FLEET_SCRIPTS_DIR":home.path, "FLEET_TMUX":"/usr/bin/false"])
        let name = "Sample Lead"
        let key = "sample-lead"
        try #"{"\#(key)":{"name":"\#(name)","role":"captain","backend":"tmux","vendor":"Claude"}}"#
            .write(to: env.fleetTable, atomically: true, encoding: .utf8)
        let recipient = try #require(Delivery.recipient(env, key: key))
        let script = home.appendingPathComponent("send-to-tmux.sh")
        try #"""
        printf '%s' "${@: -2:1}" > "$FLEET_HOME/body"
        printf '%s' "${@: -1}" > "$FLEET_HOME/readback"
        echo FAILED
        """#.write(to: script, atomically: true, encoding: .utf8)
        let id = "say-room-fixture"
        let text = "  Original <literal>\nSecond line  "
        let template = "'/fixture python' '/fixture script' --room --home /fixture --from sample-lead - --re {re}"
        let result = await Delivery.sendWithOutcome(env, to: recipient, text: text, requestID: id, roomTemplate: template)
        #expect(result.result == .failed("FAILED"))
        let injected = try String(contentsOf: home.appendingPathComponent("body"), encoding: .utf8)
        let readback = try String(contentsOf: home.appendingPathComponent("readback"), encoding: .utf8)
        #expect(injected == "【负责人·聊天室】\n" + text
            + "\n回话（正文走标准输入；附本地文件加 --file <绝对路径>，可多个）：" + template.replacingOccurrences(of: "{re}", with: id))
        #expect(injected.hasSuffix("--re " + id))
        #expect(readback.hasSuffix("--re " + id))

        try "echo DELIVERED\n".write(to: script, atomically: true, encoding: .utf8)
        _ = await Delivery.sendWithOutcome(env, to: recipient, text: text, requestID: "say-ordinary")
        let lines = try String(contentsOf: env.ownerChat, encoding: .utf8).split(separator: "\n")
        try #require(lines.count == 2)
        let room = try #require(JSONSerialization.jsonObject(with: Data(lines[0].utf8)) as? [String: Any])
        #expect(room["room"] as? Bool == true)
        #expect(room["deliveryId"] as? String == id)
        #expect(room["recipientKey"] as? String == key)
        #expect(room["deliveryState"] as? String == "failed")
        #expect(room["text"] as? String == text)
        let ordinary = try JSONDecoder().decode([String: String].self, from: Data(lines[1].utf8))
        #expect(ordinary["text"] == text)
        #expect(ordinary["room"] == nil && ordinary["deliveryState"] == nil)
    }

    @Test func ownerRoomBoardImageHasAnIndependentTypeAndSizeLimit() throws {
        let board = try #require(URL(string: "http://localhost:9000"))
        for path in ["api/owner-room/log", "api/owner-room/file"] {
            #expect(BoardManagement.allowed("GET", url: board.appendingPathComponent(path)))
            #expect(!BoardManagement.allowed("POST", url: board.appendingPathComponent(path)))
        }
        #expect(!BoardManagement.allowed("GET", url: board.appendingPathComponent("api/owner-room/unknown")))
        let data = Data(repeating: 1, count: BoardManagementReply.maximumImageBytes)
        let valid = BoardManagementReply(imageStatus: 200, data: data, contentType: "image/webp")
        #expect(valid.image?.count == 10 * 1024 * 1024)
        #expect(valid.imageType == "image/webp")
        #expect(valid.bodyJSON == "{}")
        let oversized = BoardManagementReply(imageStatus: 200, data: data + Data([1]), contentType: "image/png")
        let wrongType = BoardManagementReply(imageStatus: 200, data: Data([1]), contentType: "text/html")
        for failure in [oversized, wrongType] {
            #expect(failure.status == 502 && failure.image == nil)
        }
        for status in [404, 413, 415] {
            let error = BoardManagementReply(imageStatus: status, data: Data([1]), contentType: "text/plain")
            #expect(error.status == status && error.image == nil)
        }
        #expect(BoardManagementReply.maximumBytes == 8 * 1024 * 1024)
    }

    @Test func roomImagesUseTheSameFileChecksWithTheirOwnExtensionList() throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        for ext in ["gif", "webp", "png", "html", "txt"] {
            let file = root.appendingPathComponent("sample." + ext)
            try Data([1]).write(to: file)
            #expect(DeliveredFile.open(file.path, using: { _ in true }) == ["png", "html"].contains(ext))
            #expect(DeliveredFile.openRoomImage(file.path, using: { _ in true }) == ["gif", "webp", "png"].contains(ext))
            try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: file.path)
            #expect(!DeliveredFile.openRoomImage(file.path, using: { _ in true }))
        }
    }

    @Test func fleetRoomIsOnlySetOnTheRoomSendChild() async throws {
        let home = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: home, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: home) }
        setenv("FLEET_ROOM", "1", 1)
        defer { unsetenv("FLEET_ROOM") }
        let env = try FleetEnv.load([
            "FLEET_HOME": home.path,
            "FLEET_SCRIPTS_DIR": home.path,
            "FLEET_TMUX": "/usr/bin/false",
            "FLEET_ROOM": "1",
        ])
        #expect(env.scriptEnvironment["FLEET_ROOM"] == nil)
        let shell = #"""
        env > "$FLEET_HOME/child-env"
        echo DELIVERED
        """#
        let python = #"""
        import os, pathlib
        pathlib.Path(os.environ["FLEET_HOME"], "child-env").write_text("".join(
            f"{key}={value}\n" for key, value in sorted(os.environ.items())
        ))
        print("DELIVERED")
        """#
        func hasRoom() throws -> Bool {
            let text = try String(contentsOf: home.appendingPathComponent("child-env"), encoding: .utf8)
            return text.split(separator: "\n").contains("FLEET_ROOM=1")
        }
        let template = "reply {re}"
        let roster: [String: [String: String]] = [
            "tmux-member": ["name": "Tmux", "vendor": "Claude", "backend": "tmux", "role": "crew"],
            "iterm-member": ["name": "Term", "vendor": "Claude", "backend": "iterm", "iterm": "TEST-SESSION", "role": "crew"],
            "desk-member": ["name": "Desk", "vendor": "Codex", "backend": "codex-desktop", "agent_session": "desk-session", "role": "crew"],
        ]
        let data = try JSONSerialization.data(withJSONObject: roster)
        try data.write(to: env.fleetTable)
        for (key, script) in [("tmux-member", "send-to-tmux.sh"), ("iterm-member", "send-to-session.sh")] {
            try shell.write(to: home.appendingPathComponent(script), atomically: true, encoding: .utf8)
            let recipient = try #require(Delivery.recipient(env, key: key))
            let result = await Delivery.sendWithOutcome(env, to: recipient, text: "房间", requestID: "room-\(key)", roomTemplate: template)
            #expect(result.result == .delivered)
            #expect(try hasRoom())
            try FileManager.default.removeItem(at: home.appendingPathComponent("child-env"))
        }
        try python.write(to: home.appendingPathComponent("send-desktop.py"), atomically: true, encoding: .utf8)
        let desk = try #require(Delivery.recipient(env, key: "desk-member"))
        #expect(await Delivery.sendWithOutcome(env, to: desk, text: "房间", requestID: "room-desk", roomTemplate: template).result == .delivered)
        #expect(try hasRoom())
        try FileManager.default.removeItem(at: home.appendingPathComponent("child-env"))

        let tmux = try #require(Delivery.recipient(env, key: "tmux-member"))
        #expect(await Delivery.sendWithOutcome(env, to: tmux, text: "普通", requestID: "plain").result == .delivered)
        #expect(try hasRoom() == false)
        try FileManager.default.removeItem(at: home.appendingPathComponent("child-env"))
        #expect(await Delivery.send(env, to: tmux, text: "马上", sendQueuedNow: true, requestID: "now").isQueued == false)
        #expect(try hasRoom() == false)

        let recall = #"""
        import os, pathlib, sys
        pathlib.Path(os.environ["FLEET_HOME"], "child-env").write_text("".join(
            f"{key}={value}\n" for key, value in sorted(os.environ.items())
        ))
        print("RECALLED " + sys.argv[2])
        print("原文")
        """#
        try recall.write(to: home.appendingPathComponent("fleet-member.py"), atomically: true, encoding: .utf8)
        let recalled = await Delivery.recall(env, id: "room-tmux-member")
        #expect(recalled == .recalled("原文"))
        #expect(try hasRoom() == false)
    }
}
