import Foundation
import Testing
@testable import FleetCore

struct OwnerRoomDeliveryTests {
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
}
