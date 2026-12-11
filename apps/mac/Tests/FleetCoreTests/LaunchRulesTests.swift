import Foundation
import Testing
@testable import FleetCore

@Suite("启动规则")
struct LaunchRulesTests {
    private func executable(_ path: String) -> Bool {
        path == "/bin/sh" || path == "/opt/homebrew/bin/tmux"
    }

    @Test("舰队文件夹先看环境变量，再看存下的设置")
    func fleetHomeOrder() {
        let saved = SavedSettings(fleetHome: "/tmp/saved-home", tmuxPath: "/bin/sh", language: "en")
        let fromEnv = LaunchPlan.resolve(
            environment: ["FLEET_HOME": "/tmp/env-home", "FLEET_SCRIPTS_DIR": "/tmp/scripts", "FLEET_TMUX": "/bin/sh"],
            saved: saved,
            bundledScripts: "/bundle/scripts",
            bundledScriptsExist: true,
            isExecutable: executable,
            lookupInPath: { _, _ in nil }
        )
        #expect(fromEnv.fleetHome == "/tmp/env-home")
        #expect(fromEnv.fleetHomeOrigin == .environment)
        #expect(fromEnv.needsFirstRun == false)
        #expect(fromEnv.scriptsDir == "/tmp/scripts")
        #expect(fromEnv.scriptsFromBundle == false)
        #expect(fromEnv.language == "en")

        let fromSaved = LaunchPlan.resolve(
            environment: [:],
            saved: saved,
            bundledScripts: "/bundle/scripts",
            bundledScriptsExist: true,
            isExecutable: executable,
            lookupInPath: { _, _ in nil }
        )
        #expect(fromSaved.fleetHome == "/tmp/saved-home")
        #expect(fromSaved.fleetHomeOrigin == .saved)
        #expect(fromSaved.scriptsDir == "/bundle/scripts")
        #expect(fromSaved.scriptsFromBundle == true)
        #expect(fromSaved.tmuxPath == "/bin/sh")
        #expect(fromSaved.tmuxOrigin == .saved)

        let fresh = LaunchPlan.resolve(
            environment: [:],
            saved: SavedSettings(),
            bundledScripts: nil,
            bundledScriptsExist: false,
            isExecutable: { _ in false },
            lookupInPath: { _, _ in nil }
        )
        #expect(fresh.needsFirstRun == true)
        #expect(fresh.fleetHome == nil)
        #expect(fresh.scriptsDir == nil)
        #expect(fresh.language == "zh")
    }

    @Test("写明的 tmux 路径打不开时，不改用后面的设置")
    func brokenExplicitTmuxDoesNotFallThrough() {
        let result = LaunchPlan.resolve(
            environment: ["FLEET_HOME": "/tmp/home", "FLEET_TMUX": "/missing/tmux"],
            saved: SavedSettings(tmuxPath: "/bin/sh"),
            bundledScripts: nil,
            bundledScriptsExist: false,
            isExecutable: executable,
            lookupInPath: { _, _ in "/bin/sh" }
        )
        #expect(result.tmuxPath == nil)
        #expect(result.tmuxOrigin == .environment)
    }

    @Test("没写 tmux 时先搜路径，再看常见位置")
    func tmuxDiscoveryOrder() {
        let fromPath = LaunchPlan.resolve(
            environment: ["FLEET_HOME": "/tmp/home", "PATH": "/bin"],
            saved: SavedSettings(),
            bundledScripts: nil,
            bundledScriptsExist: false,
            isExecutable: executable,
            lookupInPath: { name, _ in name == "tmux" ? "/bin/sh" : nil }
        )
        #expect(fromPath.tmuxPath == "/bin/sh")
        #expect(fromPath.tmuxOrigin == .discovered)

        let fromFallback = LaunchPlan.resolve(
            environment: ["FLEET_HOME": "/tmp/home"],
            saved: SavedSettings(tmuxPath: "/gone/tmux"),
            bundledScripts: nil,
            bundledScriptsExist: false,
            isExecutable: executable,
            lookupInPath: { _, _ in nil }
        )
        #expect(fromFallback.tmuxPath == "/opt/homebrew/bin/tmux")
        #expect(fromFallback.tmuxOrigin == .discovered)
    }

