import AppKit
import FleetCore
import Testing
import WebKit
@testable import FleetApp

@MainActor
struct WebBridgeDeliveryReceiptTests {
    @Test func directReceiptAndOwnerChatUseThePageIDAndResolvedRecipientKey() async throws {
        _ = NSApplication.shared
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let env = try FleetEnv.load(["FLEET_HOME": root.path, "FLEET_SCRIPTS_DIR": root.path, "FLEET_TMUX": "/usr/bin/false"])
        try #"{"old":{"name":"Pilot","role":"captain","backend":"tmux","vendor":"Claude"}}"#
            .write(to: env.fleetTable, atomically: true, encoding: .utf8)
        let bridge = WebBridge(env: env)
        defer { bridge.stopPolling() }
        let view = bridge.makeWebView(frame: .zero)
        var loaded = false
        bridge.onPageLoaded = { loaded = true }
        bridge.loadPage(named: "client.html")
        for _ in 0..<200 where !loaded { try await Task.sleep(for: .milliseconds(25)) }
        try #require(loaded)

        // The page still knows the old captain. Native delivery reads the new roster at dispatch.
        let body = "test message"
        let literalPrefixes = [
            "（没送到，对方框里有没发出的字）",
            "（没送到，对方框里有折叠草稿）",
            "（对方不认这个斜杠命令，没发出去）",
            "（对方已经退出（会话不在了））",
            "（清单里的窗口号对不上，找不到会话）",
            "（对方这一轮还没跑完，跑完才读得到）",
            "（没送到，无法在对方输入框里核对完整原文）",
            "（没送到，消息太长超出系统限制）",
            "（未确认送达）",
            "（已排队，这轮做完再给他）",
            "（已送到会话）",
            "（没送到，排队失败）",
            "（送不进）",
            "（这家不支持插话，做完这一步才看到）",
            "（已排队，对方这一步做完就看到）",
            "（看不出对方现在的状态，没敢发）",
            "（对方正在确认或选择，未发送）",
            "（没送到，对方正忙）",
            "（已撤回，没发出去）",
        ]
        typealias Sample = (vendor: String, output: String, status: String, queuedFor: String?,
                            direct: Bool, tracked: Bool, prefix: String, text: String)
        let cases: [Sample] = [
            ("Claude", "DELIVERED", "delivered", nil, true, true, "", body),
            ("Codex", "DELIVERED", "delivered", nil, false, true, "", body),
            ("Claude", "QUEUED", "queued", "New Pilot", false, false, "（已排队，对方这一步做完就看到）", body),
            ("Codex", "QUEUED", "queued-wait", nil, false, true, "（这家不支持插话，做完这一步才看到）", body),
            ("Claude", "QUEUED local", "queued-local", nil, false, true, "（已排队，对方这一步做完就看到）", body),
            ("Claude", "FAILED", "failed", nil, false, false, "（没送到）", body),
            ("Claude", "DELIVERED", "delivered", nil, false, false, "", "（没送到）" + body),
            ("Claude", "QUEUE_WRITE_FAILED", "queue-failed", nil, false, true, "（没送到，排队失败）", body),
            ("Claude", "DELIVERED", "delivered", nil, true, true, "", "原文中间（没送到，排队失败）" + body),
            ("Claude", "DELIVERED", "delivered", nil, false, false, "", "（没送到，排队失败）\u{0301}" + body),
        ] + literalPrefixes.map { ("Claude", "DELIVERED", "delivered", nil, false, false, "", $0 + body) }
        var recallID = ""
        for (index, sample) in cases.enumerated() {
            let id = "say-1000-\(index)"
            let vendor = sample.vendor
            let text = sample.text
            var output = sample.output
            if sample.status == "queued-local" {
                recallID = id
                output += " " + id
            }
            try #"{"actual":{"name":"New Pilot","role":"captain","backend":"tmux","vendor":"\#(vendor)"}}"#
                .write(to: env.fleetTable, atomically: true, encoding: .utf8)
            try "echo '\(output)'\n".write(to: root.appendingPathComponent("send-to-tmux.sh"), atomically: true, encoding: .utf8)
            let reply = try await view.callAsyncJavaScript("""
                return await new Promise(resolve => {
                    Fleet.deliveryResult = (...args) => resolve(JSON.stringify(args));
                    Fleet.postNative({type:'say', id, text, plainText:text});
                });
                """, arguments: ["id": id, "text": text], in: nil, contentWorld: .page)
            let json = try #require(reply as? String)
            let arguments = try JSONDecoder().decode([String?].self, from: Data(json.utf8))
            let expected: [String?] = [id, sample.status, sample.queuedFor] + (sample.direct ? ["actual"] : [])
            #expect(arguments == expected, "\(text)")
            let rows = try String(contentsOf: env.ownerChat, encoding: .utf8).split(separator: "\n")
            #expect(rows.count == index + 1)
            let line = try #require(rows.last)
            let row = try JSONDecoder().decode([String: String].self, from: Data(line.utf8))
            #expect(row["text"] == sample.prefix + text)
            #expect(row["to"] == "New Pilot")
            #expect(row["deliveryId"] == (sample.tracked ? id : nil))
            #expect(row["recipientKey"] == (sample.tracked ? "actual" : nil))
            if sample.output == "DELIVERED", text.hasPrefix("（没送到，排队失败）"),
               let file = ProcessInfo.processInfo.environment["FLEET_TEST_LITERAL_BRIDGE_SAMPLE"] {
                let receipt = try JSONSerialization.jsonObject(with: Data(json.utf8))
                let sampleData = try JSONSerialization.data(withJSONObject: ["receipt": receipt, "row": row])
                try sampleData.write(to: URL(fileURLWithPath: file), options: .atomic)
            }
        }

        try "print('RECALLED \(recallID)\\ntest message')".write(to: root.appendingPathComponent("fleet-member.py"), atomically: true, encoding: .utf8)
        let recalled = try await view.callAsyncJavaScript("""
            return await new Promise(resolve => {
                FleetClient.recallResult = resolve;
                Fleet.postNative({type:'recallQueued', id});
            });
            """, arguments: ["id": recallID], in: nil, contentWorld: .page)
        #expect(recalled as? [String: String] == ["id": recallID, "status": "recalled", "text": "test message"])
    }
}
