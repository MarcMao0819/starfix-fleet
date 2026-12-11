import Foundation
import Testing
@testable import FleetCore

@Suite("舰队导入封装")
struct FleetImportTests {
    @Test("扫描、修改计划、预演和逐项执行结果使用 JSON")
    func pythonWrapper() async throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }
        let env = try FleetEnv.load(["FLEET_HOME": dir.path, "FLEET_SCRIPTS_DIR": dir.path, "FLEET_TMUX": "/bin/sh"])
        let script = #"""
        import json, sys
        assert sys.argv[-1] == "--json"
        if sys.argv[1] == "scan":
            print('[{"name":"演示","iterm":"tty-id","session":"agent-id","env_names":["ACCOUNT"],"env_known":true}]')
        elif sys.argv[1] == "plan":
            with open(sys.argv[2]) as handle:
                rows = json.load(handle)
            assert rows[0]["env_names"] == ["ACCOUNT"]
            rows[0].update(key="demo", role="captain", action="register", original_cmd="claude")
            print(json.dumps(rows))
        elif sys.argv[1] == "apply":
            with open(sys.argv[2]) as handle:
                rows = json.load(handle)
            assert rows[0]["original_cmd"] == "claude"
            assert rows[0]["env_file"] == "example.env"
            assert rows[0]["environment_reviewed"] is True
            dry = "--dry-run" in sys.argv
            print(json.dumps([dict(key=rows[0]["key"], status="SKIP" if dry else "ERR", reason="example")]))
            sys.exit(0 if dry else 1)
        else:
            sys.exit(2)
        """#
        try script.write(to: dir.appendingPathComponent("fleet-import.py"), atomically: true, encoding: .utf8)
        let service = FleetImport(env)
        let scan = try await service.scan()
        #expect(scan.first?.session == "agent-id")
        #expect(scan.first?.envNames == ["ACCOUNT"])
        var plan = try await service.plan(scan)
        #expect(plan.first?.action == .register)
        plan[0].action = .takeover
        plan[0].envFile = "example.env"
        plan[0].environmentReviewed = true
        #expect(try await service.apply(plan, dryRun: true).first?.status == .skip)
        let result = try await service.apply(plan)
        #expect(result.first?.key == "demo")
        #expect(result.first?.status == .error)
    }
}
