import Foundation
import Testing
@testable import FleetCore

@Suite("AskInbox POSIX O_APPEND 原子追加")
struct AskInboxAtomicTests {
    @Test("concurrent AskInbox.append calls produce intact JSONL lines without data loss")
    func concurrentAppendsRemainIntact() async throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("ask-inbox-\(UUID().uuidString)")
        defer { try? FileManager.default.removeItem(at: dir) }
        let file = dir.appendingPathComponent("ask-inbox.jsonl")

        let total = 24
        try await withThrowingTaskGroup(of: Void.self) { group in
            for i in 0..<total {
                group.addTask {
                    try AskInbox.append(qid: "Q-\(i)", answer: "option-\(i)", to: file)
                }
            }
            try await group.waitForAll()
        }

        let content = try String(contentsOf: file, encoding: .utf8)
        let lines = content.split(separator: "\n", omittingEmptySubsequences: true)
        #expect(lines.count == total)
        var seen = Set<String>()
        for line in lines {
            let obj = try #require(try JSONSerialization.jsonObject(with: Data(line.utf8)) as? [String: Any])
            let qid = try #require(obj["qid"] as? String)
            seen.insert(qid)
        }
        #expect(seen.count == total)
    }
}
