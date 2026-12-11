import AppKit
import FleetCore
import Testing
@testable import FleetApp

@Suite @MainActor
struct VendorLabelBarTests {
    @Test func dockBarShowsAllThreeHostedMembers() throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }
        let env = try FleetEnv.load(["FLEET_HOME": dir.path, "FLEET_SCRIPTS_DIR": dir.path, "FLEET_TMUX": "/bin/sh"])
        try #"""
        {
          "review":{"name":"代码审阅","backend":"tmux","cmd":"codex -p glm -m glm-5.4"},
          "writer":{"name":"文档整理","backend":"tmux","vendor":"codex","cmd":"codex --profile minimax --model MiniMax-M2.5"},
          "build":{"name":"构建验证","backend":"tmux","cmd":"codex"}
        }
        """#.write(to: env.fleetTable, atomically: true, encoding: .utf8)
        let members = FleetTable.read(env).members.map {
            RailMember(key: $0.key, name: $0.name, vendor: $0.vendor, displayVendor: $0.displayVendor, isCaptain: false)
        }
        let bar = DockedMemberBar(frame: CGRect(x: 0, y: 0, width: 470, height: 48))
        bar.setRows(members.map { ["key": $0.key, "name": $0.name, "vendor": $0.displayVendor] })
        #expect(bar.toolTips["review"] == "代码审阅 · GLM 5.4")
        #expect(bar.toolTips["writer"] == "文档整理 · MiniMax M2.5")
        #expect(bar.toolTips["build"] == "构建验证 · Codex")
    }
}
