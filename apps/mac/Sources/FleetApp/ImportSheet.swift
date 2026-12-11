import AppKit
import FleetCore
import UniformTypeIdentifiers

@MainActor
final class ImportSheet: OnboardingPanel, NSTableViewDataSource, NSTableViewDelegate, NSSearchFieldDelegate {
    private static var active: ImportSheet?

    static func present(from parent: NSWindow?, env: FleetEnv, onDone: @escaping () -> Void) {
        guard active == nil else { return }
        let sheet = ImportSheet(env: env, onDone: onDone)
        active = sheet
        sheet.onClose = {
            sheet.cancelSecretaryWait()
            active = nil
        }
        sheet.show(from: parent)
        sheet.refreshSessions()
    }

    static func presentForInitialization(
        from parent: NSWindow?,
        env: FleetEnv,
        secretary: Member,
        days: Int = FleetInitialization.defaultScanDays,
        onDone: @escaping () -> Void
    ) {
        guard active == nil else { return }
        let sheet = ImportSheet(env: env, onDone: onDone, initSecretary: secretary, defaultDays: days)
        active = sheet
        sheet.onClose = {
            sheet.cancelSecretaryWait()
            active = nil
        }
        sheet.show(from: parent)
        sheet.refreshSessions()
    }

    private enum ListRow {
        case folder(String, [String])
        case session(String)
    }

    private enum Outcome {
        case waiting, running(String), result(String)
        @MainActor var label: String {
            switch self {
            case .waiting: FormCopy.text("等待导入")
            case let .running(message): FormCopy.text("正在%@…", message)
            case let .result(message): message
            }
        }
    }

