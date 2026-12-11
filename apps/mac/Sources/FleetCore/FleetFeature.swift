import Foundation

public enum FeatureGroup: CaseIterable, Sendable {
    case windows, composer, info, members, sources, pointer
}

/// Every stored property is one settings row, in display order.
public struct FeatureCatalog: Sendable {
    public let island = FleetFeature("island", .windows, true, "灵动岛", "Dynamic Island", "在屏幕顶部显示舰队动态，可点开答题。", "Show fleet activity and answer questions at the top of the screen.")
    public let buoy = FleetFeature("buoy", .windows, true, "演示浮标", "Demo badge", "演示时显示可随时退出的浮标。", "Show a floating exit button during a demo.")
    public let memberBar = FleetFeature("fleet.drawer.visible", .windows, true, "成员栏", "Member bar", "在屏幕边缘显示成员，与菜单里的开关同步。", "Show members at the screen edge. The menu uses the same setting.")
    public let modules = FleetFeature("modules", .windows, true, "拆出浮块", "Detachable modules", "允许把模块拖到桌面。关闭后全部回到主窗口。", "Drag modules onto the desktop. Turn off to bring them all back.")
    public let keepAwakeOnPower = FleetFeature("keepAwakeOnPower", .windows, true, "接电源时保持不锁屏", "Keep awake on AC power", "Starfix 运行且接入电源时，阻止自动熄屏和锁屏；拔掉电源用电池时自动恢复系统设置。", "Prevent automatic display sleep and screen lock while Starfix is running on AC power. Releases automatically on battery.")
    public let floatingComposer = FleetFeature("floatingComposer", .composer, true, "浮动输入框", "Floating composer", "允许把输入框拖到桌面，关闭时回到主窗口。", "Allow the composer on the desktop. Turn off to bring it back into the window.")
    public let edgeTuck = FleetFeature("edgeTuck", .composer, true, "贴边自动收起", "Auto-hide at the screen edge", "输入框和拆出来的模块贴屏幕边时，闲置 3 秒收进去，鼠标移近时展开", "Hide the composer and detached modules after 3 idle seconds at the screen edge. Move the pointer near the edge to reveal them.")
    public let joinMotion = FleetFeature("joinMotion", .composer, true, "吸附与分开动画", "Animate joining and separating", "浮块靠近或分开时显示拉伸动画。关闭后直接就位。", "Show a stretching animation as modules join or separate. Turn off for immediate placement.")
    public let supplement = FleetFeature("supplement", .composer, true, "题目卡片允许补充", "Add a note to a question", "在题目选项旁显示「我要补充」，可以单独给提问人发话。", "Show an Add a note button beside the choices to message the person who asked.")
    public let dockSettings = FleetFeature("composerAccessory.settings", .composer, true, "输入框显示模型选项", "Model controls in the composer", "在浮动输入框上调整模型和推理强度。", "Show model and reasoning controls on the floating composer.")
    public let dockHandoff = FleetFeature("composerAccessory.handoff", .composer, true, "输入框显示自动交接选项", "Handoff control in the composer", "在浮动输入框上切换当前成员的自动交接。", "Show the selected member’s handoff control on the floating composer.")
    public let dockQuota = FleetFeature("composerAccessory.quota", .composer, true, "显示吸附的额度条", "Show the attached quota strip", "额度条与输入框拼在一起时显示它。", "Show the quota strip when it is attached to the composer.")
    public let dockMembers = FleetFeature("composerAccessory.members", .composer, true, "输入框显示成员栏", "Member bar on the composer", "在浮动输入框旁选择发话对象。", "Choose a recipient beside the floating composer.")
    public let dockQuestions = FleetFeature("composerAccessory.questions", .composer, true, "输入框显示待答题目", "Questions on the composer", "在浮动输入框旁显示待答题目入口。", "Show the list of open questions beside the floating composer.")
    public let replyBubbles = FleetFeature("composerAccessory.bubbles", .composer, true, "回复气泡", "Reply bubbles", "发话后跟踪本次回复，收到后在输入框旁短暂显示。", "Follow replies after sending and briefly show them beside the composer.")
    public let sendPlanes = FleetFeature("sendPlanes", .composer, true, "发送动画（纸飞机）", "Send animation (paper planes)", "发话后用纸飞机显示排队和送达，排队的可以拽回输入框撤回。", "Show queued and delivered messages as paper planes. Drag a queued one back into the composer to withdraw it.")
    public let planeDuels = FleetFeature("planeDuels", .composer, true, "排队飞机互射导弹", "Queued planes trade missiles", "两架以上在排队时互相发导弹。只是动画，不影响排队。", "Queued planes fire missiles at each other. Animation only; the queue is unaffected.")
    public let dockMove = FleetFeature("composerAccessory.move", .composer, true, "输入框显示移动按钮", "Move button on the composer", "在浮动输入框上显示调整布局的按钮。", "Show a layout editing button on the floating composer.")
    public let handoffQuota = FleetFeature("handoffQuota", .members, true, "交接时附上舰队额度", "Include the fleet quota in handoffs", "交接时读取舰队各家订阅的剩余额度和重置日期，附在给接班成员的消息末尾。", "Read each subscription’s remaining quota and reset time, and append them to the handoff message.")
    public let quota = FleetFeature("quota", .info, true, "额度条", "Quota bars", "显示各账号的额度用量，并定时刷新。", "Show account quotas and refresh them periodically.")
    public let tokens = FleetFeature("tokens", .info, true, "词元速率", "Token rate", "显示最近一分钟的词元用量与趋势。", "Show token use over the last minute and its recent trend.")
    public let preview = FleetFeature("preview", .info, true, "终端画面预览", "Terminal preview", "在主窗口读取并显示所选终端的实时画面。", "Read and display the selected iTerm session in the main window.")
    public let memoryPressure = FleetFeature("memoryPressure", .info, true, "内存紧张提醒", "Memory pressure alerts",
        "系统内存紧张时，提示可优先关闭的空闲成员。" + MemoryAdvice.zh,
        "When macOS reports memory pressure, suggest idle members you can close. " + MemoryAdvice.en)
    public let notifications = FleetFeature("notifications", .info, true, "舰队动态提醒", "Fleet notifications", "有人提问、受阻或交回文件时弹出提醒。", "Show a notification when someone asks, gets blocked, or delivers a file.")
    public let messageMotion = FleetFeature("messageMotion", .info, true, "消息到达动画", "Message animations", "新消息到达时，用动画提示消息的位置。", "Animate incoming messages so they are easier to find.")
    public let newHandoff = FleetFeature("newHandoff", .members, false, "新成员默认开启自动交接", "Enable handoff for new members", "新登记的成员默认开启交接，已有成员保留自己的选择。", "Enable handoff when registering a new member. Existing choices are kept.")
    public let cloudConfirm = FleetFeature("cloudConfirm", .members, true, "云端发话前确认", "Confirm cloud messages", "发给云端成员前，先核对接收人和文字。", "Review the recipient and text before sending to a cloud member.")
    public let secretaryCopy = FleetFeature("secretaryCopy", .members, true, "答复时抄送书记", "Copy answers to the secretary", "把给其他成员的答复抄入书记文件，投递失败时再发给书记。", "File a copy of answers to other members and notify the secretary if delivery fails.")
    public let resumeQueue = FleetFeature("resumeQueue", .members, true, "唤醒有排队消息的本地对话", "Wake local conversations with queued messages", "消息排队后，唤醒尚未载入的本地 Codex 桌面对话。", "Resume an unloaded local Codex desktop conversation after a message is queued.")
    public let idlePrompt = FleetFeature("idlePrompt", .info, true, "提醒重开未运行的成员", "Offer to reopen stopped sessions", "打开舰队时检查哪些成员没在运行，并提示重新打开。", "Check for stopped member sessions when opening a fleet and offer to reopen them.")
    public let codexDesktop = FleetFeature("codexDesktop", .sources, true, "Codex 桌面版接入", "Codex desktop access", "读取并显示 Codex 桌面版会话。", "Read and show conversations from Codex desktop.")
    public let cursorDesktop = FleetFeature("cursorDesktop", .sources, true, "Cursor 桌面版只读接入", "Cursor desktop read-only access", "读取并显示 Cursor 桌面版会话。", "Read and show conversations from Cursor desktop.")
    public let geminiDesktop = FleetFeature("geminiDesktop", .sources, true, "Gemini 桌面版接入", "Gemini desktop access", "通过本地 MCP 队列收发并显示 Gemini 桌面版会话。", "Exchange tasks and show conversations from Gemini desktop via local MCP.")
    public let updates = FleetFeature("updates", .sources, true, "自动检查新版", "Check for updates automatically", "定时在局域网查找新版。", "Periodically check the local network for a new release.")
    public let dockDismiss = FleetFeature("dockDismiss", .pointer, true, "点其他应用时收起输入框附件", "Dismiss composer panels when clicking another app", "展开浮动输入框的成员或题目后，点其他应用会收起列表。", "Close an open member or question list when you click in another app.")
    public let islandHover = FleetFeature("islandHover", .pointer, true, "移入灵动岛时展开", "Expand the island on hover", "移入时展开，移出或点到外面时收起。", "Expand on hover and collapse when you leave or click outside.")
    public let railHover = FleetFeature("railHover", .pointer, true, "移到屏幕边缘时展开成员栏", "Expand the member bar on hover", "鼠标靠近时展开，离开时收起。关闭后可点开。", "Open the bar at the screen edge and close it when you leave. You can also click to open.")
    public let railScroll = FleetFeature("railScroll", .pointer, true, "在成员间隙滚动", "Scroll between member buttons", "鼠标停在成员按钮之间也能滚动列表。", "Scroll the list even when the pointer is between member buttons.")
    public let hoverCards = FleetFeature("hoverCards", .pointer, true, "悬停查看成员卡片", "Member cards on hover", "停在成员上时弹出详情卡片。", "Show details when the pointer rests on a member.")
}

