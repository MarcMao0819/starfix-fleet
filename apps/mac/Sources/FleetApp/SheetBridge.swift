import AppKit
import FleetCore

/// 新建舰长和导入舰队的入口。表单由同一支程序里的两个窗口提供。
@MainActor
enum SheetBridge {
    static func newCaptain(from window: NSWindow?, env: FleetEnv, role: Member.Role, parentKey: String?, onDone: @escaping () -> Void) {
        NewCaptainSheet.present(from: window, env: env, onDone: onDone, role: role, parentKey: parentKey)
    }

    static func newSecretary(
        from window: NSWindow?,
        env: FleetEnv,
        autoInitializeDefault: Bool = true,
        onDone: @escaping () -> Void,
        onAutoInitialize: ((String) -> Void)? = nil
    ) {
        NewCaptainSheet.present(
            from: window,
            env: env,
            onDone: onDone,
            role: .secretary,
            autoInitializeDefault: autoInitializeDefault,
            onAutoInitialize: onAutoInitialize
        )
    }

    static func importFleet(from window: NSWindow?, env: FleetEnv, onDone: @escaping () -> Void) {
        ImportSheet.present(from: window, env: env, onDone: onDone)
    }

    static func initializeFleet(from window: NSWindow?, env: FleetEnv, secretary: Member, onDone: @escaping () -> Void) {
        ImportSheet.presentForInitialization(from: window, env: env, secretary: secretary, onDone: onDone)
    }

    /// 系统的选文件夹框。取消或直接关掉都回 nil。
    /// 不贴成某个窗口的 sheet：成员页可能拆在无边框的模块窗里，sheet 挂不上去。
    static func chooseFolder(finish: @escaping @MainActor (URL?) -> Void) {
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.canCreateDirectories = true
        panel.resolvesAliases = true
        panel.prompt = FormCopy.text("选择")
        panel.level = NSWindow.Level(rawValue: max(panel.level.rawValue, NSWindow.Level.floating.rawValue + 1))
        if !PreviewCapture.requested {
            NSApp.activate()
        }
        panel.begin { response in
            MainActor.assumeIsolated {
                finish(response == .OK ? panel.url : nil)
            }
        }
        panel.orderFrontRegardless()
    }
}
