import CoreGraphics
import Foundation
import Testing
@testable import FleetCore

@Suite("灵动岛贴顶、贴刘海")
struct IslandGeometryTests {
    // 本机内置屏量出来的数：屏 1512×993，菜单区左右各 726.5 宽，中间缺口 59。
    static let notchScreen = CGRect(x: 0, y: 0, width: 1512, height: 993)
    static let auxLeft = CGRect(x: 0, y: 953, width: 726.5, height: 40)
    static let auxRight = CGRect(x: 785.5, y: 953, width: 726.5, height: 40)

    @Test("没刘海：不留最小宽度，窗口贴顶边正中")
    func noNotchSticksToTop() {
        let screen = CGRect(x: 0, y: 0, width: 1440, height: 900)
        let p = IslandGeometry.placement(screenFrame: screen, safeTop: 0, auxLeft: nil, auxRight: nil)
        #expect(p == IslandPlacement(hasNotch: false, notchWidth: 0, notchHeight: 0, notchMidX: 720, minWidth: 0))
        let f = IslandGeometry.frame(contentSize: CGSize(width: 72, height: 8), screenFrame: screen,
                                     notchMidX: p.notchMidX, anchor: 36)
        #expect(f == CGRect(x: 684, y: 892, width: 72, height: 8))
    }

    @Test("外接屏两块菜单区挨着、没有缺口：算没刘海")
    func touchingMenuAreasAreNotANotch() {
        let screen = CGRect(x: 1512, y: -87, width: 1920, height: 1080)
        let p = IslandGeometry.placement(
            screenFrame: screen, safeTop: 0,
            auxLeft: CGRect(x: 1512, y: 963, width: 960, height: 30),
            auxRight: CGRect(x: 2472, y: 963, width: 960, height: 30)
        )
        #expect(!p.hasNotch)
        #expect(p.notchWidth == 0 && p.notchHeight == 0)
        #expect(p.notchMidX == screen.midX)
    }

    @Test("有刘海：宽 59、高 40、中心在屏幕正中，岛至少比刘海两边各宽 10")
    func notchIsTheGapBetweenMenuAreas() {
        let p = IslandGeometry.placement(screenFrame: Self.notchScreen, safeTop: 40,
                                         auxLeft: Self.auxLeft, auxRight: Self.auxRight)
        #expect(p.hasNotch)
        #expect(p.notchWidth == 59)
        #expect(p.notchHeight == 40)
        #expect(p.notchMidX == 756)
        #expect(p.minWidth == 59 + IslandGeometry.sideOverhang * 2)
    }

    @Test("有刘海、两头一样长：窗口居中，顶边在屏幕最顶上")
    func symmetricCapsuleSitsOverTheNotch() {
        let f = IslandGeometry.frame(contentSize: CGSize(width: 131, height: 46),
                                     screenFrame: Self.notchScreen, notchMidX: 756, anchor: 65.5)
        #expect(f == CGRect(x: 690.5, y: 947, width: 131, height: 46))
        #expect(f.minX + 65.5 == 756)
        #expect(f.maxY == Self.notchScreen.maxY)
    }

    @Test("窗口一出来先占刘海那么大、正好盖在刘海上；没刘海是一条 72×8 的细条")
    func launchSizeCoversTheNotch() {
        let notched = IslandGeometry.placement(screenFrame: Self.notchScreen, safeTop: 40,
                                               auxLeft: Self.auxLeft, auxRight: Self.auxRight)
        let size = IslandGeometry.launchSize(notched)
        #expect(size == CGSize(width: 59, height: 40))
        let f = IslandGeometry.frame(contentSize: size, screenFrame: Self.notchScreen,
                                     notchMidX: notched.notchMidX, anchor: size.width / 2)
        #expect(f.minX == 726.5 && f.maxX == 785.5)
        #expect(f.maxY == Self.notchScreen.maxY)

        let plain = IslandPlacement(hasNotch: false, notchWidth: 0, notchHeight: 0, notchMidX: 720, minWidth: 0)
        #expect(IslandGeometry.launchSize(plain) == CGSize(width: 72, height: 8))
    }

    @Test("有刘海、右格更长：窗口往右挪，刘海仍落在离左边缘 anchor 的地方")
    func longerRightCellShiftsTheWindow() {
        let anchor: CGFloat = 65.5
        let f = IslandGeometry.frame(contentSize: CGSize(width: 421, height: 46),
                                     screenFrame: Self.notchScreen, notchMidX: 756, anchor: anchor)
        #expect(f.minX == 756 - anchor)
        #expect(f.minX + anchor == 756)
        #expect(f.midX > Self.notchScreen.midX)
    }

    @Test("刘海不在屏幕正中：按刘海中心摆，不按屏幕中线")
    func offCenterNotch() {
        let screen = CGRect(x: 0, y: 0, width: 1000, height: 800)
        let p = IslandGeometry.placement(
            screenFrame: screen, safeTop: 32,
            auxLeft: CGRect(x: 0, y: 768, width: 300, height: 32),
            auxRight: CGRect(x: 360, y: 768, width: 640, height: 32)
        )
        #expect(p.hasNotch)
        #expect(p.notchMidX == 330)
        let f = IslandGeometry.frame(contentSize: CGSize(width: 160, height: 38),
                                     screenFrame: screen, notchMidX: p.notchMidX, anchor: 80)
        #expect(f.minX == 250)
        #expect(f.minX + 80 == 330)
    }

    @Test("窗口比屏幕还宽、或者 anchor 超出窗口：夹回屏幕里，不出屏")
    func clampedToTheScreen() {
        let screen = CGRect(x: 0, y: 0, width: 300, height: 200)
        let wide = IslandGeometry.frame(contentSize: CGSize(width: 500, height: 40),
                                        screenFrame: screen, notchMidX: 150, anchor: 250)
        #expect(wide == CGRect(x: 0, y: 160, width: 300, height: 40))
        let far = IslandGeometry.frame(contentSize: CGSize(width: 100, height: 40),
                                       screenFrame: screen, notchMidX: 150, anchor: 400)
        #expect(far.minX == 50)
        #expect(far.maxX <= screen.maxX)
    }

    @Test("副屏顶边也按那块屏的中线居中")
    func secondaryScreen() {
        let screen = CGRect(x: -1920, y: 0, width: 1920, height: 1080)
        let f = IslandGeometry.frame(contentSize: CGSize(width: 200, height: 36),
                                     screenFrame: screen, notchMidX: screen.midX, anchor: 100)
        #expect(f.midX == screen.midX)
        #expect(f.maxY == screen.maxY)
    }
}
