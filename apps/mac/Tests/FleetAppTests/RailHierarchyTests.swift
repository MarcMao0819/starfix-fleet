import AppKit
import FleetCore
import Testing
@testable import FleetApp

@Suite @MainActor
struct RailHierarchyTests {
    let captain = RailMember(key: "cap", name: "Captain", isCaptain: true)
    let deputy = RailMember(key: "dep", name: "Deputy", isCaptain: true, isDeputy: true, captainKey: "cap")
    let direct = RailMember(key: "direct", name: "Direct", isCaptain: false, captainKey: "cap")
    let crew = RailMember(key: "crew", name: "Crew", isCaptain: false, captainKey: "dep")

    @Test func mixedRosterStepsInwardFromEitherEdge() {
        let engine = RailEngine(side: .left)
        engine.setMembers([captain, deputy, crew, direct])
        #expect(engine.rows.map(\.depth) == [0, 1, 2, 1])
        #expect(engine.rows.map(\.height) == [40, 36, 32, 32])
        engine.syncSidebar(engine.rows.map { row in
            ["key": row.id, "lead": row.member.isCaptain, "open": true, "visible": true]
        })
        #expect(engine.rows.map(\.disclosure) == [true, true, nil, nil])
        for side in [DrawerSide.left, .right] {
            engine.setSide(side)
            let offsets = engine.rows.map { row in
                let x = row.originX(in: 500, side: side, itemWidth: row.width)
                return side == .left ? x : 500 - (x + row.width)
            }
            #expect(offsets == [8, 40, 72, 40])
        }
        let moved = RailMember(key: crew.key, name: crew.name, isCaptain: false, captainKey: captain.key)
        engine.setMembers([captain, deputy, moved, direct])
        #expect(engine.rows.map(\.depth) == [0, 1, 1, 1])
    }

    @Test func verticalDockReservesRoomForTheDeepestRow() {
        let bar = DockedMemberBar()
        let rows: [[String:Any]] = [["key":"cap", "name":"Captain"], ["key":"crew", "name":"Crew"]]
        bar.setRows(rows)
        let original = bar.preferredWidth
        #expect(original == 168)
        bar.setRows([rows[0], ["key":"crew", "name":"Crew", "depth":2]])
        #expect(bar.preferredWidth == original + 64)
        bar.setRows(rows)
        #expect(bar.preferredWidth == original)
    }

    @Test func legacyPillsKeepOriginalWidthOrderAndArrowPolicy() {
        let engine = RailEngine(side: .right)
        engine.setMembers([captain, direct])
        engine.syncSidebar([["key":"cap", "lead":true, "open":true, "visible":true],
                            ["key":"direct", "visible":true]])
        #expect(engine.rows.map(\.id) == ["cap", "direct"])
        #expect(engine.rows.allSatisfy { $0.depth == 0 && $0.indent == 0 && $0.disclosure == nil })
        #expect(engine.rows.map(\.height) == [40, 32])
        func width(_ name: String, _ size: CGFloat, _ weight: NSFont.Weight) -> CGFloat {
            ceil((name as NSString).size(withAttributes: [.font: NSFont.systemFont(ofSize: size, weight: weight)]).width)
        }
        let widths = [61 + width(captain.name, 13, .semibold), 48 + width(direct.name, 12, .medium)]
        #expect(engine.rows.map(\.width) == widths)
        #expect(engine.railWidth == ceil(max(120, widths.max()!) * DockLayout.magnification) + 26)
    }
    @Test func standaloneAndUnassignedRowsReflectSidebarGroups() throws {
        let secretary = RailMember(key: "sec", name: "Desk", isCaptain: true, isSecretary: true)
        let orphan = RailMember(key: "orphan", name: "Orphan", isCaptain: true, isDeputy: true)
        let worker = RailMember(key: "a", name: "A", isCaptain: false, captainKey: "orphan", status: .asking, askCount: 2)
        let engine = RailEngine(side: .left)
        engine.setMembers([secretary, orphan, worker])
        engine.syncSidebar([["key":"sec", "visible":true, "lead":true, "expandable":false, "open":false],
                            ["key":"@unassigned","name":"Unassigned","groupOnly":true,"visible":true,"lead":true,"open":false]])
        #expect(engine.rows.first?.disclosure == nil)
        let group = try #require(engine.rows.last)
        #expect(group.look.mark == "·")
        #expect(group.look.neutral)
        #expect(group.need == .asking)
        #expect(group.askCount == 2)
    }

}
