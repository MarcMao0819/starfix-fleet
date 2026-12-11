import Foundation
import Testing
@testable import FleetCore

// 成员原地换了 Agent／模型，成员栏和灵动岛要显示实际在跑的。
@Suite("成员实际在跑的厂商")
struct VendorLiveTests {
    private func roster() -> FleetTable {
        func member(_ key: String, _ name: String, vendor: String, role: Member.Role, display: String? = nil) -> Member {
            Member(key: key, name: name, vendor: vendor, displayVendor: display, role: role, captain: role == .crew ? "cap" : nil, backend: "iterm")
        }
        return FleetTable(members: [
            member("cap", "甲舰长", vendor: "Claude", role: .captain),
            member("swapped", "乙", vendor: "Claude", role: .crew),
            member("same", "丙", vendor: "Claude", role: .crew),
            member("fallback", "丁", vendor: "Claude", role: .crew),
            member("legacy", "戊", vendor: "Claude", role: .crew),
            member("minimax", "己", vendor: "codex", role: .crew, display: "MiniMax M2.5"),
            member("empty", "庚", vendor: "", role: .crew),
        ])
    }

    private func board() throws -> Data {
        try JSONSerialization.data(withJSONObject: [
            "crew": [], "questions": [],
            "members": [
                ["key": "cap", "vendor_basis": "live", "vendor_live": "agy", "model_live": "gemini-3"],
                ["key": "swapped", "vendor_basis": "live", "vendor_live": "agy", "model_live": ""],
                ["key": "same", "vendor_basis": "live", "vendor_live": "Claude", "model_live": ""],
                ["key": "fallback", "vendor_basis": "live", "vendor_live": "", "model_live": ""],
                ["key": "legacy", "live": "idle"],
                ["key": "minimax", "vendor_basis": "live", "vendor_live": "MiniMax", "model_live": "M2.5"],
                ["key": "empty", "vendor_basis": "live", "vendor_live": "agy"],
            ],
        ])
    }

    @Test("看板行的三个字段解到成员上；旧看板没有的照旧")
    func decodesLiveFields() throws {
        let state = FleetSnapshot.build(table: roster(), board: try board(), usage: nil, liveTmux: nil, lang: "zh")
        let swapped = try #require(state.member("swapped"))
        #expect(swapped.vendorLive == "agy")
        #expect(swapped.modelLive == "")
        #expect(swapped.vendorBasis == "live")
        #expect(swapped.vendor == "Claude", "名册值原样留着")
        #expect(swapped.displayVendor == "Claude")
        let legacy = try #require(state.member("legacy"))
        #expect(legacy.vendorLive == "")
        #expect(legacy.modelLive == "")
        #expect(legacy.vendorBasis == "")
        let cap = try #require(state.member("cap"))
        #expect(cap.modelLive == "gemini-3")
    }

    @Test("读数使用看板声明的三个实时厂商字段")
    func fieldNames() {
        #expect(LiveFields.vendor == "vendor_live")
        #expect(LiveFields.model == "model_live")
        #expect(LiveFields.basis == "vendor_basis")
    }

    @Test("显示优先级：basis=live 用 vendor_live；basis=roster、字段缺失、live 为空都照名册")
    func shownVendorPriority() throws {
        let state = FleetSnapshot.build(table: roster(), board: try board(), usage: nil, liveTmux: nil, lang: "zh")
        #expect(state.member("swapped")?.shownVendor == "agy")
        #expect(state.member("same")?.shownVendor == "Claude")
        #expect(state.member("fallback")?.shownVendor == "Claude", "basis=live 但 vendor_live 空：照旧")
        #expect(state.member("legacy")?.shownVendor == "Claude", "旧看板：照旧")
        #expect(state.member("minimax")?.shownVendor == "MiniMax")
        let rosterBoard = try JSONSerialization.data(withJSONObject: [
            "members": [["key": "swapped", "vendor_basis": "roster", "vendor_live": "agy", "model_live": "gemini"]],
        ])
        let rosterState = FleetSnapshot.build(table: roster(), board: rosterBoard, usage: nil, liveTmux: nil, lang: "zh")
        #expect(rosterState.member("swapped")?.vendorBasis == "roster")
        #expect(rosterState.member("swapped")?.vendorLive == "agy", "解是解了，只是不用")
        #expect(rosterState.member("swapped")?.shownVendor == "Claude")
        #expect(rosterState.member("swapped")?.shownModel == "")
        let noBoard = FleetSnapshot.build(table: roster(), board: nil, usage: nil, liveTmux: nil, lang: "zh")
        #expect(noBoard.member("swapped")?.shownVendor == "Claude")
        #expect(noBoard.member("swapped")?.vendorMismatch == nil)
    }