    @Test("依赖检查：登录 shell 优先，缺项不能进入下一步")
    func dependencyRules() {
        let shellWins = DependencyCheck.evaluate(
            shellPaths: ["tmux": "/bin/tmux", "python3": "/usr/bin/python3", "claude": "/bin/claude"],
            filePaths: ["tmux": "/other/tmux", "codex": "/bin/codex"]
        )
        #expect(shellWins.canContinue == true)
        #expect(shellWins.status("tmux")?.path == "/bin/tmux")
        #expect(shellWins.status("codex")?.path == "/bin/codex")

        let missingAgent = DependencyCheck.evaluate(
            shellPaths: ["tmux": "/bin/tmux", "python3": "/usr/bin/python3"],
            filePaths: [:]
        )
        #expect(missingAgent.canContinue == false)

        let missingPython = DependencyCheck.evaluate(
            shellPaths: [:],
            filePaths: ["tmux": "/bin/tmux", "claude": "/bin/claude"]
        )
        #expect(missingPython.canContinue == false)
        #expect(missingPython.status("python3")?.found == false)

        #expect(DependencyCheck.parseShellTable("tmux\t/bin/tmux\npython3\t\nclaude\t /bin/claude \n") == [
            "tmux": "/bin/tmux",
            "claude": "/bin/claude",
        ])
        #expect(!DependencyCheck.purpose(of: "tmux").isEmpty)
        #expect(DependencyCheck.installCommand(for: "tmux").contains("tmux"))
        let homePaths = DependencyCheck.commonPaths(for: "claude", home: "/tmp/person")
        #expect(homePaths[0] == "/tmp/person/.local/bin/claude")
    }

    @Test("首次引导每一步能不能往下")
    func firstRunGates() {
        #expect(FirstRunGate.canAdvance(from: .intro, dependenciesCanContinue: false, folderPath: "") == true)
        #expect(FirstRunGate.canAdvance(from: .machine, dependenciesCanContinue: false, folderPath: "/tmp/fleet") == false)
        #expect(FirstRunGate.canAdvance(from: .machine, dependenciesCanContinue: true, folderPath: "") == true)
        #expect(FirstRunGate.canAdvance(from: .folder, dependenciesCanContinue: true, folderPath: "  ") == false)
        #expect(FirstRunGate.canAdvance(from: .folder, dependenciesCanContinue: true, folderPath: "/tmp/fleet") == true)
        #expect(FirstRunGate.canAdvance(from: .choice, dependenciesCanContinue: true, folderPath: "/tmp/fleet") == false)
    }

    @Test("config.json 读不了就当没配，环境变量优先")
    func configPriority() throws {
        #expect(FleetFileConfig.parse(Data("{".utf8)) == FleetFileConfig())
        #expect(FleetFileConfig.parse(Data("[]".utf8)) == FleetFileConfig())
        let parsed = FleetFileConfig.parse(Data(#"{"tokens_url":" https://example.test/a ","quota_cmd":"echo hi","note":1}"#.utf8))
        #expect(parsed.tokensURL == "https://example.test/a")
        #expect(parsed.quotaCommand == "echo hi")

        let envWins = FleetFileConfig.resolve(
            environment: ["FLEET_TOKENS_URL": "https://example.test/env", "FLEET_QUOTA_CMD": "  "],
            file: parsed
        )
        #expect(envWins.tokensURL == "https://example.test/env")
        #expect(envWins.quotaCommand == "echo hi")

        let dir = URL(fileURLWithPath: "/tmp")
            .appendingPathComponent("fc-cfg-\(ProcessInfo.processInfo.processIdentifier)-\(Int.random(in: 1000...9999))")
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }
        try Data(#"{"keep":"yes","tokens_url":"old"}"#.utf8).write(to: FleetFileConfig.configURL(home: dir.path))
        try FleetFileConfig.save(tokensURL: "https://example.test/new", quotaCommand: nil, home: dir.path)
        let saved = try JSONSerialization.jsonObject(with: Data(contentsOf: FleetFileConfig.configURL(home: dir.path))) as? [String: Any]
        #expect(saved?["keep"] as? String == "yes")
        #expect(saved?["tokens_url"] as? String == "https://example.test/new")
        #expect(FleetFileConfig.load(home: dir.path).tokensURL == "https://example.test/new")
        #expect(FleetFileConfig.load(home: dir.path).quotaCommand == nil)
    }

    @Test("家目录先认 HOME，空的才用系统给的家")
    func homeDirectoryPrefersEnvironment() {
        #expect(HomeDirectory.current(environment: ["HOME": "  /tmp/isolated  "]) == "/tmp/isolated")
        #expect(HomeDirectory.current(environment: ["HOME": "   "]) == NSHomeDirectory())
        #expect(HomeDirectory.current(environment: [:]) == NSHomeDirectory())
    }

    @Test("设置文件坏了就当没存过")
    func settingsRoundTrip() throws {
        #expect(SettingsStore.load(from: Data("nope".utf8)) == SavedSettings())
        let dir = URL(fileURLWithPath: "/tmp")
            .appendingPathComponent("fc-set-\(ProcessInfo.processInfo.processIdentifier)-\(Int.random(in: 1000...9999))")
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }
        let settings = SavedSettings(fleetHome: "/tmp/fleet", tmuxPath: "/bin/sh", language: "en")
        try SettingsStore.save(settings, homeDirectory: dir.path)
        #expect(SettingsStore.load(homeDirectory: dir.path) == settings)
        #expect(SettingsStore.load(from: Data(#"{"language":"fr","fleet_home":" "}"#.utf8)) == SavedSettings())
    }

    @Test("没有清单就建空的，已有清单不动")
    func prepareFleetFolder() throws {
        let dir = URL(fileURLWithPath: "/tmp")
            .appendingPathComponent("fc-dir-\(ProcessInfo.processInfo.processIdentifier)-\(Int.random(in: 1000...9999))")
        defer { try? FileManager.default.removeItem(at: dir) }
        let first = try FleetFolder.prepare(dir.path)
        #expect(first.createdDirectory == true)
        #expect(first.createdTable == true)
        let table = dir.appendingPathComponent("fleet-table.json")
        #expect(try String(contentsOf: table, encoding: .utf8) == "{}\n")
        try "keep\n".write(to: table, atomically: true, encoding: .utf8)
        let second = try FleetFolder.prepare(dir.path)
        #expect(second.createdDirectory == false)
        #expect(second.createdTable == false)
        #expect(try String(contentsOf: table, encoding: .utf8) == "keep\n")
        #expect(throws: FleetFolderError.pathEmpty) {
            try FleetFolder.prepare("  ")
        }
        #expect(FleetFolder.defaultPath(homeDirectory: "/tmp/person") == "/tmp/person/fleet-data")
    }

    @Test("只开一个；冒烟不抢已经开着的")
    func singleInstance() {
        #expect(SingleInstance.choose(myPID: 10, peerPIDs: [10, 4, 8], smoke: true) == .run)
        #expect(SingleInstance.choose(myPID: 10, peerPIDs: [10, 4, 8], smoke: false) == .activateExisting(pid: 4))
        #expect(SingleInstance.choose(myPID: 10, peerPIDs: [10], smoke: false) == .run)
    }

    @Test("清单里有人但会话没在跑")
    func idleMembers() throws {
        let data = Data(#"""
        {
          "captain": {"name": "舰长", "backend": "tmux", "session": "cap-1"},
          "crew-a": {"name": "舰员甲", "backend": "tmux"},
          "crew-b": {"name": "舰员乙", "backend": "iterm", "iterm": "sess"}
        }
        """#.utf8)
        let table = try FleetTable.decode(data)
        let idle = SessionLiveness.idleMembers(in: table, liveSessions: ["cap-1"])
        #expect(idle == [IdleMember(key: "crew-a", name: "舰员甲")])
        #expect(SessionLiveness.parseSessionNames("cap-1\n\ncrew-a\n") == ["cap-1", "crew-a"])
        switch FleetTable.inspect(at: URL(fileURLWithPath: "/tmp/fc-missing-\(UUID().uuidString)/fleet-table.json")) {
        case .absent:
            break
        default:
            Issue.record("缺文件应是没有清单")
        }
    }

    @Test("演示端口躲开已经占用的那几个")
    func demoPorts() {
        let chosen = DemoPorts.next(after: 8765, isFree: { _ in true })
        #expect(chosen == nil)
        let later = DemoPorts.next(after: 8790, isFree: { $0 >= 8791 })
        #expect(later == 8796)
        #expect(DemoPorts.reserved.isDisjoint(with: [chosen, later].compactMap { $0 }))
        #expect(DemoPorts.next(after: 9995, isFree: { _ in false }) == nil)
        #expect(DemoMarker.fileName == ".starfix-demo")
        #expect(DemoMarker.contents == "starfix-demo-v1\n")
    }

    @Test("启动失败要能说出步骤、原因和办法")
    func startupCopy() {
        for problem in [
            StartupProblems.scriptsMissing(),
            StartupProblems.tmuxMissing(path: nil),
            StartupProblems.tmuxMissing(path: "/missing/tmux"),
            StartupProblems.tableUnreadable(path: "/tmp/fleet-table.json"),
            StartupProblems.fleetHomeMissing(path: "/tmp/fleet"),
            StartupProblems.board(.noAvailablePort(8800)),
            StartupProblems.board(.startTimeout(8801)),
            StartupProblems.demoFailed("临时文件夹建不了"),
        ] {
            #expect(!problem.step.isEmpty)
            #expect(!problem.why.isEmpty)
            #expect(!problem.remedy.isEmpty)
            #expect(problem.diagnostics.contains(problem.step))
        }
    }
}
