import AppKit
import WebKit

/// 极简浮窗的图钉。钉住：失焦不再缩成圆图标，浮块抬到普通窗口之上；再点一下：立刻缩回圆图标。
/// 钉没钉住记在偏好里，重开照旧。
@MainActor
final class FloatingPin {
    static let preferenceKey = "fleet.floatingPin.composer"
    static let restingLevel = NSWindow.Level(rawValue: NSWindow.Level.floating.rawValue - 1)
    static let pinnedLevel = NSWindow.Level.floating
    static let detailPinnedLevel = NSWindow.Level(rawValue: NSWindow.Level.floating.rawValue + 1)

    private let store: UserDefaults
    private(set) var pinned: Bool

    init(store: UserDefaults) {
        self.store = store
        pinned = store.bool(forKey: Self.preferenceKey)
    }

    var level: NSWindow.Level { pinned ? Self.pinnedLevel : Self.restingLevel }
    var detailLevel: NSWindow.Level { pinned ? Self.detailPinnedLevel : Self.pinnedLevel }

    /// 钉住期间失焦不缩圆（守 ModuleWindows.init 里那条通知路）。
    var suppressesCollapse: Bool { pinned }

    /// 网页状态条上的图钉被点了一下。
    func set(_ value: Bool, in owner: ModuleWindows) {
        pinned = value
        store.set(value, forKey: Self.preferenceKey)
        applyAll(in: owner)
        push(to: owner)
        if !value { owner.composerOrb.collapse() }
    }

    /// 一块装好（或重开）后对齐层级：同组面板是影子窗的子窗，层级跟父窗走；附属抽屉与详情弹层同步抬升。
    func applyLevel(for id: String, in owner: ModuleWindows) {
        owner.shadow(of: id)?.level = level
        let group = owner.moduleGroup(id)
        for panel in group.values { panel.level = level }
        if group["composer"] != nil { owner.drawer?.syncDockedLevel(level) }
        owner.syncDetailLevel()
        if let member = group["member"] { owner.onMemberPanelStateChanged?(member) }
        if id == "status" { push(to: owner) }
    }

    func applyAll(in owner: ModuleWindows) {
        for id in Array(owner.panels.keys) { applyLevel(for: id, in: owner) }
        if let composer = owner.panels["composer"] { owner.drawer?.syncDockedLevel(composer.level) }
        owner.syncDetailLevel()
    }

    func push(to owner: ModuleWindows) {
        owner.web?.evaluateJavaScript("window.FleetFloating&&window.FleetFloating.sync(\(pinned));", completionHandler: nil)
    }
}
