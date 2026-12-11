import Foundation
import Testing
@testable import FleetCore

/// The owner token is born in this app, crosses only the board's standard input, and stays in memory.
/// Assertions look at lengths, shapes and flags; no test prints or stores the token itself.
@Suite("看板 owner 令牌：App 生成，经标准输入交给看板，只在内存里")
struct BoardOwnerStdinTests {
    private static func reply(_ server: BoardServer, _ method: String, _ url: URL) async throws -> BoardManagementReply {
        try await server.managementRequest(method: method, url: url, body: method == "POST" ? Data("{}".utf8) : nil)
    }

    @Test("令牌恰好 64 个小写十六进制字符，每次都不一样")
    func tokenShape() throws {
        let first = try BoardServer.makeOwnerToken(), second = try BoardServer.makeOwnerToken()
        // Reduce to counts and flags first: a failed expectation would otherwise print the token values.
        for token in [first, second] {
            let length = token.count
            let lowercaseHex = token.utf8.allSatisfy { (0x30...0x39).contains($0) || (0x61...0x66).contains($0) }
            #expect(length == 64)
            #expect(lowercaseHex)
        }
        let differ = first != second
        #expect(differ)
    }

    @Test("起看板：环境里只有开关，令牌一行 65 字节走标准输入后关写端，不吃满看板 5 秒的读超时")
    func handOverOnStandardInput() async throws {
        let fixture = try OwnedBoardFixture()
        defer { fixture.remove() }
        let server = BoardServer(fixture.env)
        defer { server.stop() }
        let started = ContinuousClock.now
        let base = try await server.ensureRunning()
        #expect(ContinuousClock.now - started < .seconds(5))
        let receipts = try fixture.lines("stdin-receipts.jsonl")
        try #require(receipts.count == 1)
        let receipt = receipts[0]
        // The stand-in reads to EOF, so arriving here also proves the write end was closed.
        #expect(receipt["bytes"] as? Int == 65)
        #expect(receipt["shape"] as? Bool == true)
        #expect(receipt["switch"] as? String == "1")
        #expect(receipt["environ"] as? Bool == false)
        #expect(receipt["argv"] as? Bool == false)
        #expect(receipt["ps"] as? Bool == false)

        let owned = try await Self.reply(server, "POST", base.appendingPathComponent("api/reseat"))
        #expect(owned.status == 200)
        let seen = try fixture.lines("board-requests.jsonl")
        #expect(seen.count == 1 && seen[0]["header"] as? Bool == true && seen[0]["allowed"] as? Bool == true)
    }

    @Test("两次起看板交过去的令牌不一样")
    func restartHandsOverNewToken() async throws {
        let fixture = try OwnedBoardFixture()
        defer { fixture.remove() }
        let server = BoardServer(fixture.env)
        defer { server.stop() }
        _ = try await server.ensureRunning()
        server.stop()
        _ = try await server.ensureRunning()
        let receipts = try fixture.lines("stdin-receipts.jsonl")
        try #require(receipts.count == 2)
        #expect(receipts.allSatisfy { $0["shape"] as? Bool == true })
        let digests = Set(receipts.compactMap { $0["digest"] as? String })
        #expect(digests.count == 2)
    }

    @Test("第二个窗口连上别人起的看板：不带令牌，403 换成「请在起看板的那个窗口操作」的标记")
    func secondWindowHasNoToken() async throws {
        let fixture = try OwnedBoardFixture()
        defer { fixture.remove() }
        let first = BoardServer(fixture.env), second = BoardServer(fixture.env)
        defer { second.stop(); first.stop() }
        let base = try await first.ensureRunning()
        #expect(try await second.ensureRunning() == base)
        #expect(try fixture.lines("stdin-receipts.jsonl").count == 1)

        let notOwner = Data(#"{"error":"not_board_owner"}"#.utf8)
        for (method, path) in [("POST", "api/reseat"), ("GET", "api/reseat-status?request_id=sample"),
                               ("GET", "api/member-options"), ("POST", "api/member-create")] {
            let url = try #require(URL(string: path, relativeTo: base)?.absoluteURL)
            let reply = try await Self.reply(second, method, url)
            #expect(reply.status == 403, "\(path)")
            #expect(reply.json == notOwner, "\(path)")
        }
        let dismissal = try await Self.reply(second, "POST", base.appendingPathComponent("api/delivery-dismiss"))
        #expect(dismissal.status == 403 && dismissal.json == notOwner)
        let seen = try fixture.lines("board-requests.jsonl")
        #expect(seen.count == 4)
        #expect(seen.allSatisfy { $0["header"] as? Bool == false })

        let owner = try await Self.reply(first, "POST", base.appendingPathComponent("api/reseat"))
        #expect(owner.status == 200)
    }

    @Test("新 App 配旧看板：旧看板不读标准输入、令牌写在发现文件里，App 不拿文件里的令牌，管理照旧 403")
    func newAppOldBoardIsRefused() async throws {
        let fixture = try OwnedBoardFixture(legacy: true)
        defer { fixture.remove() }
        let server = BoardServer(fixture.env)
        defer { server.stop() }
        let base = try await server.ensureRunning()
        let reply = try await Self.reply(server, "POST", base.appendingPathComponent("api/reseat"))
        #expect(reply.status == 403)
        #expect(reply.json == Data(#"{"error":"read_only"}"#.utf8))
        let seen = try fixture.lines("board-requests.jsonl")
        #expect(seen.count == 1 && seen[0]["header"] as? Bool == true && seen[0]["allowed"] as? Bool == false)
    }

    @Test("看板已经退了、令牌写不进管道时抛错，App 不会被 SIGPIPE 打断")
    func handOverToExitedBoardThrows() throws {
        let pipe = Pipe()
        try pipe.fileHandleForReading.close()
        #expect(throws: (any Error).self) { try BoardServer.handOver(try BoardServer.makeOwnerToken(), to: pipe.fileHandleForWriting) }
    }
}
