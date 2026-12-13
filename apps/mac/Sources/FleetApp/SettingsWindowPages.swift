import AppKit
import FleetCore

extension SettingsController {
    func buildPages() {
        buildGeneralPage(makePage(.general))
        buildAppearancePage(makePage(.appearance))
        buildComposerPage(makePage(.composer))
        buildNotificationsPage(makePage(.notifications))
        apiPage.build(in: makePage(.apiAllowance), settings: self)
        buildMembersPage(makePage(.members))
        buildConnectionsPage(makePage(.connections))
        buildPointerPage(makePage(.pointer))
    }

    private func makePage(_ category: SettingsCategory) -> NSStackView {
        let page = NSStackView()
        page.orientation = .vertical
        page.alignment = .leading
        page.spacing = 14
        page.translatesAutoresizingMaskIntoConstraints = false
        page.wantsLayer = true
        page.identifier = NSUserInterfaceItemIdentifier("settings.page." + category.rawValue)

        let title = NSTextField(labelWithString: "")
        title.font = .systemFont(ofSize: 17, weight: .bold)
        title.textColor = .labelColor
        title.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)

        let subtitle = noteLabel("", "", extraInset: 0)
        subtitle.font = .systemFont(ofSize: 12)
        translations.append {
            title.stringValue = category.title($0)
            subtitle.stringValue = category.subtitle($0)
        }
        pageHeaders[category] = (title, subtitle)

        let headerBox = NSStackView(views: [title, subtitle])
        headerBox.orientation = .vertical
        headerBox.alignment = .leading
        headerBox.spacing = 3
        headerBox.translatesAutoresizingMaskIntoConstraints = false
        page.addArrangedSubview(headerBox)
        headerBox.widthAnchor.constraint(equalTo: page.widthAnchor).isActive = true

