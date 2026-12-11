import AppKit
import FleetCore
import Foundation
import Testing
@testable import FleetApp

struct ClaudeSeatTests {
    @MainActor @Test func dockShowsReportedSeatAndOmitsLegacySeat() {
        let bar = DockedMemberBar(frame: .zero)
        bar.setRows([["key":"main", "name":"Lead", "vendor":"Claude", "seatLabel":"Seat 2"],
                     ["key":"legacy", "name":"Crew", "vendor":"Claude"]])
        #expect(bar.toolTips["main"] == "Lead · Claude · Seat 2")
        #expect(bar.toolTips["legacy"] == "Crew · Claude")
    }

    @Test func hoverCardReadsOnlyReportedClaudeSeats() throws {
        let roster = ["main", "pro", "unknown", "legacy", "other"].map {
            Member(key: $0, name: $0, vendor: $0 == "other" ? "Codex" : "Claude", backend: "tmux")
        }
        let board = Data("""
        {"members":[{"key":"main","vendor":"claude","seat":"main"},
        {"key":"pro","vendor":"Claude","seat":"pro"},{"key":"unknown","vendor":"claude","seat":null},
        {"key":"legacy","vendor":"claude"},{"key":"other","vendor":"codex","seat":"main"}]}
        """.utf8)
        for (lang, labels) in [("zh", ["主号", "2 号", "待核实"]), ("en", ["Main", "Seat 2", "Unverified"])] {
            let state = FleetSnapshot.build(table: FleetTable(members: roster), board: board, usage: nil, liveTmux: nil, lang: lang)
            #expect(roster.map { state.member($0.key)?.seatLabel } == labels.map(Optional.some) + [nil, nil])
        }
    }

    @MainActor @Test func liveVendorSwitchHidesStaleClaudeSeatAndUsesFullDockTooltip() throws {
        let roster = [
            Member(key: "swappedOut", name: "甲", vendor: "Claude", backend: "tmux"),
            Member(key: "swappedIn", name: "乙", vendor: "Codex", backend: "tmux"),
        ]
        let board = Data("""
        {"members":[
          {"key":"swappedOut","vendor":"Claude","seat":"pro","vendor_basis":"live","vendor_live":"Codex"},
          {"key":"swappedIn","vendor":"Codex","seat":"main","vendor_basis":"live","vendor_live":"Claude"}
        ]}
        """.utf8)
        let state = FleetSnapshot.build(table: FleetTable(members: roster), board: board, usage: nil, liveTmux: nil, lang: "zh")
        #expect(state.member("swappedOut")?.seatLabel == nil)
        #expect(state.member("swappedIn")?.seatLabel == "主号")

        let bar = DockedMemberBar(frame: .zero)
        bar.setRows([["key": "swappedOut", "name": "甲", "vendor": "Codex", "title": "甲 · Codex · 名册写的是 Claude，实际在跑 Codex"]])
        #expect(bar.toolTips["swappedOut"] == "甲 · Codex · 名册写的是 Claude，实际在跑 Codex")
    }
}