public let fleetFeatures = FeatureCatalog()

public struct FleetFeature: CaseIterable, Equatable, Sendable {
    public let rawValue: String
    public let group: FeatureGroup
    public let initial: Bool
    public let zh, en, explanation, detail: String

    fileprivate init(_ id: String, _ group: FeatureGroup, _ initial: Bool,
                     _ zh: String, _ en: String, _ explanation: String, _ detail: String) {
        rawValue = id
        self.group = group
        self.initial = initial
        self.zh = zh
        self.en = en
        self.explanation = explanation
        self.detail = detail
    }

    // Enumerate the typed catalog once. Adding a row also registers its UI and bridge value.
    public static let allCases = Mirror(reflecting: fleetFeatures).children.compactMap { $0.value as? Self }

    public var key: String { rawValue.contains(".") ? rawValue : "fleet.feature." + rawValue }

    public func enabled(in defaults: UserDefaults) -> Bool {
        defaults.object(forKey: key) as? Bool ?? initial
    }

    public func set(_ enabled: Bool, in defaults: UserDefaults) {
        defaults.set(enabled, forKey: key)
        // The board and the member CLI also consume these preferences.
        defaults.synchronize()
    }
}

public enum FeaturePreferences {
    // Smoke and unit-test runs also get an isolated suite so they never touch live preferences.
    public static let suite: String? = {
        let info = ProcessInfo.processInfo
        if let name = info.environment["FLEET_PREFERENCES_SUITE"], !name.isEmpty {
            return "org.multi-agent-commander.fleet.preview." + name
        }
        if CommandLine.arguments.contains("--smoke")
            || info.environment["XCTestConfigurationFilePath"] != nil
            || info.processName.contains("testing-helper")
            || info.processName.contains("PackageTests") {
            return "fleet.smoke.\(UUID().uuidString)"
        }
        return nil
    }()
    public static var preferences: DisplayPreferences {
        guard let suite else { return DisplayPreferences(.standard) }
        return DisplayPreferences(UserDefaults(suiteName: suite)!)
    }
}

