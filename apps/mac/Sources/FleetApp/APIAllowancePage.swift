import AppKit

@MainActor
final class APIAllowancePage: NSObject {
    private weak var settings: SettingsController?
    private var service: APIAllowanceService?
    private var loginWindow: UltraLoginWindow?
    let gateway = NSTextField(labelWithString: "")
    private let authorization = NSTextField(labelWithString: "")
    private let refreshButton = NSButton()
    private let loginButton = NSButton()
    private(set) var rows: [APIProfileRow] = []
    private var lang: String { settings?.lang ?? "zh" }

    func build(in page: NSStackView, settings: SettingsController) {
        self.settings = settings
        let connection = settings.makeCard(id: "api.service", zh: "OpenCode 服务", en: "OpenCode services")
        configure(refreshButton, "刷新", "Refresh", #selector(refresh))
        configure(loginButton, "登录 Ultra", "Log in to Ultra", #selector(login))
        connection.addRow(horizontal([settings.fieldCaption("计费转发", "Local gateway"), gateway, NSView(), refreshButton]))
        connection.addRow(horizontal([settings.fieldCaption("Google Ultra", "Google Ultra"), authorization, NSView(), loginButton]))
        settings.addCard(connection, to: page)

        let card = settings.makeCard(id: "api.profiles", zh: "按量计费（美元）", en: "Metered profiles (USD)")
        let profiles = [("gemini-api", "Gemini API"), ("openai-api", "OpenAI API"),
                        ("claude-api-1", "Claude API 1"), ("claude-api-2", "Claude API 2")]
        for (id, name) in profiles {
            let row = APIProfileRow(id: id, name: name, settings: settings)
            row.onSubmit = { [weak self, weak row] action, data in
                guard let self, let row else { return }
                self.submit(action, row: row, payload: data)
            }
            row.onToggle = { [weak self, weak row] in
                guard let self, let row else { return }
                self.expand(row.expanded ? nil : row)
            }
            row.onReview = { [weak self, weak row] in
                guard let self, let row else { return nil }
                return self.review(for: row)
            }
            rows.append(row)
            card.addRow(row.view)
        }
        settings.addCard(card, to: page)
        settings.translations.append { [weak self] _ in self?.render() }
        expand(rows.first)
    }

    private func configure(_ button: NSButton, _ zh: String, _ en: String, _ action: Selector) {
        button.bezelStyle = .rounded
        button.target = self
        button.action = action
        settings?.translations.append { button.title = L(zh, en, $0) }
    }

    func connect(_ newService: APIAllowanceService?) {
        guard service !== newService else { return }
        clearInputs()
        service?.changed = nil
        service = newService
        service?.changed = { [weak self] in self?.render() }
        render()
    }

    func clearInputs() {
        for row in rows {
            row.clearKeyField()
            row.cancelTakeover()
        }
    }

    private func review(for selected: APIProfileRow) -> String? {
        guard let profiles = service?.snapshot?.profiles, profiles[selected.id]?.manual == true else { return nil }
        let intro = L("只接管 \(selected.name)，其余档位保持原状。", "Take over \(selected.name) only. Other profiles stay as configured.", lang)
        let states = rows.compactMap { row -> String? in
            guard let item = profiles[row.id] else { return nil }
            let mode = item.manual ? L("手动管理", "Manual", lang)
                : item.enabled ? L("托管", "Managed", lang) : L("未启用", "Disabled", lang)
            let key = item.key == "ready" ? L("钥匙合格", "Key ready", lang) : L("钥匙不可用", "Key unavailable", lang)
            let ledger = item.recovery || item.legacy ? L("需核账", "Reconcile", lang)
                : item.used == nil ? L("无有效账期", "No active period", lang) : L("已开账", "Open", lang)
            let ready = !item.stopped && (item.manual || service?.gateway == .running)
            return [row.name, mode, key, ledger, ready ? L("可派", "Ready", lang) : L("停派", "Stopped", lang)].joined(separator: " · ")
        }
        return ([intro] + states).joined(separator: "\n")
    }

    private func expand(_ row: APIProfileRow?) {
        if let settings, settings.selectedCategory == .apiAllowance {
            settings.statusBanner.update(kind: .hidden, message: "", motion: settings.motion, animated: false)
        }
        for item in rows {
            item.expanded = item === row
        }
        if let row, settings?.window.isVisible == true {
            settings?.window.contentView?.layoutSubtreeIfNeeded()
            row.view.scrollToVisible(row.view.bounds)
        }
    }

    @objc func refresh() {
        service?.refresh()
        render()
    }

    @objc private func login() {
        if let loginWindow {
            loginWindow.window.makeKeyAndOrderFront(nil)
            return
        }
        guard let client = service?.client else { return }
        let binary = URL(fileURLWithPath: client.home).appendingPathComponent(".local/opt/opencode-2.5.1/opencode")
        guard FileManager.default.isExecutableFile(atPath: binary.path) else {
            showError("binary")
            return
        }
        loginWindow = UltraLoginWindow(client: client, language: lang) { [weak self] in
            self?.loginWindow = nil
            self?.refresh()
        }
    }

    private func submit(_ action: APIAllowanceClient.Action, row: APIProfileRow, payload: Data) {
        guard let service else { return }
        if action == .enable && !row.secret.stringValue.isEmpty {
            showError("pending")
            return
        }
        Task { [weak self] in
            let error = await service.request(action, profile: row.id, payload: payload)
            guard let self, self.service === service, let settings = self.settings,
                  settings.selectedCategory == .apiAllowance else { return }
            if let error {
                self.showError(error)
                return
            }
            let message: String
            switch action {
            case .put: message = L("钥匙已放好。", "Key stored.", lang)
            case .clear: message = L("钥匙已清除，已停用。", "Key cleared and profile disabled.", lang)
            case .save: message = L("额度已保存。", "Allowance saved.", lang)
            case .enable: message = L("本期已启用。", "Period enabled.", lang)
            case .disable: message = L("已停用，保留本期账本。", "Disabled. The journal is preserved.", lang)
            case .status: return
            }
            settings.statusBanner.update(kind: .success, message: row.name + "  " + message, motion: settings.motion)
        }
    }

    private func showError(_ error: String) {
        guard let settings else { return }
        let message = switch error {
        case "key": L("请先存入有效的单行钥匙，并确认权限合格。", "Store a valid single-line key with private permissions first.", lang)
        case "pending": L("请先点「存入钥匙」，再启用本期。", "Store the new key before enabling this period.", lang)
        case "unsafe": L("文件或目录不安全，请检查所有者、链接与权限。", "Check file ownership, links and permissions.", lang)
        case "cleanup": L("未能清除全部钥匙文件，请检查目录权限后重试。", "Some key files remain. Check directory permissions and retry.", lang)
        case "dates": L("请按年/月/日填写。本期须包含今天，不超过 31 天，重置日和核验截止日不含当天。", "Use YYYY/MM/DD. Include today within 31 days. Reset and verification end are exclusive.", lang)
        case "amount": L("月上限须大于零，已用金额不能为负。", "Enter a positive limit and a nonnegative opening amount.", lang)
        case "opened": L("本期已开账，不能更改期初已用和重置日。", "The opening amount and reset are fixed for an open period.", lang)
        case "recover": L("已停派。请找回本期账本并核账，再启用。", "Stopped. Restore and reconcile this period’s journal before enabling.", lang)
        case "legacy": L("发现没有开账记录的旧账本，需要核账。", "The old journal has no verified opening. Reconcile it first.", lang)
        case "previous": L("请找回上期账本，核账并结清在途后再开新期。", "Restore the previous journal and settle pending charges before opening a new period.", lang)
        case "disable_first": L("更换账期前，请先停用这一档。", "Disable the profile before changing periods.", lang)
        case "ledger": L("开账失败，请检查上期是否重叠或还有在途请求。", "Check the previous period for overlap or pending requests.", lang)
        case "alert": L("额度提醒缺少有效的书记或投递助手。", "Check the secretary and allowance notification helper.", lang)
        case "port": L("计费转发端口无效。", "Invalid gateway port.", lang)
        case "busy": L("正在处理上次操作，请稍后再试。", "An operation is in progress. Try again shortly.", lang)
        case "binary": L("未找到指定版本的 OpenCode。", "The pinned OpenCode executable is missing.", lang)
        default: L("无法读取或保存额度，请检查配置和本机权限。", "Check the allowance configuration and local permissions.", lang)
        }
        settings.statusBanner.update(kind: .error, message: message, motion: settings.motion)
    }

    private func render() {
        let busy = service?.busy == true
        let snapshot = service?.snapshot
        let available = snapshot?.profiles != nil
        let running = service?.gateway == .running
        let manual = snapshot?.profiles?.values.contains { $0.manual && $0.connected } == true
        refreshButton.isEnabled = service != nil && !busy
        loginButton.isEnabled = service != nil
        if service == nil {
            gateway.stringValue = L("请先打开本机舰队", "Open a local fleet first", lang)
        } else if service?.refreshPending == true {
            gateway.stringValue = running ? L("运行中 · 稍后重查", "Running · Checking again soon", lang)
                : L("稍后重查", "Checking again soon", lang)
        } else if snapshot?.error == "cleanup" || snapshot?.error == "unsafe" {
            gateway.stringValue = L("文件不安全或未清理", "Check private files", lang)
        } else if !available {
            gateway.stringValue = busy ? L("正在读取…", "Loading…", lang) : L("配置无效", "Invalid configuration", lang)
        } else {
            gateway.stringValue = switch service?.gateway {
            case .running: L("●  运行中", "●  Running", lang)
            case .starting: L("正在启动…", "Starting…", lang)
            case .retrying: L("启动失败，稍后重试", "Unavailable, retrying", lang)
            case .portBusy: L("端口被别的程序占了", "Port in use by another program", lang)
            case .invalidConfiguration: L("配置无效", "Invalid configuration", lang)
            default: manual ? L("手动转发运行中", "Manual gateway running", lang) : L("已停止", "Stopped", lang)
            }
        }
        gateway.textColor = switch service?.gateway {
        case .portBusy, .invalidConfiguration, .retrying: .systemOrange
        case .running: .systemGreen
        default: manual ? .systemGreen : .secondaryLabelColor
        }
        authorization.stringValue = switch snapshot?.ultra {
        case true: L("已授权", "Authorized", lang)
        case false: L("没授权", "Not authorized", lang)
        case nil: "—"
        }
        authorization.textColor = snapshot?.ultra == true ? .systemGreen : .secondaryLabelColor
        for row in rows {
            row.render(snapshot?.profiles?[row.id], running: running, editable: available && !busy, lang: lang)
        }
    }
}

@MainActor
private func horizontal(_ views: [NSView]) -> NSStackView {
    let stack = NSStackView(views: views)
    stack.orientation = .horizontal
    stack.alignment = .centerY
    stack.spacing = 8
    return stack
}

@MainActor
final class APIProfileRow: NSObject {
    let id: String
    let name: String
    let view = NSStackView()
    private let detail = NSStackView()
    private let header = NSButton()
    private let keyStatus = NSTextField(labelWithString: "")
    private let dispatch = NSTextField(labelWithString: "")
    let balance = SettingsWrappingLabel(wrappingText: "")
    let takeover = SettingsWrappingLabel(wrappingText: "")
    private let reviewPanel = NSStackView()
    private let confirm = NSButton(), cancel = NSButton()
    private let put = NSButton(), clear = NSButton(), save = NSButton(), enable = NSButton(), disable = NSButton()
    let secret = NSSecureTextField()
    let limit = NSTextField(), opening = NSTextField(), start = NSTextField(), reset = NSTextField(), valid = NSTextField()
    private weak var settings: SettingsController?
    private var previous: APIAllowanceSnapshot.Profile?
    var onSubmit: ((APIAllowanceClient.Action, Data) -> Void)?
    var onToggle: (() -> Void)?
    var onReview: (() -> String?)?
    var expanded = false {
        didSet {
            if !expanded {
                clearKeyField()
                cancelTakeover()
            }
            detail.isHidden = !expanded
            header.image = NSImage(systemSymbolName: expanded ? "chevron.down" : "chevron.right", accessibilityDescription: nil)
            header.setAccessibilityExpanded(expanded)
        }
    }

    init(id: String, name: String, settings: SettingsController) {
        self.id = id
        self.name = name
        self.settings = settings
        super.init()
        for stack in [view, detail, reviewPanel] {
            stack.orientation = .vertical
            stack.alignment = .leading
            stack.spacing = 8
        }
        view.identifier = NSUserInterfaceItemIdentifier("api." + id)
        header.title = name
        header.font = .systemFont(ofSize: 13, weight: .semibold)
        header.isBordered = false
        header.imagePosition = .imageLeading
        header.imageScaling = .scaleProportionallyDown
        header.target = self
        header.action = #selector(toggle)
        keyStatus.font = .systemFont(ofSize: 11.5)
        keyStatus.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        dispatch.font = .systemFont(ofSize: 11.5, weight: .medium)
        add(horizontal([header, NSView(), keyStatus, dispatch]), to: view)
        balance.font = .monospacedDigitSystemFont(ofSize: 11.5, weight: .regular)
        balance.textColor = .secondaryLabelColor
        balance.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        settings.wrappingNotes.append((balance, 0))
        add(balance, to: view)
        add(detail, to: view)

        for field in [secret, limit, opening, start, reset, valid] {
            field.bezelStyle = .roundedBezel
            field.usesSingleLineMode = true
            field.setContentHuggingPriority(.defaultLow, for: .horizontal)
            field.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        }
        for field in [start, reset] { field.placeholderString = "YYYY/MM/DD" }
        settings.translations.append { [weak self] lang in
            self?.secret.placeholderString = L("粘贴新钥匙", "Paste new key", lang)
            self?.valid.placeholderString = L("同重置日", "Same as reset", lang)
        }
        secret.identifier = NSUserInterfaceItemIdentifier("api." + id + ".secret")
        configure(put, "存入钥匙", "Store key", #selector(storeKey))
        configure(clear, "清除", "Clear", #selector(confirmClear))
        configure(save, "保存额度", "Save", #selector(savePeriod))
        configure(enable, "启用本期", "Enable period", #selector(enablePeriod))
        configure(disable, "停用", "Disable", #selector(disablePeriod))
        enable.bezelColor = .controlAccentColor
        add(horizontal([secret, put, clear]), to: detail)
        add(columns([(limit, "每月上限", "Monthly limit"), (opening, "期初已用", "Opening spend")]), to: detail)
        add(columns([(start, "起始日", "Start"), (reset, "重置日", "Reset"), (valid, "核验截止日", "Verified until")]), to: detail)
        add(settings.noteLabel("重置日和核验截止日均不含当天。开账后，期初已用和重置日锁定。",
                               "Both end dates are exclusive. Opening spend and reset are fixed once opened.", extraInset: 0), to: detail)
        add(horizontal([disable, NSView(), save, enable]), to: detail)
        configure(confirm, "接管并启用", "Take over and enable", #selector(confirmTakeover))
        configure(cancel, "取消", "Cancel", #selector(cancelTakeover))
        takeover.font = .systemFont(ofSize: 11.5)
        settings.wrappingNotes.append((takeover, 0))
        add(takeover, to: reviewPanel)
        add(horizontal([NSView(), cancel, confirm]), to: reviewPanel)
        add(reviewPanel, to: detail)
        reviewPanel.isHidden = true
    }

    private func add(_ child: NSView, to parent: NSStackView) {
        parent.addArrangedSubview(child)
        child.widthAnchor.constraint(equalTo: parent.widthAnchor).isActive = true
    }

    private func columns(_ entries: [(NSTextField, String, String)]) -> NSStackView {
        let stack = horizontal(entries.map { field, zh, en in
            let label = NSTextField(labelWithString: "")
            label.font = .systemFont(ofSize: 11.5, weight: .medium)
            label.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
            settings?.translations.append {
                label.stringValue = L(zh, en, $0)
                field.setAccessibilityLabel(label.stringValue)
            }
            let box = NSStackView()
            box.orientation = .vertical
            box.alignment = .leading
            box.spacing = 3
            box.addArrangedSubview(label)
            add(field, to: box)
            return box
        })
        stack.distribution = .fillEqually
        return stack
    }

    private func configure(_ button: NSButton, _ zh: String, _ en: String, _ action: Selector) {
        button.bezelStyle = .rounded
        button.target = self
        button.action = action
        settings?.translations.append { button.title = L(zh, en, $0) }
    }

    func render(_ row: APIAllowanceSnapshot.Profile?, running: Bool, editable: Bool, lang: String) {
        for control in [put, clear, save, enable, disable, confirm] { control.isEnabled = editable }
        if row?.manual != true { cancelTakeover() }
        clear.isEnabled = editable && row?.key != "missing"
        disable.isHidden = row?.enabled != true
        enable.isHidden = !disable.isHidden
        for field in [limit, valid, secret] { field.isEnabled = row != nil }
        for field in [opening, start, reset] { field.isEnabled = row?.enabled == false }
        keyStatus.stringValue = switch row?.key {
        case "ready": L("已放好 · 0600 合格", "Stored · 0600 OK", lang)
        case "unsafe": L("权限或文件不合格", "Unsafe file or mode", lang)
        case "invalid": L("文件无效 · 0600 合格", "Invalid file · 0600 OK", lang)
        case "missing": L("没放", "No key", lang)
        default: "—"
        }
        if row?.stage_error != nil {
            keyStatus.stringValue = L("暂存文件异常，请检查", "Check staging file", lang)
        }
        keyStatus.textColor = row?.stage_error != nil || row?.key == "unsafe" || row?.key == "invalid" ? .systemOrange : .secondaryLabelColor
        let active = row?.stopped == false && (running || row?.manual == true)
        let mode = row?.manual == true ? L("手动管理 · ", "Manual · ", lang)
            : row?.enabled == true ? L("托管 · ", "Managed · ", lang) : ""
        dispatch.stringValue = mode + (active ? L("可派", "Ready", lang) : L("停派", "Stopped", lang))
        dispatch.textColor = active ? .systemGreen : (row?.enabled == true ? .systemOrange : .secondaryLabelColor)
        let amounts = [row?.used, row?.held, row?.remaining].map { $0.map { "$" + $0 } ?? "—" }
        let end = row.flatMap { $0.reset.isEmpty ? nil : String($0.reset.suffix(5)).replacingOccurrences(of: "-", with: "/") } ?? "—"
        let over = row?.remaining?.hasPrefix("-") == true
        balance.textColor = over || row?.recovery == true || row?.legacy == true ? .systemOrange : .secondaryLabelColor
        if row?.legacy == true {
            balance.stringValue = L("发现没有开账记录的旧账本，需要核账。", "The old journal has no verified opening. Reconcile it first.", lang)
        } else if row?.recovery == true {
            balance.stringValue = L("请找回本期账本并核账，再启用。", "Restore and reconcile this period’s journal before enabling.", lang)
        } else {
            let excess = row?.remaining == "-0.00" ? "<0.01" : String(row?.remaining?.dropFirst() ?? "")
            let left = over ? L("超额 \(excess) 美元", "Over by $\(excess)", lang) : L("剩余 \(amounts[2])", "Left \(amounts[2])", lang)
            balance.stringValue = L("已花 \(amounts[0])   在途 \(amounts[1])   \(left)   重置 \(end)",
                                    "Spent \(amounts[0])   In flight \(amounts[1])   \(left)   Reset \(end)", lang)
        }
        // 刷新余额时保留尚未保存的输入。
        for (field, path) in [(limit, \.limit_usd), (opening, \.opening_usd), (start, \.start),
                              (reset, \.reset), (valid, \.valid_until)] as [(NSTextField, KeyPath<APIAllowanceSnapshot.Profile, String>)] {
            let old = previous?[keyPath: path].replacingOccurrences(of: "-", with: "/")
            let next = row?[keyPath: path].replacingOccurrences(of: "-", with: "/")
            if previous == nil || row == nil || next != old || field.stringValue == old {
                field.stringValue = next ?? ""
            }
        }
        previous = row
    }

    func clearKeyField() {
        if let editor = secret.currentEditor() {
            editor.string = ""
            _ = secret.abortEditing()
        }
        secret.stringValue = ""
    }

    @objc func storeKey() {
        let data = Data((secret.currentEditor()?.string ?? secret.stringValue).trimmingCharacters(in: .newlines).utf8)
        clearKeyField()
        onSubmit?(.put, data)
    }

    @objc private func confirmClear() {
        guard let settings else { return }
        let alert = NSAlert()
        alert.messageText = L("清除 \(name) 的钥匙并停用？", "Clear the key and disable \(name)?", settings.lang)
        alert.informativeText = L("账本会保留。再次启用需要重新放入钥匙。", "The journal will remain. Re-enabling requires a new key.", settings.lang)
        alert.addButton(withTitle: L("取消", "Cancel", settings.lang))
        alert.addButton(withTitle: L("清除", "Clear", settings.lang)).hasDestructiveAction = true
        alert.beginSheetModal(for: settings.window) { [weak self] response in
            guard response == .alertSecondButtonReturn else { return }
            self?.clearKeyField()
            self?.onSubmit?(.clear, Data())
        }
    }

    private func submitPeriod(_ action: APIAllowanceClient.Action) {
        func iso(_ field: NSTextField) -> String { field.stringValue.replacingOccurrences(of: "/", with: "-") }
        let values = ["limit_usd": limit.stringValue, "opening_usd": opening.stringValue, "start": iso(start),
                      "reset": iso(reset), "valid_until": iso(valid)]
        guard let data = try? JSONEncoder().encode(values) else { return }
        onSubmit?(action, data)
    }

    @objc private func toggle() { onToggle?() }
    @objc func savePeriod() { submitPeriod(.save) }
    @objc func enablePeriod() {
        guard secret.stringValue.isEmpty, let summary = onReview?() else {
            submitPeriod(.enable)
            return
        }
        takeover.stringValue = summary
        reviewPanel.isHidden = false
        reviewPanel.scrollToVisible(reviewPanel.bounds)
    }

    @objc func cancelTakeover() {
        takeover.stringValue = ""
        reviewPanel.isHidden = true
    }

    @objc func confirmTakeover() {
        guard !reviewPanel.isHidden, let summary = onReview?() else { return }
        guard takeover.stringValue == summary else {
            takeover.stringValue = summary
            return
        }
        cancelTakeover()
        submitPeriod(.enable)
    }
    @objc func disablePeriod() { onSubmit?(.disable, Data()) }
}
