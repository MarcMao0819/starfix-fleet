import CoreGraphics
import Foundation
import Testing
@testable import FleetCore

@Suite("终端分栏贴在右边")
struct TerminalSplitLayoutTests {
    @Test("宽窗口：网页占 56%，终端贴右，中间留出分隔条")
    func wideWindowPutsTerminalOnTheRight() {
        let frames = TerminalSplitLayout.frames(
            in: CGRect(x: 0, y: 0, width: 1600, height: 640),
            shown: true, thickness: 1, floorWebWidth: true)
        #expect(frames.web == CGRect(x: 0, y: 0, width: 896, height: 640))
        #expect(frames.terminal == CGRect(x: 897, y: 0, width: 703, height: 640))
        #expect(frames.terminal.maxX == 1600)
        #expect(frames.terminal.minX > frames.web.maxX)
    }

    @Test("窄窗口：网页至少留 420，终端仍贴右")
    func narrowWindowKeepsMinimumWebWidth() {
        let frames = TerminalSplitLayout.frames(
            in: CGRect(x: 0, y: 0, width: 720, height: 460),
            shown: true, thickness: 1, floorWebWidth: true)
        #expect(frames.web.width == 420)
        #expect(frames.terminal == CGRect(x: 421, y: 0, width: 299, height: 460))
        #expect(frames.terminal.minX != 0)
    }

    @Test("收起时网页铺满，终端框停在右边而不是原点")
    func hiddenTerminalStaysParkedOnTheRight() {
        let frames = TerminalSplitLayout.frames(
            in: CGRect(x: 0, y: 0, width: 1120, height: 700),
            shown: false, thickness: 1, floorWebWidth: true)
        #expect(frames.web == CGRect(x: 0, y: 0, width: 1120, height: 700))
        #expect(frames.terminal.minX == 628)
        #expect(frames.terminal.width == 492)
        #expect(frames.terminal.minX > 0)
    }

    @Test("从浮层收回时只按 56%，不再抬到 420")
    func returnFromOverlayUsesFractionOnly() {
        let frames = TerminalSplitLayout.frames(
            in: CGRect(x: 0, y: 0, width: 720, height: 460),
            shown: true, thickness: 1, floorWebWidth: false)
        #expect(frames.web.width == 403)
        #expect(frames.terminal.minX == 404)
        #expect(frames.terminal.maxX == 720)
    }

    @Test("分栏不在原点时，两块一起平移")
    func framesFollowBoundsOrigin() {
        let frames = TerminalSplitLayout.frames(
            in: CGRect(x: 8, y: 12, width: 1600, height: 640),
            shown: true, thickness: 1, floorWebWidth: true)
        #expect(frames.web.minX == 8 && frames.web.minY == 12)
        #expect(frames.terminal.minX == 905 && frames.terminal.minY == 12)
    }
}

@Suite("单独终端窗不叠在原点")
struct TerminalWindowPlacementTests {
    @Test("主窗右边有空位就贴在右边")
    func sitsBesideTheMainWindow() {
        let placed = TerminalWindowPlacement.frame(
            beside: CGRect(x: 40, y: 80, width: 500, height: 400),
            visible: CGRect(x: 0, y: 0, width: 1920, height: 1080))
        #expect(placed == CGRect(x: 552, y: 30, width: 760, height: 500))
    }

    @Test("右边放不下就贴到主窗左边")
    func flipsToTheLeftWhenTheRightIsBlocked() {
        let placed = TerminalWindowPlacement.frame(
            beside: CGRect(x: 1400, y: 100, width: 400, height: 500),
            visible: CGRect(x: 0, y: 0, width: 1800, height: 1000))
        #expect(placed == CGRect(x: 628, y: 100, width: 760, height: 500))
    }

    @Test("拆出聊天时两侧都放不下默认宽度，终端缩到较宽的一侧")
    func detachedChatFitsBesideTheLargerMargin() {
        let visible = CGRect(x: -1200, y: 30, width: 1200, height: 800)
        let chat = CGRect(x: -640, y: 200, width: 300, height: 320)
        let placed = TerminalWindowPlacement.frame(beside: chat, visible: visible, fitBeside: true)
        #expect(placed.maxX == chat.minX - 12)
        #expect(placed.minX == visible.minX)
        #expect(visible.contains(placed))
    }

    @Test("两边都不够时收进可见区，不回到屏幕原点")
    func clampsInsideTheVisibleArea() {
        let visible = CGRect(x: 2000, y: 50, width: 800, height: 600)
        let placed = TerminalWindowPlacement.frame(
            beside: CGRect(x: 2100, y: 80, width: 700, height: 500),
            visible: visible)
        #expect(visible.contains(placed))
        #expect(placed.minX != 0 && placed.minY != 0)
        #expect(placed.size == CGSize(width: 760, height: 500))
    }
}
