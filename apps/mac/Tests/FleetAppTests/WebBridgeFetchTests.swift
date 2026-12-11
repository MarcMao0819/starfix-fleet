import AppKit
import Foundation
import Testing
@testable import FleetApp

@Suite("WebBridge、外置设置入口与浮层文件选择器")
@MainActor
struct WebBridgeFetchTests {
    @Test("receiveTranscript emits null callback on fetch failure instead of hanging 8s")
    func transcriptFailureEmitsNullCallback() {
        let script = WebBridge.fetchCallbackScript(receive: "receiveTranscript", id: "tr-1", literal: nil)
        #expect(script == "window.Fleet && window.Fleet.receiveTranscript(\"tr-1\", null);")
    }

    @Test("receiveTranscript emits payload literal on success and board failure stays silent")
    func transcriptSuccessAndBoardFailure() {
        let ok = WebBridge.fetchCallbackScript(receive: "receiveTranscript", id: "tr-2", literal: "{\"ok\":true}")
        #expect(ok == "window.Fleet && window.Fleet.receiveTranscript(\"tr-2\", {\"ok\":true});")
        let boardFail = WebBridge.fetchCallbackScript(receive: "receiveBoard", id: nil, literal: nil)
        #expect(boardFail == nil)
    }

    @Test("composer accessory menu includes Open Settings item when wired")
    func composerMenuIncludesOpenSettingsItem() throws {
        let suite = "s09-menu-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let modules = ModuleWindows(defaults: defaults, displays: { [] })
        defer { modules.teardown() }
        var opened = false
        modules.onOpenSettings = { opened = true }
        modules.language = "zh"
        let zhMenu = modules.accessoryMenu(for: "composer")
        let zhItem = try #require(zhMenu.items.first { $0.title == "打开设置…" })
        if let action = zhItem.action {
            _ = (zhItem.target as AnyObject?)?.perform(action, with: zhItem)
        }
        #expect(opened)

        modules.language = "en"
        let enMenu = modules.accessoryMenu(for: "composer")
        #expect(enMenu.items.contains { $0.title == "Settings…" })
    }

    @Test("MatterImport presents floating open panel when main window is nil or hidden")
    func matterImportFloatsWhenWindowHidden() {
        #expect(MatterImport.shouldPresentFloating(window: nil) == true)
        let hidden = NSWindow(contentRect: CGRect(x: 0, y: 0, width: 300, height: 200),
                              styleMask: [.titled], backing: .buffered, defer: false)
        hidden.orderOut(nil)
        #expect(MatterImport.shouldPresentFloating(window: hidden) == true)
    }
}
