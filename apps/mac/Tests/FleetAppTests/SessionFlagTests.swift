import Foundation
import XCTest
@testable import FleetApp
@testable import FleetCore

final class SessionFlagTests: XCTestCase {
    private var suiteName: String!
    private var defaults: UserDefaults!

    override func setUp() {
        super.setUp()
        suiteName = "fleet.test.sessionflag.\(UUID().uuidString)"
        defaults = UserDefaults(suiteName: suiteName)!
    }

    override func tearDown() {
        defaults.removePersistentDomain(forName: suiteName)
        defaults = nil
        suiteName = nil
        super.tearDown()
    }

    func testSessionFlagSideDefaultsAndChoiceApply() {
        let prefs = DisplayPreferences(defaults)
        XCTAssertEqual(prefs.sessionFlagSide, .right)
        XCTAssertTrue(DisplayChoice.sessionFlagSide(.right).selected(in: prefs))
        XCTAssertFalse(DisplayChoice.sessionFlagSide(.left).selected(in: prefs))

        DisplayChoice.sessionFlagSide(.left).apply(to: prefs)
        XCTAssertEqual(prefs.sessionFlagSide, .left)
        XCTAssertTrue(DisplayChoice.sessionFlagSide(.left).selected(in: prefs))

        DisplayChoice.sessionFlagSide(.off).apply(to: prefs)
        XCTAssertEqual(prefs.sessionFlagSide, .off)
        XCTAssertTrue(DisplayChoice.sessionFlagSide(.off).selected(in: prefs))
    }

    @MainActor
    func testSessionFlagChoiceTitlesBilingual() {
        XCTAssertEqual(DisplayChoice.sessionFlagSide(.right).title("zh"), "右侧（默认）")
        XCTAssertEqual(DisplayChoice.sessionFlagSide(.left).title("zh"), "左侧")
        XCTAssertEqual(DisplayChoice.sessionFlagSide(.off).title("zh"), "关闭")
        XCTAssertEqual(DisplayChoice.sessionFlagSide(.right).title("en"), "Right (Default)")
        XCTAssertEqual(DisplayChoice.sessionFlagSide(.left).title("en"), "Left")
        XCTAssertEqual(DisplayChoice.sessionFlagSide(.off).title("en"), "Off")
    }

