import AppKit
import FleetCore

@MainActor
final class NewCaptainSheet: OnboardingPanel, NSTextFieldDelegate {
    private static var active: NewCaptainSheet?

    static func present(
        from parent: NSWindow?,
        env: FleetEnv,
        onDone: @escaping () -> Void,
        role: Member.Role = .captain,
        parentKey: String? = nil,
        autoInitializeDefault: Bool = false,
        onAutoInitialize: ((String) -> Void)? = nil
    ) {
        guard active == nil else { return }
        let sheet = NewCaptainSheet(
            parent: parent,
            env: env,
            onDone: onDone,
            role: role,
            parentKey: parentKey,
            autoInitializeDefault: autoInitializeDefault,
            onAutoInitialize: onAutoInitialize
        )
        active = sheet
        sheet.onClose = { active = nil }
        sheet.show(from: parent)
        sheet.loadMembers()
    }

    private weak var parent: NSWindow?
    private var initialParentKey: String?
    private let env: FleetEnv
    private let onDone: () -> Void
    private let onAutoInitialize: ((String) -> Void)?
    private let programs = AgentProgram.installed()
    private var table: FleetTable?
    private var setup: NewMemberSetup?
    private var progress: NewMemberProgress?
    private var terminalPanel: NSWindow?
    private var terminalTab: TerminalTab?
    private var chosenFolder: URL?
    private var chosenFile: URL?
    private let form = NSStackView()
    private let advanced = NSStackView()
    private let crew = NSStackView()
    private let status = NSTextField(wrappingLabelWithString: "")
    private let role = NSPopUpButton()
    private let name = NSTextField()
    private let location = NSPopUpButton()
    private let program = NSPopUpButton()
    private let provider = NSPopUpButton()
    private var desktops: [FleetMembers.Desktop] = []
    private var openingDesktop = false
    private var desktop: FleetMembers.Desktop? {
        location.selectedItem?.representedObject as? String == "desktop" ? desktops[safe: provider.indexOfSelectedItem] : nil
    }
    private lazy var advancedButton = button(FormCopy.text("高级设置 ▸"), #selector(toggleAdvanced))
    private let folder = NSTextField(wrappingLabelWithString: "")
    private let brief = NSTextField()
    private let captain = NSPopUpButton()
    private let command = NSTextField()
    private let envLabel = NSTextField(wrappingLabelWithString: FormCopy.text("未选择"))
    private let primary = NSButton(checkboxWithTitle: FormCopy.text("设为主舰长"), target: nil, action: nil)
    private let autoInitialize = NSButton(checkboxWithTitle: FormCopy.text("上任后自动梳理已有会话（舰队初始化）"), target: nil, action: nil)
    private let steps = NSStackView()
    private let actions = NSStackView()
    private lazy var create = button(FormCopy.text("创建"), #selector(start))
    private lazy var closeButton = button(FormCopy.text("取消"), #selector(closeForm))
    private lazy var retry = button(FormCopy.text("重试"), #selector(advance))
    private lazy var undo = button(FormCopy.text("撤销"), #selector(cancelSetup))
    private lazy var inspectTerminal = button(FormCopy.text("核对终端"), #selector(showPendingTerminal))
    private lazy var confirmSent = button(FormCopy.text("已送达，完成创建"), #selector(finishAfterChecking))
    private lazy var confirmUnsent = button(FormCopy.text("没送达，重新发"), #selector(resendAfterChecking))
    private lazy var done = button(FormCopy.text("完成并打开终端"), #selector(finish))
    private lazy var reload = button(FormCopy.text("重读成员"), #selector(loadMembers))

    private init(
        parent: NSWindow?,
        env: FleetEnv,
        onDone: @escaping () -> Void,
        role fixed: Member.Role = .captain,
        parentKey: String? = nil,
        autoInitializeDefault: Bool = false,
        onAutoInitialize: ((String) -> Void)? = nil
    ) {
        self.initialParentKey = parentKey
        self.parent = parent
        self.env = env
        self.onDone = onDone
        self.onAutoInitialize = onAutoInitialize
        let title: String = switch fixed {
        case .secretary: FormCopy.text("新建书记")
        case .captain: FormCopy.text("新建舰长")
        case .deputy: FormCopy.text("新建副舰长")
        case .crew: FormCopy.text("新建舰员")
        }
        super.init(title: title, size: NSSize(width: 630, height: 650))
        add(heading(title))
        add(note(fixed == .secretary
            ? FormCopy.text("书记管全队：替你开舰长、派舰员。开好以后会自己登记进来。")
            : FormCopy.text("舰长会和你对话、安排工作。舰员通常由舰长自己登记，也可以在这里手动添加。")))
        for stack in [form, advanced, crew, steps] {
            stack.orientation = .vertical
            stack.alignment = .leading
            stack.spacing = 12
        }
        location.addItem(withTitle: FormCopy.text("在终端里开"))
        location.target = self
        location.action = #selector(updateForm)
        field(FormCopy.text("在哪里开"), location, hint: FormCopy.text("选择新对话打开的位置。"), in: form)
        provider.target = self
        provider.action = #selector(updateForm)
        field(FormCopy.text("选择桌面版"), provider, hint: FormCopy.text("执行位置：本地。对话在这台电脑的工作文件夹中运行。"), in: form)
        role.addItems(withTitles: [FormCopy.text("书记"), FormCopy.text("舰长"), FormCopy.text("舰员"), FormCopy.text("副舰长")])
        role.selectItem(at: fixed == .secretary ? 0 : (fixed == .crew ? 2 : (fixed == .deputy ? 3 : 1)))
        if fixed == .secretary { role.isEnabled = false }
        role.target = self
        role.action = #selector(updateForm)
        field(FormCopy.text("要建哪种成员"), role, hint: fixed == .secretary
            ? FormCopy.text("这一位就是书记，不能改成别的。一支舰队只认一位书记。")
            : FormCopy.text("副舰长归总舰长带队。舰员可归书记、舰长或副舰长。"), in: form)
        name.placeholderString = FormCopy.text("例如：读书会助手")
        name.delegate = self
        field(FormCopy.text("名字"), name, hint: FormCopy.text("写一个你能认出来的称呼。留空就不能创建。"), in: form)
        program.addItems(withTitles: programs.map { $0.program.rawValue })
        program.target = self
        program.action = #selector(selectProgram)
        field(FormCopy.text("用哪个程序"), program, hint: FormCopy.text("这里列出本机已装的程序。默认用列表里的第一个。"), in: form)
        let folders = NSStackView(views: [folder, button(FormCopy.text("选择文件夹…"), #selector(pickFolder)),
                                         button(FormCopy.text("用默认位置"), #selector(resetFolder))])
        field(FormCopy.text("工作文件夹"), folders, hint: FormCopy.text("这个程序从这里找文件。桌面版须选择已有文件夹。终端可以使用默认位置。"), in: form)
        brief.placeholderString = FormCopy.text("例如：整理每周读书笔记 / 检查网站链接 / 汇总借还记录")
        brief.delegate = self
        field(FormCopy.text("第一句话"), brief, hint: FormCopy.text("写下它要帮你做的事。桌面版可留空，稍后再聊。"), in: form)
        autoInitialize.state = (fixed == .secretary || autoInitializeDefault) ? .on : .off
        field(FormCopy.text("舰队初始化"), autoInitialize, hint: FormCopy.text("书记上任后自动扫描近 14 天本地助手会话，由书记区分舰长和舰员，再弹窗由你确认后建立。"), in: form)
        field(FormCopy.text("归哪个舰长"), captain, hint: FormCopy.text("由所选上级安排和验收工作。"), in: crew)
        captain.target = self
        captain.action = #selector(updateForm)
        add(crew, to: form)

        add(advancedButton, to: form, fill: false)
        command.delegate = self
        field(FormCopy.text("启动命令"), command, hint: FormCopy.text("这条命令负责打开你选的程序，已自动填好。改空后不能启动。"), in: advanced)
        field(FormCopy.text("默认联系对象"), primary, hint: FormCopy.text("勾选后，未指定接收方的消息会发给这位舰长。留空继续用当前默认舰长。"), in: advanced)
        let envs = NSStackView(views: [envLabel, button(FormCopy.text("选择文件…"), #selector(pickEnvironment)),
                                      button(FormCopy.text("清空"), #selector(resetEnvironment))])
        field(FormCopy.text("环境变量文件"), envs, hint: FormCopy.text("只有需要自定义账号或配置时才选。留空会用程序自己的设置。"), in: advanced)
        add(advanced, to: form)
        advanced.isHidden = true
        add(form)
        add(steps)
        steps.isHidden = true
        add(status)
        actions.spacing = 8
        for action in [closeButton, reload, create, retry, undo, inspectTerminal, confirmSent, confirmUnsent, done] {
            actions.addArrangedSubview(action)
        }
        create.keyEquivalent = "\r"
        done.keyEquivalent = "\r"
        add(actions, fill: false)
        selectProgram()
    }

    private var draft: NewMemberDraft {
        var item = NewMemberDraft()
        item.name = name.stringValue
        item.brief = brief.stringValue
        item.program = programs[safe: program.indexOfSelectedItem]?.program
        item.command = command.stringValue
        switch role.indexOfSelectedItem {
        case 0: item.role = .secretary
        case 3: item.role = .deputy
        case 2: item.role = .crew
        default: item.role = .captain
        }
        item.captain = captain.selectedItem?.representedObject as? String
        item.main = primary.state == .on
        item.envFile = chosenFile
        item.folder = chosenFolder
        return item
    }

    func controlTextDidChange(_ notification: Notification) { updateForm() }

    @objc private func loadMembers() {
        reload.isHidden = true
        create.isEnabled = false
        status.stringValue = FormCopy.text("正在读取已有成员…")
        Task {
            do {
                let service = FleetMembers(env)
                let loaded = try await service.list()
                desktops = try await service.desktops()
                location.removeAllItems()
                if !programs.isEmpty { location.addItem(withTitle: FormCopy.text("在终端里开")) }
                if !desktops.isEmpty {
                    location.addItem(withTitle: FormCopy.text("在桌面版里开"))
                    location.lastItem?.representedObject = "desktop"
                }
                provider.removeAllItems()
                provider.addItems(withTitles: desktops.map(\.name))
                table = loaded
                parentRole = nil
                updateForm()
            } catch {
                status.stringValue = FormCopy.text("读不到成员名单。%@", String(error.localizedDescription))
                reload.isHidden = false
            }
        }
    }

    @objc private func selectProgram() {
        if let selected = programs[safe: program.indexOfSelectedItem] {
            command.stringValue = selected.program.launchCommand(path: selected.path)
        }
        updateForm()
    }

    private var parentRole: Member.Role?

    private func updateParents() {
        let role = draft.role
        guard let table, parentRole != role else { return }
        parentRole = role
        captain.removeAllItems()
        if role == .deputy { captain.addItem(withTitle: FormCopy.text("请选择")) }
        for member in table.parentChoices(for: role) {
            let option = NSMenuItem(title: member.name, action: nil, keyEquivalent: "")
            option.representedObject = member.key
            captain.menu?.addItem(option)
        }
        if role == .deputy, let key = initialParentKey {
            let index = captain.indexOfItem(withRepresentedObject: key)
            if index >= 0 { captain.selectItem(at: index) }
            initialParentKey = nil
        }
        if role == .crew, let key = table.mainCaptain?.key {
            captain.selectItem(at: captain.indexOfItem(withRepresentedObject: key))
        }
    }

    @objc private func updateForm() {
        guard !openingDesktop, progress == nil else { return }
        updateParents()
        let item = draft
        let inDesktop = desktop != nil
        provider.superview?.isHidden = !inDesktop
        program.superview?.isHidden = inDesktop
        advancedButton.isHidden = inDesktop
        if inDesktop { advanced.isHidden = true; advancedButton.title = FormCopy.text("高级设置 ▸") }
        crew.isHidden = !item.role.hasParent
        autoInitialize.superview?.isHidden = item.role != .secretary || onAutoInitialize == nil
        if item.role != .captain { primary.state = .off }
        primary.isEnabled = item.role == .captain
        switch item.role {
        case .secretary:
            create.title = FormCopy.text("创建书记")
            window?.title = FormCopy.text("新建书记")
        case .deputy:
            create.title = FormCopy.text("创建副舰长")
            window?.title = FormCopy.text("新建副舰长")
        case .crew:
            create.title = FormCopy.text("创建舰员")
            window?.title = FormCopy.text("新建舰员")
        case .captain:
            create.title = FormCopy.text("创建舰长")
            window?.title = FormCopy.text("新建舰长")
        }
        let key = NewMemberDraft.key(name: item.name, used: Set(table?.members.map(\.key) ?? []))
        folder.stringValue = chosenFolder?.path ?? (inDesktop ? FormCopy.text("请选择已有文件夹") : FormCopy.text("默认：舰队文件夹 / %@ / %@", item.role.workspaceDirectory, key))
        envLabel.stringValue = chosenFile?.lastPathComponent ?? FormCopy.text("未选择")
        let issue = item.issue(captains: Set(table?.parentChoices(for: item.role).map(\.key) ?? []), desktop: inDesktop)
        create.isEnabled = table != nil && issue == nil
        create.isHidden = false
        closeButton.isHidden = false
        canClose = true
        if table != nil { status.stringValue = issue.map { FormCopy.text($0) } ?? FormCopy.text("点击创建后，软件会打开对话并告诉它要负责的事。") }
        for action in [retry, undo, inspectTerminal, confirmSent, confirmUnsent, done] { action.isHidden = true }
    }

    @objc private func toggleAdvanced(_ sender: NSButton) {
        advanced.isHidden.toggle()
        sender.title = advanced.isHidden ? FormCopy.text("高级设置 ▸") : FormCopy.text("高级设置 ▾")
    }

    @objc private func pickFolder() { choose(folderOnly: true) }
    @objc private func pickEnvironment() { choose(folderOnly: false) }
    @objc private func resetFolder() { chosenFolder = nil; updateForm() }
    @objc private func resetEnvironment() { chosenFile = nil; updateForm() }

    private func choose(folderOnly: Bool) {
        guard let window else { return }
        let picker = NSOpenPanel()
        picker.canChooseDirectories = folderOnly
        picker.canChooseFiles = !folderOnly
        picker.canCreateDirectories = folderOnly
        picker.prompt = FormCopy.text("选择")
        picker.beginSheetModal(for: window) { [weak self] response in
            guard response == .OK, let self else { return }
            if folderOnly { chosenFolder = picker.url } else { chosenFile = picker.url }
            updateForm()
        }
    }

    @objc private func start() {
        guard progress == nil, create.isEnabled, let table else { return }
        let item = draft
        let key = NewMemberDraft.key(name: item.name, used: Set(table.members.map(\.key)))
        if let desktop {
            openingDesktop = true
            form.isHidden = true
            create.isEnabled = false
            closeButton.isHidden = true
            canClose = false
            status.stringValue = FormCopy.text("正在后台创建本地对话…")
            Task {
                do {
                    try await FleetMembers(env).add(key: key, name: item.name, role: item.role,
                        captain: item.role.hasParent ? item.captain : nil, source: .desktop(desktop.id),
                        cwd: item.folder?.path, brief: item.brief.isEmpty ? nil : item.brief, start: true)
                    let shouldInit = item.role == .secretary && autoInitialize.state == .on
                    canClose = true
                    dismiss()
                    onDone()
                    let client = (parent as? ClientWindow) ?? NSApp.windows.compactMap { $0 as? ClientWindow }.first
                    client?.selectChat(key: key, name: item.name)
                    if shouldInit { onAutoInitialize?(key) }
                } catch {
                    openingDesktop = false
                    form.isHidden = false
                    updateForm()
                    status.stringValue = error.localizedDescription
                }
            }
            return
        }
        let setup = NewMemberSetup(env: env, key: key, draft: item,
                                   captainName: table.leads.first { $0.key == item.captain }?.name)
        self.setup = setup
        progress = setup.progress()
        form.isHidden = true
        steps.isHidden = false
        scrollToTop()
        advance()
    }

    @objc private func advance() { Task { await progress?.advance(onChange: refresh) } }
    @objc private func finishAfterChecking() { Task { await progress?.confirmWelcome(onChange: refresh) } }
    @objc private func resendAfterChecking() { Task { await progress?.retryUnsentWelcome(onChange: refresh) } }
    @objc private func cancelSetup() {
        Task {
            await progress?.cancel(onChange: refresh)
            if progress?.undone == true {
                teardownTerminal()
                progress = nil
                setup = nil
                form.isHidden = false
                steps.isHidden = true
                updateForm()
                loadMembers()
            }
        }
    }

    private func refresh() {
        guard let progress else { return }
        let index = NewMemberStep.allCases.firstIndex { $0 == progress.next } ?? NewMemberStep.allCases.count
        for view in steps.arrangedSubviews {
            steps.removeArrangedSubview(view)
            view.removeFromSuperview()
        }
        for (offset, step) in NewMemberStep.allCases.enumerated() {
            let marker = offset < index ? "✓" : offset == index ? "→" : "○"
            add(note("\(marker)  \(FormCopy.text(step.label))"), to: steps)
        }
        let failed = progress.failure != nil && !progress.busy
        canClose = false
        closeButton.isHidden = true
        create.isHidden = true
        retry.isHidden = !failed || progress.uncertain
        undo.isHidden = !failed
        inspectTerminal.isHidden = !failed || (progress.next != .ready && progress.next != .welcome)
        confirmSent.isHidden = !failed || !progress.uncertain
        confirmUnsent.isHidden = !failed || !progress.uncertain
        done.isHidden = progress.next != nil
        status.stringValue = progress.failure ?? (progress.next == nil ? FormCopy.text("创建完成，可以打开终端开始对话。") : FormCopy.text("正在%@…", FormCopy.text(progress.next?.label ?? "")))
    }

    @objc private func showPendingTerminal() {
        guard let setup else { return }
        if terminalPanel == nil {
            let panel = NSPanel(contentRect: NSRect(x: 0, y: 0, width: 700, height: 480),
                                styleMask: [.titled, .closable, .resizable, .utilityWindow], backing: .buffered, defer: false)
            panel.isReleasedWhenClosed = false
            panel.title = FormCopy.text("核对第一句话")
            let tab = TerminalTab(env: env, key: setup.key, name: name.stringValue)
            panel.contentView = tab
            terminalPanel = panel
            terminalTab = tab
        }
        terminalPanel?.center()
        terminalPanel?.makeKeyAndOrderFront(nil)
        terminalTab?.focusTerminal()
    }

    private func teardownTerminal() {
        terminalTab?.closeTab()
        terminalPanel?.close()
        terminalPanel = nil
        terminalTab = nil
    }

    @objc private func finish() {
        guard let setup, progress?.next == nil else { return }
        let key = setup.key
        let displayName = name.stringValue
        let shouldInit = draft.role == .secretary && autoInitialize.state == .on
        let client = (parent as? ClientWindow) ?? NSApp.windows.compactMap { $0 as? ClientWindow }.first
        canClose = true
        if let client {
            teardownTerminal()
            dismiss()
            onDone()
            client.presentTerminal(key: key, name: displayName)
        } else {
            showPendingTerminal()
            terminalPanel?.title = displayName
            terminalPanel?.isReleasedWhenClosed = true
            dismiss()
            onDone()
        }
        if shouldInit { onAutoInitialize?(key) }
    }

    @objc private func closeForm() { dismiss() }
}

private extension Array {
    subscript(safe index: Int) -> Element? { indices.contains(index) ? self[index] : nil }
}
