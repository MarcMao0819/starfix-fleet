import Foundation
import Testing
@testable import FleetCore

final class DisplayPreferencesTests {
    private let suite: String
    private let values: UserDefaults
    private let p: DisplayPreferences
    private let left = RailDisplay(frame: CGRect(x: 0, y: 0, width: 800, height: 600),
                                   visible: CGRect(x: 0, y: 0, width: 800, height: 560), id: "internal")
    private let right = RailDisplay(frame: CGRect(x: 800, y: -100, width: 1000, height: 800),
                                    visible: CGRect(x: 800, y: -100, width: 1000, height: 770), id: "external")

    init() {
        suite = "fleet.tests.\(UUID().uuidString)"
        values = UserDefaults(suiteName: suite)!
        p = DisplayPreferences(values)
    }
    deinit { values.removePersistentDomain(forName: suite) }

    @Test func testLegacyDefaultsAndLegacyKeys() {
        #expect(p.visible)
        #expect(p.locked)
        #expect(p.side == .right)
        #expect(p.screen == nil)
        #expect(p.topOffset == nil)
        #expect(p.island == .auto)
        #expect(p.style == .wings)
        #expect((values.persistentDomain(forName: suite) ?? [:]).isEmpty)
        values.set("left", forKey: "fleet.drawer.side")
        values.set("off", forKey: "fleet.island.mode")
        values.set("drop", forKey: "fleet.island.compact")
        #expect(DisplayChoice.side(.left).selected(in: p))
        #expect(DisplayChoice.island(.off).selected(in: p))
        #expect(DisplayChoice.compact.selected(in: p))
    }

    @Test func testSelectingDockShowsTheBarAndPersistsDestination() {
        p.setVisible(false)
        DisplayChoice.island(.off).apply(to: p)
        let reopened = DisplayPreferences(UserDefaults(suiteName: suite)!)
        #expect(reopened.visible)
        #expect(DisplayChoice.island(.off).selected(in: reopened))
        #expect(!DisplayChoice.island(.on).selected(in: reopened))
        DisplayChoice.island(.on).apply(to: reopened)
        #expect(p.island == .on)
    }

    @Test func testLockedDropDoesNotWrite() {
        p.drop(at: CGPoint(x: 100, y: 260), topGap: 12, among: [left, right])
        #expect((values.persistentDomain(forName: suite) ?? [:]).isEmpty)
    }

    @Test func testDropAcrossDisplaysAndExactlyAtSeam() {
        p.setLocked(false)
        for (x, screen, side) in [(20, left, DrawerSide.left), (780, left, .right),
                                  (800, right, .left), (830, right, .left), (1780, right, .right)] {
            p.drop(at: CGPoint(x: x, y: 280), topGap: 12, among: [left, right])
            let reopened = DisplayPreferences(UserDefaults(suiteName: suite)!)
            #expect(reopened.screen == screen.id)
            #expect(reopened.side == side)
            #expect(reopened.topOffset == screen.visible.maxY - 292)
        }
    }

    @Test func testDisconnectReconnectAndReorderedList() {
        p.setScreen(left.id)
        func host(_ list: [RailDisplay]) -> RailDisplay? {
            RailPlacement.host(among: list, side: p.side, preferred: p.screen)
        }
        #expect(host([right, left]) == left)
        #expect(host([right]) == right)
        #expect(p.screen == left.id)
        #expect(host([left, right]) == left)
    }

    @Test func testClampingAndLegacyCenter() {
        func frame(_ offset: CGFloat?) -> CGRect {
            RailPlacement.windowFrame(width: 80, height: 200, visible: left.visible, side: .right, topOffset: offset)
        }
        #expect(frame(nil).midY == left.visible.midY)
        #expect(frame(-80).maxY == left.visible.maxY)
        #expect(frame(90).maxY == left.visible.maxY - 90)
        #expect(frame(900).minY == left.visible.minY)
    }

    @Test func testSharedSelectionAfterMenuSettingsAndReset() {
        let other = DisplayPreferences(UserDefaults(suiteName: suite)!)
        for choice: DisplayChoice in [.locked, .visible, .compact] {
            let before = choice.selected(in: other)
            choice.apply(to: p)
            #expect(choice.selected(in: other) == !before)
        }
        DisplayChoice.island(.on).apply(to: other)
        #expect(DisplayChoice.island(.on).selected(in: p))
        #expect(!DisplayChoice.island(.auto).selected(in: p))
        p.drop(at: CGPoint(x: 815, y: 290), topGap: 12, among: [left, right])
        #expect(DisplayChoice.screen(right.id).selected(in: other))
        DisplayChoice.reset.apply(to: other)
        #expect(DisplayChoice.screen(nil).selected(in: p))
        #expect(DisplayChoice.side(.right).selected(in: p))
        #expect(p.topOffset == nil)
        #expect(!p.locked)
        #expect(!p.visible)
    }
}
