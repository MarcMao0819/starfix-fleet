import Foundation
import WebKit
import Testing
import FleetCore
@testable import FleetApp

/// Gemini 桌面版成员的「工作文件夹」：只在它的 ⋯ 菜单里出现，改完走 fleet-member set --cwd。
/// 表里的 Gemini 成员故意不带 agent_session：这样命令不会去动本机真实的 MCP 队列目录。
@Suite @MainActor
struct MemberFolderTests {
    private struct Shown {
        let menuHidden: Bool
        let hasCwd: Bool
        let actionHidden: Bool
        let disabled: Bool
        let text: String
        let note: String?
        let error: String?
    }

    private func shown(_ web: WKWebView) async throws -> Shown {
        let json = try await web.evaluateJavaScript("""
          JSON.stringify({
            menu: document.getElementById('terminalMore').hidden,
            hasCwd: document.getElementById('terminalMore').classList.contains('has-cwd'),
            action: document.getElementById('terminalCwdAction').hidden,
            disabled: document.getElementById('terminalCwdAction').disabled,
            text: document.getElementById('terminalCwdAction').textContent,
            note: document.getElementById('terminalCwdNote').hidden ? null : document.getElementById('terminalCwdNote').textContent,
            error: document.getElementById('terminalCwdError').hidden ? null : document.getElementById('terminalCwdError').textContent
          })
          """) as? String
        let raw = try #require(json)
        let object = try #require(JSONSerialization.jsonObject(with: Data(raw.utf8)) as? [String: Any])
        func flag(_ key: String) throws -> Bool {
            let value = try #require(object[key] as? Bool, "缺 \(key)")
            return value
        }
        return Shown(
            menuHidden: try flag("menu"), hasCwd: try flag("hasCwd"), actionHidden: try flag("action"),
            disabled: try flag("disabled"), text: object["text"] as? String ?? "",
            note: object["note"] as? String, error: object["error"] as? String
        )
    }

    private func folder(of key: String, in env: FleetEnv) -> String? {
        FleetTable.read(env).members.first { $0.key == key }?.cwd
    }

    @Test func geminiMemberShowsItsFolderAndChangesItThroughTheNativePicker() async throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let scripts = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
            .deletingLastPathComponent().deletingLastPathComponent().appendingPathComponent("scripts")
        let env = try FleetEnv.load([
            "FLEET_HOME": root.path, "FLEET_SCRIPTS_DIR": scripts.path, "FLEET_TMUX": "/bin/sh",
        ])
        let oldFolder = root.appendingPathComponent("old-work")
        let newFolder = root.appendingPathComponent("new-work")
        for folder in [oldFolder, newFolder] {
            try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        }
        try """
        {
          "gem": {"name":"Gemini 舰长","role":"captain","backend":"gemini-desktop","cwd":"\(oldFolder.path)"},
          "crew": {"name":"舰员","role":"crew","captain":"gem","backend":"tmux","cmd":"codex","cwd":"\(oldFolder.path)"}
        }
        """.write(to: env.fleetTable, atomically: true, encoding: .utf8)

        let bridge = WebBridge(env: env)
        var pickCount = 0
        var finishPick: (@MainActor (URL?) -> Void)?
        bridge.presentFolderPicker = { finish in
            pickCount += 1
            finishPick = finish
        }
        let web = bridge.makeWebView(frame: CGRect(x: 0, y: 0, width: 900, height: 600))
        var loaded = false
        bridge.onPageLoaded = { loaded = true }
        bridge.loadPage(named: "client.html")
        try #require(try await AppTestWait.until { loaded })

        func waitForPicker() async throws {
            try #require(try await AppTestWait.until { finishPick != nil })
        }

        func waitForDisplay(_ ready: (Shown) -> Bool) async throws -> Shown {
            var state: Shown?
            try #require(try await AppTestWait.until {
                let current = try await shown(web)
                state = current
                return ready(current)
            })
            return try #require(state)
        }

        _ = try await web.evaluateJavaScript("FleetClient.openMember({key:'gem', name:'Gemini 舰长'}); true")
        let initial = try await waitForDisplay { $0.hasCwd && !$0.disabled && $0.text.contains(oldFolder.path) }
        #expect(!initial.menuHidden && initial.hasCwd && !initial.actionHidden && !initial.disabled)
        #expect(initial.text.contains("工作文件夹：") && initial.text.contains(oldFolder.path))
        #expect(initial.note == "Gemini 自己能不能读写这个文件夹，要在 Gemini 设置里连接这个文件夹（或它的上层文件夹）")
        #expect(initial.error == nil)

        // 选了新文件夹：等原生这边存完，页面和清单都换成新路径。
        _ = try await web.evaluateJavaScript("document.getElementById('terminalCwdAction').click(); true")
        try await waitForPicker()
        #expect(pickCount == 1)
        let saving = try await shown(web)
        #expect(saving.disabled && saving.text.contains("正在保存…"))
        finishPick?(newFolder)
        finishPick = nil
        try #require(try await AppTestWait.until { folder(of: "gem", in: env) == newFolder.path })
        let saved = try await waitForDisplay { !$0.disabled && $0.text.contains(newFolder.path) }
        #expect(!saved.disabled && saved.text.contains(newFolder.path) && saved.error == nil)
        #expect(folder(of: "crew", in: env) == oldFolder.path)

        // 取消：什么都不改，也不报错。
        _ = try await web.evaluateJavaScript("document.getElementById('terminalCwdAction').click(); true")
        try await waitForPicker()
        finishPick?(nil)
        finishPick = nil
        let cancelled = try await waitForDisplay { !$0.disabled }
        #expect(!cancelled.disabled && cancelled.error == nil && cancelled.text.contains(newFolder.path))
        #expect(folder(of: "gem", in: env) == newFolder.path)

        // 选了个不存在的目录：报错一行，清单不动。
        _ = try await web.evaluateJavaScript("document.getElementById('terminalCwdAction').click(); true")
        try await waitForPicker()
        finishPick?(root.appendingPathComponent("missing"))
        finishPick = nil
        let failed = try await waitForDisplay { !$0.disabled && $0.error != nil }
        #expect(!failed.disabled && failed.error == "工作目录不存在，请重新选择文件夹")
        #expect(failed.text.contains(newFolder.path))
        #expect(folder(of: "gem", in: env) == newFolder.path)
        #expect(pickCount == 3)

        // 别的成员类型不出这一项：tmux 成员没有「工作文件夹」那行，也没有那句小字；
        // 它的 ⋯ 还是改之前那样（菜单不挂 has-cwd，宽屏照旧由样式藏起来）。
        _ = try await web.evaluateJavaScript("FleetClient.openMember({key:'crew', name:'舰员'}); true")
        let crew = try await waitForDisplay { $0.actionHidden && !$0.hasCwd }
        #expect(crew.actionHidden && crew.note == nil && crew.error == nil && !crew.hasCwd)
        let menuDisplay = try await web.evaluateJavaScript("getComputedStyle(document.getElementById('terminalMore')).display") as? String
        #expect(menuDisplay == "none")
    }
}
