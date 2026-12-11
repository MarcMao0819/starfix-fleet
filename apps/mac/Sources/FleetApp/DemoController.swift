import Foundation
import FleetCore

enum DemoError: Error {
    case message(String)
}

struct RunningDemo {
    let home: URL
    let socketPath: String
    let env: FleetEnv
    let scriptsDir: String
    let tmuxPath: String
    let player: Process?

    func stop() {
        if let player, player.isRunning {
            player.terminate()
            player.waitUntilExit()
        }
        let script = URL(fileURLWithPath: scriptsDir).appendingPathComponent("tmux/fleet-tmux.sh").path
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: "/bin/bash")
        proc.arguments = [script, "stop", "--all"]
        var environment = ProcessInfo.processInfo.environment
        environment["FLEET_HOME"] = home.path
        environment["FLEET_SCRIPTS_DIR"] = scriptsDir
        environment["FLEET_TMUX"] = tmuxPath
        environment["FLEET_TMUX_SOCKET"] = socketPath
        proc.environment = environment
        proc.standardOutput = FileHandle.nullDevice
        proc.standardError = FileHandle.nullDevice
        if (try? proc.run()) != nil {
            proc.waitUntilExit()
        }
        try? FileManager.default.removeItem(at: home)
    }
}

enum DemoStarter {
    static func start(scriptsDir: String, tmuxPath: String) throws -> RunningDemo {
        let fileManager = FileManager.default
        let home = fileManager.temporaryDirectory.appendingPathComponent("fleet-demo-\(ProcessInfo.processInfo.processIdentifier)-\(Int.random(in: 1000...9999))")
        let socketPath = home.appendingPathComponent("tmux.sock").path
        do {
            try fileManager.createDirectory(at: home, withIntermediateDirectories: true)
            let source = URL(fileURLWithPath: scriptsDir).appendingPathComponent("fleet-board/demo")
            guard fileManager.fileExists(atPath: source.path) else {
                throw DemoError.message("程序包里没有演示数据。")
            }
            let items = try fileManager.contentsOfDirectory(at: source, includingPropertiesForKeys: nil)
            for item in items where item.lastPathComponent != "play.py" {
                try fileManager.copyItem(at: item, to: home.appendingPathComponent(item.lastPathComponent))
            }
            try Data(DemoMarker.contents.utf8).write(to: home.appendingPathComponent(DemoMarker.fileName), options: .atomic)
            let agent = URL(fileURLWithPath: scriptsDir).appendingPathComponent("tmux/demo-agent.py").path
            let table = """
            {
              "captain": {"name": "舰长", "backend": "tmux", "cmd": "python3 \\"\(agent)\\""},
              "crew-a": {"name": "舰员甲", "backend": "tmux", "cmd": "python3 \\"\(agent)\\""},
              "crew-b": {"name": "舰员乙", "backend": "tmux", "cmd": "python3 \\"\(agent)\\""}
            }
            """
            try Data(table.utf8).write(to: home.appendingPathComponent("fleet-table.json"), options: .atomic)

            let start = FleetEnv.defaultBoardPort(in: URL(fileURLWithPath: scriptsDir))
            guard let port = DemoPorts.next(after: start, isFree: BoardServer.isLoopbackFree) else {
                throw DemoError.message("没有空着的端口可以给演示看板。")
            }
            var environment = ProcessInfo.processInfo.environment
            environment["FLEET_HOME"] = home.path
            environment["FLEET_SCRIPTS_DIR"] = scriptsDir
            environment["FLEET_TMUX"] = tmuxPath
            environment["FLEET_TMUX_SOCKET"] = socketPath
            environment["FLEET_BOARD_PORT"] = String(port)
            environment.removeValue(forKey: "FLEET_BOARD_DEMO")

            let up = Process()
            up.executableURL = URL(fileURLWithPath: "/bin/bash")
            up.arguments = [URL(fileURLWithPath: scriptsDir).appendingPathComponent("tmux/fleet-tmux.sh").path, "up"]
            up.environment = environment
            let upOut = Pipe()
            up.standardOutput = upOut
            up.standardError = upOut
            try up.run()
            let upData = upOut.fileHandleForReading.readDataToEndOfFile()
            up.waitUntilExit()
            if up.terminationStatus != 0 {
                let text = String(data: upData, encoding: .utf8) ?? ""
                throw DemoError.message(text.isEmpty ? "演示会话没能开起来。" : text)
            }

            let env = try FleetEnv.load(environment)
            let player = startPlayer(scriptsDir: scriptsDir, home: home, environment: environment)
            return RunningDemo(home: home, socketPath: socketPath, env: env, scriptsDir: scriptsDir, tmuxPath: tmuxPath, player: player)
        } catch let error as DemoError {
            try? fileManager.removeItem(at: home)
            throw error
        } catch {
            try? fileManager.removeItem(at: home)
            throw DemoError.message("演示没能准备好。")
        }
    }

    private static func startPlayer(scriptsDir: String, home: URL, environment: [String: String]) -> Process? {
        let play = URL(fileURLWithPath: scriptsDir).appendingPathComponent("fleet-board/demo/play.py")
        guard FileManager.default.fileExists(atPath: play.path) else { return nil }
        let python = FileManager.default.isExecutableFile(atPath: "/usr/bin/python3") ? "/usr/bin/python3" : "/usr/bin/env"
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: python)
        proc.arguments = python == "/usr/bin/env"
            ? ["python3", play.path, "--home", home.path, "--loop"]
            : [play.path, "--home", home.path, "--loop"]
        proc.environment = environment
        proc.standardOutput = FileHandle.nullDevice
        proc.standardError = FileHandle.nullDevice
        guard (try? proc.run()) != nil else { return nil }
        return proc
    }
}