    private let env: FleetEnv
    private let importer: SessionImport
    private let onDone: () -> Void
    private let initSecretary: Member?
    private let days: NSTextField
    private let search = NSSearchField()
    private let vendor = NSPopUpButton()
    private let vendors = [("", FormCopy.text("全部程序")), ("claude", "Claude"), ("codex", "Codex"), ("glm", "GLM"), ("minimax", "MiniMax"),
                           ("cursor-agent", FormCopy.text("Cursor 命令行")),
                           ("agy", "agy"), ("opencode", "OpenCode")] +
        (fleetFeatures.codexDesktop.enabled ? [("codex-desktop", FormCopy.text("Codex 桌面版"))] : []) +
        (fleetFeatures.cursorDesktop.enabled ? [("cursor-desktop", FormCopy.text("Cursor 桌面版"))] : []) +
        (fleetFeatures.geminiDesktop.enabled ? [("gemini-desktop", FormCopy.text("Gemini 桌面版"))] : [])
    private var vendorIDs: [String] { vendors.map { $0.0 } }
    private let source = NSTextField(wrappingLabelWithString: FormCopy.text("你最近的会话"))
    private let status = NSTextField(wrappingLabelWithString: "")
    private let listing = NSTableView()
    private lazy var load = button(FormCopy.text("查一下"), #selector(refreshSessions))
    private lazy var refreshClosed = button(FormCopy.text("我关好了，再查一下"), #selector(refreshSessions))
    private lazy var link = button(FormCopy.text("查找 iTerm2 标签"), #selector(linkTabs))
    private lazy var chooseFile = button(FormCopy.text("从清单文件导入…"), #selector(pickTable))
    private lazy var back = button(FormCopy.text("看最近的会话"), #selector(recent))
    private lazy var skipWaitButton = button(FormCopy.text("跳过等待，直接手动勾选"), #selector(skipSecretaryWait))
    private lazy var askSecretaryButton = button(FormCopy.text("重新请书记分析"), #selector(requestSecretaryPlan))
    private lazy var applyButton = button(FormCopy.text("导入"), #selector(beginApply))
    private lazy var closeButton = button(FormCopy.text("取消"), #selector(closeForm))
    private var order: [String] = []
    private var drafts: [String: SessionImportDraft] = [:]
    private var rows: [ListRow] = []
    private var captains: [Member] = []
    private var deputies: [Member] = []
    private var secretaries: [Member] = []
    private var tableFile: URL?
    private var busy = false
    private var finished = false
    private var waitingForSecretary = false
    private var initRequestID: String?
    private var initReasons: [String: String] = [:]
    private var initSummary: String?
    private var initWaitTask: Task<Void, Never>?
    private var hasRequestedInitialPlan = false
    private var outcomes: [String: Outcome] = [:]
    private var currentScanMessage = ""
    private let timeFormatter: RelativeDateTimeFormatter = {
        let formatter = RelativeDateTimeFormatter()
        formatter.locale = Locale(identifier: FormCopy.language)
        formatter.unitsStyle = .full
        return formatter
    }()

    private init(env: FleetEnv, onDone: @escaping () -> Void, initSecretary: Member? = nil, defaultDays: Int = 7) {
        self.env = env
        self.importer = SessionImport(env)
        self.onDone = onDone
        self.initSecretary = initSecretary
        self.days = NSTextField(string: String(defaultDays))
        let windowTitle = initSecretary != nil ? FormCopy.text("舰队初始化") : FormCopy.text("导入舰队")
        super.init(title: windowTitle, size: NSSize(width: 900, height: 710))
        window?.minSize = NSSize(width: 810, height: 520)
        source.font = .systemFont(ofSize: 17, weight: .semibold)
        if let initSecretary {
            source.stringValue = FormCopy.text("舰队初始化 · 书记「%@」梳理中", initSecretary.name)
        }
        add(source)
        add(note(initSecretary != nil
            ? FormCopy.text("书记会自动分析最近 %@ 天的本地会话，区分舰长与舰员并填入建议。你可以自由增删勾选或改角色后再建立。", String(defaultDays))
            : FormCopy.text("选出你想继续的旧对话。展开后可以给它改名，设成舰长或舰员。")))
        days.widthAnchor.constraint(equalToConstant: 46).isActive = true
        days.setAccessibilityLabel(FormCopy.text("扫描最近几天"))
        days.toolTip = FormCopy.text("默认找近 %@ 天有过活动的对话。改完点「查一下」。", String(defaultDays))
        days.target = self
        days.action = #selector(refreshSessions)
        search.placeholderString = FormCopy.text("搜标题、名字或工作文件夹")
        search.toolTip = FormCopy.text("留空时显示当前筛选下的全部会话。")
        search.delegate = self
        search.target = self
        search.action = #selector(filter)
        vendor.addItems(withTitles: vendors.map { $0.1 })
        vendor.toolTip = FormCopy.text("选一个程序就只看它的历史，默认显示全部。")
        vendor.target = self
        vendor.action = #selector(filter)
        let filters = NSStackView(views: [NSTextField(labelWithString: FormCopy.text("近")), days,
                                          NSTextField(labelWithString: FormCopy.text("天")), load, search, vendor])
        filters.spacing = 8
        add(filters)
        let tools = NSStackView(views: [chooseFile, back, link, refreshClosed, skipWaitButton, askSecretaryButton])
        tools.spacing = 8
        add(tools, fill: false)
        add(note(FormCopy.text("可以读取 Claude Code、Codex、Cursor、agy 和 OpenCode 的本地记录。Cursor 桌面版对话可以只读登记。")))

        let column = NSTableColumn(identifier: .init("session"))
        column.resizingMask = .autoresizingMask
        listing.addTableColumn(column)
        listing.columnAutoresizingStyle = .uniformColumnAutoresizingStyle
        listing.headerView = nil
        listing.delegate = self
        listing.dataSource = self
        listing.selectionHighlightStyle = .none
        listing.intercellSpacing = NSSize(width: 0, height: 1)
        listing.usesAlternatingRowBackgroundColors = true
        let tableScroll = NSScrollView()
        tableScroll.documentView = listing
        tableScroll.hasVerticalScroller = true
        tableScroll.borderType = .bezelBorder
        tableScroll.heightAnchor.constraint(equalToConstant: 375).isActive = true
        add(tableScroll)
        add(status)
        let actions = NSStackView(views: [closeButton, applyButton])
        applyButton.keyEquivalent = "\r"
        add(actions, fill: false)
        updateControls()
    }

    func controlTextDidChange(_ notification: Notification) {
        if notification.object as? NSSearchField === search { filter() }
        if !busy, let field = notification.object as? NSTextField, let id = field.identifier?.rawValue,
           drafts[id] != nil {
            drafts[id]?.name = field.stringValue
            updateControls()
        }
    }

    @objc private func filter() {
        let query = search.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        let selectedVendor = vendorIDs[max(0, vendor.indexOfSelectedItem)]
        let matching = order.filter { id in
            guard let draft = drafts[id] else { return false }
            let session = draft.session
            if finished { return outcomes[id] != nil }
            if !selectedVendor.isEmpty && session.filterVendor != selectedVendor { return false }
            let text = [session.title, session.cwd, draft.name, session.displayVendor].compactMap { $0 }.joined(separator: " ")
            return query.isEmpty || text.localizedStandardContains(query)
        }
        let groups = Dictionary(grouping: matching) { drafts[$0]?.session.cwd ?? FormCopy.text("工作文件夹未知") }
        rows = groups.keys.sorted { $0.localizedStandardCompare($1) == .orderedAscending }.flatMap { folder in
            let ids = groups[folder] ?? []
            return [.folder(folder, ids)] + ids.map(ListRow.session)
        }
        listing.reloadData()
        updateControls()
    }

    @objc private func recent() {
        guard !busy else { return }
        tableFile = nil
        refreshSessions()
    }

    @objc private func linkTabs() {
        guard !busy else { return }
        refreshSessions()
    }

    @objc private func pickTable() {
        guard let window, !busy else { return }
        let dialog = NSOpenPanel()
        dialog.allowedContentTypes = [.json]
        dialog.allowsMultipleSelection = false
        dialog.prompt = FormCopy.text("读取清单")
        dialog.beginSheetModal(for: window) { [weak self] response in
            guard response == .OK, let self, let url = dialog.url else { return }
            if tableFile != url { drafts.removeAll() }
            tableFile = url
            refreshSessions()
        }
    }

    @objc private func refreshSessions() {
        guard !busy, !finished else { return }
        guard tableFile != nil || Int(days.stringValue).map({ (1...3650).contains($0) }) == true else {
            status.stringValue = FormCopy.text("请输入 1 到 3650 之间的天数，例如 7。")
            return
        }
        busy = true
        updateControls()
        listing.reloadData()
        status.stringValue = FormCopy.text("正在检查本地会话和 iTerm2 标签…")
        Task {
            defer { busy = false; filter(); updateControls() }
            do {
                async let loaded = FleetMembers(env).list()
                let found = try await importer.scan(days: Int(days.stringValue) ?? 7, table: tableFile,
                                                    linkITerm: true)
                let table = try await loaded
                deputies = table.members.filter { $0.role == .deputy }
                captains = table.captains
                secretaries = table.secretaries
                let joined = Set(table.members.compactMap { $0.iterm?.lowercased() })
                var next: [String: SessionImportDraft] = [:]
                var ids: [String] = []
                for session in found where next[session.id] == nil {
                    var draft = drafts[session.id] ?? SessionImportDraft(session, joined: joined)
                    draft.session = session
                    if !session.availableActions.contains(draft.action) {
                        draft.action = session.availableActions.first ?? .wait
                    }
                    next[session.id] = draft
                    ids.append(session.id)
                }
                drafts = next
                order = ids
                source.stringValue = tableFile.map { FormCopy.text("清单 · %@", String($0.lastPathComponent)) }
                    ?? (initSecretary != nil ? FormCopy.text("舰队初始化 · 最近 %@ 天", days.stringValue) : FormCopy.text("你最近的会话"))
                currentScanMessage = found.isEmpty
                    ? FormCopy.text("这次没找到会话。可以扩大天数，或确认对话是在这台电脑开的。")
                    : FormCopy.text("找到 %@ 段会话。没有勾选的会话保持原样。", String(found.count))
                if let secretary = initSecretary, !hasRequestedInitialPlan, tableFile == nil {
                    hasRequestedInitialPlan = true
                    startSecretaryAnalysis(secretary: secretary)
                }
            } catch {
                drafts.removeAll()
                order.removeAll()
                currentScanMessage = FormCopy.text("暂时读不到会话。%@", error.localizedDescription)
            }
        }
    }

    private func cancelSecretaryWait() {
        initWaitTask?.cancel()
        initWaitTask = nil
        waitingForSecretary = false
    }

    @objc private func skipSecretaryWait() {
        cancelSecretaryWait()
        currentScanMessage = FormCopy.text("已跳过等待，可以直接手动勾选要建立的舰长和舰员。")
        updateControls()
    }

    @objc private func requestSecretaryPlan() {
        guard let secretary = initSecretary, !busy, !finished else { return }
        startSecretaryAnalysis(secretary: secretary)
    }

    private func startSecretaryAnalysis(secretary: Member) {
        cancelSecretaryWait()
        let sessions = order.compactMap { drafts[$0]?.session }
        let importableCount = sessions.filter { !$0.availableActions.isEmpty }.count
        guard importableCount > 0 else {
            currentScanMessage = FormCopy.text("最近 %@ 天没有可导入的历史会话。可以扩大天数后再查。", days.stringValue)
            updateControls()
            return
        }
        let requestID = UUID().uuidString.lowercased()
        initRequestID = requestID
        let scanDays = Int(days.stringValue) ?? FleetInitialization.defaultScanDays
        let candidatesURL: URL
        do {
            candidatesURL = try FleetInitialization.writeCandidates(
                sessions,
                existingLeads: secretaries + captains + deputies,
                days: scanDays,
                requestID: requestID,
                in: env.fleetHome
            )
        } catch {
            currentScanMessage = FormCopy.text("没能写入候选会话清单：%@", error.localizedDescription)
            updateControls()
            return
        }
        let planURL = FleetInitialization.planURL(in: env.fleetHome)
        let prompt = FleetInitialization.prompt(
            secretaryName: secretary.name,
            candidatesURL: candidatesURL,
            planURL: planURL,
            requestID: requestID,
            candidateCount: importableCount,
            days: scanDays,
            language: FormCopy.language
        )
        waitingForSecretary = true
        currentScanMessage = FormCopy.text("正在把 %@ 段候选会话交给书记「%@」分类…", String(importableCount), secretary.name)
        updateControls()

        initWaitTask = Task { @MainActor [weak self] in
            guard let self else { return }
            let delivery = await Delivery.send(self.env, to: secretary, text: prompt)
            guard !Task.isCancelled else { return }
            guard delivery == .delivered || delivery.isQueued else {
                self.waitingForSecretary = false
                self.currentScanMessage = FormCopy.text("未能自动发给书记「%@」，你可以直接手动勾选，或点「重新请书记分析」。", secretary.name)
                self.updateControls()
                return
            }
            self.currentScanMessage = FormCopy.text("已请书记「%@」梳理最近 %@ 天的 %@ 段会话，正在等待分类建议…", secretary.name, String(scanDays), String(importableCount))
            self.updateControls()
            for _ in 0..<180 {
                try? await Task.sleep(for: .seconds(1))
                guard !Task.isCancelled else { return }
                if let plan = FleetInitialization.readPlan(from: planURL, expectedRequestID: requestID) {
                    try? FileManager.default.removeItem(at: planURL)
                    self.applySecretaryPlan(plan, secretary: secretary)
                    return
                }
            }
            self.waitingForSecretary = false
            self.currentScanMessage = FormCopy.text("书记暂时还没有返回分类方案。你可以直接手动勾选，或点「重新请书记分析」。")
            self.updateControls()
        }
    }

    private func applySecretaryPlan(_ plan: FleetInitPlan, secretary: Member) {
        cancelSecretaryWait()
        let summary = FleetInitialization.applyPlan(
            plan,
            to: &drafts,
            existingLeads: secretaries + captains + deputies,
            secretaryKey: secretary.key
        )
        initReasons = summary.reasons
        initSummary = plan.summary
        source.stringValue = FormCopy.text("书记「%@」的舰队编排建议", secretary.name)
        let base = FormCopy.text("书记已给出建议：%@ 位舰长、%@ 位舰员。确认或调整后点「导入」建立。", String(summary.captains), String(summary.crew))
        if let noteText = plan.summary?.trimmingCharacters(in: .whitespacesAndNewlines), !noteText.isEmpty {
            currentScanMessage = "\(base) \(noteText)"
        } else {
            currentScanMessage = base
        }
        filter()
        updateRows()
        if !PreviewCapture.requested {
            window?.makeKeyAndOrderFront(nil)
            NSApp.activate()
        }
    }

    private var selected: [String] {
        let selectedVendor = vendorIDs[max(0, vendor.indexOfSelectedItem)]
        return order.filter { id in
            guard let draft = drafts[id], draft.selected else { return false }
            return !selectedVendor.hasSuffix("-desktop") || draft.session.source == selectedVendor
        }
    }

    private func roleIndex(_ role: Member.Role) -> Int {
        switch role {
        case .secretary: 0
        case .captain: 1
        case .crew: 2
        case .deputy: 3
        }
    }

    private func roleAt(_ index: Int) -> Member.Role {
        switch index {
        case 0: .secretary
        case 1: .captain
        case 3: .deputy
        default: .crew
        }
    }

    private func captainChoices(for role: Member.Role) -> [(String, ImportCaptain)] {
        let existing = role == .deputy ? captains : secretaries + captains + deputies
        return existing.map { ($0.name, .existing($0.key)) } + selected.compactMap { id in
            guard let row = drafts[id], row.role.isLead, role != .deputy || row.role == .captain,
                  NewMemberDraft.oneLine(row.name), row.session.availableActions.contains(row.action) else { return nil }
            return (FormCopy.text("%@（本次导入）", String(row.name)), .selected(id))
        }
    }

    private func defaultCaptain(for row: SessionImportDraft) -> ImportCaptain? {
        let choices = captainChoices(for: row.role)
        if let legacy = row.session.legacyCaptain {
            if choices.contains(where: { $0.1 == .existing(legacy) }) { return .existing(legacy) }
            if let id = selected.first(where: { id in
                let draft = drafts[id]
                return draft?.session.legacyKey == legacy && choices.contains { $0.1 == .selected(id) }
            }) {
                return .selected(id)
            }
        }
        if let main = captains.first(where: \.main) { return .existing(main.key) }
        if let captain = captains.first { return .existing(captain.key) }
        if row.role != .deputy, let secretary = secretaries.first { return .existing(secretary.key) }
        return choices.first?.1
    }

    private func updateControls() {
        let issue = selected.compactMap { id -> String? in
            guard let row = drafts[id], let reason = row.issue(captains: Set(captainChoices(for: row.role).map(\.1))) else { return nil }
            return "\(row.name.isEmpty ? FormCopy.text("未命名会话") : row.name) · \(importMessage(reason))"
        }.first
        let editing = !busy && !finished && !waitingForSecretary
        canClose = !busy
        for button in [load, chooseFile, back, link, refreshClosed] { button.isEnabled = editing }
        for input in [days, search, vendor] as [NSControl] { input.isEnabled = editing }
        back.isHidden = tableFile == nil || finished
        link.isHidden = finished
        refreshClosed.isHidden = finished || !drafts.values.contains {
            ["desktop", "terminal", "recent", "other", "iterm"].contains($0.session.location ?? "")
        }
        skipWaitButton.isHidden = !waitingForSecretary
        skipWaitButton.isEnabled = waitingForSecretary
        askSecretaryButton.isHidden = initSecretary == nil || waitingForSecretary || busy || finished
        askSecretaryButton.isEnabled = editing
        applyButton.isEnabled = editing && !selected.isEmpty && issue == nil
        applyButton.isHidden = finished
        closeButton.isEnabled = !busy
        closeButton.title = finished ? FormCopy.text("完成") : FormCopy.text("取消")
        if finished { closeButton.keyEquivalent = "\r" }
        if waitingForSecretary {
            status.stringValue = currentScanMessage
        } else if editing {
            status.stringValue = issue ?? (selected.isEmpty ? currentScanMessage : FormCopy.text("已选 %@ 段对话。", String(selected.count)))
        }
    }

    func numberOfRows(in tableView: NSTableView) -> Int { rows.count }

    func tableView(_ tableView: NSTableView, heightOfRow row: Int) -> CGFloat {
        switch rows[row] {
        case .folder: return 39
        case .session(let id):
            let extra: CGFloat = initReasons[id] != nil ? 20 : 0
            return (outcomes[id] != nil ? 105 : (drafts[id]?.selected == true ? 184 : 69)) + extra
        }
    }

    func tableView(_ tableView: NSTableView, shouldSelectRow row: Int) -> Bool { false }

    func tableView(_ tableView: NSTableView, viewFor tableColumn: NSTableColumn?, row index: Int) -> NSView? {
        let stack = NSStackView()
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 5
        stack.edgeInsets = NSEdgeInsets(top: 6, left: 12, bottom: 5, right: 12)
        let cell = NSTableCellView()
        stack.translatesAutoresizingMaskIntoConstraints = false
        cell.addSubview(stack)
        NSLayoutConstraint.activate([
            stack.topAnchor.constraint(equalTo: cell.topAnchor),
            stack.leadingAnchor.constraint(equalTo: cell.leadingAnchor),
            stack.trailingAnchor.constraint(equalTo: cell.trailingAnchor),
        ])
        switch rows[index] {
        case let .folder(folder, ids):
            let row = NSStackView()
            let text = NSTextField(labelWithString: folder)
            text.lineBreakMode = .byTruncatingMiddle
            text.toolTip = folder
            row.addArrangedSubview(text)
            if !finished {
                let choose = button(FormCopy.text("全选这组"), #selector(selectGroup(_:)))
                choose.tag = index
                choose.toolTip = FormCopy.text("勾选这个文件夹下当前筛选中可以导入的对话。")
                choose.isEnabled = !busy && ids.contains { drafts[$0]?.session.availableActions.isEmpty == false }
                row.addArrangedSubview(choose)
            }
            row.setContentHuggingPriority(.defaultLow, for: .horizontal)
            add(row, to: stack)
        case .session(let id):
            guard let draft = drafts[id] else { return nil }
            buildSession(draft, id: id, in: stack)
        }
        return cell
    }

    private func buildSession(_ draft: SessionImportDraft, id: String, in stack: NSStackView) {
        let session = draft.session
        let top = NSStackView()
        if outcomes[id] == nil && !finished {
            let tick = NSButton(checkboxWithTitle: "", target: self, action: #selector(toggleRow(_:)))
            tick.identifier = .init(id)
            tick.state = draft.selected ? .on : .off
            tick.isEnabled = !busy && (draft.selected || !session.availableActions.isEmpty)
            tick.setAccessibilityLabel(FormCopy.text("选中 %@", session.title ?? draft.name))
            tick.toolTip = session.reason.map(importMessage) ?? FormCopy.text("勾选后填写名字和角色。不勾选就保留这段对话的现状。")
            top.addArrangedSubview(tick)
        }
        let headline = NSTextField(labelWithString: session.title ?? draft.name)
        headline.font = .systemFont(ofSize: 13, weight: .medium)
        headline.lineBreakMode = .byTruncatingTail
        headline.toolTip = session.title ?? draft.name
        top.addArrangedSubview(headline)
        if session.source?.hasSuffix("-desktop") == true {
            top.addArrangedSubview(note(FormCopy.text((session.executionLocation ?? .unknown).label)))
        }
        let modified = session.modified.map {
            abs($0 - Date().timeIntervalSince1970) < 60 ? FormCopy.text("刚刚") :
                timeFormatter.localizedString(for: Date(timeIntervalSince1970: $0), relativeTo: Date())
        } ?? FormCopy.text("时间未知")
        let turns = ["codex-desktop", "gemini-desktop"].contains(session.source) ? session.turns.map { FormCopy.text("%@ 轮", String($0)) } : nil
        let subtitle = [session.displayVendor ?? session.vendor.map(VendorName.standard), FormCopy.text(session.entryName), modified, turns, sessionState(session)]
            .compactMap { $0 }.joined(separator: "  ·  ")
        add(top, to: stack)
        let details = NSTextField(labelWithString: subtitle)
        details.textColor = .secondaryLabelColor
        details.lineBreakMode = .byTruncatingTail
        details.toolTip = session.pid.map { FormCopy.text("%@ · 进程 %@", subtitle, String($0)) } ?? subtitle
        add(details, to: stack)
        if let recommendation = initReasons[id] {
            let badge = NSTextField(labelWithString: FormCopy.text("书记建议：%@", recommendation))
            badge.textColor = .controlAccentColor
            badge.font = .systemFont(ofSize: 11.5, weight: .medium)
            badge.lineBreakMode = .byTruncatingTail
            badge.toolTip = recommendation
            add(badge, to: stack)
        }

        if let outcome = outcomes[id] {
            let result = note(outcome.label)
            result.maximumNumberOfLines = 3
            result.toolTip = outcome.label
            add(result, to: stack)
        } else if draft.selected {
            buildOptions(draft, id: id, in: stack)
        } else if let reason = session.reason {
            let reasonLabel = NSTextField(labelWithString: importMessage(reason))
            reasonLabel.textColor = .secondaryLabelColor
            reasonLabel.font = .systemFont(ofSize: 11)
            reasonLabel.lineBreakMode = .byTruncatingTail
            reasonLabel.toolTip = reasonLabel.stringValue
            add(reasonLabel, to: stack)
        }
    }

    private func buildOptions(_ draft: SessionImportDraft, id: String, in stack: NSStackView) {
        let name = NSTextField(string: draft.name)
        name.identifier = .init(id)
        name.delegate = self
        name.setAccessibilityLabel(FormCopy.text("导入后的名字"))
        name.widthAnchor.constraint(greaterThanOrEqualToConstant: 140).isActive = true
        name.toolTip = FormCopy.text("默认用文件夹名，留空时这一行不能导入。")
        let role = popup(id, titles: [FormCopy.text("书记"), FormCopy.text("舰长"), FormCopy.text("舰员"), FormCopy.text("副舰长")], selector: #selector(changeRole(_:)))
        role.selectItem(at: roleIndex(draft.role))
        role.toolTip = FormCopy.text("副舰长归总舰长带队。舰员可归书记、舰长或副舰长。")
        let controls = NSStackView(views: [NSTextField(labelWithString: FormCopy.text("名字")), name,
                                           NSTextField(labelWithString: FormCopy.text("角色")), role])
        if draft.role.hasParent {
            let choices = captainChoices(for: draft.role)
            let parent = popup(id, titles: [FormCopy.text("请选择")] + choices.map(\.0), selector: #selector(changeCaptain(_:)))
            for (index, choice) in choices.enumerated() { parent.item(at: index + 1)?.representedObject = choice.1 }
            parent.selectItem(at: (choices.firstIndex { $0.1 == draft.captain }.map { $0 + 1 }) ?? 0)
            parent.toolTip = FormCopy.text("由所选上级安排和验收工作。")
            controls.addArrangedSubview(NSTextField(labelWithString: FormCopy.text("归哪个舰长")))
            controls.addArrangedSubview(parent)
        }
        add(controls, to: stack)

        let options = draft.session.availableActions
        let choices = options == [.register] ? [.register, .takeover] : options
        let action = popup(id, titles: choices.map { FormCopy.text($0.title) }, selector: #selector(changeAction(_:)))
        action.menu?.autoenablesItems = false
        for (index, item) in choices.enumerated() {
            action.item(at: index)?.isEnabled = options.contains(item)
            action.item(at: index)?.toolTip = options.contains(item) ? FormCopy.text(item.help) : draft.session.moveReason.map(importMessage)
        }
        if let index = choices.firstIndex(of: draft.action) { action.selectItem(at: index) }
        action.isEnabled = !busy && choices.count > 1
        action.toolTip = draft.session.reason.map(importMessage) ?? FormCopy.text(draft.action.help)
        add(action, to: stack, fill: false)
        let help = [draft.session.reason.map(importMessage) ?? FormCopy.text(draft.action.help), draft.session.moveReason.map(importMessage)].compactMap { $0 }.joined(separator: " ")
        let guidance = note(help)
        guidance.toolTip = help
        add(guidance, to: stack)
    }

    private func sessionState(_ session: LocalAgentSession) -> String {
        if session.location == "iterm", let tab = session.tabName { return FormCopy.text("开在 iTerm2 · %@", tab) }
        if let location = session.locationName, !["closed", "recent", "unmatched"].contains(session.location ?? "") {
            return FormCopy.text("开在 %@", location)
        }
        return FormCopy.text(session.stateLabel)
    }

    private func popup(_ id: String, titles: [String], selector: Selector) -> NSPopUpButton {
        let popup = NSPopUpButton()
        popup.addItems(withTitles: titles)
        popup.identifier = .init(id)
        popup.target = self
        popup.action = selector
        return popup
    }

    @objc private func toggleRow(_ sender: NSButton) {
        guard !busy, let id = sender.identifier?.rawValue, let row = drafts[id] else { return }
        drafts[id]?.selected = sender.state == .on
        if row.role.hasParent && row.captain == nil { drafts[id]?.captain = defaultCaptain(for: row) }
        updateRows()
    }

    @objc private func selectGroup(_ sender: NSButton) {
        guard !busy, rows.indices.contains(sender.tag), case .folder(_, let ids) = rows[sender.tag] else { return }
        for id in ids where drafts[id]?.session.availableActions.isEmpty == false {
            drafts[id]?.selected = true
        }
        for id in ids {
            if let row = drafts[id], row.selected, row.role.hasParent, row.captain == nil {
                drafts[id]?.captain = defaultCaptain(for: row)
            }
        }
        updateRows()
    }

    @objc private func changeRole(_ sender: NSPopUpButton) {
        guard let id = sender.identifier?.rawValue, drafts[id] != nil, !busy else { return }
        let role = roleAt(sender.indexOfSelectedItem)
        drafts[id]?.role = role
        if role.hasParent, let updated = drafts[id] { drafts[id]?.captain = defaultCaptain(for: updated) }
        updateRows()
    }

    @objc private func changeCaptain(_ sender: NSPopUpButton) {
        guard let id = sender.identifier?.rawValue, !busy else { return }
        drafts[id]?.captain = sender.selectedItem?.representedObject as? ImportCaptain
        updateControls()
    }

    @objc private func changeAction(_ sender: NSPopUpButton) {
        guard let id = sender.identifier?.rawValue, let row = drafts[id], !busy else { return }
        let options = row.session.availableActions
        if options.indices.contains(sender.indexOfSelectedItem) {
            drafts[id]?.action = options[sender.indexOfSelectedItem]
            updateRows()
        }
    }

    private func updateRows() {
        listing.noteHeightOfRows(withIndexesChanged: IndexSet(integersIn: rows.indices))
        listing.reloadData()
        updateControls()
    }

    @objc private func beginApply() {
        guard !busy, applyButton.isEnabled else { return }
        // Commit the last name field edit before reading the selection.
        window?.makeFirstResponder(nil)
        let keys = selected
        if keys.contains(where: { drafts[$0]?.action == .takeover }), let window {
            let confirm = NSAlert()
            confirm.messageText = FormCopy.text("把选中的 iTerm2 对话搬进 Starfix？")
            confirm.informativeText = FormCopy.text("Starfix 会先让原标签里的程序正常退出，再打开同一段对话。如果失败，会尝试把对话放回原标签。")
            confirm.addButton(withTitle: FormCopy.text("确认搬入并导入"))
            confirm.addButton(withTitle: FormCopy.text("返回"))
            confirm.beginSheetModal(for: window) { [weak self] response in
                if response == .alertFirstButtonReturn { self?.apply(keys) }
            }
        } else {
            apply(keys)
        }
    }

    private func roleIndexForImport(_ role: Member.Role) -> Int {
        switch role { case .captain, .secretary: 0; case .deputy: 1; case .crew: 2 }
    }

    private func apply(_ ids: [String]) {
        guard !busy else { return }
        let chosen = ids.compactMap { drafts[$0] }.sorted { roleIndexForImport($0.role) < roleIndexForImport($1.role) }
        guard !chosen.isEmpty else { return }
        for row in chosen { outcomes[row.session.id] = .waiting }
        busy = true
        updateRows()
        status.stringValue = FormCopy.text("正在准备导入…")

        Task {
            var successful = 0
            var importedKeys: [String: String] = [:]
            do {
                let planned = try await importer.plan(chosen.map { draft in
                    var row = draft.session
                    row.name = draft.name.trimmingCharacters(in: .whitespaces)
                    row.role = draft.role
                    return row
                })
                for (draft, plan) in zip(chosen, planned) {
                    let id = draft.session.id
                    var row = plan
                    guard row.availableActions.contains(draft.action) else {
                        outcomes[id] = .result(importMessage(row.reason ?? row.moveReason ?? "做法已不可用，请重查。"))
                        updateRows()
                        continue
                    }
                    row.action = draft.action
                    row.role = draft.role
                    row.main = draft.role == .captain ? plan.main : nil
                    if draft.role.hasParent {
                        row.captain = nil
                        switch draft.captain {
                        case .existing(let key): row.captain = key
                        case .selected(let id): row.captain = importedKeys[id]
                        default: break
                        }
                        guard row.captain != nil else {
                            outcomes[id] = .result(FormCopy.text("没导入：它选的舰长没有导入成功。"))
                            updateRows()
                            continue
                        }
                    } else {
                        row.captain = nil
                    }
                    outcomes[id] = .running(FormCopy.text("准备导入"))
                    status.stringValue = "\(row.name) · \(FormCopy.text(draft.action.title))"
                    updateRows()
                    if let index = rows.firstIndex(where: {
                        if case .session(let visible) = $0 { return visible == id }
                        return false
                    }) {
                        listing.scrollRowToVisible(index)
                    }
                    do {
                        let name = row.name
                        let result = try await importer.apply(row) { [weak self] step in
                            await self?.showProgress(step, id: id, name: name)
                        }
                        let ok = result.status == .ok
                        if ok {
                            successful += 1
                            importedKeys[id] = result.key
                        }
                        let prefix = ok ? FormCopy.text("成功") : result.status == .skip ? FormCopy.text("已跳过") : FormCopy.text("失败")
                        outcomes[id] = .result("\(prefix) · \(importMessage(result.reason))")
                    } catch {
                        outcomes[id] = .result(FormCopy.text("失败 · %@", error.localizedDescription))
                    }
                    updateRows()
                }
            } catch {
                for id in ids { outcomes[id] = .result(FormCopy.text("未开始 · %@", error.localizedDescription)) }
            }
            busy = false
            finished = true
            filter()
            updateRows()
            status.stringValue = FormCopy.text("已导入 %@ 段，%@ 段跳过或失败。可以查看每行结果。", String(successful), String(ids.count - successful))
            if successful > 0 { onDone() }
        }
    }

    /// The scanner returns fixed status messages. Its application names and diagnostics stay verbatim.
    private func importMessage(_ message: String) -> String {
        guard FormCopy.language == "en" else { return message }
        let prefix = "先在 ", suffix = " 关闭这段对话，再点「我关好了，再查一下」。"
        if message.hasPrefix(prefix), message.hasSuffix(suffix) {
            let app = String(message.dropFirst(prefix.count).dropLast(suffix.count))
            return FormCopy.text("先在 %@ 关闭这段对话，再点「我关好了，再查一下」。", app)
        }
        return message.components(separatedBy: "；").map { FormCopy.text($0) }.joined(separator: ". ")
    }

    private func showProgress(_ step: String, id: String, name: String) {
        let label = FormCopy.text(step)
        outcomes[id] = .running(label)
        status.stringValue = "\(name) · \(label)"
        listing.reloadData()
    }

    @objc private func closeForm() {
        cancelSecretaryWait()
        dismiss()
    }
}
