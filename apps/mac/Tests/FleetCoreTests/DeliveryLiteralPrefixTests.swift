import Foundation
import Testing
@testable import FleetCore

struct DeliveryLiteralPrefixTests {
    @Test func directJournalLeavesReservedPrefixesUntracked() async throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let env = try FleetEnv.load(["FLEET_HOME": root.path, "FLEET_SCRIPTS_DIR": root.path])
        try #"{"pilot":{"name":"Pilot","role":"captain","vendor":"Claude","backend":"tmux"}}"#
            .write(to: env.fleetTable, atomically: true, encoding: .utf8)
        try "echo DELIVERED".write(to: root.appendingPathComponent("send-to-tmux.sh"), atomically: true, encoding: .utf8)
        let pilot = try #require(Delivery.recipient(env, key: "pilot"))
        let prefixes = [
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
            "（没送到）",
            "（这家不支持插话，做完这一步才看到）",
            "（已排队，对方这一步做完就看到）",
            "（看不出对方现在的状态，没敢发）",
            "（对方正在确认或选择，未发送）",
            "（没送到，对方正忙）",
            "（已撤回，没发出去）",
        ]
        let combiningPrefixes = prefixes.map { $0 + "\u{0301}" }
        for (i, prefix) in (prefixes + combiningPrefixes + [""]).enumerated() {
            let body = prefix + "引文内也可以有（没送到，排队失败）"
            let id = "say-1000-\(i)"
            let result = await Delivery.send(env, to: pilot, text: body, requestID: id)
            #expect(result == .delivered)
            let lines = try String(contentsOf: env.ownerChat, encoding: .utf8).split(separator: "\n")
            #expect(lines.count == i + 1)
            let line = try #require(lines.last)
            let data = Data(line.utf8)
            let row = try JSONDecoder().decode([String: String].self, from: data)
            #expect(row["text"] == body)
            #expect(row["deliveryId"] == (prefix.isEmpty ? id : nil), "\(prefix)")
            #expect(row["recipientKey"] == (prefix.isEmpty ? "pilot" : nil), "\(prefix)")
            if prefix == "（没送到，排队失败）",
               let file = ProcessInfo.processInfo.environment["FLEET_TEST_LITERAL_ROW"] {
                try data.write(to: URL(fileURLWithPath: file), options: .atomic)
            }
        }
    }
}
