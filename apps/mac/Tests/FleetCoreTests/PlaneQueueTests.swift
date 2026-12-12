import Foundation
import Testing
@testable import FleetCore

@Suite("排队的纸飞机")
struct PlaneQueueTests {
    private var repo: URL {
        URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent()
            .deletingLastPathComponent()
            .deletingLastPathComponent()
            .deletingLastPathComponent()
            .deletingLastPathComponent()
    }

    private func temporary() throws -> URL {
        let dir = FileManager.default.temporaryDirectory
            .appendingPathComponent("plane-queue-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        return dir
    }

    @Test("自己贴的字不算草稿")
    func ownPasteIsNotADraft() async throws {
        let dir = try temporary()
        defer { try? FileManager.default.removeItem(at: dir) }
        let message = "排队这句话要进队"
        let state: [String: Any] = [
            "queue": [String](), "draft": "", "working": true,
            "busy_reads": 5, "wrap": true, "wrap_lines": ["排队这句", "话要进队"],
        ]
        try JSONSerialization.data(withJSONObject: state)
            .write(to: dir.appendingPathComponent("terminal.json"))
        let env = try terminalEnv(dir)

        let result = await Delivery.send(env, key: "pilot", text: message)
        #expect(result == .queued)
        let queued = try json(dir.appendingPathComponent("terminal.json"))
        #expect(queued["queue"] as? [String] == [message])
        #expect((queued["draft"] as? String)?.isEmpty == true)

        var held = queued
        held["draft"] = "人在打字"
        held["wrap"] = false
        held["working"] = true
        try JSONSerialization.data(withJSONObject: held)
            .write(to: dir.appendingPathComponent("terminal.json"))
        #expect(await Delivery.send(env, key: "pilot", text: "另一句") == .draftPresent)
        #expect(await Delivery.send(env, key: "pilot", text: "另一句") == .draftPresent)
        let left = try json(dir.appendingPathComponent("terminal.json"))
        #expect(left["draft"] as? String == "人在打字")
        #expect(left["queue"] as? [String] == [message])
        let chat = try String(contentsOf: env.ownerChat, encoding: .utf8)
        let notes = chat.split(separator: "\n").filter { $0.contains("没送到，对方框里有没发出的字") }
        #expect(notes.count == 1)
    }

    private func terminalEnv(_ dir: URL) throws -> FleetEnv {
        let python = repo.appendingPathComponent("scripts/tests/test_claude_queue.py").path
        let wrapper = dir.appendingPathComponent("tmux")
        try "#!/bin/sh\nexec /usr/bin/python3 \"\(python)\" \"$@\"\n"
            .write(to: wrapper, atomically: true, encoding: .utf8)
        try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: wrapper.path)
        try #"{"pilot":{"name":"飞行员","backend":"tmux","session":"test","cmd":"claude"}}"#
            .write(to: dir.appendingPathComponent("fleet-table.json"), atomically: true, encoding: .utf8)
        return try FleetEnv.load([
            "FLEET_HOME": dir.path,
            "FLEET_SCRIPTS_DIR": repo.appendingPathComponent("scripts").path,
            "FLEET_TMUX": wrapper.path,
            "FLEET_TMUX_SOCKET": dir.appendingPathComponent("test").path,
            "FLEET_SEND_WAIT": "0",
        ])
    }

