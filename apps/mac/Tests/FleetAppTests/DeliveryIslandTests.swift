import Foundation
import SwiftUI
import WebKit
import Testing
import FleetCore
@testable import FleetApp

@Suite @MainActor
struct DeliveryIslandTests {
    @Test func fileToastsShareQueueAndRecheckOnTap() throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let env = try FleetEnv.load(["FLEET_HOME": root.path, "FLEET_SCRIPTS_DIR": root.path, "FLEET_TMUX": "/bin/sh"])
        let table = #"{"sample":{"name":"产品舰长","role":"captain","backend":"tmux","cmd":"claude"}}"#
        try Data(table.utf8).write(to: env.fleetTable)
        let feed = FleetFeed(env: env)
        let placement = IslandGeometry.placement(screenFrame: CGRect(x: 0, y: 0, width: 1200, height: 800),
                                                  safeTop: 0, auxLeft: nil, auxRight: nil)
        var opened: [String] = []
        let island = IslandModel(feed: feed, placement: placement, style: .wings) {
            opened.append($0.lastPathComponent)
            return true
        }
        let first = root.appendingPathComponent("样例.html")
        let second = root.appendingPathComponent("操作样稿.pdf")
        try Data().write(to: first)
        try Data().write(to: second)
        let events: [IslandEvent] = [.file(key: "sample", path: first.path, vendor: "claude"), .file(key: "sample", path: second.path, vendor: "claude"),
                                     .receipt(key: "sample", task: "Review")]
        island.enqueue(events)
        #expect(island.toast?.path == first.path)
        try capture(island, "01-delivery")
        island.tap()
        #expect(opened == [first.lastPathComponent])
        #expect(island.toast?.path == second.path)
        try capture(island, "02-next-in-queue")
        try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: second.path)
        island.tap()
        #expect(opened.count == 1)
        #expect(island.toast?.text.contains("Review") == true)
        island.active = false
        island.enqueue(events)
        island.tap()
        #expect(island.toast == nil && !island.isOpen && opened.count == 1)
        island.active = true
        island.tap()
        island.enqueue(events)
        #expect(island.toast == nil)
        island.close()
        #expect(island.toast?.path == first.path)
    }

    @Test func webKitDeliveryLinkUsesDefaultOpenerOnlyForDocuments() async throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let env = try FleetEnv.load(["FLEET_HOME": root.path, "FLEET_SCRIPTS_DIR": root.path, "FLEET_TMUX": "/bin/sh"])
        let file = root.appendingPathComponent("样稿 (A)#1.html")
        try Data().write(to: file)
        var opened: [URL] = []
        let bridge = WebBridge(env: env) { opened.append($0); return true }
        let config = WKWebViewConfiguration()
        config.websiteDataStore = .nonPersistent()
        let web = WKWebView(frame: .zero, configuration: config)
        let path = try #require(file.path.addingPercentEncoding(withAllowedCharacters: .alphanumerics))
        // 页面加载完成时链接还在模板里，下一轮事件循环才挂到正文。
        web.loadHTMLString("<body><template id='sample'><a id='file' href='fleet-delivery:\(path)'>Open</a></template></body>", baseURL: nil)
        try #require(try await AppTestWait.until {
            guard !web.isLoading else { return false }
            return try await web.evaluateJavaScript("Boolean(document.getElementById('sample'))") as? Bool == true
        })
        let presentAtLoad = try await web.evaluateJavaScript("""
            setTimeout(() => document.body.append(document.getElementById('sample').content), 0);
            Boolean(document.getElementById('file'))
            """) as? Bool
        try #require(presentAtLoad == false)
        try #require(try await AppTestWait.until {
            try await web.evaluateJavaScript("Boolean(document.getElementById('file'))") as? Bool == true
        })
        web.navigationDelegate = bridge
        _ = try await web.evaluateJavaScript("document.getElementById('file').click(); true")
        try #require(try await AppTestWait.until { !opened.isEmpty })
        #expect(opened.map(\.path) == [file.resolvingSymlinksInPath().path])
        let script = root.appendingPathComponent("sample.command")
        try Data().write(to: script)
        try FileManager.default.removeItem(at: file)
        try FileManager.default.createSymbolicLink(at: file, withDestinationURL: script)
        for rejected in [file.path, script.path, root.path, "https://example.invalid/a.html", "//host/a.pdf"] {
            #expect(!DeliveredFile.open(rejected, using: { _ in Issue.record("Unexpected open"); return true }))
        }
    }

    // Render the actual SwiftUI view offscreen when collecting acceptance screenshots.
    private func capture(_ island: IslandModel, _ name: String) throws {
        guard let directory = ProcessInfo.processInfo.environment["FLEET_DELIVERY_SHOTS"] else { return }
        let view = IslandView(model: island, feed: island.feed).frame(width: 390, height: 54)
        let renderer = ImageRenderer(content: view)
        renderer.scale = 2
        let cg = try #require(renderer.cgImage)
        let png = try #require(NSBitmapImageRep(cgImage: cg).representation(using: .png, properties: [:]))
        try png.write(to: URL(fileURLWithPath: directory).appendingPathComponent(name + ".png"))
    }
}
