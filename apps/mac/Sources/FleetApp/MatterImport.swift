import AppKit
import Foundation
import FleetCore
import UniformTypeIdentifiers

@MainActor
enum MatterImport {
    static func shouldPresentFloating(window: NSWindow?) -> Bool {
        guard let window else { return true }
        return !window.isVisible || window.isMiniaturized
    }

    static func pick(env: FleetEnv, window: NSWindow?, finish: @escaping @MainActor (String) -> Void) {
        let picker = NSOpenPanel()
        picker.title = "导入旧看板事项"
        picker.message = "选择保存的看板 JSON。同目录的群线文件夹会随文件变动更新。"
        picker.allowedContentTypes = [.json]
        let handle: @MainActor (NSApplication.ModalResponse) -> Void = { result in
            guard result == .OK, let board = picker.url else { return }
            Task {
                let note = await Task.detached { run(env, board: board) }.value
                finish(note)
            }
        }
        if let window, !shouldPresentFloating(window: window) {
            picker.beginSheetModal(for: window) { result in
                MainActor.assumeIsolated { handle(result) }
            }
        } else {
            picker.level = NSWindow.Level(rawValue: max(picker.level.rawValue, NSWindow.Level.floating.rawValue + 1))
            if !PreviewCapture.requested {
                NSApp.activate()
            }
            picker.begin { result in
                MainActor.assumeIsolated { handle(result) }
            }
            picker.orderFrontRegardless()
        }
    }

    private nonisolated static func run(_ env: FleetEnv, board: URL) -> String {
        let folder = board.deletingLastPathComponent()
        let groups = [folder.appendingPathComponent("群线"),
                      env.fleetHome.appendingPathComponent("captain-secretary/群线")].first {
            (try? $0.resourceValues(forKeys: [.isDirectoryKey]).isDirectory) == true
        }
        let review = folder.appendingPathComponent("事项导入核对.json")
        var args = [env.scriptsDir.appendingPathComponent("fleet-matter.py").path, "import", "--board", board.path]
        if let groups { args += ["--groups", groups.path] }
        if FileManager.default.fileExists(atPath: review.path) { args += ["--review", review.path] }
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
        proc.arguments = args
        proc.environment = ProcessInfo.processInfo.environment.merging(["FLEET_HOME":env.fleetHome.path]) { _, current in current }
        let pipe = Pipe()
        proc.standardOutput = pipe
        proc.standardError = pipe
        do {
            try proc.run()
            let data = pipe.fileHandleForReading.readDataToEndOfFile()
            proc.waitUntilExit()
            guard proc.terminationStatus == 0,
                  let summary = try JSONSerialization.jsonObject(with: data) as? [String: Any],
                  let count = summary["groupItems"] as? Int else { return "导入未完成，请检查快照和群线文件" }
            let skipped = (summary["skipped"] as? [[String]])?.count ?? 0
            return "已导入群线事项 \(count) 件，跳过 \(skipped) 条待核记录"
        } catch { return "导入未完成，请检查快照和群线文件" }
    }
}
