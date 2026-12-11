import Foundation
import FleetCore

enum SmokeReport {
    static func writeFirstRun(_ report: DependencyReport, to path: String) {
        var dependencies: [String: [String: Any]] = [:]
        for tool in report.tools {
            var row: [String: Any] = ["found": tool.found]
            if let toolPath = tool.path {
                row["path"] = toolPath
            }
            dependencies[tool.name] = row
        }
        write(["first_run": true, "dependencies": dependencies], to: path)
    }

    static func writeReady(
        drawerReady: Bool,
        islandReady: Bool,
        clientReady: Bool,
        members: Int,
        questions: Int,
        scriptsDir: String,
        to path: String
    ) {
        write([
            "first_run": false,
            "drawer_ready": drawerReady,
            "island_ready": islandReady,
            "client_ready": clientReady,
            "members": members,
            "questions": questions,
            "scripts_dir": scriptsDir,
        ], to: path)
    }

    private static func write(_ payload: [String: Any], to path: String) {
        guard let data = try? JSONSerialization.data(withJSONObject: payload, options: [.sortedKeys]) else { return }
        var out = data
        out.append(0x0A)
        let url = URL(fileURLWithPath: path)
        try? FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
        try? out.write(to: url, options: .atomic)
    }
}
