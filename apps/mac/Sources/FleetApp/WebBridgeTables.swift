import AppKit
import WebKit
import FleetCore

/// Driver-gate tables and self-contained push helpers of `WebBridge`, kept apart so the bridge file stays small.
extension WebBridge {
    /// 冒烟驱动已启用时，网页发到原生的 `fleet` 消息默认拒绝，只放行表内的类型。
    /// 放行操作可以更新隔离数据或页面状态。以下四项也在放行范围内：
    /// toggleMoveMode（写偏好，激活条件已把 HOME 锁在临时目录）、planeLand（只放纸飞机动画）、memberRosterChanged（只刷新名册）、
    /// webError（只记日志）。moduleLayout 不在这张表里，按子命令另放（moduleLayoutAllowedWhileDriving）。
    static let allowedWhileDriving: Set<String> = [
        "remoteDisconnect", "remoteRemove", "remoteMember", "remoteAnnounce", "remoteSay",
        "dockQuestions", "dockAnswer", "dockDismiss",
        "matterAck", "matterAnswer", "matterDismiss",
        "answer", "say", "sendQueuedNow", "recallQueued",
        "openChat", "memberOpened", "setLang",
        "fetchBoard", "fetchUsage", "fetchTranscript",
        "setModel", "setEffort", "setAutoHandoff", "setRole", "setHandoffPercent", "setTeamHandoffPercent",
        "saveAttachment", "ready",
        "toggleMoveMode", "planeLand", "memberRosterChanged", "webError",
    ]
    /// 驱动开启时，这些消息由入口拦截。部分处理分支还调用 `nativeExitBlocked` 作二次检查。
    /// 接着 4 个是同事书记（登记、撤销会写远程主机资料，发话、推送会起 ssh），按默认拒绝归拦，后两个另有 nativeExitBlocked；
    /// 后 3 个只有 drawer.html／island.html 发（这两页现在没有 Swift 代码加载，只加载 client.html），按默认拒绝归拦。
    /// 这张表只给测试管名字用（网页新发的 type 不在放行表也不在这张表就红），闸门本身不看它。
    static let knownBlockedWhileDriving: Set<String> = [
        "importMatters", "openTerminal", "openItem", "pickFolder",
        "remoteAdd", "remoteEdit", "remoteConnect", "terminalWindow", "revealReportSurface",
        "importFleet", "newCaptain", "newSecretary",
        "remotePeerRegister", "remotePeerUnregister", "peerSay", "remotePeerPush",
        "drawerResize", "drawerSet", "islandResize",
        // 打开设置窗（会把程序叫到前面），按默认拒绝归拦。
        "openPeerSettings",
        "openOwnerRoomFile",
    ]
    /// moduleLayout 的子命令：只放行只动布局、不弹菜单／不开框／不激活程序的（逐个核 ModuleWindows.receive）。
    /// 拦的是 composerMenu（NSMenu.popUp）、present（把主窗口叫到前面）、focusPanel、usageDetail 和 resizeDetail（focusForKeyboard 会 NSApp.activate；resizeDetail 在 dialog 时）、
    /// revealPanel（把浮窗叫到最前）、prepareFilePick（准备文件选择。驱动通过 presentOpenPanel 拦截 WebKit 的原生选择框）。
    static let moduleLayoutAllowedWhileDriving: Set<String> = [
        "attach", "dockContent", "dockRail", "fitHeight", "fitNatural",
        "floatDrag", "floatPin", "home", "inside", "insideMany",
        "memberCollapsed", "moduleFocus", "nativeOutside", "partRegions", "pointerTrack",
        "presentation", "quotaCatalog", "rejectDrop", "retire", "silhouette",
    ]
    /// dockRail 放行，但 body 带这几个字段的整条拦：
    /// memberOperation → ClientWindow.presentMemberOperation → present()（NSApp.activate＋makeKeyAndOrderFront）；
    /// memberMenu → DockedMemberBar.showMenu、memberOverflow → showOverflow（都是 NSMenu.popUp）。拦下记成 "moduleLayout/dockRail.<字段>"。
    static let dockRailBlockedFieldsWhileDriving: [String] = ["memberOperation", "memberMenu", "memberOverflow"]

    static func scriptInt(_ value: Any?) -> Int {
        if let number = value as? Int { return number }
        if let number = value as? NSNumber { return number.intValue }
        return 0
    }

