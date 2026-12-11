import Foundation
import Testing
@testable import FleetCore

@Suite("看板取数与网页导航")
struct WebPolicyTests {
    @Test("fetchBoard 只放行本机回环的 http")
    func fetchBoardAllowsOnlyLoopbackHTTP() {
        #expect(BoardFetch.isAllowed(URL(string: "http://127.0.0.1:9/api/board")!))
        #expect(BoardFetch.isAllowed(URL(string: "http://localhost/api/board")!))
        #expect(BoardFetch.isAllowed(URL(string: "http://LOCALHOST:9/x")!))
        #expect(!BoardFetch.isAllowed(URL(string: "https://127.0.0.1/api/board")!))
        #expect(!BoardFetch.isAllowed(URL(string: "http://evil.example/api/board")!))
        #expect(!BoardFetch.isAllowed(URL(string: "http://127.0.0.1.evil.example/api")!))
        #expect(!BoardFetch.isAllowed(URL(string: "http://127.0.0.1@evil.example/")!))
        #expect(!BoardFetch.isAllowed(URL(string: "http://evil.example@127.0.0.1/")!))
        #expect(!BoardFetch.isAllowed(URL(string: "file:///tmp/board.json")!))
        #expect(!BoardFetch.isAllowed(URL(string: "http://[::1]/api/board")!))
    }

    @Test("不是 JSON 的正文不交给网页，合法 JSON 重新序列化")
    func scriptLiteralRequiresJSON() throws {
        #expect(BoardFetch.scriptLiteral(from: Data("not json".utf8)) == nil)
        #expect(BoardFetch.scriptLiteral(from: Data("{\"a\":1});alert(1)".utf8)) == nil)
        let literal = try #require(BoardFetch.scriptLiteral(from: Data("{\"captain\":{\"role\":\"舰长\"}}".utf8)))
        let parsed = try JSONSerialization.jsonObject(with: Data(literal.utf8)) as? [String: Any]
        let captain = parsed?["captain"] as? [String: Any]
        #expect(captain?["role"] as? String == "舰长")

        let sneaky = try #require(BoardFetch.scriptLiteral(from: Data(#"{"q":"</script>"}"#.utf8)))
        #expect(!sneaky.contains("</"))
    }

    @Test("导航只打开自带目录里的 file 页面，http 链接交出去")
    func navigationPolicy() throws {
        let root = URL(fileURLWithPath: "/tmp/fleet-web", isDirectory: true)
        let page = root.appendingPathComponent("client.html")
        let outside = URL(fileURLWithPath: "/tmp/other/client.html")
        #expect(WebNavigation.decide(url: page, webDirectory: root, userActivatedLink: false) == .allow)
        #expect(WebNavigation.decide(url: outside, webDirectory: root, userActivatedLink: false) == .cancel)
        #expect(WebNavigation.decide(url: URL(string: "about:blank")!, webDirectory: root, userActivatedLink: false) == .allow)
        let link = URL(string: "https://example.com/help")!
        #expect(WebNavigation.decide(url: link, webDirectory: root, userActivatedLink: true) == .openExternally)
        #expect(WebNavigation.decide(url: link, webDirectory: root, userActivatedLink: false) == .cancel)
        #expect(WebNavigation.decide(url: URL(string: "http://127.0.0.1/api/board")!, webDirectory: root, userActivatedLink: false) == .cancel)
    }
}
