import Foundation
import Testing
@testable import FleetApp

@Suite("关于面板的版本栏")
struct AboutPanelTests {
    private static let noon: Date = {
        var parts = DateComponents()
        parts.year = 2026
        parts.month = 12
        parts.day = 1
        parts.hour = 12
        parts.timeZone = TimeZone(secondsFromGMT: 0)
        return Calendar(identifier: .gregorian).date(from: parts)!
    }()

    private static var full: [String: Any] { ["CFBundleShortVersionString": "3.2.1", "CFBundleVersion": "123", "FleetCommit": "abc1234"] }
    private static var buildOnly: [String: Any] { ["CFBundleShortVersionString": "3.2.1", "CFBundleVersion": "123"] }
    private static var commitOnly: [String: Any] { ["CFBundleShortVersionString": "3.2.1", "FleetCommit": "abc1234"] }
    private static var bare: [String: Any] { ["CFBundleShortVersionString": "3.2.1"] }

    private static func version(_ info: [String: Any], _ language: String) -> String? {
        AboutPanel.options(info: info, date: noon, language: language)[.applicationVersion] as? String
    }

    @Test("有 build 也有提交号：中文全角括号")
    func buildAndCommitChinese() {
        #expect(Self.version(Self.full, "zh") == "3.2.1（123） · abc1234")
    }

    @Test("有 build 也有提交号：英文半角括号")
    func buildAndCommitEnglish() {
        #expect(Self.version(Self.full, "en") == "3.2.1 (123) · abc1234")
    }

    @Test("只有 build：不留悬空的分隔点（中）")
    func buildOnlyChinese() {
        #expect(Self.version(Self.buildOnly, "zh") == "3.2.1（123）")
    }

    @Test("只有 build：不留悬空的分隔点（英）")
    func buildOnlyEnglish() {
        #expect(Self.version(Self.buildOnly, "en") == "3.2.1 (123)")
    }

    @Test("都没有：只写原版本号，不出空括号，日期照旧（中）")
    func neitherChinese() {
        let options = AboutPanel.options(info: Self.bare, date: Self.noon, language: "zh")
        #expect(options[.applicationVersion] as? String == "3.2.1")
        #expect(options[.version] as? String == "2026年12月1日")
    }

    @Test("都没有：只写原版本号，不出空括号，日期照旧（英）")
    func neitherEnglish() {
        let options = AboutPanel.options(info: Self.bare, date: Self.noon, language: "en")
        #expect(options[.applicationVersion] as? String == "3.2.1")
        #expect(options[.version] as? String == "December 1, 2026")
    }

    @Test("只有提交号时不把它当成构建号")
    func commitOnly() {
        #expect(Self.version(Self.commitOnly, "zh") == "3.2.1 · abc1234")
        #expect(Self.version(Self.commitOnly, "en") == "3.2.1 · abc1234")
    }

    @Test("旧包缺少版本号时不标成新版本")
    func missingVersion() {
        #expect(Self.version(["CFBundleVersion": "123"], "zh") == "123")
        #expect(Self.version([:], "zh") == "开发版")
    }

    @Test("读不到日期：不放 version 键，版本栏照拼")
    func noDate() {
        let options = AboutPanel.options(info: Self.full, date: nil, language: "en")
        #expect(options[.applicationVersion] as? String == "3.2.1 (123) · abc1234")
        #expect(options[.version] == nil)
    }
}