/// Which members the universal context steward may manage. Missing, unknown or wrongly typed values read as off.
public enum StewardScope: String, CaseIterable, Sendable {
    case off
    case nonClaudeOnly = "non-claude-only"
    case all

    public static let key = "fleet.feature.universalSteward"

    public static func read(in defaults: UserDefaults) -> StewardScope {
        guard let raw = defaults.object(forKey: key) as? String else { return .off }
        return StewardScope(rawValue: raw) ?? .off
    }

    public func set(in defaults: UserDefaults) {
        defaults.set(rawValue, forKey: Self.key)
        // The board steward reads this preference again on every pass.
        defaults.synchronize()
    }
}

/// Quota alert preferences. The board reads the same keys through `fleet_features` (`fleet.feature.quotaAlert.*`).
/// A missing key means the default, so nothing is written until the user changes a value.
public enum QuotaAlertSettings {
    public static let enabledKey = "fleet.feature.quotaAlert.enabled"
    public static let pushKey = "fleet.feature.quotaAlert.push"

    /// The two alert windows and their level lists.
    public enum Span: String, CaseIterable, Sendable {
        case short, week

        public var key: String { "fleet.feature.quotaAlert." + rawValue }
        public var defaultLevels: String { self == .short ? "80,90,95" : "85,95" }
    }