    @Test("不一致：厂商不同才提；同家族（MiniMax M2.5 对 MiniMax）、basis=roster、名册没写都不提")
    func mismatch() throws {
        let state = FleetSnapshot.build(table: roster(), board: try board(), usage: nil, liveTmux: nil, lang: "zh")
        let swapped = try #require(state.member("swapped"))
        #expect(swapped.vendorMismatch?.roster == "Claude")
        #expect(swapped.vendorMismatch?.live == "agy")
        #expect(state.member("same")?.vendorMismatch == nil)
        #expect(state.member("minimax")?.vendorMismatch == nil, "MiniMax M2.5 和 MiniMax 是一家的")
        #expect(state.member("fallback")?.vendorMismatch == nil)
        #expect(state.member("legacy")?.vendorMismatch == nil)
        #expect(state.member("empty")?.vendorMismatch == nil, "名册没写厂商，没有「名册写的是 X」可说")
        let codexLive = RailMember(key: "x", name: "x", vendor: "codex", displayVendor: "MiniMax M2.5", isCaptain: false,
                                   vendorLive: "Codex", vendorBasis: "live")
        #expect(codexLive.vendorMismatch?.roster == "MiniMax M2.5")
        #expect(codexLive.vendorMismatch?.live == "Codex")
        let custom = RailMember(key: "y", name: "y", vendor: "Codex", displayVendor: "Codex（custom）", isCaptain: false,
                                vendorLive: "codex", vendorBasis: "live")
        #expect(custom.vendorMismatch == nil)
        #expect(custom.shownVendor == "codex")
        #expect(RailMember.vendorFamily("  GLM 5.4 ") == "glm")
        #expect(RailMember.vendorFamily("cursor-agent") == "cursor", "后端补签点名的别名")
        #expect(RailMember.vendorFamily("Cursor") == "cursor")
        let cursor = RailMember(key: "z", name: "z", vendor: "cursor-agent", isCaptain: false, vendorLive: "Cursor", vendorBasis: "live")
        #expect(cursor.vendorMismatch == nil)
        #expect(RailMember.vendorFamily("Gemini 桌面版") == "gemini")
    }

    @Test("模型名同法：basis=live 写 model_live，否则空")
    func shownModel() throws {
        let state = FleetSnapshot.build(table: roster(), board: try board(), usage: nil, liveTmux: nil, lang: "zh")
        #expect(state.member("cap")?.shownModel == "gemini-3")
        #expect(state.member("swapped")?.shownModel == "", "读不出给空串就是空")
        #expect(state.member("legacy")?.shownModel == "")
    }

    @Test("后端补签①：比较按厂商别名归一，Claude/claude、Cursor/cursor-agent 不误报；真不同才提")
    func aliasNormalization() {
        for (roster, live) in [("Claude", "claude"), ("claude", "Claude"), ("Cursor", "cursor-agent"), ("cursor-agent", "Cursor"), ("Gemini 桌面版", "Gemini")] {
            let member = RailMember(key: "z", name: "z", vendor: roster, isCaptain: false, vendorLive: live, vendorBasis: "live")
            #expect(member.vendorMismatch == nil, "\(roster) 对 \(live) 是一家")
        }
        let real = RailMember(key: "z", name: "z", vendor: "Claude", isCaptain: false, vendorLive: "codex", vendorBasis: "live")
        #expect(real.vendorMismatch?.roster == "Claude")
        #expect(real.vendorMismatch?.live == "codex")
    }

    @Test("后端补签②「跨厂商不借用旧模型」：换了厂商且 model_live 空，模型就是空，不拿名册的")
    func crossVendorModel() throws {
        let state = FleetSnapshot.build(table: roster(), board: try board(), usage: nil, liveTmux: nil, lang: "zh")
        #expect(state.member("swapped")?.shownVendor == "agy")
        #expect(state.member("swapped")?.shownModel == "", "名册 Claude 的模型不借给 agy")
        #expect(state.member("same")?.shownModel == "", "同一家但 live 没给模型：原生没有名册模型可沿用，也是空")
        #expect(state.member("cap")?.shownModel == "gemini-3", "live 给了模型就用 live 的")
        let legacy = try JSONSerialization.data(withJSONObject: ["crew": [], "questions": [], "members": [["key": "swapped", "live": "idle"]]])
        let old = FleetSnapshot.build(table: roster(), board: legacy, usage: nil, liveTmux: nil, lang: "zh")
        #expect(old.member("swapped")?.shownModel == "" && old.member("swapped")?.shownVendor == "Claude")
    }

    @Test("名册 Claude／opus、实跑 agy、model_live 空 → 模型空，不显示 opus；同一家才给模型")
    func bu1NoOpusForOtherVendor() throws {
        // 原生名册（FleetTable.Member）没有 model 字段，modelLive 只从看板行取，没有名册模型可借——这条把规则钉住。
        let state = FleetSnapshot.build(table: roster(), board: try board(), usage: nil, liveTmux: nil, lang: "zh")
        let swapped = state.member("swapped")   // 名册 Claude，实跑 agy，model_live ""
        #expect(swapped?.shownVendor == "agy")
        #expect(swapped?.shownModel == "", "opus 不会冒出来")
        #expect(swapped?.vendorMismatch?.live == "agy")
        #expect(state.member("cap")?.shownModel == "gemini-3", "同一位名册 Claude、实跑 agy：live 给了模型就用 live 的")
        let rosterBasis = try JSONSerialization.data(withJSONObject: ["crew": [], "questions": [],
            "members": [["key": "swapped", "vendor_basis": "roster", "vendor_live": "agy", "model_live": ""]]])
        let old = FleetSnapshot.build(table: roster(), board: rosterBasis, usage: nil, liveTmux: nil, lang: "zh")
        #expect(old.member("swapped")?.shownVendor == "Claude" && old.member("swapped")?.shownModel == "")
    }

    @Test("GLM／MiniMax 展示名各自独立：照写自己的名字，两家之间对不上才提")
    func glmMiniMaxNames() {
        let glm = RailMember(key: "z", name: "z", vendor: "GLM", isCaptain: false, vendorLive: "GLM", vendorBasis: "live")
        #expect(glm.shownVendor == "GLM" && glm.vendorMismatch == nil)
        let minimax = RailMember(key: "z", name: "z", vendor: "GLM 5.4", displayVendor: "GLM 5.4", isCaptain: false, vendorLive: "MiniMax", vendorBasis: "live")
        #expect(minimax.shownVendor == "MiniMax")
        #expect(minimax.vendorMismatch?.roster == "GLM 5.4" && minimax.vendorMismatch?.live == "MiniMax")
        #expect(RailMember.vendorFamily("GLM 5.4") == "glm")
    }
}
