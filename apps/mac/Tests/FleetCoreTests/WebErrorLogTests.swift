import Foundation
import Testing
@testable import FleetCore

@Suite("网页报错日志")
struct WebErrorLogTests {
    @Test("同一条一分钟只记一次，每分钟最多二十条")
    func rateLimit() {
        var log = WebErrorLog()
        let start = Date(timeIntervalSince1970: 1_000_000)
        #expect(log.accept(message: "出错了", page: "client.html", file: "a.js", line: 3, now: start) != nil)
        #expect(log.accept(message: "出错了", page: "client.html", file: "a.js", line: 3, now: start.addingTimeInterval(30)) == nil)
        var kept = 1
        for index in 0..<100 {
            if log.accept(message: "另一条 \(index)", page: "client.html", file: "a.js", line: index + 1,
                          now: start.addingTimeInterval(1)) != nil {
                kept += 1
            }
        }
        #expect(kept == 20)
        #expect(log.accept(message: "出错了", page: "client.html", file: "a.js", line: 3,
                           now: start.addingTimeInterval(61)) != nil)
    }

    @Test("一条不超过三百字，页面和位置还在")
    func truncates() throws {
        var log = WebErrorLog()
        let accepted = log.accept(
            message: String(repeating: "错", count: 800),
            page: "client.html", file: "app.js", line: 12
        )
        let line = try #require(accepted)
        #expect(line.count <= 300)
        #expect(line.contains("client.html"))
        #expect(line.contains("app.js:12"))
    }

    @Test("令牌和长十六进制打码")
    func redacts() throws {
        var log = WebErrorLog()
        let sample = "失败 token=probevalue sk-probevalueextra " + "/Users/" + "person" + "/a.py 0123456789abcdeffedcba9876543210"
        let accepted = log.accept(
            message: sample,
            page: "client.html", file: "app.js", line: 1
        )
        let line = try #require(accepted)
        #expect(!line.contains("probevalue"))
        #expect(!line.contains("probevalueextra"))
        #expect(!line.contains("person"))
        #expect(!line.contains("0123456789abcdeffedcba9876543210"))
        #expect(line.contains("****"))
        #expect(line.contains("失败"))
    }
}
