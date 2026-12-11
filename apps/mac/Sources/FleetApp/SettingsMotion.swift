import AppKit
import QuartzCore

/// 设置窗口动画时长与「减少动态效果」适配策略。
/// 默认读取系统辅助功能开关，测试可注入固定布尔值以验证时长与直接到位行为。
@MainActor
struct SettingsMotionPolicy {
    enum Kind: CaseIterable {
        case categorySwitch
        case sectionToggle
        case statusFeedback
        case inlineError
        case layoutTransition

        var standardDuration: TimeInterval {
            switch self {
            case .categorySwitch: 0.18
            case .sectionToggle: 0.20
            case .statusFeedback: 0.20
            case .inlineError: 0.18
            case .layoutTransition: 0.18
            }
        }
    }

    private let reduceMotionProvider: () -> Bool

    init(reduceMotion: @escaping () -> Bool = { NSWorkspace.shared.accessibilityDisplayShouldReduceMotion }) {
        self.reduceMotionProvider = reduceMotion
    }

    static var system: SettingsMotionPolicy {
        SettingsMotionPolicy()
    }

    static func fixed(reduceMotion: Bool) -> SettingsMotionPolicy {
        SettingsMotionPolicy(reduceMotion: { reduceMotion })
    }

    var shouldReduceMotion: Bool {
        reduceMotionProvider()
    }

    func duration(for kind: Kind) -> TimeInterval {
        shouldReduceMotion ? 0 : kind.standardDuration
    }

    /// 按策略执行平滑过渡；开启「减少动态效果」或 `animated == false` 时直接同步到位。
    func perform(
        _ kind: Kind,
        animated: Bool = true,
        animations: () -> Void,
        completion: (@MainActor () -> Void)? = nil
    ) {
        let time = animated ? duration(for: kind) : 0
        guard time > 0 else {
            NSAnimationContext.beginGrouping()
            NSAnimationContext.current.duration = 0
            NSAnimationContext.current.allowsImplicitAnimation = false
            animations()
            NSAnimationContext.endGrouping()
            completion?()
            return
        }
        NSAnimationContext.runAnimationGroup({ context in
            context.duration = time
            context.allowsImplicitAnimation = true
            context.timingFunction = CAMediaTimingFunction(name: .easeInEaseOut)
            animations()
        }, completionHandler: {
            guard let completion else { return }
            if Thread.isMainThread {
                MainActor.assumeIsolated {
                    completion()
                }
            } else {
                Task { @MainActor in
                    completion()
                }
            }
        })
    }
}