    @Test("看不出状态时只在本地排队，空闲后才投递")
    func unknownWaitsForIdle() async throws {
        let dir = try temporary()
        defer { try? FileManager.default.removeItem(at: dir) }
        let env = try terminalEnv(dir)
        let terminal = dir.appendingPathComponent("terminal.json")
        let row = dir.appendingPathComponent(".send-queue/sample.json")
        let message = String(repeating: "字", count: 173)
        let pilot = try #require(Delivery.recipient(env, key: "pilot"))
        func screen(_ draft: String, hidden: Bool) throws {
            let data: [String: Any] = ["queue": [String](), "draft": draft, "working": false,
                                       "busy_left": hidden ? 999 : 0]
            try JSONSerialization.data(withJSONObject: data).write(to: terminal, options: .atomic)
        }
        try screen("手写草稿", hidden: true)
        let result = await Delivery.send(env, to: pilot, text: message, requestID: "sample")
        let chat = try json(env.ownerChat)
        #expect((chat["text"] as? String)?.hasPrefix("（已排队") == true)
        #expect(chat["deliveryId"] as? String == "sample")
        #expect(chat["recipientKey"] as? String == "pilot")
        try #require(result == .locallyQueued)
        #expect(try status(row) == "deferred")
        #expect(try json(terminal)["draft"] as? String == "手写草稿")
        try screen("", hidden: false)
        for _ in 0..<100 {
            if try status(row) == "delivered" { break }
            try await Task.sleep(for: .milliseconds(150))
        }
        #expect(try status(row) == "delivered")
        #expect(try json(terminal)["queue"] as? [String] == [message])
        let feed = try String(contentsOf: dir.appendingPathComponent(".send-feed.jsonl"), encoding: .utf8)
        #expect(feed.contains("sample") && feed.contains("delivered"))
    }

    @Test("本地排队写不进，聊天保留失败和重发目标")
    func unknownQueueWriteFailure() async throws {
        let dir = try temporary()
        defer { try? FileManager.default.removeItem(at: dir) }
        let env = try terminalEnv(dir)
        try Data().write(to: dir.appendingPathComponent(".send-queue"))
        try #"{"queue":[],"draft":"保留","working":false,"busy_left":999}"#
            .write(to: dir.appendingPathComponent("terminal.json"), atomically: true, encoding: .utf8)
        let result = await Delivery.send(env, key: "pilot", text: "再试原文")
        #expect(result == .failed("QUEUE_WRITE_FAILED"))
        let chat = try json(env.ownerChat)
        #expect(chat["text"] as? String == "（没送到，排队失败）再试原文")
        #expect(chat["recipientKey"] as? String == "pilot")
    }

    @Test("排队收走后变送达")
    func queuedBecomesDeliveredWhenTaken() throws {
        let dir = try temporary()
        defer { try? FileManager.default.removeItem(at: dir) }
        let folder = dir.appendingPathComponent(".send-queue")
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        let row = folder.appendingPathComponent("say-1.json")
        try #"""
        {"id":"say-1","backend":"tmux","target":"pilot","cli":"claude","text":"先排着","source":"client","at":1700000000000000000,"status":"queued"}
        """#.write(to: row, atomically: true, encoding: .utf8)

        let early = try taken(dir, time: "1699999995000000000", text: "先排着")
        #expect(early.contains("DELIVERED"))
        #expect(try status(row) == "queued")
        _ = try taken(dir, time: "1700000001000000000", text: "先排着")
        #expect(try status(row) == "delivered")
    }

    private func json(_ url: URL) throws -> [String: Any] {
        let object = try JSONSerialization.jsonObject(with: Data(contentsOf: url))
        return try #require(object as? [String: Any])
    }

    private func status(_ url: URL) throws -> String {
        try #require(try json(url)["status"] as? String)
    }

    private func taken(_ home: URL, time: String, text: String) throws -> String {
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
        proc.arguments = ["-B", repo.appendingPathComponent("scripts/fleet_recall.py").path, "taken"]
        var environment = ProcessInfo.processInfo.environment
        environment["FLEET_HOME"] = home.path
        environment["FLEET_TABLE"] = ""
        environment.removeValue(forKey: "TMUX")
        environment.removeValue(forKey: "TMUX_PANE")
        proc.environment = environment
        let input = Pipe()
        let output = Pipe()
        proc.standardInput = input
        proc.standardOutput = output
        proc.standardError = Pipe()
        try proc.run()
        let payload = #"[{"time":"\#(time)","text":"\#(text)"}]"#
        input.fileHandleForWriting.write(Data(payload.utf8))
        try input.fileHandleForWriting.close()
        proc.waitUntilExit()
        #expect(proc.terminationStatus == 0)
        return String(data: output.fileHandleForReading.readDataToEndOfFile(), encoding: .utf8) ?? ""
    }
}
