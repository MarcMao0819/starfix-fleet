import AppKit
import Foundation
import Testing
import FleetCore
@testable import FleetApp

@Suite("更新日志", .serialized) @MainActor
struct ChangelogTests {
    @Test("包里的日志能解析，build 唯一且降序，中英条数都合规")
    func bundledFileIsWellFormed() throws {
        let data = try changelogSourceData()
        let log = try #require(Changelog.parse(data))
        let problems = log.problems()
        #expect(problems.isEmpty, "\(problems)")
        let builds = log.entries.map(\.build)
        #expect(Set(builds).count == builds.count)
        #expect(zip(builds, builds.dropFirst()).allSatisfy { $0 > $1 })
        #expect(builds.contains(1060) && builds.contains(1056) && builds.contains(1012))
        let wheel = try #require(log.entries.first { $0.build == 1060 })
        #expect(wheel.zh == [
            "tmux 终端里用滚轮或触控板双指可以往上翻历史了，滚到底自动回到输入；不再翻成输入框的历史记录。",
            "终端被藏起或被盖住时，滚轮不再被它吞掉。",
        ])
        #expect(wheel.en == [
            "In tmux terminals, the mouse wheel and two-finger scrolling now page back through history and return to input at the bottom, instead of cycling through input history.",
            "A hidden or covered terminal no longer swallows scroll events.",
        ])
        let light = try #require(log.entries.first { $0.build == 1056 })
        #expect(light.zh == [
            "右上角终端区改为固定浅色，不再忽黑忽白。",
            "舰长聊天栏不再显示交接之前很久的发送失败记录。",
            "副舰长忙时发出的小飞机，按实际排队情况落地，不再一直绕圈。",
            "外置浮窗里点「看终端」「看日报」、成员操作、远程主机，都就地打开，不再把主窗口拉出来。",
            "欢迎窗、空闲成员窗、启动检查窗的按钮不再被裁掉，语言切换跟着变。",
            "外置对话里显示成员实际在用的厂商。",
            "浅色外观下欢迎卡不再发黑。",
            "拖文件到悬浮球更稳；拖到不能放附件的页面会提示。",
            "收起外置成员抽屉时，额度、座位、规矩几条一起收起；额度告警阈值可以用中文逗号。",
            "把成员迁进 tmux 时，不再被 Claude 的后台进程误拦。",
            "名册、会话记录、额度的读取更快。",
        ])
        #expect(light.en == [
            "The terminal area at the top right now stays light instead of flickering between dark and light.",
            "The captain chat no longer shows old failed sends from before a handoff.",
            "Paper planes sent while a deputy is busy now land according to the real queue instead of circling.",
            "In floating windows, View Terminal, View Report, member actions and remote hosts open in place without pulling up the main window.",
            "Buttons in the welcome, idle members and startup check windows are no longer clipped and follow the language setting.",
            "Detached chats show the vendor the member is actually running.",
            "The welcome card no longer turns dark in light appearance.",
            "Dropping files on the floating orb is more reliable, with a notice when the current page cannot take attachments.",
            "Collapsing the floating member drawer also hides the quota, seat and rules strips; quota alert thresholds accept Chinese commas.",
            "Moving a member into tmux is no longer blocked by Claude background processes.",
            "Faster loading of the roster, transcripts and quota.",
        ])
        let quota = try #require(log.entries.first { $0.build == 1012 })
        #expect(quota.zh == [
            "额度告警：顶栏额度旁打点并显示「额度告警 N」，浮层里写清重置时间、已触顶或临近上限。",
            "成员卡和左栏标出额度告警的成员。",
            "名册里的厂商名不再被改坏（GLM、MiniMax 等保持原样）。",
        ])
        #expect(quota.en == [
            "Quota alerts: the quota badge in the top bar shows a dot and \"Quota alerts N\"; the popover shows reset times and whether a limit is reached or close.",
            "Member cards and the sidebar mark members with quota alerts.",
            "Vendor names in the roster are no longer altered (GLM, MiniMax and others stay as written).",
        ])
    }

    @Test("坏正文解析不了")
    func badBodyDoesNotParse() {
        #expect(Changelog.parse(Data("{".utf8)) == nil)
        #expect(Changelog.parse(Data("[]".utf8)) == nil)
        #expect(Changelog.parse(Data(#"{"entries":{}}"#.utf8)) == nil)
    }

    @Test("build 是字符串就解析不了")
    func stringBuildDoesNotParse() {
        let raw = #"{"entries":[{"build":"1060","zh":["甲"],"en":["A"]}]}"#
        #expect(Changelog.parse(Data(raw.utf8)) == nil)
    }

    @Test("中英条数不等算格式问题")
    func unequalLanguagesAreAProblem() throws {
        let raw = #"{"entries":[{"build":2,"zh":["甲","乙"],"en":["A"]}]}"#
        let log = try #require(Changelog.parse(Data(raw.utf8)))
        #expect(log.problems().contains { $0.contains("中英条数") })
    }

    @Test("空数组算没有条目")
    func emptyEntriesAreAProblem() throws {
        let log = try #require(Changelog.parse(Data(#"{"entries":[]}"#.utf8)))
        #expect(log.problems() == ["没有条目"])
    }

    @Test("测试进程里没有包内日志，取不到就当没有")
    func missingBundleIsEmpty() {
        #expect(Changelog.bundled() == nil)
    }

    @Test("本机 1012、远端 1056 只列 1056 的前 8 条，并写出还有 3 条")
    func notesBetweenLocalAndRemote() throws {
        let log = try #require(Changelog.parse(try changelogSourceData()))
        let newest = try #require(log.entries.first { $0.build == 1056 })
        let zh = log.visibleNotes(local: 1012, remote: 1056, language: "zh")
        #expect(zh.lines == Array(newest.zh.prefix(8)))
        #expect(zh.more == 3)
        #expect(!zh.lines.joined().contains("额度告警"))
        let en = log.visibleNotes(local: 1012, remote: 1056, language: "en")
        #expect(en.lines == Array(newest.en.prefix(8)))
        #expect(en.more == 3)
        let same = log.visibleNotes(local: 1056, remote: 1056, language: "zh")
        #expect(same == .none)
    }

    @Test("确认框同时留下版本详情和日志，日志可选中但不能改")
    func confirmKeepsTheVersionMenuAndTheNotes() {
        let copy = UpdateCopy.available(language: "zh", builtAt: "1999-01-02T03:04:00+0800", mark: "abc")
        let alert = UpdateController.makeConfirmAlert(copy: copy, language: "zh", notes: ChangelogNotes(lines: ["第一条"], more: 3))
        let accessory = alert.accessoryView
        let fields = textFields(in: accessory)
        #expect(fields.contains { $0.stringValue.contains("第一条") && !$0.isEditable && $0.isSelectable })
        #expect(fields.contains { $0.stringValue == "还有 3 条，见更新日志" })
        #expect(popups(in: accessory).contains { $0.itemTitles.first == "版本详情" })
        #expect(alert.messageText == "有可用更新")
    }

    @Test("更新日志窗口按版本分段，文字可选中，不摆到前面")
    func releaseNotesStayOffscreen() throws {
        let log = try #require(Changelog.parse(try changelogSourceData()))
        let info = ["CFBundleShortVersionString": "4.5.6", "CFBundleVersion": "3141"]
        let window = ReleaseNotesWindow.make(language: "en", changelog: log, info: info)
        defer { window.close() }
        #expect(window.isVisible == false)
        let view = try #require(textView(in: window.contentView))
        #expect(view.string.hasPrefix("Starfix 4.5.6 (3141)\n"))
        #expect(view.isEditable == false)
        #expect(view.isSelectable == true)
        #expect(view.string.contains("1056\n"))
        #expect(view.string.contains("1012\n"))
        #expect(!view.string.contains("·"))
        #expect(view.string.contains("The terminal area at the top right"))
        #expect(!view.string.contains("右上角终端区"))
    }

    @Test("更新日志顶部显示当前版本和构建号，首条构建号相同时不重复")
    func currentBuildHeading() throws {
        let info = ["CFBundleShortVersionString": "4.5.6", "CFBundleVersion": "7"]
        let log = Changelog(entries: [.init(build: 7, zh: ["本次更新"], en: ["Changes"])])
        let window = ReleaseNotesWindow.make(language: "zh", changelog: log, info: info)
        defer { window.close() }
        let view = try #require(textView(in: window.contentView))
        #expect(view.string == "Starfix 4.5.6（7）\n\n• 本次更新")
    }

    private func textFields(in view: NSView?) -> [NSTextField] {
        guard let view else { return [] }
        var found = view.subviews.flatMap { textFields(in: $0) }
        if let field = view as? NSTextField { found.append(field) }
        return found
    }

    private func popups(in view: NSView?) -> [NSPopUpButton] {
        guard let view else { return [] }
        var found = view.subviews.flatMap { popups(in: $0) }
        if let popup = view as? NSPopUpButton { found.append(popup) }
        return found
    }

    private func textView(in view: NSView?) -> NSTextView? {
        guard let view else { return nil }
        if let text = view as? NSTextView { return text }
        for child in view.subviews {
            if let found = textView(in: child) { return found }
        }
        return (view as? NSScrollView)?.documentView as? NSTextView
    }

}

func changelogSourceData() throws -> Data {
    let here = URL(fileURLWithPath: #filePath)
    let url = here
        .deletingLastPathComponent()
        .deletingLastPathComponent()
        .deletingLastPathComponent()
        .appendingPathComponent("Sources/FleetApp/Resources/changelog.json")
    return try Data(contentsOf: url)
}
