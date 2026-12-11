import AppKit
import FleetCore

@MainActor
final class FirstRunController: NSObject {
    let window: NSWindow
    var onInterfaceStyleChanged: ((InterfaceStyle) -> Void)?
    var onWatchDemo: (() -> Void)?
    var onNewCaptain: (() -> Void)?
    var onImport: (() -> Void)?

    private var step: FirstRunStep
    private let preferences: DisplayPreferences
    private let displays: () -> [RailDisplay]
    private var styleButtons: [(NSButton, InterfaceStyle)] = []
    private var report = DependencyReport(tools: [], canContinue: false)
    private var checking = false
    private let body = NSView()
    private let backButton = NSButton(title: FormCopy.text("上一步"), target: nil, action: nil)
    private let nextButton = NSButton(title: FormCopy.text("下一步"), target: nil, action: nil)
    private let errorLabel = NSTextField(wrappingLabelWithString: "")

    private static func contentHeight(for step: FirstRunStep) -> CGFloat {
        switch step {
        case .intro: 380
        case .machine: 540
        case .folder: 300
        case .choice: 495
        }
    }

    init(
        startAt step: FirstRunStep = .intro,
        preferences: DisplayPreferences = DisplayEnvironment.preferences,
        displays: @escaping () -> [RailDisplay] = { DisplayEnvironment.screens.map(\.display) }
    ) {
        self.step = step
        self.preferences = preferences
        self.displays = displays
        window = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 640, height: Self.contentHeight(for: step)),
            styleMask: [.titled, .closable, .miniaturizable],
            backing: .buffered,
            defer: false
        )
        super.init()
        window.title = FormCopy.text("开始使用 Starfix")
        window.isReleasedWhenClosed = false
        let content = NSView(frame: window.contentView?.bounds ?? .zero)
        content.autoresizingMask = [.width, .height]
        window.contentView = content

        let header = NSStackView()
        header.orientation = .horizontal
        header.alignment = .centerY
        header.spacing = 8
        header.translatesAutoresizingMaskIntoConstraints = false
        let mark = BrandMarkView(frame: NSRect(x: 0, y: 0, width: 18, height: 16))
        mark.translatesAutoresizingMaskIntoConstraints = false
        let title = NSTextField(labelWithString: "Starfix")
        title.font = NSFont.systemFont(ofSize: 20, weight: .bold)
        header.addArrangedSubview(mark)
        header.addArrangedSubview(title)

        body.translatesAutoresizingMaskIntoConstraints = false
        errorLabel.translatesAutoresizingMaskIntoConstraints = false
        errorLabel.textColor = .systemRed
        errorLabel.font = NSFont.systemFont(ofSize: 12)
        errorLabel.maximumNumberOfLines = 3

        backButton.target = self
        backButton.action = #selector(goBack)
        backButton.bezelStyle = .rounded
        nextButton.target = self
        nextButton.action = #selector(goNext)
        nextButton.bezelStyle = .rounded
        nextButton.keyEquivalent = "\r"
        let footer = NSStackView(views: [backButton, NSView(), nextButton])
        footer.orientation = .horizontal
        footer.translatesAutoresizingMaskIntoConstraints = false

        content.addSubview(header)
        content.addSubview(body)
        content.addSubview(errorLabel)
        content.addSubview(footer)
        NSLayoutConstraint.activate([
            mark.widthAnchor.constraint(equalToConstant: 18),
            mark.heightAnchor.constraint(equalToConstant: 16),
            header.topAnchor.constraint(equalTo: content.topAnchor, constant: 20),
            header.leadingAnchor.constraint(equalTo: content.leadingAnchor, constant: 24),
            body.topAnchor.constraint(equalTo: header.bottomAnchor, constant: 16),
            body.leadingAnchor.constraint(equalTo: content.leadingAnchor, constant: 24),
            body.trailingAnchor.constraint(equalTo: content.trailingAnchor, constant: -24),
            errorLabel.leadingAnchor.constraint(equalTo: body.leadingAnchor),
            errorLabel.trailingAnchor.constraint(equalTo: body.trailingAnchor),
            errorLabel.bottomAnchor.constraint(equalTo: footer.topAnchor, constant: -8),
            body.bottomAnchor.constraint(equalTo: errorLabel.topAnchor, constant: -8),
            footer.leadingAnchor.constraint(equalTo: content.leadingAnchor, constant: 24),
            footer.trailingAnchor.constraint(equalTo: content.trailingAnchor, constant: -24),
            footer.bottomAnchor.constraint(equalTo: content.bottomAnchor, constant: -16),
            footer.heightAnchor.constraint(equalToConstant: 32),
        ])
        window.center()
        rebuild()
    }

    func show() {
        window.center()
        window.makeKeyAndOrderFront(nil)
        NSApp.activate()
    }

    private func rebuild() {
        let targetHeight = Self.contentHeight(for: step)
        if let content = window.contentView, content.bounds.height != targetHeight {
            window.setContentSize(NSSize(width: content.bounds.width, height: targetHeight))
        }
        body.subviews.forEach { $0.removeFromSuperview() }
        styleButtons.removeAll()
        errorLabel.stringValue = ""
        let stack = NSStackView()
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 12
        stack.translatesAutoresizingMaskIntoConstraints = false
        switch step {
        case .intro:
            stack.addArrangedSubview(wrapping(
                FormCopy.text("你说想做什么，舰长把话拆成任务派出去，舰员做完交回来。"),
                size: 16, weight: .semibold
            ))
            stack.addArrangedSubview(roleRow(
                symbol: "person.fill",
                title: FormCopy.text("你（负责人）"),
                text: FormCopy.text("你决定要做什么，在软件里说出来。")
            ))
            stack.addArrangedSubview(roleRow(
                symbol: "flag.fill",
                title: FormCopy.text("舰长"),
                text: FormCopy.text("把你的话拆成任务，派给合适的人，做完再验收。")
            ))
            stack.addArrangedSubview(roleRow(
                symbol: "wrench.and.screwdriver.fill",
                title: FormCopy.text("舰员"),
                text: FormCopy.text("接过任务去做，做完交回执。")
            ))
        case .machine:
            stack.addArrangedSubview(wrapping(L(MemoryAdvice.zh, MemoryAdvice.en, FormCopy.language), size: 12))
            stack.addArrangedSubview(wrapping(FormCopy.text("先看这台电脑齐不齐。缺的可以先装，装好再检查一次。不会因为缺东西就退出。"), size: 13))
            if checking {
                stack.addArrangedSubview(wrapping(FormCopy.text("正在检查…"), size: 13, weight: .semibold))
            } else {
                for tool in report.tools {
                    stack.addArrangedSubview(toolRow(tool))
                }
                if !report.canContinue {
                    stack.addArrangedSubview(wrapping(FormCopy.text("至少要有 tmux、Python 3，以及一个能当舰长或舰员的程序，才能继续。"), size: 12))
                }
            }
            let recheck = NSButton(title: FormCopy.text("重新检查"), target: self, action: #selector(recheck))
            recheck.bezelStyle = .rounded
            stack.addArrangedSubview(recheck)
        case .folder:
            stack.addArrangedSubview(wrapping(FormCopy.text("舰队的清单、对话和回执都放在这个文件夹里。可以换地方。没有的话，下一步会建一个空的。"), size: 13))
            let field = NSTextField(string: folderPath())
            field.placeholderString = FormCopy.text("文件夹路径")
            field.translatesAutoresizingMaskIntoConstraints = false
            field.identifier = NSUserInterfaceItemIdentifier("fleet-folder")
            let choose = NSButton(title: FormCopy.text("选择…"), target: self, action: #selector(chooseFolder))
            choose.bezelStyle = .rounded
            let row = NSStackView(views: [field, choose])
            row.orientation = .horizontal
            row.translatesAutoresizingMaskIntoConstraints = false
            field.widthAnchor.constraint(greaterThanOrEqualToConstant: 360).isActive = true
            stack.addArrangedSubview(row)
        case .choice:
            stack.addArrangedSubview(wrapping(FormCopy.text("文件夹已经准备好。接下来想先看一眼，还是直接开始？"), size: 13))
            stack.addArrangedSubview(interfaceStyleSection())
            stack.addArrangedSubview(choiceButton(
                title: FormCopy.text("先看演示"),
                detail: FormCopy.text("用一份假舰队看窗口怎么动，不会碰到你自己的会话。"),
                action: #selector(watchDemo)
            ))
            stack.addArrangedSubview(choiceButton(
                title: FormCopy.text("新建第一个舰长"),
                detail: FormCopy.text("起一位听你指挥的舰长。"),
                action: #selector(newCaptain)
            ))
            stack.addArrangedSubview(choiceButton(
                title: FormCopy.text("把我已经在用的 agent 会话搬进来"),
                detail: FormCopy.text("按各家自己的会话记录来找，不管原来开在哪个窗口里。"),
                action: #selector(importFleet)
            ))
        }
        body.addSubview(stack)
        NSLayoutConstraint.activate([
            stack.topAnchor.constraint(equalTo: body.topAnchor),
            stack.leadingAnchor.constraint(equalTo: body.leadingAnchor),
            stack.trailingAnchor.constraint(equalTo: body.trailingAnchor),
        ])
        backButton.isEnabled = step != .intro
        nextButton.isHidden = step == .choice
        let folder = (body.viewWithTag(0) as? NSTextField)?.stringValue ?? folderPath()
        let typed = folderFieldText() ?? folder
        nextButton.isEnabled = !checking && FirstRunGate.canAdvance(
            from: step,
            dependenciesCanContinue: report.canContinue,
            folderPath: step == .folder ? typed : folder
        )
        if step == .machine && report.tools.isEmpty && !checking {
            recheck()
        }
    }

    private func folderFieldText() -> String? {
        guard let field = body.subviews.first?.subviews.compactMap({ $0 as? NSStackView }).flatMap(\.arrangedSubviews).compactMap({ $0 as? NSTextField }).first(where: {
            $0.identifier?.rawValue == "fleet-folder"
        }) else { return nil }
        return field.stringValue
    }

    private func folderPath() -> String {
        let saved = SettingsStore.load(homeDirectory: HomeDirectory.current()).fleetHome
        if let saved, !saved.isEmpty { return saved }
        return FleetFolder.defaultPath(homeDirectory: HomeDirectory.current())
    }

    @objc private func goBack() {
        guard let previous = FirstRunStep(rawValue: step.rawValue - 1) else { return }
        step = previous
        rebuild()
    }

    @objc private func goNext() {
        if step == .folder {
            let path = (folderFieldText() ?? folderPath()).trimmingCharacters(in: .whitespacesAndNewlines)
            do {
                _ = try FleetFolder.prepare(path)
                var saved = SettingsStore.load(homeDirectory: HomeDirectory.current())
                saved.fleetHome = path
                if let tmux = report.status("tmux")?.path {
                    saved.tmuxPath = tmux
                }
                try SettingsStore.save(saved, homeDirectory: HomeDirectory.current())
            } catch {
                errorLabel.stringValue = FormCopy.text("这个文件夹建不了。请换一个你有权限的位置。")
                return
            }
        }
        guard let next = FirstRunStep(rawValue: step.rawValue + 1) else { return }
        step = next
        rebuild()
    }

    @objc private func recheck() {
        checking = true
        rebuild()
        Task.detached { [weak self] in
            let report = DependencyProbe.run()
            await MainActor.run {
                guard let self else { return }
                self.report = report
                self.checking = false
                self.rebuild()
            }
        }
    }

    @objc private func chooseFolder() {
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.canCreateDirectories = true
        panel.prompt = FormCopy.text("选择")
        panel.beginSheetModal(for: window) { [weak self] response in
            guard response == .OK, let url = panel.url, let self else { return }
            self.folderField()?.stringValue = url.path
            self.rebuildKeepingFolder(url.path)
        }
    }

    private func rebuildKeepingFolder(_ path: String) {
        rebuild()
        folderField()?.stringValue = path
        nextButton.isEnabled = FirstRunGate.canAdvance(from: .folder, dependenciesCanContinue: true, folderPath: path)
    }

    private func folderField() -> NSTextField? {
        body.subviews.first?.subviews.compactMap { $0 as? NSStackView }.flatMap(\.arrangedSubviews).compactMap { $0 as? NSTextField }.first {
            $0.identifier?.rawValue == "fleet-folder"
        }
    }

    @objc private func watchDemo() { onWatchDemo?() }
    @objc private func newCaptain() { onNewCaptain?() }
    @objc private func importFleet() { onImport?() }

    private func interfaceStyleSection() -> NSView {
        let heading = NSTextField(labelWithString: FormCopy.text("界面样式"))
        heading.font = NSFont.systemFont(ofSize: 13, weight: .semibold)
        let hint = wrapping(FormCopy.text("选一种顺手的摆法，之后随时可以在设置或菜单栏里切换。"), size: 11)
        hint.textColor = .secondaryLabelColor
        let current = preferences.interfaceStyle
        let options: [(InterfaceStyle, String, String)] = [
            (.full, FormCopy.text("完整"), FormCopy.text("默认主窗口，成员、聊天和终端都在同一个窗口里。")),
            (.minimal, FormCopy.text("极简"), FormCopy.text("桌面浮窗：输入框与聊天框连在一起，成员栏停在旁，状态条置顶，失焦缩成圆图标。")),
        ]
        let section = NSStackView()
        section.orientation = .vertical
        section.alignment = .leading
        section.spacing = 6
        section.addArrangedSubview(heading)
        section.addArrangedSubview(hint)
        for (style, title, detail) in options {
            let radio = NSButton(radioButtonWithTitle: title, target: self, action: #selector(selectInterfaceStyle(_:)))
            radio.font = NSFont.systemFont(ofSize: 13, weight: .medium)
            radio.state = style == current ? .on : .off
            styleButtons.append((radio, style))
            let text = wrapping(detail, size: 11, inset: 72)
            text.textColor = .secondaryLabelColor
            let row = NSStackView(views: [radio, text])
            row.orientation = .vertical
            row.alignment = .leading
            row.spacing = 1
            section.addArrangedSubview(row)
        }
        return section
    }

    @objc private func selectInterfaceStyle(_ sender: NSButton) {
        guard let style = styleButtons.first(where: { $0.0 === sender })?.1 else { return }
        if let onInterfaceStyleChanged {
            onInterfaceStyleChanged(style)
        } else {
            DisplayChoice.interfaceStyle(style).apply(to: preferences, among: displays())
        }
        let active = preferences.interfaceStyle
        for (button, item) in styleButtons {
            button.state = item == active ? .on : .off
        }
    }

    private func wrapping(_ text: String, size: CGFloat, weight: NSFont.Weight = .regular, inset: CGFloat = 48) -> NSTextField {
        let label = NSTextField(wrappingLabelWithString: text)
        label.font = NSFont.systemFont(ofSize: size, weight: weight)
        let width = window.contentView?.bounds.width ?? 640
        label.preferredMaxLayoutWidth = max(200, width - inset)
        label.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        return label
    }

    private func roleRow(symbol: String, title: String, text: String) -> NSView {
        let icon = NSImageView()
        icon.image = NSImage(systemSymbolName: symbol, accessibilityDescription: title)
        icon.symbolConfiguration = NSImage.SymbolConfiguration(pointSize: 22, weight: .regular)
        icon.translatesAutoresizingMaskIntoConstraints = false
        icon.widthAnchor.constraint(equalToConstant: 36).isActive = true
        icon.heightAnchor.constraint(equalToConstant: 36).isActive = true
        let name = NSTextField(labelWithString: title)
        name.font = NSFont.systemFont(ofSize: 14, weight: .semibold)
        let detail = wrapping(text, size: 12, inset: 96)
        detail.textColor = .secondaryLabelColor
        let words = NSStackView(views: [name, detail])
        words.orientation = .vertical
        words.alignment = .leading
        words.spacing = 2
        let row = NSStackView(views: [icon, words])
        row.orientation = .horizontal
        row.alignment = .centerY
        row.spacing = 10
        return row
    }

    private func toolRow(_ tool: ToolStatus) -> NSView {
        let mark = NSTextField(labelWithString: tool.found ? "✓" : "✗")
        mark.textColor = tool.found ? .systemGreen : .systemRed
        mark.font = NSFont.systemFont(ofSize: 14, weight: .bold)
        let name = NSTextField(labelWithString: displayName(tool.name))
        name.font = NSFont.systemFont(ofSize: 13, weight: .semibold)
        let purpose = wrapping(FormCopy.text(DependencyCheck.purpose(of: tool.name)), size: 12)
        purpose.textColor = .secondaryLabelColor
        let words = NSStackView(views: [name, purpose])
        words.orientation = .vertical
        words.alignment = .leading
        words.spacing = 2
        let row = NSStackView(views: [mark, words])
        row.orientation = .horizontal
        row.alignment = .top
        row.spacing = 8
        if !tool.found, !DependencyCheck.installCommand(for: tool.name).isEmpty {
            let copy = NSButton(title: FormCopy.text("复制安装命令"), target: self, action: #selector(copyInstall(_:)))
            copy.bezelStyle = .rounded
            copy.identifier = NSUserInterfaceItemIdentifier(tool.name)
            row.addArrangedSubview(copy)
        }
        return row
    }

    private func choiceButton(title: String, detail: String, action: Selector) -> NSView {
        let button = NSButton(title: title, target: self, action: action)
        button.bezelStyle = .rounded
        button.font = NSFont.systemFont(ofSize: 14, weight: .semibold)
        let text = wrapping(detail, size: 12)
        text.textColor = .secondaryLabelColor
        button.widthAnchor.constraint(equalToConstant: 280).isActive = true
        let column = NSStackView(views: [button, text])
        column.orientation = .vertical
        column.alignment = .leading
        column.spacing = 2
        return column
    }

    private func displayName(_ name: String) -> String {
        switch name {
        case "tmux": return "tmux"
        case "python3": return "Python 3"
        case "cursor-agent": return "Cursor"
        default: return name
        }
    }

    @objc private func copyInstall(_ sender: NSButton) {
        guard let name = sender.identifier?.rawValue else { return }
        let command = DependencyCheck.installCommand(for: name)
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(command, forType: .string)
        sender.title = FormCopy.text("已复制")
    }
}