    func testChatSessionFlagWebLogicInJSC() throws {
        let root = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent()
            .deletingLastPathComponent()
            .deletingLastPathComponent()
            .appendingPathComponent("Sources/FleetApp/Resources/web")
        let chatPath = root.appendingPathComponent("chat.js").path
        let timePath = root.appendingPathComponent("time-dividers.js").path
        let chatCSS = try String(contentsOf: root.appendingPathComponent("chat.css"), encoding: .utf8)
        let layoutCSS = try String(contentsOf: root.appendingPathComponent("module-layout.css"), encoding: .utf8)

        XCTAssertTrue(chatCSS.contains(".chat-sticky-summary"))
        XCTAssertTrue(chatCSS.contains(".chat-session-flag"))
        XCTAssertTrue(chatCSS.contains(".chat-transcript[data-flag-side=\"left\"]"))
        XCTAssertTrue(layoutCSS.contains(".member-collapsed #memberTranscript .chat-sticky-anchor"))
        XCTAssertTrue(layoutCSS.contains(".member-collapsed #memberTranscript .chat-flag-anchor"))

        let chatSrc = try String(contentsOfFile: chatPath, encoding: .utf8)
            .replacingOccurrences(of: "import './time-dividers.js';", with: "")
            .replacingOccurrences(of: "export const ", with: "const ")
            .replacingOccurrences(of: "export function ", with: "function ")
            // `export { name, ... };` lists (ROOMBUBBLE added one) are a syntax error in a classic script.
            .replacingOccurrences(of: #"\nexport \{[^}]*\};?"#, with: "\n", options: .regularExpression)
        let timeSrc = try String(contentsOfFile: timePath, encoding: .utf8)

        let script = """
        var window = globalThis;
        \(timeSrc)
        \(chatSrc)
        function assert(cond, msg) { if (!cond) throw new Error(msg); }

        assert(normalizeSessionFlagSide('left') === 'left', 'left');
        assert(normalizeSessionFlagSide('off') === 'off', 'off');
        assert(normalizeSessionFlagSide('unknown') === 'right', 'default right');

        const h = extractReplySummary('## 透明区域滚轮穿透根因定位\\n这里是一段详细说明。', 'zh');
        assert(h.source === 'heading' && !h.needsAsync && h.text === '透明区域滚轮穿透根因定位', 'heading extract: ' + JSON.stringify(h));

        const lead = extractReplySummary('**核心结论：缓存命中率达到 99%**\\n更多细节如下。', 'zh');
        assert(lead.source === 'lead' && !lead.needsAsync && lead.text.indexOf('核心结论') === 0, 'lead extract');

        const shortR = extractReplySummary('已完成修复并通过测试。', 'zh');
        assert(shortR.source === 'short' && !shortR.needsAsync, 'short reply');

        const longBody = '我刚刚连续回放了大量流式增量帧并排查了滚动条在高频刷新下的锚点计算问题。' +
          '经过进一步核对发现问题出在代码块折行撑开高度之前触发了两次底端吸附判定导致用户上滑时被拉回底部。' +
          '把高度同步合并到单次动画帧之后五百帧连续回放完全稳定无抖动，同时保留了历史回看时的顶部摘要吸顶行为与侧边刻度精准定位能力。';
        const longR = extractReplySummary(longBody, 'zh');
        assert(longR.source === 'fallback' && longR.needsAsync && longR.text.length > 0, 'long fallback');

        const fenced = extractReplySummary('```markdown\\n# not-a-heading\\n```\\n## 真正的标题\\n正文', 'zh');
        assert(fenced.source === 'heading' && fenced.text === '真正的标题', 'ignore fenced heading');

        print('SESSION_FLAG_JSC_OK');
        """

        let tmp = FileManager.default.temporaryDirectory.appendingPathComponent("session-flag-test-\(UUID().uuidString).js")
        try script.write(to: tmp, atomically: true, encoding: .utf8)
        defer { try? FileManager.default.removeItem(at: tmp) }

        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: "/System/Library/Frameworks/JavaScriptCore.framework/Versions/A/Helpers/jsc")
        proc.arguments = [tmp.path]
        let out = Pipe()
        let err = Pipe()
        proc.standardOutput = out
        proc.standardError = err
        try proc.run()
        proc.waitUntilExit()
        let stdout = String(data: out.fileHandleForReading.readDataToEndOfFile(), encoding: .utf8) ?? ""
        let stderr = String(data: err.fileHandleForReading.readDataToEndOfFile(), encoding: .utf8) ?? ""
        XCTAssertEqual(proc.terminationStatus, 0, "JSC failed: \(stderr)")
        XCTAssertTrue(stdout.contains("SESSION_FLAG_JSC_OK"), "Unexpected output: \(stdout)")
    }

