import CoreGraphics
import Foundation
import Testing
@testable import FleetCore

@Suite("成员抽屉吸边计算")
struct DrawerGeometryTests {
    private let metrics = DrawerMetrics(tabWidth: 14, fullWidth: 258)
    // 一块可见区域：左下角 (0, 40)，宽 1440、高 820（下面让出程序坞）。
    private let visible = CGRect(x: 0, y: 40, width: 1440, height: 820)

    @Test("默认贴右边、竖着居中")
    func defaultFrameIsRightCentered() {
        let f = DrawerGeometry.defaultFrame(height: 300, metrics: metrics, in: visible)
        #expect(f == CGRect(x: 1440 - 258, y: 40 + (820 - 300) / 2, width: 258, height: 300))
    }

    @Test("松手在左半边吸到左边，上下位置跟手")
    func snapToLeft() {
        let drop = CGRect(x: 300, y: 500, width: 258, height: 300)
        let r = DrawerGeometry.snap(dropFrame: drop, metrics: metrics, in: visible)
        #expect(r.side == .left)
        #expect(r.frame == CGRect(x: 0, y: 500, width: 258, height: 300))
    }

    @Test("松手在右半边吸到右边")
    func snapToRight() {
        let drop = CGRect(x: 900, y: 200, width: 258, height: 300)
        let r = DrawerGeometry.snap(dropFrame: drop, metrics: metrics, in: visible)
        #expect(r.side == .right)
        #expect(r.frame == CGRect(x: 1440 - 258, y: 200, width: 258, height: 300))
    }

    @Test("拖出屏幕上下沿时夹回屏内")
    func snapClampsVertically() {
        let above = DrawerGeometry.snap(dropFrame: CGRect(x: 1200, y: 800, width: 258, height: 300),
                                        metrics: metrics, in: visible)
        #expect(above.frame.maxY == visible.maxY)
        let below = DrawerGeometry.snap(dropFrame: CGRect(x: 10, y: -120, width: 258, height: 300),
                                        metrics: metrics, in: visible)
        #expect(below.frame.minY == visible.minY)
        #expect(below.side == .left)
    }

    @Test("在副屏（原点为负）上也按那块屏的中线判边")
    func snapOnSecondaryScreen() {
        let secondary = CGRect(x: -1920, y: 0, width: 1920, height: 1050)
        let r = DrawerGeometry.snap(dropFrame: CGRect(x: -700, y: 300, width: 258, height: 300),
                                    metrics: metrics, in: secondary)
        #expect(r.side == .right)
        #expect(r.frame.maxX == secondary.maxX)
    }

    @Test("缩回：滑动终点只露拉手，缩完窗口只剩拉手宽")
    func collapseFrames() {
        let slidRight = DrawerGeometry.slidFrame(side: .right, y: 300, height: 300, metrics: metrics, in: visible)
        #expect(slidRight.minX == visible.maxX - 14)
        #expect(slidRight.width == 258)
        let slidLeft = DrawerGeometry.slidFrame(side: .left, y: 300, height: 300, metrics: metrics, in: visible)
        #expect(slidLeft.maxX == visible.minX + 14)

        let collapsedRight = DrawerGeometry.collapsedFrame(side: .right, y: 300, height: 300, metrics: metrics, in: visible)
        #expect(collapsedRight == CGRect(x: 1440 - 14, y: 300, width: 14, height: 300))
        let collapsedLeft = DrawerGeometry.collapsedFrame(side: .left, y: 300, height: 300, metrics: metrics, in: visible)
        #expect(collapsedLeft == CGRect(x: 0, y: 300, width: 14, height: 300))
    }

    @Test("比屏幕还高时贴顶")
    func tallerThanScreen() {
        let y = DrawerGeometry.clampY(0, height: 1000, in: visible)
        #expect(y + 1000 == visible.maxY)
    }

    @Test("抽屉最多长到可见区域那么高，网页报再多也夹回去")
    func heightFitsVisibleArea() {
        #expect(DrawerGeometry.maxHeight(in: visible) == 820)
        #expect(DrawerGeometry.fittedHeight(1368, in: visible) == 820)
        #expect(DrawerGeometry.fittedHeight(304, in: visible) == 304)
        #expect(DrawerGeometry.fittedHeight(0, in: visible) == 0)
        // 带小数的屏高向下取整，窗口不比可见区域多出零点几像素。
        #expect(DrawerGeometry.maxHeight(in: CGRect(x: 0, y: 0, width: 1440, height: 800.6)) == 800)
    }
}
