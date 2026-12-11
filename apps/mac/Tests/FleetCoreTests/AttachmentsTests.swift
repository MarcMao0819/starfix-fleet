import Foundation
import Testing
@testable import FleetCore

@Suite("粘贴和拖进的附件")
struct AttachmentsTests {
    private func env() throws -> FleetEnv {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        return FleetEnv(fleetHome: root, scriptsDir: root, askInbox: root.appendingPathComponent("ask"),
                        ownerChat: root.appendingPathComponent("chat"), fleetTable: root.appendingPathComponent("table"),
                        boardPort: 0, tmuxPath: "", tmuxSocket: nil)
    }

    @Test func fileNamesStayInsideTheFolderAndGetAnExtension() {
        #expect(Attachments.fileName("../../etc/passwd", mime: "text/plain") == "passwd.txt")
        #expect(Attachments.fileName("a b:c?.png", mime: "image/png") == "abc.png")
        #expect(Attachments.fileName("", mime: "image/png") == "图片.png")
        #expect(Attachments.fileName("...", mime: "application/zip") == "附件")
        #expect(Attachments.fileName("report.pdf", mime: "application/pdf") == "report.pdf")
        #expect(Attachments.fileName(String(repeating: "长", count: 120) + ".png", mime: "image/png").count == 80)
    }

    @Test func savesByDayWithoutOverwriting() throws {
        let env = try env()
        defer { try? FileManager.default.removeItem(at: env.fleetHome) }
        let day = Date(timeIntervalSince1970: 1_000_000_000)
        let first = try Attachments.save(Data("one".utf8), name: "shot.png", mime: "image/png", env: env, now: day)
        let second = try Attachments.save(Data("two".utf8), name: "shot.png", mime: "image/png", env: env, now: day)
        #expect(first.deletingLastPathComponent() == Attachments.directory(env, now: day))
        #expect(first.lastPathComponent == "shot.png")
        #expect(second.lastPathComponent == "shot-2.png")
        #expect(try String(contentsOf: first, encoding: .utf8) == "one")
        #expect(try String(contentsOf: second, encoding: .utf8) == "two")
    }

    @Test func refusesEmptyAndTooLarge() throws {
        let env = try env()
        defer { try? FileManager.default.removeItem(at: env.fleetHome) }
        #expect(throws: Attachments.SaveError.empty) {
            try Attachments.save(Data(), name: "a.txt", mime: "text/plain", env: env)
        }
        #expect(throws: Attachments.SaveError.tooLarge) {
            try Attachments.save(Data(count: Attachments.limit + 1), name: "a.bin", mime: "", env: env)
        }
    }
}
