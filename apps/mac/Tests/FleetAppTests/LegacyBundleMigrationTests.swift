import Foundation
import Testing
@testable import FleetApp

struct LegacyBundleMigrationTests {
    @Test func exchangeIsRecoverableAndKeepsTheLegacyScriptPath() throws {
        let fm = FileManager.default
        let root = fm.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? fm.removeItem(at: root) }
        let legacy = root.appendingPathComponent("Fleet.app")
        let canonical = root.appendingPathComponent("Starfix.app")
        try fm.createDirectory(at: legacy, withIntermediateDirectories: true)
        let script = legacy.appendingPathComponent("fleet-member.py")
        try Data("joined".utf8).write(to: script)
        try fm.createDirectory(at: canonical, withIntermediateDirectories: true)
        #expect(throws: (any Error).self) { try LegacyBundleMigration.exchange(in: root) }
        #expect(try String(contentsOf: script, encoding: .utf8) == "joined")
        try fm.removeItem(at: canonical)

        // Simulate quitting after preparation and before the atomic exchange.
        try fm.createSymbolicLink(atPath: canonical.path, withDestinationPath: "Starfix.app")
        for _ in 0..<2 {
            let installed = try LegacyBundleMigration.exchange(in: root)
            #expect(installed.path == canonical.path)
            #expect(try fm.destinationOfSymbolicLink(atPath: legacy.path) == "Starfix.app")
            #expect(try String(contentsOf: script, encoding: .utf8) == "joined")
            #expect(try String(contentsOf: canonical.appendingPathComponent("fleet-member.py"), encoding: .utf8) == "joined")
        }
    }
}