        pagesContainer.addArrangedSubview(page)
        page.widthAnchor.constraint(equalTo: pagesContainer.widthAnchor).isActive = true
        pageViews[category] = page
        return page
    }

    func makeCard(
        id: String,
        zh: String,
        en: String,
        collapsible: Bool = false,
        badge: (SettingsBadgeView.Tone, String, String)? = nil
    ) -> SettingsCardView {
        let card = SettingsCardView(
            sectionId: id,
            collapsible: collapsible,
            badgeTone: badge?.0,
            motionProvider: { [weak self] in self?.motion ?? .system }
        )
        translations.append { lang in
            card.titleLabel.stringValue = L(zh, en, lang)
            if let badge {
                card.setBadgeText(L(badge.1, badge.2, lang))
            }
            if collapsible {
                card.setToggleAccessibility(
                    expandedLabel: L("展开此区块", "Expand section", lang),
                    collapsedLabel: L("收起此区块", "Collapse section", lang)
                )
            }
        }
        card.onToggle = { [weak self] _ in
            guard let self else { return }
            card.setToggleAccessibility(
                expandedLabel: L("展开此区块", "Expand section", self.lang),
                collapsedLabel: L("收起此区块", "Collapse section", self.lang)
            )
        }
        cardsById[id] = card
        return card
    }

    func addCard(_ card: SettingsCardView, to page: NSStackView) {
        page.addArrangedSubview(card)
        card.widthAnchor.constraint(equalTo: page.widthAnchor).isActive = true
    }

    private func buildGeneralPage(_ page: NSStackView) {
        let langCard = makeCard(
            id: "general.language",
            zh: "语言",
            en: "Language",
            badge: (.saveRequired, "需点保存", "Save to apply")
        )
        languagePopup.addItems(withTitles: ["中文", "English"])
        languagePopup.identifier = NSUserInterfaceItemIdentifier("settings.language")
        langCard.addRow(controlRow(
            titleZh: "界面语言",
            titleEn: "Interface language",
            noteZh: "切换语言后，点击右下角「保存」立即生效。",
            noteEn: "Click Save in the bottom right to apply a language change.",
            control: languagePopup
        ))
        addCard(langCard, to: page)

        let pathsCard = makeCard(
            id: "general.paths",
            zh: "路径与数据来源",
            en: "Paths & Data Sources",
            collapsible: true,
            badge: (.saveRequired, "需点保存", "Save to apply")
        )
        homeField.identifier = NSUserInterfaceItemIdentifier("settings.path.home")
        tmuxField.identifier = NSUserInterfaceItemIdentifier("settings.path.tmux")
        tokensField.identifier = NSUserInterfaceItemIdentifier("settings.path.tokens")
        quotaField.identifier = NSUserInterfaceItemIdentifier("settings.path.quota")

        translations.append { [weak self] lang in
            self?.tmuxField.placeholderString = L("留空自动查找", "Leave blank to auto-detect", lang)
            self?.tokensField.placeholderString = L("留空使用默认来源", "Leave blank for default address", lang)
            self?.quotaField.placeholderString = L("留空使用默认命令", "Leave blank for default command", lang)
        }

        pathsCard.addRow(pathRow(
            titleZh: "舰队文件夹",
            titleEn: "Fleet folder",
            badgeZh: "可选 · 留空用默认目录",
            badgeEn: "Optional · Default if blank",
            field: homeField,
            choose: #selector(chooseHome),
            noteZh: nil,
            noteEn: nil
        ))
        pathsCard.addRow(pathRow(
            titleZh: "终端复用工具位置",
            titleEn: "tmux location",
            badgeZh: "可选",
            badgeEn: "Optional",
            field: tmuxField,
            choose: #selector(chooseTmux),
            noteZh: "更改舰队文件夹或终端复用工具位置后，请重新启动。悬停输入框可查看完整路径。",
            noteEn: "Restart after changing the fleet folder or tmux location. Hover a field to view its full path."
        ))
        pathsCard.addRow(pathRow(
            titleZh: "词元来源地址",
            titleEn: "Token source address",
            badgeZh: "可选",
            badgeEn: "Optional",
            field: tokensField,
            choose: nil,
            noteZh: nil,
            noteEn: nil
        ))
        pathsCard.addRow(pathRow(
            titleZh: "额度来源命令",
            titleEn: "Quota source command",
            badgeZh: "可选",
            badgeEn: "Optional",
            field: quotaField,
            choose: nil,
            noteZh: "以上两项保存在舰队文件夹中，下次刷新生效；若启动时已指定来源，以启动时的为准。",
            noteEn: "Saved in the fleet folder for the next refresh. Sources provided at launch take precedence."
        ))
        addCard(pathsCard, to: page)

        let maintCard = makeCard(
            id: "general.maintenance",
            zh: "维护与帮助",
            en: "Maintenance & Help",
            collapsible: true
        )
        let initFleetButton = actionButton("开始舰队初始化…", "Initialize Fleet…", #selector(initializeFleet))
        maintCard.addRow(controlRow(
            titleZh: "舰队初始化",
            titleEn: "Fleet Initialization",
            noteZh: "还没有书记时会先创建书记，再自动整理最近 14 天的本地助手会话，由你勾选确认后建立舰队。",
            noteEn: "Creates a Secretary first if needed, then classifies the last 14 days of local sessions for you to review and confirm.",
            control: initFleetButton
        ))
        let diagButton = actionButton("把诊断发给舰长…", "Send diagnostics to the captain…", #selector(sendDiagnostics(_:)))
        maintCard.addRow(controlRow(
            titleZh: "诊断报告",
            titleEn: "Diagnostics",
            noteZh: "收集环境信息与脱敏日志，发送前会弹窗供你逐项核对。",
            noteEn: "Collects environment info and redacted logs for you to review before sending.",
            control: diagButton
        ))
        addCard(maintCard, to: page)
    }

    private func buildAppearancePage(_ page: NSStackView) {
        let layoutCard = makeCard(
            id: "appearance.layout",
            zh: "外观与窗口布局",
            en: "Appearance & Window Layout",
            badge: (.immediate, "即时生效", "Applies immediately")
        )
        layoutCard.addRow(controlRow(
            titleZh: "界面样式",
            titleEn: "Interface Style",
            noteZh: "完整：默认主窗口布局；极简：桌面浮窗布局（输入框与聊天框连在一起，成员栏停在旁，状态条置顶，失焦缩成圆图标）。切换时会记住两边各自的摆法。",
            noteEn: "Full: default main-window layout. Minimal: floating desktop layout (grouped composer and chat, docked member bar, top status bar, collapses to the orb on blur). Each style remembers its own layout.",
            control: picker(DisplayChoice.interfaceStyles)
        ))
        layoutCard.addRow(controlRow(
            titleZh: "成员栏停靠边",
            titleEn: "Member Bar Edge",
            noteZh: "选择成员栏贴靠在屏幕的左侧还是右侧。",
            noteEn: "Choose which edge of the screen the member bar attaches to.",
            control: picker(DisplayChoice.sides)
        ))
        let sessionFlagPicker = picker(DisplayChoice.sessionFlagSides)
        sessionFlagPicker.identifier = NSUserInterfaceItemIdentifier("settings.sessionFlagSide")
        layoutCard.addRow(controlRow(
            titleZh: "回复摘要导航",
            titleEn: "Reply Summary Navigation",
            noteZh: "在成员对话栏侧边显示每轮回复刻度，上下滑动时将当前回复摘要固定在顶部。",
            noteEn: "Show reply ticks along the edge of member chats and pin the active reply summary at the top while scrolling.",
            control: sessionFlagPicker
        ))

        let reset = actionButton("全部位置复位", "Reset All Positions", #selector(resetAllPositions))
        let moveControls = NSStackView(views: [toggle(.moveMode), reset])
        moveControls.orientation = .horizontal
        moveControls.alignment = .centerY
        moveControls.spacing = 10
        moveControls.translatesAutoresizingMaskIntoConstraints = false
        layoutCard.addRow(controlRow(
            titleZh: "窗口位置与成员栏",
            titleEn: "Window Layout & Member Bar",
            noteZh: "主窗口随时可拖动。开启移动模式可调整成员栏、灵动岛和浮标的位置。",
            noteEn: "Drag the main window at any time. Turn on Move Mode to position the member bar, Dynamic Island and floating bars.",
            control: moveControls
        ))

        let questionControls = NSStackView(views: [picker(DisplayChoice.modes), toggle(.compact)])
        questionControls.orientation = .horizontal
        questionControls.alignment = .centerY
        questionControls.spacing = 10
        questionControls.translatesAutoresizingMaskIntoConstraints = false
        layoutCard.addRow(controlRow(
            titleZh: "答题与提醒位置",
            titleEn: "Questions & Notifications",
            noteZh: "选择在灵动岛或成员栏答题；勾选「紧凑」可让灵动岛收起时占用更少空间。",
            noteEn: "Choose where questions appear. Turn on Compact for a smaller idle Dynamic Island.",
            control: questionControls
        ))

        layoutCard.addRow(displayToggleRow(
            choice: .hideITerm,
            noteZh: "Starfix 在前台时，自动把 iTerm2 窗口藏到后台。",
            noteEn: "Automatically hide iTerm2 windows while Starfix is active."
        ))
        addCard(layoutCard, to: page)

        let windowsCard = makeCard(
            id: "appearance.windows",
            zh: "窗口与浮块",
            en: "Windows & Floating Controls",
            collapsible: true,
            badge: (.immediate, "即时生效", "Applies immediately")
        )
        for item in FleetFeature.allCases where item.group == .windows {
            windowsCard.addRow(featureRow(item))
        }
        addCard(windowsCard, to: page)
    }

    private func buildComposerPage(_ page: NSStackView) {
        let behaviorCard = makeCard(
            id: "composer.behavior",
            zh: "基础行为",
            en: "Composer Behavior",
            badge: (.immediate, "即时生效", "Applies immediately")
        )
        translations.append { [weak self] lang in
            guard let self else { return }
            followComposer.removeAllItems()
            followComposer.addItems(withTitles: [
                L("留在原位不动", "Keep on desktop", lang),
                L("跟着回到窗口", "Return to window", lang),
            ])
        }
        followComposer.target = self
        followComposer.action = #selector(changeComposer)
        behaviorCard.addRow(controlRow(
            titleZh: "从成员栏打开成员时",
            titleEn: "When Opening a Member",
            noteZh: "决定浮动输入框留在桌面原位，还是跟随切回主窗口。",
            noteEn: "Choose whether the floating composer stays on the desktop or returns to the main window.",
            control: followComposer
        ))

        translations.append { [weak self] lang in
            self?.providerButton.title = L("吸附额度显示哪几家…", "Quota providers…", lang)
        }
        providerButton.bezelStyle = .rounded
        providerButton.target = self
        providerButton.action = #selector(openProviders)
        behaviorCard.addRow(controlRow(
            titleZh: "吸附额度条显示范围",
            titleEn: "Attached Quota Providers",
            noteZh: "挑选在输入框旁额度条里展示哪些订阅账号。",
            noteEn: "Pick which subscription providers appear in the attached quota strip.",
            control: providerButton
        ))

        let coreIds: Set<String> = [
            fleetFeatures.floatingComposer.rawValue,
            fleetFeatures.edgeTuck.rawValue,
            fleetFeatures.joinMotion.rawValue,
            fleetFeatures.supplement.rawValue,
        ]
        for item in FleetFeature.allCases where item.group == .composer && coreIds.contains(item.rawValue) {
            behaviorCard.addRow(featureRow(item))
        }
        addCard(behaviorCard, to: page)

        let accessoryIds: Set<String> = [
            fleetFeatures.dockSettings.rawValue,
            fleetFeatures.dockHandoff.rawValue,
            fleetFeatures.dockQuota.rawValue,
            fleetFeatures.dockMembers.rawValue,
            fleetFeatures.dockQuestions.rawValue,
            fleetFeatures.dockMove.rawValue,
        ]
        let accessoriesCard = makeCard(
            id: "composer.accessories",
            zh: "输入框附件",
            en: "Composer Accessories",
            collapsible: true,
            badge: (.immediate, "即时生效", "Applies immediately")
        )
        for item in FleetFeature.allCases where item.group == .composer && accessoryIds.contains(item.rawValue) {
            accessoriesCard.addRow(featureRow(item))
        }
        addCard(accessoriesCard, to: page)

        let animCard = makeCard(
            id: "composer.animations",
            zh: "回复与发送动效",
            en: "Reply & Send Animations",
            collapsible: true,
            badge: (.immediate, "即时生效", "Applies immediately")
        )
        for item in FleetFeature.allCases
            where item.group == .composer && !coreIds.contains(item.rawValue) && !accessoryIds.contains(item.rawValue) {
            animCard.addRow(featureRow(item))
        }
        addCard(animCard, to: page)
    }

    private func buildNotificationsPage(_ page: NSStackView) {
        let infoCard = makeCard(
            id: "notifications.info",
            zh: "信息与提醒",
            en: "Information & Notifications",
            collapsible: true,
            badge: (.immediate, "即时生效", "Applies immediately")
        )
        for item in FleetFeature.allCases where item.group == .info {
            infoCard.addRow(featureRow(item))
        }
        addCard(infoCard, to: page)

        let quotaCard = makeCard(
            id: "notifications.quotaAlert",
            zh: "额度告警",
            en: "Quota Alerts",
            collapsible: true,
            badge: (.immediate, "即时生效", "Applies immediately")
        )
        quotaAlertSection(quotaCard)
        addCard(quotaCard, to: page)
    }

    private func buildMembersPage(_ page: NSStackView) {
        let stewardCard = makeCard(
            id: "members.steward",
            zh: "通用自动交接",
            en: "Universal Auto-Handoff",
            badge: (.immediate, "即时生效", "Applies immediately")
        )
        stewardCard.addRow(controlRow(
            titleZh: "交接接管范围",
            titleEn: "Auto-Handoff Scope",
            noteZh: """
                · 关：看板不接管任何成员。
                · 只接非 Claude：Codex、GLM、MiniMax、agy、Cursor、opencode 等非 Claude 成员，以及临时顶班运行中的活非 Claude 会话均由看板接管交接，真 Claude 会话一律让路。
                · 全厂商：旧管家心跳新鲜时仅真 Claude 会话让路，顶班运行中的活非 Claude 会话不让路。
                """,
            noteEn: """
                • Off: the board manages nobody.
                • Non-Claude only: handles non-Claude vendors (Codex, GLM, MiniMax, agy, Cursor, opencode, etc.) and active non-Claude swap sessions, while live Claude sessions always yield.
                • All vendors: only live Claude sessions yield while the other steward's heartbeat is fresh; active non-Claude swap sessions do not yield.
                """,
            control: picker(DisplayChoice.stewardScopes)
        ))
        addCard(stewardCard, to: page)

        let optionsCard = makeCard(
            id: "members.options",
            zh: "成员与发话",
            en: "Members & Messages",
            collapsible: true,
            badge: (.immediate, "即时生效", "Applies immediately")
        )
        for item in FleetFeature.allCases where item.group == .members {
            optionsCard.addRow(featureRow(item))
        }
        addCard(optionsCard, to: page)
    }

    private func buildConnectionsPage(_ page: NSStackView) {
        let desktopCard = makeCard(
            id: "connections.desktop",
            zh: "桌面版接入",
            en: "Desktop Integrations",
            badge: (.immediate, "即时生效", "Applies immediately")
        )
        for item in FleetFeature.allCases where item.group == .sources && item != fleetFeatures.updates {
            desktopCard.addRow(featureRow(item))
        }
        addCard(desktopCard, to: page)

        let updatesCard = makeCard(
            id: "connections.updates",
            zh: "软件更新",
            en: "Software Updates",
            badge: (.immediate, "即时生效", "Applies immediately")
        )
        updatesCard.addRow(featureRow(fleetFeatures.updates))
        addCard(updatesCard, to: page)

        // 同事书记：开关、同意、撤销都即时调随包 host_send.py，不走底部「保存」。
        let peerCard = makeCard(
            id: "connections.peerSecretary",
            zh: "同事书记",
            en: "Peer secretary",
            badge: (.immediate, "即时生效", "Applies immediately")
        )
        peerSecretaryHost.translatesAutoresizingMaskIntoConstraints = false
        peerCard.addRow(peerSecretaryHost)
        addCard(peerCard, to: page)
        translations.append { [weak self] _ in self?.syncPeerSecretarySection() }
    }

    /// 按 Starfix 正在用的舰队文件夹和当前语言建这一节；文件夹或语言变了就重建，没变不动。
    func syncPeerSecretarySection() {
        let home = diagnosticHome()?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        let scripts = peerScriptsDir()
        let keyFiles = peerHostKeyFiles.map(\.path).joined(separator: ",")
        let key = [lang, home, scripts?.path ?? "", String(peerPushUpdates), keyFiles].joined(separator: "|")
        guard key != peerSecretaryKey else { return }
        peerSecretaryKey = key
        let content: NSView
        if !home.isEmpty, let scripts {
            content = PeerHostSettings.section(fleetHome: URL(fileURLWithPath: home), scriptsDir: scripts,
                                               language: lang, pushUpdates: peerPushUpdates,
                                               hostKeyFiles: peerHostKeyFiles, showsTitle: false)
        } else {
            let note = NSTextField(wrappingLabelWithString: L("舰队启动以后，可以在这里设置同事书记。",
                                                             "Set up the peer secretary here once the fleet is running.", lang))
            note.textColor = .secondaryLabelColor
            content = note
        }
        peerSecretaryHost.subviews.forEach { $0.removeFromSuperview() }
        content.translatesAutoresizingMaskIntoConstraints = false
        peerSecretaryHost.addSubview(content)
        NSLayoutConstraint.activate([
            content.leadingAnchor.constraint(equalTo: peerSecretaryHost.leadingAnchor),
            content.trailingAnchor.constraint(equalTo: peerSecretaryHost.trailingAnchor),
            content.topAnchor.constraint(equalTo: peerSecretaryHost.topAnchor),
            content.bottomAnchor.constraint(equalTo: peerSecretaryHost.bottomAnchor),
        ])
    }

    private func buildPointerPage(_ page: NSStackView) {
        let pointerCard = makeCard(
            id: "pointer.behavior",
            zh: "鼠标操作",
            en: "Pointer Behavior",
            badge: (.immediate, "即时生效", "Applies immediately")
        )
        for item in FleetFeature.allCases where item.group == .pointer {
            pointerCard.addRow(featureRow(item))
        }
        addCard(pointerCard, to: page)
    }

    // MARK: - Quota Alerts Section

    func quotaAlertSection(_ card: SettingsCardView) {
        let section = NSStackView()
        section.orientation = .vertical
        section.alignment = .leading
        section.spacing = 10
        section.translatesAutoresizingMaskIntoConstraints = false

        quotaAlertToggle.target = self
        quotaAlertToggle.action = #selector(changeQuotaAlert)
        quotaAlertToggle.identifier = NSUserInterfaceItemIdentifier("quotaAlert.enabled")
        quotaAlertToggle.lineBreakMode = .byWordWrapping
        quotaAlertToggle.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        translations.append { [weak self] in
            self?.quotaAlertToggle.title = L("开启额度告警", "Turn on quota alerts", $0)
        }
        section.addArrangedSubview(quotaAlertToggle)
        section.setCustomSpacing(3, after: quotaAlertToggle)
        let enableNote = noteLabel(
            "额度到档时在顶栏和成员卡上提醒。",
            "Warn in the top bar and on member cards when a quota reaches a level.",
            extraInset: 22
        )
        let enableNoteWrap = NSView()
        enableNoteWrap.translatesAutoresizingMaskIntoConstraints = false
        enableNote.translatesAutoresizingMaskIntoConstraints = false
        enableNoteWrap.addSubview(enableNote)
        NSLayoutConstraint.activate([
            enableNote.topAnchor.constraint(equalTo: enableNoteWrap.topAnchor),
            enableNote.bottomAnchor.constraint(equalTo: enableNoteWrap.bottomAnchor),
            enableNote.leadingAnchor.constraint(equalTo: enableNoteWrap.leadingAnchor, constant: 22),
            enableNote.trailingAnchor.constraint(equalTo: enableNoteWrap.trailingAnchor),
        ])
        section.addArrangedSubview(enableNoteWrap)
        enableNoteWrap.widthAnchor.constraint(equalTo: section.widthAnchor).isActive = true

        var captions: [NSTextField] = []
        for (span, zh, en) in [(QuotaAlertSettings.Span.short, "五小时档位", "5-hour levels"), (.week, "周档位", "Weekly levels")] {
            let field = SettingsValidatedTextField()
            field.identifier = NSUserInterfaceItemIdentifier("quotaAlert." + span.rawValue)
            field.placeholderString = span.defaultLevels
            field.target = self
            field.action = #selector(commitQuotaLevels(_:))
            field.cell?.sendsActionOnEndEditing = true
            field.widthAnchor.constraint(greaterThanOrEqualToConstant: 140).isActive = true
            field.widthAnchor.constraint(lessThanOrEqualToConstant: 200).isActive = true
            quotaLevelFields.append((field, span))

            let caption = fieldCaption(zh, en)
            captions.append(caption)
            let row = horizontalPair(caption: caption, control: field)

            let errorBanner = SettingsInlineErrorBanner(labelIdentifier: "quotaAlert." + span.rawValue + ".error")
            errorBanner.identifier = NSUserInterfaceItemIdentifier("quotaAlert." + span.rawValue + ".errorBanner")
            wrappingNotes.append((errorBanner.messageLabel, 38))
            quotaErrorBanners[span] = errorBanner

            let fieldGroup = NSStackView(views: [row, errorBanner])
            fieldGroup.orientation = .vertical
            fieldGroup.alignment = .leading
            fieldGroup.spacing = 5
            fieldGroup.translatesAutoresizingMaskIntoConstraints = false
            row.widthAnchor.constraint(equalTo: fieldGroup.widthAnchor).isActive = true
            errorBanner.widthAnchor.constraint(equalTo: fieldGroup.widthAnchor).isActive = true

            section.addArrangedSubview(fieldGroup)
            fieldGroup.widthAnchor.constraint(equalTo: section.widthAnchor).isActive = true
        }

        let formatNote = noteLabel(
            "档位填 1–100 的整数，从小到大，用逗号隔开，例如 80,90,95。",
            "Use whole numbers from 1 to 100, low to high, separated by commas, such as 80,90,95.",
            extraInset: 0
        )
        section.addArrangedSubview(formatNote)

        quotaPushPopup.identifier = NSUserInterfaceItemIdentifier("quotaAlert.push")
        quotaPushPopup.target = self
        quotaPushPopup.action = #selector(changeQuotaPush)
        let pushCaption = fieldCaption("推给书记", "Notify the secretary")
        captions.append(pushCaption)
        let pushRow = horizontalPair(caption: pushCaption, control: quotaPushPopup)
        section.addArrangedSubview(pushRow)
        pushRow.widthAnchor.constraint(equalTo: section.widthAnchor).isActive = true

        for caption in captions.dropFirst() {
            caption.widthAnchor.constraint(equalTo: captions[0].widthAnchor).isActive = true
        }

        let pushNote = noteLabel(
            "自动：书记自带的额度提醒正常运行时交由它推送，未运行时由看板代推。\n关：看板从不推送。",
            "Auto: lets the secretary's own quota monitor send alerts while active, and the board fills in when it stops.\nOff: the board never sends.",
            extraInset: 0
        )
        section.addArrangedSubview(pushNote)

        for view in quotaAlertExtraRows() {
            section.addArrangedSubview(view)
        }
        card.addRow(section, inset: NSEdgeInsets(top: 12, left: 14, bottom: 12, right: 14), showSeparator: false)
    }

    /// 返回额度告警末尾的顶班开关、范围和型号设置行。
    func quotaAlertExtraRows() -> [NSView] { [] }

    // MARK: - Row Builders

    func fieldCaption(_ zh: String, _ en: String) -> NSTextField {
        let field = NSTextField(labelWithString: "")
        field.font = .systemFont(ofSize: 13, weight: .medium)
        field.textColor = .labelColor
        field.setContentCompressionResistancePriority(.required, for: .horizontal)
        field.setContentHuggingPriority(.defaultHigh, for: .horizontal)
        translations.append { field.stringValue = L(zh, en, $0) }
        return field
    }

    func noteLabel(_ zh: String, _ en: String, extraInset: CGFloat) -> NSTextField {
        let field = SettingsWrappingLabel(wrappingText: "")
        field.font = .systemFont(ofSize: 11.5)
        field.textColor = .secondaryLabelColor
        field.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        wrappingNotes.append((field, extraInset))
        translations.append { field.stringValue = L(zh, en, $0) }
        return field
    }

    func actionButton(_ zh: String, _ en: String, _ action: Selector) -> NSButton {
        let button = NSButton(title: "", target: self, action: action)
        button.bezelStyle = .rounded
        button.setContentHuggingPriority(.required, for: .horizontal)
        translations.append { button.title = L(zh, en, $0) }
        return button
    }

    func toggle(_ choice: DisplayChoice) -> NSButton {
        let button = NSButton(checkboxWithTitle: "", target: self, action: #selector(toggleChoice(_:)))
        button.lineBreakMode = .byWordWrapping
        button.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        switches.append((button, choice))
        return button
    }

    func picker(_ choices: [DisplayChoice]) -> NSPopUpButton {
        let popup = NSPopUpButton()
        popup.target = self
        popup.action = #selector(pick(_:))
        popup.setContentHuggingPriority(.required, for: .horizontal)
        pickers.append((popup, choices))
        return popup
    }

    func horizontalPair(caption: NSTextField, control: NSView) -> NSStackView {
        let stack = NSStackView(views: [caption, control])
        stack.orientation = .horizontal
        stack.alignment = .centerY
        stack.spacing = 12
        stack.translatesAutoresizingMaskIntoConstraints = false
        responsiveRows.append((stack, nil))
        return stack
    }

    private func pathRow(
        titleZh: String,
        titleEn: String,
        badgeZh: String,
        badgeEn: String,
        field: SettingsPathTextField,
        choose: Selector?,
        noteZh: String?,
        noteEn: String?
    ) -> NSView {
        let title = fieldCaption(titleZh, titleEn)
        let badge = SettingsBadgeView(tone: .neutral)
        translations.append { badge.text = L(badgeZh, badgeEn, $0) }

        let topLine = NSStackView(views: [title, badge])
        topLine.orientation = .horizontal
        topLine.alignment = .centerY
        topLine.spacing = 8
        topLine.translatesAutoresizingMaskIntoConstraints = false

        field.widthAnchor.constraint(greaterThanOrEqualToConstant: 140).isActive = true
        var inputViews: [NSView] = [field]
        if let choose {
            inputViews.append(actionButton("选择…", "Choose…", choose))
        }
        let inputRow = NSStackView(views: inputViews)
        inputRow.orientation = .horizontal
        inputRow.alignment = .centerY
        inputRow.spacing = 8
        inputRow.translatesAutoresizingMaskIntoConstraints = false

        let wrapper = NSStackView(views: [topLine, inputRow])
        wrapper.orientation = .vertical
        wrapper.alignment = .leading
        wrapper.spacing = 6
        wrapper.translatesAutoresizingMaskIntoConstraints = false
        inputRow.widthAnchor.constraint(equalTo: wrapper.widthAnchor).isActive = true

        if let noteZh, let noteEn {
            let hint = noteLabel(noteZh, noteEn, extraInset: 0)
            wrapper.addArrangedSubview(hint)
        }
        return wrapper
    }

    private func controlRow(
        titleZh: String,
        titleEn: String,
        noteZh: String,
        noteEn: String,
        control: NSView
    ) -> NSView {
        let title = fieldCaption(titleZh, titleEn)
        title.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        let hint = noteLabel(noteZh, noteEn, extraInset: 0)

        let spacer = NSView()
        spacer.translatesAutoresizingMaskIntoConstraints = false
        spacer.setContentHuggingPriority(.init(1), for: .horizontal)
        spacer.setContentCompressionResistancePriority(.init(1), for: .horizontal)

        let headerRow = NSStackView(views: [title, spacer, control])
        headerRow.orientation = .horizontal
        headerRow.alignment = .centerY
        headerRow.spacing = 12
        headerRow.translatesAutoresizingMaskIntoConstraints = false
        responsiveRows.append((headerRow, spacer))

        let wrapper = NSStackView(views: [headerRow, hint])
        wrapper.orientation = .vertical
        wrapper.alignment = .leading
        wrapper.spacing = 5
        wrapper.translatesAutoresizingMaskIntoConstraints = false
        headerRow.widthAnchor.constraint(equalTo: wrapper.widthAnchor).isActive = true
        hint.widthAnchor.constraint(equalTo: wrapper.widthAnchor).isActive = true
        return wrapper
    }

    private func displayToggleRow(choice: DisplayChoice, noteZh: String, noteEn: String) -> NSView {
        let check = toggle(choice)
        let hint = noteLabel(noteZh, noteEn, extraInset: 22)
        return indentedToggleRow(check: check, hint: hint)
    }

    private func featureRow(_ item: FleetFeature) -> NSView {
        let check = NSButton(checkboxWithTitle: "", target: self, action: #selector(changeFeature(_:)))
        check.lineBreakMode = .byWordWrapping
        check.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        featureButtons.append((check, item))
        translations.append { check.title = L(item.zh, item.en, $0) }
        let hint = noteLabel(item.explanation, item.detail, extraInset: 22)
        return indentedToggleRow(check: check, hint: hint)
    }

    private func indentedToggleRow(check: NSButton, hint: NSTextField) -> NSView {
        let indentWrap = NSView()
        indentWrap.translatesAutoresizingMaskIntoConstraints = false
        hint.translatesAutoresizingMaskIntoConstraints = false
        indentWrap.addSubview(hint)
        NSLayoutConstraint.activate([
            hint.topAnchor.constraint(equalTo: indentWrap.topAnchor),
            hint.bottomAnchor.constraint(equalTo: indentWrap.bottomAnchor),
            hint.leadingAnchor.constraint(equalTo: indentWrap.leadingAnchor, constant: 22),
            hint.trailingAnchor.constraint(equalTo: indentWrap.trailingAnchor),
        ])

        let stack = NSStackView(views: [check, indentWrap])
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 3
        stack.translatesAutoresizingMaskIntoConstraints = false
        check.widthAnchor.constraint(lessThanOrEqualTo: stack.widthAnchor).isActive = true
        indentWrap.widthAnchor.constraint(equalTo: stack.widthAnchor).isActive = true
        return stack
    }
}
