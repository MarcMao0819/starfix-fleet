import Darwin
import Foundation
import Testing
@testable import FleetCore

struct BoardOwnerTests {
    @Test func replyContainsOnlySafeJSON() throws {
        let proof = UUID().uuidString
        for payload in [["note": ["echo " + proof]], ["owner_token": ["value"]]] {
            let data = try JSONSerialization.data(withJSONObject: payload)
            let result = BoardManagementReply(status: 403, data: data, proof: proof)
            let cleared = result.json == Data("{}".utf8)
            #expect(cleared)
            #expect(result.status == 403)
        }
    }

    @Test func verifiedInstanceAndPrivateFileRequired() throws {
        let home = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: home, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: home) }
        let file = home.appendingPathComponent(".fleet-board.json")
        let port = 8031
        let record = BoardInstance(port: port, instance: "sample", pid: 1)
        let url = try #require(URL(string: "http://127.0.0.1:\(port)/api/reseat"))
        var diagnostics: [String] = []
        // The discovery file carries no token now; `fileToken` stands for an old board that still writes one.
        func write(_ fileToken: String? = nil, instance: String = "sample", pid: Int = 1, mode: mode_t = 0o600) throws {
            var obj: [String: Any] = ["port": port, "instance": instance, "pid": pid]
            obj["owner_token"] = fileToken
            try JSONSerialization.data(withJSONObject: obj).write(to: file, options: .atomic)
            #expect(chmod(file.path, mode) == 0)
        }
        // The token the app handed to board process 1 on its standard input, kept in memory.
        let first = UUID().uuidString, second = UUID().uuidString
        func matches(_ expected: String?, target: URL? = nil, demo: Bool = false,
                     owner: BoardOwner? = BoardOwner(pid: 1, token: first)) throws -> Bool {
            (try record.proof(for: target ?? url, file: file, demo: demo, owner: owner,
                              diagnose: { diagnostics.append($0) })) == expected
        }
        try write()
        let localAccepted = try matches(first)
        #expect(localAccepted)
        #expect(try matches(nil, demo: true))
        let forwarded = try #require(URL(string: "http://127.0.0.1:8032/api/reseat"))
        #expect(try matches(nil, target: forwarded))
        // A board this app did not start (another window, a manual start) gets no token.
        #expect(try matches(nil, owner: nil))
        #expect(try matches(nil, owner: BoardOwner(pid: 2, token: first)))
        // A token still sitting in the file is never used, with or without one in memory.
        try write(second)
        #expect(try matches(first))
        #expect(try matches(nil, owner: nil))
        try write(instance: "next")
        #expect(throws: URLError(.userAuthenticationRequired)) { try matches(nil) }
        let next = BoardInstance(port: port, instance: "next", pid: 1)
        let rotated = try next.proof(for: url, file: file, demo: false, owner: BoardOwner(pid: 1, token: second),
                                     diagnose: { diagnostics.append($0) }) == second
        #expect(rotated)
        try write(pid: 2)
        #expect(throws: URLError(.userAuthenticationRequired)) { try matches(nil) }
        try write(mode: 0o644)
        #expect(throws: URLError(.userAuthenticationRequired)) { try matches(nil) }
        let moved = home.appendingPathComponent("record")
        try FileManager.default.moveItem(at: file, to: moved)
        #expect(chmod(moved.path, 0o600) == 0)
        try FileManager.default.createSymbolicLink(at: file, withDestinationURL: moved)
        #expect(throws: URLError(.userAuthenticationRequired)) { try matches(nil) }
        #expect(diagnostics == ["凭据文件不合格", "凭据文件不合格"])
    }
}