    /// `auto` yields to the secretary's quota watch while its heartbeat is fresh; `off` never notifies.
    public enum Push: String, CaseIterable, Sendable {
        case auto, off
    }

    public enum LevelError: Error, Equatable, Sendable {
        case empty, notInteger, outOfRange, notAscending, duplicate
    }

    public static func enabled(in defaults: UserDefaults) -> Bool {
        defaults.object(forKey: enabledKey) as? Bool ?? true
    }

    public static func setEnabled(_ enabled: Bool, in defaults: UserDefaults) {
        defaults.set(enabled, forKey: enabledKey)
        defaults.synchronize()
    }

    /// Unknown or wrongly typed values read as `auto`, matching the board.
    public static func push(in defaults: UserDefaults) -> Push {
        (defaults.object(forKey: pushKey) as? String).flatMap(Push.init(rawValue:)) ?? .auto
    }

    public static func setPush(_ push: Push, in defaults: UserDefaults) {
        defaults.set(push.rawValue, forKey: pushKey)
        defaults.synchronize()
    }

    /// The stored list, or the default when the key is missing or holds an invalid list.
    public static func levels(_ span: Span, in defaults: UserDefaults) -> String {
        guard let raw = defaults.object(forKey: span.key) as? String, case .success(let text) = normalize(raw) else {
            return span.defaultLevels
        }
        return text
    }

    /// Validates `text` and saves its canonical form. An invalid list is not saved; an unchanged one is not written.
    @discardableResult
    public static func setLevels(_ text: String, for span: Span, in defaults: UserDefaults) throws(LevelError) -> String {
        let canonical = try normalize(text).get()
        if canonical != levels(span, in: defaults) {
            defaults.set(canonical, forKey: span.key)
            defaults.synchronize()
        }
        return canonical
    }

    /// Whole numbers from 1 to 100, strictly ascending, separated by commas (ASCII or full-width).
    /// Returns the canonical form without spaces, such as `80,90,95`.
    public static func normalize(_ text: String) -> Result<String, LevelError> {
        let parts = text.split(omittingEmptySubsequences: false) { $0 == "," || $0 == "，" }
            .map { $0.trimmingCharacters(in: .whitespaces) }
        if parts.allSatisfy(\.isEmpty) { return .failure(.empty) }
        var values: [Int] = []
        for part in parts {
            guard !part.isEmpty, part.allSatisfy({ $0.isASCII && $0.isNumber }), let value = Int(part) else {
                return .failure(.notInteger)
            }
            guard (1...100).contains(value) else { return .failure(.outOfRange) }
            if values.contains(value) { return .failure(.duplicate) }
            if let last = values.last, value < last { return .failure(.notAscending) }
            values.append(value)
        }
        return .success(values.map(String.init).joined(separator: ","))
    }
}
