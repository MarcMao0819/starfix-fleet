import CoreGraphics
import Foundation
import Testing
@testable import FleetCore

@Suite("成员栏贴在真边上")
struct RailPlacementTests {
    // 窗口宽 400、高 200。自带屏可见区域从 y=40 起、高 913，竖着居中后下沿在 397。
    // 外接屏可见区域高 1050，居中后相对可见下沿抬 425。
    private let width: CGFloat = 400
    private let height: CGFloat = 200

    /// 有菜单栏的自带屏，宽 1512。下面让出程序坞，上面让出菜单栏。
    private let builtin = RailDisplay(
        frame: CGRect(x: 0, y: 0, width: 1512, height: 993),
        visible: CGRect(x: 0, y: 40, width: 1512, height: 913)
    )
    /// 1920×1080 接在自带屏右边，左缘正好贴着自带屏右缘。
    private let onRight = RailDisplay(
        frame: CGRect(x: 1512, y: -87, width: 1920, height: 1080),
        visible: CGRect(x: 1512, y: -87, width: 1920, height: 1050)
    )
    /// 同一块外接屏接到左边。
    private let onLeft = RailDisplay(
        frame: CGRect(x: -1920, y: -87, width: 1920, height: 1080),
        visible: CGRect(x: -1920, y: -87, width: 1920, height: 1050)
    )
    /// 外接屏在正上方，左右缘和自带屏对齐，只在顶边相接。
    private let above = RailDisplay(
        frame: CGRect(x: 0, y: 993, width: 1512, height: 1080),
        visible: CGRect(x: 0, y: 993, width: 1512, height: 1050)
    )

    private func placed(_ screens: [RailDisplay], side: DrawerSide) -> CGRect {
        guard let host = RailPlacement.host(among: screens, side: side) else {
            Issue.record("没有可摆的屏")
            return .zero
        }
        return RailPlacement.windowFrame(width: width, height: height, visible: host.visible, side: side)
    }

    @Test("只有一块屏：右边贴它的右缘，左边贴它的左缘")
    func singleScreen() {
        #expect(RailPlacement.host(among: [builtin], side: .right) == builtin)
        #expect(placed([builtin], side: .right) == CGRect(x: 1112, y: 397, width: 400, height: 200))
        #expect(placed([builtin], side: .left) == CGRect(x: 0, y: 397, width: 400, height: 200))
    }

    @Test("外接屏在右边：右栏贴外接屏右缘，左栏仍贴自带屏左缘")
    func externalOnTheRight() {
        let screens = [builtin, onRight]
        #expect(RailPlacement.host(among: screens, side: .right) == onRight)
        #expect(placed(screens, side: .right) == CGRect(x: 3032, y: 338, width: 400, height: 200))
        #expect(RailPlacement.host(among: screens, side: .left) == builtin)
        #expect(placed(screens, side: .left) == CGRect(x: 0, y: 397, width: 400, height: 200))
    }

    @Test("外接屏在左边：左栏贴外接屏左缘，右栏仍贴自带屏右缘")
    func externalOnTheLeft() {
        let screens = [builtin, onLeft]
        #expect(RailPlacement.host(among: screens, side: .left) == onLeft)
        #expect(placed(screens, side: .left) == CGRect(x: -1920, y: 338, width: 400, height: 200))
        #expect(RailPlacement.host(among: screens, side: .right) == builtin)
        #expect(placed(screens, side: .right) == CGRect(x: 1112, y: 397, width: 400, height: 200))
    }

    @Test("外接屏在上方：左右都是真边，一样靠外时用更靠上的那块")
    func externalAbove() {
        let screens = [builtin, above]
        #expect(RailPlacement.host(among: screens, side: .right) == above)
        #expect(placed(screens, side: .right) == CGRect(x: 1112, y: 1418, width: 400, height: 200))
        #expect(RailPlacement.host(among: screens, side: .left) == above)
        #expect(placed(screens, side: .left) == CGRect(x: 0, y: 1418, width: 400, height: 200))
    }
}
