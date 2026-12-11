import FleetCore
import Testing
@testable import FleetApp

// 名册和实际在跑的对不上时，成员栏悬停卡和头像图标按实际在跑的画。
@Suite @MainActor
struct VendorLiveHintTests {
    private func member(_ live: String, basis: String, display: String = "Claude") -> RailMember {
        RailMember(key: "cap", name: "甲舰长", vendor: "Claude", displayVendor: display, isCaptain: true,
                   vendorLive: live, vendorBasis: basis)
    }

    @Test("提示文案中英各一句；一致、basis=roster、名册没写都是空串")
    func hintCopy() {
        let swapped = member("agy", basis: "live")
        #expect(swapped.vendorHint(lang: "zh") == "名册写的是 Claude，实际在跑 agy")
        #expect(swapped.vendorHint(lang: "en") == "Roster says Claude, actually running agy")
        #expect(member("Claude", basis: "live").vendorHint(lang: "zh") == "")
        #expect(member("MiniMax", basis: "live", display: "MiniMax M2.5").vendorHint(lang: "zh") == "")
        #expect(member("agy", basis: "roster").vendorHint(lang: "zh") == "")
        #expect(member("agy", basis: "live", display: "").vendorHint(lang: "zh") == "")
        #expect(member("", basis: "live").vendorHint(lang: "en") == "")
    }

    @Test("头像图标按 shownVendor 选：名册 Claude 实跑 agy 画 agy；basis=roster 还是 claude")
    func lookFollowsShownVendor() {
        let swapped = member("agy", basis: "live")
        let looks = MemberLook.table(for: [swapped])
        #expect(looks["cap"]?.icon == "agy")
        #expect(swapped.displayVendor == "Claude", "名册值没动")
        let roster = MemberLook.table(for: [member("agy", basis: "roster")])
        #expect(roster["cap"]?.icon == "claude")
    }
}
