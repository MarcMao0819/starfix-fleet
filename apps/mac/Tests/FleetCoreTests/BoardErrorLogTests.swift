import Foundation
import Testing
@testable import FleetCore

@Suite("看板错误日志")
struct BoardErrorLogTests {
    @Test("日志目录可以指到临时目录")
    func logDirectoryOverride() {
        let url = BoardErrorLog.directory(environment: ["STARFIX_LOG_DIR": "/tmp/obslog-demo"])
        #expect(url.path == "/tmp/obslog-demo")
    }

    @Test("超过上限轮转只留一份旧日志，权限是 600")
    func rotatesAndKeepsMode() throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: dir) }
        let sink = BoardErrorSink(directory: dir, limit: 10)
        #expect(sink.open())
        sink.write(Data("aaaaaaaaaa\n".utf8))
        sink.sync()
        sink.write(Data("bbbbbbbbbb\n".utf8))
        sink.sync()
        sink.write(Data("cccccccccc\n".utf8))
        sink.close()
        sink.sync()

        let current = try String(contentsOf: sink.fileURL, encoding: .utf8)
        let oldURL = sink.fileURL.appendingPathExtension("1")
        let old = try String(contentsOf: oldURL, encoding: .utf8)
        #expect(current.contains("cccccccccc"))
        #expect(!current.contains("aaaaaaaaaa"))
        #expect(old.contains("bbbbbbbbbb"))
        #expect(!old.contains("aaaaaaaaaa"))
        let mode = try fileMode(sink.fileURL)
        #expect(mode == 0o600)
    }

    @Test("看板日志里的令牌和长十六进制打码")
    func redactsSecrets() throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: dir) }
        let sink = BoardErrorSink(directory: dir, limit: 4000)
        #expect(sink.open())
        let sample = "失败 token=probevalue " + "/Users/" + "person" + "/a.py 0123456789abcdeffedcba9876543210\n"
        sink.write(Data(sample.utf8))
        sink.close()
        sink.sync()
        let text = try String(contentsOf: sink.fileURL, encoding: .utf8)
        #expect(!text.contains("probevalue"))
        #expect(!text.contains("person"))
        #expect(!text.contains("0123456789abcdeffedcba9876543210"))
        #expect(text.contains("****"))
        #expect(text.contains("失败"))
    }

    private func fileMode(_ url: URL) throws -> Int {
        let attrs = try FileManager.default.attributesOfItem(atPath: url.path)
        let mode = try #require(attrs[.posixPermissions] as? NSNumber)
        return mode.intValue & 0o777
    }
}