    func testCurrentTaskExcludesHandoffInJSC() throws {
        let root = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent()
            .deletingLastPathComponent()
            .deletingLastPathComponent()
            .appendingPathComponent("Sources/FleetApp/Resources/web")
        let memberChatSrc = try String(contentsOf: root.appendingPathComponent("member-chat.js"), encoding: .utf8)
        let clientChatCSS = try String(contentsOf: root.appendingPathComponent("client-chat.css"), encoding: .utf8)
        let layoutCSS = try String(contentsOf: root.appendingPathComponent("module-layout.css"), encoding: .utf8)

        XCTAssertTrue(clientChatCSS.contains(".member-task-strip"))
        XCTAssertTrue(layoutCSS.contains("#memberTask, #desktopMemberTask"))

        let script = """
        var window = globalThis;
        \(memberChatSrc)
        function assert(cond, msg) { if (!cond) throw new Error(msg); }
        const MC = window.MemberChat;

        assert(MC.isHandoffMessage('交接程序（自动消息，照做即可）：本会话上下文已用 88%，到交接线了。'), 'steward handoff');
        assert(MC.isHandoffMessage('交接程序催一次（自动消息）：交接卡手写段还没见更新'), 'steward nudge');
        assert(MC.isHandoffMessage('HANDOFF-READY'), 'handoff ready');
        assert(MC.isHandoffMessage('TAKEOVER-DONE'), 'takeover done');
        assert(MC.isHandoffMessage('/clear'), 'slash clear');
        assert(MC.isHandoffMessage('/compact'), 'slash compact');
        assert(!MC.isHandoffMessage('帮我修复外置浮窗滚轮穿透问题'), 'real task');

        const msgs = [
          { id: '1', role: 'user', type: 'text', text: '修复外置聊天浮窗滚轮穿透问题并补回归测试' },
          { id: '2', role: 'assistant', type: 'text', text: '正在排查中' },
          { id: '3', role: 'user', type: 'text', text: '交接程序（自动消息，照做即可）：本会话上下文已用 86%，请现在把交接卡手写段定稿' },
          { id: '4', type: 'notice', kind: 'segment', text: '从这里起是新的一段对话' },
          { id: '5', role: 'user', type: 'text', text: '交接程序（自动消息，照做即可）：你是「舰员甲」。上一会话上下文到线，已写好交接卡并清了会话。先完整读旧卡' },
        ];
        const fromChat = MC.resolveCurrentTask({ key: 'crew-a', name: '舰员甲', board: {}, messages: msgs, working: true, lang: 'zh' });
        assert(fromChat && fromChat.source === 'chat' && fromChat.active === true && fromChat.label === '当前任务', 'chat active');
        assert(fromChat.text.indexOf('修复外置聊天浮窗滚轮穿透问题') === 0, 'cross-segment task: ' + JSON.stringify(fromChat));

        const idleChat = MC.resolveCurrentTask({ key: 'crew-a', name: '舰员甲', board: {}, messages: msgs, working: false, lang: 'en' });
        assert(idleChat && idleChat.active === false && idleChat.label === 'Last task', 'idle en');

        const board = {
          crew: [{ role: '舰员甲', task_id: 'example-task', task_title: '统一 Session Flag 交互', status: '施工中' }],
          matters: { lines: [{ member: 'crew-a', items: [{ id: 'M-1', title: '事项标题', active: true }] }] },
        };
        const fromBoard = MC.resolveCurrentTask({ key: 'crew-a', name: '舰员甲', board, messages: msgs, working: true, lang: 'zh' });
        assert(fromBoard && fromBoard.source === 'board' && fromBoard.badge === 'example-task' && fromBoard.text === '统一 Session Flag 交互', 'board priority');

        const onlyHandoff = MC.resolveCurrentTask({
          key: 'crew-b', name: '舰员乙', board: {},
          messages: [{ id: '9', role: 'user', type: 'text', text: '交接程序（自动消息，照做即可）：先完整读旧卡' }],
          working: true, lang: 'zh',
        });
        assert(onlyHandoff === null, 'only handoff must be null');

        print('CURRENT_TASK_JSC_OK');
        """

        let tmp = FileManager.default.temporaryDirectory.appendingPathComponent("current-task-test-\(UUID().uuidString).js")
        try script.write(to: tmp, atomically: true, encoding: .utf8)
        defer { try? FileManager.default.removeItem(at: tmp) }

        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: "/System/Library/Frameworks/JavaScriptCore.framework/Versions/A/Helpers/jsc")
        proc.arguments = [tmp.path]
        let out = Pipe()
        let err = Pipe()
        proc.standardOutput = out
        proc.standardError = err
        try proc.run()
        proc.waitUntilExit()
        let stdout = String(data: out.fileHandleForReading.readDataToEndOfFile(), encoding: .utf8) ?? ""
        let stderr = String(data: err.fileHandleForReading.readDataToEndOfFile(), encoding: .utf8) ?? ""
        XCTAssertEqual(proc.terminationStatus, 0, "JSC failed: \(stderr)")
        XCTAssertTrue(stdout.contains("CURRENT_TASK_JSC_OK"), "Unexpected output: \(stdout)")
    }
}
