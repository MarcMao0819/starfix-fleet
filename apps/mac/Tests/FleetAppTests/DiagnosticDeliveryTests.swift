import AppKit
import Testing
@testable import FleetApp
@testable import FleetCore

@Suite("确认和投递诊断")
struct DiagnosticDeliveryTests {
    private let sample = DiagnosticReport(computerName: "Workstation-A", version: "1.0", build: "7", commit: "abc1234",
                                          system: "15.0.0", chip: "Apple silicon", codexHomeExists: true, tools: [],
                                          stores: [], members: [], boardLog: "ValueError: [redacted]")

    @Test("确认框双语、回车默认取消，同一份报告可逐项核对")
    @MainActor func confirmation() throws {
        for (lang, cancel, send) in [("zh", "取消", "发送"), ("en", "Cancel", "Send")] {
            let alert = DiagnosticDialog.makeAlert(sample, lang: lang)
            #expect(alert.buttons.map(\.title) == [cancel, send])
            #expect(alert.window.defaultButtonCell === alert.buttons[0].cell)
            #expect(alert.buttons[1].keyEquivalent.isEmpty)
            let scroll = try #require(alert.accessoryView as? NSScrollView)
            let text = try #require((scroll.documentView as? NSTextView)?.string)
            for value in [sample.computerName, sample.version, sample.build, sample.commit, sample.system, sample.boardLog!] {
                #expect(text.contains(value))
            }
        }
    }

    @Test("只向更新服务同一来源的固定收件路径发送")
    func sameOrigin() {
        let address = "https://example.invalid:8443/packages/latest.json?query=hidden#fragment"
        #expect(DiagnosticDelivery.endpoint(address)?.absoluteString == "https://example.invalid:8443/diag")
        #expect(DiagnosticDelivery.endpoint("file:///tmp/update") == nil)
        #expect(DiagnosticDelivery.endpoint("https://user:pass@example.invalid") == nil)
    }

    @Test("客户端将预览中的同一份报告送进临时接收服务")
    func roundTrip() async throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let mac = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: "/bin/bash")
        proc.arguments = [mac.appendingPathComponent("scripts/publish-lan.sh").path, "--serve"]
        proc.environment = ["HOME": root.path, "PATH": "/usr/bin:/bin", "FLEET_RELEASE_PORT": "0",
                            "FLEET_RELEASE_DIR": root.appendingPathComponent("release").path]
        let pipe = Pipe()
        proc.standardOutput = pipe
        try proc.run()
        defer { if proc.isRunning { proc.terminate() }; proc.waitUntilExit() }
        let line = String(decoding: pipe.fileHandleForReading.availableData, as: UTF8.self).trimmingCharacters(in: .whitespacesAndNewlines)
        let port = try #require(Int(line))
        let url = try #require(DiagnosticDelivery.endpoint("http://127.0.0.1:\(port)/updates"))
        try await DiagnosticDelivery.send(sample, to: url)
        let files = try FileManager.default.contentsOfDirectory(at: root.appendingPathComponent("fleet-data/diag-inbox"),
                                                               includingPropertiesForKeys: nil)
        #expect(files.count == 1)
        let file = try #require(files.first)
        let received = try JSONSerialization.jsonObject(with: Data(contentsOf: file)) as? NSDictionary
        let reviewed = try JSONSerialization.jsonObject(with: JSONEncoder().encode(sample)) as? NSDictionary
        #expect(received == reviewed)
    }
}