    static func sayStatus(_ result: DeliveryResult) -> String {
        switch result {
        case .delivered: return "delivered"
        case .queued, .locallyQueued: return "queued"
        case .targetInteractive: return "target-interactive"
        case .targetStateUnknown: return "target-state-unknown"
        case .busy: return "busy"
        case .draftPresent: return "draft-present"
        case .slashRejected: return "slash-rejected"
        case .sessionGone: return "session-gone"
        case .sessionMismatch: return "session-mismatch"
        case .cursorTurn: return "cursor-turn"
        case .foldedDraftPresent: return "folded-draft"
        case .pasteNotVerified: return "paste-not-verified"
        case .messageTooLarge: return "message-too-large"
        case .unconfirmed: return "unconfirmed"
        case .failed("QUEUE_WRITE_FAILED"): return "queue-failed"
        case .failed: return "failed"
        }
    }

    nonisolated static func extractLiveVendors(from data: Data) -> [String: String] {
        guard let root = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let rows = root["members"] as? [[String: Any]] else { return [:] }
        var map: [String: String] = [:]
        for row in rows {
            guard let key = row["key"] as? String, !key.isEmpty,
                  (row["vendor_basis"] as? String) == "live",
                  let live = (row["vendor_live"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines),
                  !live.isEmpty else { continue }
            map[key] = live
        }
        return map
    }

    static func fetchCallbackScript(receive: String, id: String?, literal: String?) -> String? {
        if receive == "receiveTranscript" {
            let idLit = jsStringLiteral(id ?? "")
            let body = literal ?? "null"
            return "window.Fleet && window.Fleet.receiveTranscript(\(idLit), \(body));"
        }
        guard let literal else { return nil }
        return "window.Fleet && window.Fleet.\(receive)(\(literal));"
    }

    /// 把成员栏当天定下的次数推给左栏。次数只在这台电脑上，看板的额度接口是另一份数。
    func pushRailUsage() {
        guard pageLoaded else { return }
        let ranking = UsageStore.shared.ranking()
        var object: [String: NSNumber] = [:]
        for (key, value) in ranking {
            object[key] = NSNumber(value: value)
        }
        guard let data = try? JSONSerialization.data(withJSONObject: object),
              let json = String(data: data, encoding: .utf8) else { return }
        webView?.evaluateJavaScript("window.Fleet && window.Fleet.setRailUsage(\(json));", completionHandler: nil)
    }

    func pushMembers() {
        let members = FleetTable.read(env).chatMembers
        guard let data = try? JSONEncoder().encode(members),
              let jsonStr = String(data: data, encoding: .utf8) else {
            return
        }
        webView?.evaluateJavaScript("window.Fleet && window.Fleet.setMembers(\(jsonStr));", completionHandler: nil)
    }


    func pushSwitchResult(id: String, result: DeliveryResult) {
        let status: String
        let reason: String?
        switch result {
        case .delivered: (status, reason) = ("delivered", nil)
        case .busy: (status, reason) = ("busy", nil)
        case .queued, .locallyQueued, .targetStateUnknown, .targetInteractive, .foldedDraftPresent, .pasteNotVerified, .messageTooLarge: (status, reason) = (Self.sayStatus(result), nil)
        case .draftPresent: (status, reason) = ("draft-present", nil)
        case .slashRejected: (status, reason) = ("slash-rejected", nil)
        case .sessionGone: (status, reason) = ("session-gone", nil)
        case .sessionMismatch: (status, reason) = ("session-mismatch", nil)
        case .cursorTurn: (status, reason) = ("cursor-turn", nil)
        case .unconfirmed: (status, reason) = ("unconfirmed", nil)
        case .failed(let message): (status, reason) = ("failed", message)
        }
        let arguments = [
            Self.jsStringLiteral(id), Self.jsStringLiteral(status),
            reason.map { Self.jsStringLiteral($0) } ?? "null",
        ]
        let callback = "window.__onFleetSwitchResult"
        webView?.evaluateJavaScript("\(callback) && \(callback)(\(arguments.joined(separator: ", ")));",
                                    completionHandler: nil)
    }

    static func jsStringLiteral(_ value: String) -> String {
        if let data = try? JSONEncoder().encode(value),
           let str = String(data: data, encoding: .utf8) {
            return str
        }
        return "\"\""
    }
}
