import Foundation
import Testing
@testable import FleetCore

/// A temporary fleet whose `fleet-board/server.py` is the stand-in `Tests/Fixtures/owned-board.py`,
/// so the board a `BoardServer` starts is its own and holds the token it handed over.
struct OwnedBoardFixture {
    static let stub = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
        .appendingPathComponent("Fixtures/owned-board.py")

    let root: URL
    let env: FleetEnv

    /// Port 0 lets the stand-in serve loopback HTTP itself; any other port is answered by a URL protocol.
    init(port: Int = 0, legacy: Bool = false) throws {
        let fm = FileManager.default
        root = fm.temporaryDirectory.appendingPathComponent(UUID().uuidString).resolvingSymlinksInPath()
        let scripts = root.appendingPathComponent("scripts"), home = root.appendingPathComponent("home")
        try fm.createDirectory(at: scripts.appendingPathComponent("fleet-board"), withIntermediateDirectories: true)
        try fm.createDirectory(at: home, withIntermediateDirectories: true)
        try fm.copyItem(at: Self.stub, to: scripts.appendingPathComponent("fleet-board/server.py"))
        env = try FleetEnv.load(["FLEET_HOME": home.path, "FLEET_SCRIPTS_DIR": scripts.path,
                                 "FLEET_BOARD_PORT": String(port), "FLEET_TMUX": "/usr/bin/false"])
        try Data(#"{"captain":{"backend":"tmux"}}"#.utf8).write(to: env.fleetTable)
        if legacy { try Data().write(to: home.appendingPathComponent("legacy-board")) }
    }

    func remove() { try? FileManager.default.removeItem(at: root) }

    /// JSON lines the stand-in appended: `stdin-receipts.jsonl` or `board-requests.jsonl`.
    func lines(_ name: String) throws -> [[String: Any]] {
        let url = env.fleetHome.appendingPathComponent(name)
        guard FileManager.default.fileExists(atPath: url.path) else { return [] }
        return try String(contentsOf: url, encoding: .utf8).split(separator: "\n").map {
            try #require(JSONSerialization.jsonObject(with: Data($0.utf8)) as? [String: Any])
        }
    }

    /// Waits for the stand-in's discovery record and returns its instance and pid.
    func published() async throws -> (instance: String, pid: Int32) {
        let file = env.fleetHome.appendingPathComponent(".fleet-board.json")
        let deadline = ContinuousClock.now + .seconds(8)
        while ContinuousClock.now < deadline {
            if let data = try? Data(contentsOf: file),
               let record = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
               let instance = record["instance"] as? String, let pid = record["pid"] as? Int {
                return (instance, Int32(pid))
            }
            try await Task.sleep(for: .milliseconds(20))
        }
        throw POSIXError(.ETIMEDOUT)
    }
}
