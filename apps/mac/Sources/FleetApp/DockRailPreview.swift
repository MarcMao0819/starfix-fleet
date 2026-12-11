import AppKit
import WebKit
import FleetCore

extension PreviewCapture {
    static func compareLongComposer(client: ClientWindow, directory: URL, prefix: String) async {
        guard let composer = client.modules.panels["composer"], let view = composer.moduleView as? WKWebView else { return }
        let quota = client.modules.panels["quota"]
        let installed = """
            (()=>{const t=document.querySelector('textarea'), target=t.closest('.composer-well');
            const dt=new DataTransfer();
            for(let i=1;i<=12;i++){dt.items.add(new File(['sample'], '核对附件-'+String(i).padStart(2,'0')+'-评审记录.txt',{type:'text/plain'}));}
            const ev=new Event('drop',{bubbles:true,cancelable:true});Object.defineProperty(ev,'dataTransfer',{value:dt});target.dispatchEvent(ev);
            t.value=Array.from({length:18},(_,i)=>'第'+(i+1)+'行 · 核对长草稿和下方按钮的位置').join('\\n');
            t.dispatchEvent(new Event('input',{bubbles:true}));return true;})()
            """
        _ = try? await view.evaluateJavaScript(installed)
        try? await Task.sleep(for:.milliseconds(1100))
        let script = """
            (()=>{const root=document.querySelector('.module-slot'),t=document.querySelector('textarea'), send=document.querySelector('.send-btn').getBoundingClientRect(), tray=document.querySelector('.attach-tray').getBoundingClientRect();
            return {slotHeight:root.clientHeight,slotScrollHeight:root.scrollHeight,textHeight:t.clientHeight,textScrollHeight:t.scrollHeight,sendBottom:send.bottom,trayBottom:tray.bottom,windowHeight:innerHeight,files:document.querySelectorAll('.attach-chip').length}})()
            """
        if let metrics = try? await view.evaluateJavaScript(script), let data=try? JSONSerialization.data(withJSONObject:metrics,options:.prettyPrinted) {
            try? data.write(to:directory.appendingPathComponent(prefix+"-geometry.json"))
        }
        captureOwnWindowsComposite([quota,composer].compactMap{$0},to:directory.appendingPathComponent(prefix+".png"),transparent:false)
    }

    /// The opt-in fixture owns the roster, socket and transcript writer. Never send via the default tmux socket.
    @MainActor static func captureDockRail(session: FleetSession, client: ClientWindow, drawer: MemberDrawer, directory: URL) async {
        let env = ProcessInfo.processInfo.environment
        guard env["FLEET_PREFERENCES_SUITE"] == "DOCKRAIL", let home = env["FLEET_HOME"],
              let socket = env["FLEET_TMUX_SOCKET"], let web = client.bridge.webView else { return }
        let root = URL(fileURLWithPath: home).deletingLastPathComponent().resolvingSymlinksInPath()
        guard root.path.hasPrefix(URL(fileURLWithPath: "/tmp").resolvingSymlinksInPath().path + "/") || root.path.hasPrefix("/private/tmp/") || root.path.hasPrefix(FileManager.default.temporaryDirectory.resolvingSymlinksInPath().path),
              URL(fileURLWithPath: socket).deletingLastPathComponent().resolvingSymlinksInPath() == root,
              FileManager.default.fileExists(atPath: root.appendingPathComponent("dockrail-fixture").path) else { return }

        var evidence: [String: Any] = [:]
        func record() {
            if let data = try? JSONSerialization.data(withJSONObject: evidence, options: [.prettyPrinted, .sortedKeys]) {
                try? data.write(to: directory.appendingPathComponent("runtime.json"), options: .atomic)
            }
        }
        func pause(_ ms: Int) async { try? await Task.sleep(for: .milliseconds(ms)) }
        func js(_ code: String, in view: WKWebView = web) async -> Any {
            do { return try await view.evaluateJavaScript(code) ?? NSNull() }
            catch { return String(describing: error) }
        }
        func until(_ predicate: () async -> Bool, _ seconds: Double = 5) async -> Bool {
            let end = Date().addingTimeInterval(seconds)
            while Date() < end {
                if await predicate() { return true }
                await pause(80)
            }
            return false
        }
        func shot(_ file: String, _ windows: [NSWindow]) {
            captureOwnWindowsComposite(windows, to: directory.appendingPathComponent(file + ".png"), transparent: false)
            record()
        }
        func detach(_ id: String) async {
            _ = await js("""
                (()=>{const handle=document.querySelector('[data-module="\(id)"]');
                if (!handle || handle.hidden) return false;
                const r=handle.getBoundingClientRect(), event=(type,x,y)=>new PointerEvent(type,{bubbles:true,pointerId:1,button:0,clientX:x,clientY:y});
                handle.dispatchEvent(event('pointerdown', r.x+8,r.y+8));
                window.dispatchEvent(event('pointermove', innerWidth+88,200));window.dispatchEvent(event('pointerup',innerWidth+88,200));return true})()
                """)
            _ = await until { client.modules.panels[id] != nil }
        }
        func pressBanner(_ title: String) {
            let stack = session.previewBanner?.contentView?.subviews.compactMap { $0 as? NSStackView }.first
            stack?.arrangedSubviews.compactMap { $0 as? NSButton }.first { $0.title == title }?.performClick(nil)
        }
        func describeLayout() {
            if let data = try? JSONEncoder().encode(client.modules.placements) {
                evidence["layout"] = try? JSONSerialization.jsonObject(with:data)
            }
            evidence["railSide"] = drawer.dockSide.rawValue
            evidence["clientFrame"] = NSStringFromRect(client.frame)
        }
        if env["FLEET_DOCKRAIL_PHASE"] == "upgrade" {
            _ = await js("FleetClient.openMember({key:'crew-a',name:'演示甲'});true")
            await pause(550)
            describeLayout()
            evidence["repair"] = await js("(()=>{const b=FleetModules.find('moveModeBtn');return b.offsetWidth>0 && !b.classList.contains('module-surface')})()")
            shot("26-upgraded",[client]); return
        }
        if env["FLEET_DOCKRAIL_PHASE"] == "reopen" {
            _ = await until { client.modules.panels["composer"] != nil && client.modules.panels["quota"] != nil }
            describeLayout()
            if let panel = client.modules.panels["composer"] {
                _ = await js("FleetClient.openMember({key:'crew-b',name:'演示乙'}); true")
                if let view = panel.moduleView as? WKWebView {
                    _ = await js("document.querySelector('textarea').focus();true",in:view)
                }
                await pause(400)
                describeLayout()
                shot("19-reopened",[panel,drawer,client.modules.panels["quota"]].compactMap{$0})
            }
            record(); return
        }
        let run = String(Int(Date().timeIntervalSince1970))
        _ = await js("""
            window.dockTrace=[];window.resultTrace=[];const receipt=window.__onFleetDeliveryResult;window.__onFleetDeliveryResult=(...args)=>{window.resultTrace.push(args);return receipt(...args)};const notify=FleetModules.dockMessage;FleetModules.dockMessage=data=>{
              if (window.dockTrace.at(-1)?.mode!==data.mode || data.feedback)
                window.dockTrace.push({t:Date.now(),mode:data.mode||'roster',feedback:data.feedback||''});
              return notify(data)};
            true
            """)
        session.resetAllPositions()
        drawer.setDockSide(.top)
        if !DisplayEnvironment.layoutStore.isMoveMode { session.toggleMoveMode() }
        _ = await js("FleetClient.openMember({key:'crew-a',name:'演示甲'});true")
        await pause(450)
        _=await js(#"""
            (()=>{const t=FleetModules.find('memberInput');t.value=Array(40).fill('在主窗口核对发送和排队控件').join('\n');
            t.dispatchEvent(new Event('input',{bubbles:true}));return true})()
            """#)
        await pause(200)
        evidence["mainLongText"]=await js("""
            (()=>{const t=FleetModules.find('memberInput'), well=t.closest('.composer-well').getBoundingClientRect(),
              send=t.closest('.composer').querySelector('.send-btn').getBoundingClientRect();
              return {textHeight:t.clientHeight,scroll:t.scrollHeight,send:send.bottom,well:well.bottom,viewport:innerHeight}})()
            """)
        _=await js("const t=FleetModules.find('memberInput');t.value='';t.dispatchEvent(new Event('input',{bubbles:true}));true")
        await detach("composer")
        await detach("quota")
        evidence["panels"] = client.modules.panels.keys.sorted()
        record()
        guard let composer = client.modules.panels["composer"], let quota = client.modules.panels["quota"],
              let inputWeb = composer.moduleView as? WKWebView else { return }
        await pause(300)
        session.exitMoveMode()
        await pause(200)
        let screen = client.screen?.visibleFrame ?? client.frame
        let x = screen.minX + 420, y = screen.minY + 425
        composer.setFrame(CGRect(x: x,y: y,width:480,height:composer.frame.height),display:true)
        quota.setFrameOrigin(CGPoint(x: x, y: y - quota.frame.height - 8))
        func type(_ text: String) async {
            guard let data = try? JSONSerialization.data(withJSONObject: text, options: .fragmentsAllowed),
                  let encoded = String(data: data, encoding: .utf8) else { return }
            _ = await js("""
                (()=>{const t=document.querySelector('textarea');t.focus();t.value=\(encoded);t.dispatchEvent(new Event('input',{bubbles:true}));return t.value})()
                """, in: inputWeb)
        }
        func focus() async {
            composer.makeKeyAndOrderFront(nil)
            _ = await js("document.querySelector('textarea').focus();document.querySelector('textarea').dispatchEvent(new PointerEvent('pointerdown',{bubbles:true}));true", in: inputWeb)
            _ = await until { drawer.isVisible && drawer.alphaValue>0.99 && drawer.contentView === drawer.dockBar }
            await pause(80)
        }
        func dismiss() async {
            _ = await js("document.querySelector('textarea').dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}));true", in: inputWeb)
            _ = await until { !drawer.isVisible }
        }
        if env["FLEET_DOCKRAIL_PHASE"] == "seat" {
            client.miniaturize(nil)
            await pause(300)
            if !DisplayEnvironment.layoutStore.isMoveMode {session.toggleMoveMode()}
            _ = await until { client.modules.editing }
            await pause(250)
            quota.startDrag?(false)
            quota.drag?(CGPoint(x:composer.frame.minX-quota.frame.minX,y:composer.frame.minY-quota.frame.maxY-8))
            quota.endDrag?(CGPoint(x:quota.frame.midX,y:quota.frame.midY),false)
            await pause(350)
            session.exitMoveMode()
            await pause(250)
            drawer.setDockSide(.left)
            composer.setContentSize(CGSize(width:540,height:composer.frame.height))
            _ = await js("FleetClient.openMember({key:'captain',name:'演示舰长'});true")
            await focus()
            guard let q = quota.moduleView as? WKWebView else { return }
            _ = await until { await js("document.body.classList.contains('quota-joined') && !!document.querySelector('.uc-meter[aria-current=true]')",in:q) as? Bool == true }
            _ = await js("FleetClient.openMember({key:'crew-b',name:'演示乙'});true")
            _ = await until { await js("document.querySelector('.uc-meter[aria-current=true]')?.dataset.provider === 'Claude 2'",in:q) as? Bool == true }
            evidence["secondAccount"] = await js("document.querySelector('.uc-meter[aria-current=true]')?.dataset.provider",in:q)
            _ = await js("FleetClient.openMember({key:'captain',name:'演示舰长'});true")
            await focus()
            await type("核对交接资料，确认后发给演示舰长。")
            await pause(250)
            for theme in ["light","dark"] {
                _ = await js("document.documentElement.dataset.theme='" + theme + "';document.body.dataset.theme='" + theme + "';true")
                await pause(500)
                shot("46-"+theme,[composer,drawer,quota])
            }
            evidence["joined"] = await js("document.body.classList.contains('quota-joined')",in:q)
            evidence["geometry"] = await js("""
                (()=>({window:innerHeight,cells:Array.from(document.querySelectorAll('.uc-meter:not([hidden])'),c=>{
                  const number=c.querySelector('b').getBoundingClientRect(),name=c.querySelector(':scope > span > span').getBoundingClientRect();
                  return {bottom:number.bottom,top:number.top,right:number.right,x:c.getBoundingClientRect().right,left:number.left, nameRight:name.right};
                })}))()
                """,in:q)
            describeLayout()
            evidence["selected"] = await js("document.querySelector('[aria-current=true]')?.dataset.provider",in:q)
            evidence["cells"] = await js("Array.from(document.querySelectorAll('.uc-meter:not([hidden])'),c=>[c.dataset.provider,c.querySelector('b').textContent,getComputedStyle(c).filter,c.offsetWidth])",in:q)
            record();return
        }
        if env["FLEET_DOCKRAIL_PHASE"] == "round2" {
            guard let display = composer.screen else { return }
            quota.orderOut(nil)
            let bounds = display.visibleFrame
            client.setFrame(CGRect(x:bounds.minX+16,y:bounds.minY+55,width:min(870,bounds.width-40),height:min(640,bounds.height-100)),display:true)
            let cx = min(client.frame.minX+300,bounds.maxX-540)
            composer.setFrame(CGRect(x:cx,y:client.frame.minY+58,width:510,height:composer.frame.height),display:true)
            _ = await js("FleetClient.openMember({key:'crew-a',name:'演示甲'});true")
            await type("核对交接资料")
            await focus()
            guard let members = drawer.dockBar.memberView else { evidence["error"]="missing member view";record();return }
            for theme in ["light","dark"] {
                _ = await js("document.documentElement.dataset.theme='" + theme + "';document.body.dataset.theme='" + theme + "';true")
                for side: SeamDetector.Edge in [.top,.left] {
                    drawer.setDockSide(side)
                    await focus()
                    await pause(350)
                    let name = side == .top ? "horizontal" : "vertical"
                    shot("40-"+theme+"-"+name,[client,composer,drawer])
                    evidence["rows-"+name] = await js("Array.from(document.querySelectorAll('.mrow:not([hidden])'),r=>[r.dataset.key,r.title])",in:members)
                }
            }
            _ = await js("document.documentElement.dataset.theme='light';document.body.dataset.theme='light';true")
            drawer.setDockSide(.left)
            await focus()
            // Reorder siblings on the real sidebar, then capture both surfaces.
            _ = await js("""
                (()=>{const rows=document.querySelector('#membersCol'), dt=new DataTransfer();
                const a=rows.querySelector('[data-key="crew-a"]'), b=rows.querySelector('[data-key="crew-b"]');
                a.dispatchEvent(new DragEvent('dragstart',{bubbles:true,dataTransfer:dt}));
                b.dispatchEvent(new DragEvent('drop',{bubbles:true,dataTransfer:dt}));
                a.dispatchEvent(new DragEvent('dragend',{bubbles:true,dataTransfer:dt}));return true})()
                """)
            await pause(250)
            evidence["sidebarAfterDrop"] = await js("SidebarMembers.snapshot(document.querySelector('#membersCol')).filter(r=>r.visible).map(r=>r.key)")
            evidence["nativeAfterDrop"] = drawer.engine.rows.map(\.id)
            evidence["floatingAfterDrop"] = await js("Array.from(document.querySelectorAll('.mrow'),r=>r.dataset.key)",in:members)
            shot("39-sidebar-reorder",[client,composer,drawer])
            let expected = "document.querySelectorAll('[data-question]').length"
            func tap() async { _ = await js("document.querySelector('.dock-question-open').click();true",in:inputWeb); await pause(450) }
            await tap()
            guard let detail=drawer.dockDetailPanel, let questions=detail.contentView as? WKWebView else {
                evidence["error"]="missing question view";record();return
            }
            _ = await until { await js(expected,in:questions) as? Int == 2 }
            evidence["questions"] = await js("Array.from(document.querySelectorAll('[data-question]'),r=>[r.querySelector('.q').textContent,r.querySelector('.from').textContent])",in:questions)
            _ = await until { abs(detail.frame.height - ((await js("document.querySelector('.dock-question-list').offsetHeight",in:questions) as? CGFloat) ?? -1)) < 1 }
            evidence["height"] = [detail.frame.height, (await js("document.querySelector('.dock-question-list').offsetHeight",in:questions) as? CGFloat) ?? -1]
            shot("41-question-stack",[client,client.modules.shadow(of:"composer"),composer,drawer,detail].compactMap{$0})
            if #available(macOS 15, *) {
                do {
                    let area = composer.frame.union(detail.frame).union(drawer.frame).insetBy(dx:-24,dy:-20)
                    let movie = try await DockRailRecording.start(on:display,around:area,windows:[client,composer,drawer,detail],to:directory.appendingPathComponent("41-question-actions.mp4"))
                    await pause(450); await tap()
                    evidence["clickClosed"] = !detail.isVisible
                    await focus(); await tap()
                    _ = await js("document.querySelector('textarea').dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}));true",in:inputWeb)
                    await pause(700); evidence["escClosed"] = !detail.isVisible
                    await focus(); await tap()
                    if let e = NSEvent.mouseEvent(with:.leftMouseDown,location:CGPoint(x:22,y:22),modifierFlags:[],timestamp:ProcessInfo.processInfo.systemUptime,windowNumber:client.windowNumber,context:nil,eventNumber:1,clickCount:1,pressure:1) { NSApp.sendEvent(e) }
                    await pause(700); evidence["outsideClosed"] = !detail.isVisible
                    try await movie.stop()
                } catch { evidence["questionMovieError"]=error.localizedDescription }
            }
            await focus(); await tap()
            _ = await js("FleetClient.dockQuestionRows(Array.from({length:15},(_,i)=>({id:'fixture-'+i,title:'核对第 '+(i+1)+' 项交接记录',member:'captain',who:'演示舰长',askedAt:'11:46',choices:[{title:'已核对',value:'yes'}]})));true")
            _ = await until { let height = await js("document.scrollingElement.scrollHeight",in:questions) as? Int ?? 0
                return height > 1000 && detail.frame.height <= (composer.screen?.visibleFrame.height ?? 0)/2 }
            evidence["manyQuestions"] = [detail.frame.height, (composer.screen?.visibleFrame.height ?? 0)/2, (await js("document.scrollingElement.scrollHeight",in:questions) as? CGFloat) ?? -1]
            _ = await js("FleetClient.dockQuestionRows([]);true"); await pause(250)
            evidence["emptyClosed"] = !detail.isVisible
            await focus(); await tap()
            _ = await js("document.querySelector('.question-heading button')?.click();true",in:questions)
            await pause(300); evidence["headerClosed"] = !detail.isVisible
            await compareLongComposer(client:client,directory:directory,prefix:"qa-long-attachments")
            // Begin the shelf demonstration with freshly detached, current panels.
            // WebKit can replace a native panel when resetting or reattaching a layout.
            session.resetAllPositions()
            client.makeKeyAndOrderFront(nil)
            _ = await until { client.modules.panels.isEmpty }
            if !client.modules.editing { session.toggleMoveMode() }
            await detach("quota"); await detach("tokens")
            guard let quota = client.modules.panels["quota"], let tokens = client.modules.panels["tokens"],
                  let screen = quota.screen else { evidence["edgeError"]="modules unavailable"; record(); return }
            client.miniaturize(nil)
            _ = await until { client.isMiniaturized }
            let visible = screen.visibleFrame
            let top = NSEvent.mouseLocation.y < visible.midY ? visible.maxY-125 : visible.minY+240
            func land(_ panel:ModulePanel, top:CGFloat) {
                let target = CGPoint(x:visible.maxX-panel.frame.width,y:top-panel.frame.height)
                panel.startDrag?(true)
                panel.drag?(CGPoint(x:target.x-panel.frame.minX,y:target.y-panel.frame.minY))
                panel.endDrag?(CGPoint(x:target.x+panel.frame.width/2,y:target.y+panel.frame.height/2),false)
            }
            land(quota,top:top); land(tokens,top:top-130)
            let edge = client.modules.edgeController(for:"quota"), second = client.modules.edgeController(for:"tokens")
            evidence["edgePlacement"] = ["display":NSStringFromRect(visible),"quota":NSStringFromRect(quota.frame),
                "tokens":NSStringFromRect(tokens.frame),"edge":edge.edge?.rawValue ?? "", "second":second.edge?.rawValue ?? ""]
            session.exitMoveMode()
            await pause(400)
            guard edge.edge == .right && second.edge == .right && edge !== second else { record(); return }
            let area = CGRect(x:visible.maxX-max(420,quota.frame.width+40),y:quota.frame.minY-48,width:max(420,quota.frame.width+40),height:quota.frame.height+96)
            func edgeShot(_ name:String,_ windows:[NSWindow]) {
                captureOwnWindowsComposite(windows,to:directory.appendingPathComponent(name+".png"),viewport:area)
            }
            if let view = quota.moduleView as? WKWebView {
                evidence["quotaFits"] = await js("""
                    (()=>{const rows=Array.from(document.querySelectorAll('.uc-meter:not([hidden])'),n=>n.getBoundingClientRect());
                    return rows.length>=4 && rows.length===document.querySelectorAll('.uc-meter').length && rows.every((r,i)=>r.width>35 && r.right<=innerWidth+1 && (!i || r.left>=rows[i-1].right-1))})()
                    """,in:view)
            }
            edgeShot("42-quota-open",[quota])
            _ = await until({ edge.tucked && second.tucked && quota.alphaValue == 0 && tokens.alphaValue == 0 },8)
            if let a=edge.handle,let b=second.handle, a.isVisible, b.isVisible {
                edgeShot("43-quota-tucked",[a])
                evidence["separateHandles"] = !a.frame.intersects(b.frame)
                captureOwnWindowsComposite([a,b],to:directory.appendingPathComponent("44-separate-handles.png"),
                    viewport:area.union(b.frame.insetBy(dx:0,dy:-30)))
                func revealQuota() async -> Bool {
                    let point = CGPoint(x:a.frame.midX,y:a.frame.midY)
                    edge.activity(at:point)
                    return await until {
                        edge.activity(at:point)
                        return !edge.tucked && quota.alphaValue == 1 && second.tucked &&
                            abs(quota.frame.maxX - visible.maxX) < 2
                    }
                }
                if #available(macOS 15, *) {
                    do {
                        let movie = try await DockRailRecording.start(on:screen,around:area,windows:[a,quota],
                            to:directory.appendingPathComponent("43-edge-drawer.mp4"))
                        await pause(400)
                        evidence["quotaRevealed"] = await revealQuota()
                        // Keep the fixture pointer inside the expanded panel before moving away.
                        for _ in 0..<8 {
                            edge.activity(at:CGPoint(x:quota.frame.midX,y:quota.frame.midY))
                            await pause(60)
                        }
                        _ = await until({edge.tucked && quota.alphaValue == 0},8)
                        await pause(450)
                        try await movie.stop()
                    } catch { evidence["edgeMovieError"]=error.localizedDescription }
                }
                client.deminiaturize(nil)
                client.makeKeyAndOrderFront(nil)
                if !client.styleMask.contains(.fullScreen) { client.toggleFullScreen(nil) }
                _ = await until { client.styleMask.contains(.fullScreen) && client.isOnActiveSpace }
                await pause(700)
                _ = await until { edge.tucked && second.tucked }
                let handlesOnSpace = a.isVisible && b.isVisible && a.isOnActiveSpace && b.isOnActiveSpace
                let revealedInSpace = await revealQuota()
                evidence["fullscreenDrawer"] = client.styleMask.contains(.fullScreen) && handlesOnSpace && revealedInSpace && quota.isVisible && quota.isOnActiveSpace && second.tucked
                if client.styleMask.contains(.fullScreen) { client.toggleFullScreen(nil); await pause(800) }
            }
            record(); return
        }
        if env["FLEET_DOCKRAIL_PHASE"] == "questions" {
            client.miniaturize(nil); await pause(350)
            // Open the actual control on the detached composer while the main window is minimized.
            composer.setContentSize(CGSize(width:480,height:composer.frame.height))
            _ = await js("FleetClient.openMember({key:'crew-b',name:'演示乙'});true")
            let previousDraft = "演示乙的草稿，等核对后再发。"
            await type(previousDraft)
            func tapQuestions() async {
                _ = await js("document.querySelector('.dock-question-open')?.click();true", in: inputWeb)
            }
            await tapQuestions()
            _ = await until { drawer.dockDetailPanel?.isVisible == true }
            if let detail = drawer.dockDetailPanel, let content = detail.contentView as? WKWebView {
                let card = "document.querySelector('[data-question*=captain], [data-question*=win-host]')"
                let count = "document.querySelectorAll('[data-question]').length"
                _ = await until { await js(count,in:content) as? Int == 2 }
                evidence["questionCount"] = await js(count,in:content)
                evidence["questionEntry"] = await js("document.querySelector('.dock-question-open').innerText",in:inputWeb)
                evidence["questionAbove"] = detail.frame.minY >= composer.frame.maxY - 1
                shot("45-before-two",[composer,detail]); shot("06-questions",[composer,detail]); shot("36-question-cards",[composer,detail])
                func supplement() async {
                    _ = await js("\(card)?.querySelector('.supplement')?.click();true",in:content)
                    _ = await until { await js("!document.querySelector('.supplement-ref').hidden",in:inputWeb) as? Bool == true }
                }
                func restored() async -> Bool {
                    await until { await js("document.querySelector('textarea').value==='\(previousDraft)' && document.querySelector('.module-to-chip')?.dataset.recipient==='crew-b'",in:inputWeb) as? Bool == true }
                }
                await supplement()
                evidence["supplementRecipient"] = await js("document.querySelector('textarea').placeholder",in:inputWeb)
                evidence["supplementReference"] = await js("document.querySelector('.supplement-ref span').innerText",in:inputWeb)
                shot("37-question-reference",[composer])
                await type("取消这条")
                _ = await js("document.querySelector('textarea').dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}));true",in:inputWeb)
                evidence["supplementEscape"] = await restored()
                await tapQuestions(); await pause(220); await supplement()
                _ = await js("document.querySelector('.supplement-ref button').click();true",in:inputWeb)
                evidence["supplementCancel"] = await restored()
                await tapQuestions(); await pause(220); await supplement()
                await type("请把核对记录一起附上 " + run)
                _ = await js("document.querySelector('textarea').dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true,cancelable:true}));true",in:inputWeb)
                evidence["supplementRestored"] = await restored()
                _ = await until { await js(count,in:content) as? Int == 1 }
                evidence["remaining"] = await js(count,in:content)
                evidence["entryAfter"] = await js("document.querySelector('.dock-question-open').innerText",in:inputWeb)
                // Wait for both WebKit backing stores to present the restored draft and updated entry.
                await pause(300)
                shot("45-after-one",[composer,detail])
                let history = URL(fileURLWithPath:home).appendingPathComponent("owner-chat.jsonl")
                let lines = (try? String(contentsOf:history,encoding:.utf8))?.components(separatedBy:.newlines) ?? []
                evidence["supplementDelivery"] = lines.last { $0.contains(run) && $0.contains("请把核对记录") }
                await pause(200);shot("38-question-returned",[composer,detail])
                _ = await js("document.querySelector('[data-question*=crew-a] .opts button')?.click();true",in:content)
                // The journal reserves an answer before delivering it. Wait for the
                // independent delivery receipt, even if the board already removed the card.
                _ = await until({
                    await js("!document.querySelector('.dock-question-open') || document.querySelector('.dock-question-open').hidden", in: inputWeb) as? Bool == true
                }, 20)
                evidence["afterAnswer"] = await js("document.body.innerText",in:content)
                shot("43-option-answered",[composer,detail])
                await type(""); await dismiss()
            }
            record();return
        }
        func pickMember(_ key: String) async {
            guard let view = drawer.dockBar.memberView else { return }
            _ = await js("document.querySelector('.mrow[data-key=\(key)]')?.click();true",in:view)
        }
        await dismiss()
        evidence["hiddenOnDesktop"] = !drawer.isVisible && drawer.composer === composer
        shot("01-hidden", [composer]);shot("27-core",[composer])
        await focus()
        if client.modules.editing {session.exitMoveMode();await pause(200);await focus()}
        evidence["shownOnFocus"] = drawer.isVisible && drawer.alphaValue > 0.99
        evidence["focusTrace"] = await js("window.dockTrace.slice(-12)")
        if let view = drawer.dockBar.memberView { evidence["members"] = await js("[...document.querySelectorAll('.mrow')].map(r=>r.dataset.key)",in:view) }
        evidence["matchesComposer"] = drawer.frame == DockedMemberBar.frame(above: composer.frame)
        shot("02-members", [composer, drawer])
        // Do the real Space transition first, while the console is available.
        client.present()
        if !client.styleMask.contains(.fullScreen) { client.toggleFullScreen(nil) }
        _ = await until { client.styleMask.contains(.fullScreen) && client.isOnActiveSpace }
        await pause(800)
        let full = client.frame
        composer.setFrameOrigin(CGPoint(x:full.midX - composer.frame.width/2,y:full.minY + full.height*0.25))
        quota.setFrameOrigin(CGPoint(x:composer.frame.minX,y:composer.frame.minY-quota.frame.height-8))
        evidence["sameFullScreenDisplay"] = full.contains(composer.frame) && full.contains(quota.frame)
        session.exitMoveMode();await pause(200)
        await type("DOCKRAIL 全屏回执 " + run)
        await focus()
        evidence["fullScreen"] = client.styleMask.contains(.fullScreen) && client.isOnActiveSpace
        evidence["onActiveSpace"] = await until { [composer, quota, drawer].allSatisfy { $0.isVisible && $0.isOnActiveSpace } }
        shot("05-fullscreen", [client, quota, composer, drawer])
        await pickMember("crew-b")
        func delivered() async -> Bool {
            await until {
                guard let view = drawer.dockBar.memberView else { return false }
                return await js("document.querySelector('.mrow[data-key=crew-b]')?.textContent.includes('已送到')",in:view) as? Bool == true
            }
        }
        evidence["fullScreenClickDelivered"] = await delivered()
        if evidence["fullScreenClickDelivered"] as? Bool == true { shot("03-delivered", [composer, drawer]) }
        if client.styleMask.contains(.fullScreen) { client.toggleFullScreen(nil); await pause(900) }
        if env["FLEET_DOCKRAIL_PHASE"] == "fullscreen" { record();return }
        client.miniaturize(nil); await pause(350)
        await focus()
        composer.setContentSize(CGSize(width:320,height:composer.frame.height));await pause(230)
        evidence["narrow"] = [composer.frame.width, drawer.frame.width]
        shot("04-narrow", [composer,drawer])
        _ = await js("FleetModules.find('pulse').querySelector('[data-jump=asking]')?.click();true")
        await pause(350)
        if let detail=drawer.dockContentWindow,let content = detail.contentView as? WKWebView {
            evidence["questionCount"] = await js("document.querySelectorAll('[data-question]').length",in:content)
            shot("45-before-two",[composer,detail]); shot("06-questions", [composer,detail]); await dismiss()
        }
        if !DisplayEnvironment.layoutStore.isMoveMode {session.toggleMoveMode()}
        func motionFrames(_ gaps:[CGFloat],_ phase:String,_ peel:Bool) async {
            quota.startDrag?(peel)
            let start=quota.frame
            for (index,gap) in gaps.enumerated() {
                quota.drag?(CGPoint(x:composer.frame.minX-start.minX,y:composer.frame.minY-start.height-gap-start.minY))
                await pause(35)
                shot("motion-"+phase+"-"+String(index),[composer,quota,client.modules.liquidPreview].compactMap{$0})
            }
            quota.endDrag?(CGPoint(x:quota.frame.midX,y:quota.frame.midY),false);await pause(350)
        }
        await motionFrames([42,30,18,8],"join",false)
        await motionFrames([8,16,29,54],"split",true)
        let clock=DockAnimationProbe()
        let startFrame=quota.frame
        quota.startDrag?(true)
        let gaps=await clock.sample(in:quota.moduleView) { fraction in
            let gap=8+28*sin(Double.pi*fraction)
            quota.drag?(CGPoint(x:composer.frame.minX-startFrame.minX,y:composer.frame.minY-startFrame.maxY-gap))
        }
        quota.endDrag?(CGPoint(x:quota.frame.midX,y:quota.frame.midY),false)
        evidence["animationFrameIntervalsMs"]=gaps
        await pause(350)
        let dy = composer.frame.minY - quota.frame.height - 8 - quota.frame.minY
        quota.startDrag?(false);quota.drag?(CGPoint(x:composer.frame.minX-quota.frame.minX,y:dy))
        quota.endDrag?(CGPoint(x:quota.frame.minX,y:quota.frame.minY),false)
        await pause(350)
        composer.setFrame(CGRect(x:x,y:y,width:480,height:composer.frame.height),display:true)
        session.exitMoveMode()
        await pause(260)
        evidence["grouped"] = client.modules.placements["composer"]?.group != nil && client.modules.placements["composer"]?.group == client.modules.placements["quota"]?.group
        evidence["groupWidths"] = [composer.frame.width,quota.frame.width]
        shot("07-quota-width", [composer,quota])
        if let qview=quota.moduleView as? WKWebView {
            let measures = """
                (()=>{const cells=[...document.querySelectorAll('.uc-meter')].filter(c=>!c.hidden);
                return {joined:document.body.classList.contains('quota-joined'), compact:document.body.classList.contains('quota-compact'),
                  lines:cells.map(c=>getComputedStyle(c,'::after').width), values:cells.map(c=>getComputedStyle(c.querySelector('b')).textAlign),
                  barsHidden:cells.every(c=>getComputedStyle(c.querySelector('.uc-bar')).display==='none'),
                  icons:cells.map(c=>{const i=c.querySelector('img');return !!i&&i.complete&&i.naturalWidth>0})}})()
                """
            let counts=[8,5,3]
            _=await js("window.previousQuota=Fleet.state.usage;true")
            for count in counts {
                _=await js("""
                    (()=>{const base=window.previousQuota, demo=[...base.quota.slice(0,4),
                      {name:'Gemini',week:92},{name:'通义千问',week:74},{name:'DeepSeek',week:48},{name:'智谱',week:31}].slice(0,\(count));
                      Fleet.receiveUsage({...base,quota:demo});return demo.length})()
                    """)
                await pause(120)
                evidence["quotaCount"+String(count)]=await js("[...document.querySelectorAll('.uc-meter')].filter(e=>!e.hidden).map(e=>e.dataset.provider).concat(document.querySelector('.quota-more')?.textContent || '')",in:qview)
                if count==8 {
                    _=await js("document.querySelector('.quota-more')?.click();true",in:qview)
                    _=await until {drawer.dockDetailPanel?.isVisible == true}
                    await pause(150)
                    shot("30-eight-expanded",[composer,quota,drawer.dockContentWindow].compactMap{$0})
                    await dismiss()
                } else {shot("quota-"+String(count),[composer,quota])}
            }
            _=await js("Fleet.receiveUsage(window.previousQuota);true");await pause(150)
            await focus();shot("28-fused",[quota,composer,drawer])
            if !client.modules.editing {session.toggleMoveMode()}
            await pause(200);shot("29-separated",[quota,composer,drawer]);session.exitMoveMode();await dismiss()
            evidence["quotaWide"] = await js(measures,in:qview)
            for view in [web,inputWeb,qview] { _ = await js("document.documentElement.dataset.theme='dark';document.body.dataset.theme='dark';true",in:view) }
            await pause(180);shot("quota-A-dark",[composer,quota])
            composer.setContentSize(CGSize(width:320,height:composer.frame.height));await pause(350)
            evidence["quotaCompact"] = await js(measures,in:qview)
            shot("quota-A-compact",[composer,quota])
            for view in [web,inputWeb,qview] { _ = await js("document.documentElement.dataset.theme='light';document.body.dataset.theme='light';true",in:view) }
            composer.setContentSize(CGSize(width:480,height:composer.frame.height));await pause(200)
        }
        await type((1...18).map{"第\($0)行 · 核对长草稿和下方按钮的位置"}.joined(separator:"\n"))
        await dismiss()
        await compareLongComposer(client:client,directory:directory,prefix:"09-after")
        await focus()
        for scheme in ["light","dark"] {
            _=await js("document.documentElement.dataset.theme='"+scheme+"';document.body.dataset.theme='"+scheme+"';true")
            await pause(250)
            let prefix=scheme=="light" ? "34-light" : "35-dark"
            evidence[prefix+"Seam"]=drawer.frame.minY-composer.frame.maxY
            evidence[prefix+"Surface"]=await js("getComputedStyle(document.body).getPropertyValue('--card').trim()",in:inputWeb)
            shot(prefix,[quota,composer,drawer])
        }
        _=await js("document.documentElement.dataset.theme='light';document.body.dataset.theme='light';true")
        await dismiss()
        evidence["gapAfterGrowth"] = composer.frame.minY - quota.frame.maxY
        record()
        shot("14-accessories", [composer])
        _ = await js("for(const b of [...document.querySelectorAll('.attach-x')]) b.click();true",in:inputWeb)
        let defaults = DisplayEnvironment.preferences.defaults
        let previous = ComposerAccessory.handoff.visible(in: defaults)
        let list = client.modules.accessoryMenu().items.first?.submenu
        if previous, let index=list?.items.firstIndex(where:{$0.representedObject as? String == "handoff"}) { list?.performActionForItem(at:index) }
        await pause(250)
        evidence["hiddenViaMenu"] = !ComposerAccessory.handoff.visible(in:defaults)
        shot("15-hidden-accessory", [composer])
        ComposerAccessory.handoff.set(previous,in:defaults); client.modules.syncAccessories()
        // Leave enough room above the composer for the three-line stack. A long
        // draft can otherwise keep the resized group at the top of the display.
        let evidenceScreen=NSScreen.screens.max(by:{$0.visibleFrame.width<$1.visibleFrame.width})?.visibleFrame ?? screen
        func positionForConversation() {
            let target=CGPoint(x:evidenceScreen.minX+24,y:evidenceScreen.minY+100)
            composer.nudge?(CGPoint(x:target.x-composer.frame.minX,y:target.y-composer.frame.minY))
        }
        positionForConversation()
        // A fresh send starts a fresh turn on the disposable writer, including its real transcript.
        await type("DOCKRAIL 气泡回执 " + run);await pause(200);positionForConversation();await focus();await pickMember("crew-b")
        _ = await delivered()
        let bubble = await until({
            guard let content = drawer.bubblePanel?.contentView as? WKWebView, drawer.bubblePanel?.isVisible == true else { return false }
            return await js("!!document.querySelector('.dock-bubble')",in:content) as? Bool == true
        }, 35)
        evidence["replyBubble"] = bubble
        if bubble, let content = drawer.bubblePanel?.contentView as? WKWebView,let bubbles=drawer.bubblePanel {
            _=await js("document.body.dispatchEvent(new MouseEvent('mouseenter'));true",in:content)
            await dismiss();await pause(200)
            evidence["bubbleGap"]=bubbles.frame.minY-composer.frame.maxY
            evidence["bubbleWidth"]=[bubbles.frame.width,composer.frame.width]
            shot("10-reply", [composer,bubbles]);shot("31-bubble",[composer,bubbles])
            _ = await js("document.querySelector('.dock-bubble').click();true", in:content)
            await pause(230)
            if let detail=drawer.dockContentWindow {
                evidence["conversationAbove"]=detail.frame.minY>=composer.frame.maxY-1
                shot("11-conversation",[composer,detail])
            }
            await type("DOCKRAIL 收到回复")
            _ = await js("document.querySelector('.send-btn').click();true",in:inputWeb)
            _ = await delivered();await pause(1500)
            shot("12-replied", [composer,drawer])
        }
        // Each target writes its own transcript. Coordinate finish times so the three
        // real final replies fall within the same five-second on-screen interval.
        positionForConversation()
        try? String(Date().timeIntervalSince1970+7).write(to:root.appendingPathComponent("burst-at"),atomically:true,encoding:.utf8)
        for (key,name) in [("crew-a","甲"),("crew-b","乙"),("captain","舰长")] {
            await type("三人验收 · "+name+" "+run);await focus()
            await pickMember(key)
            _=await until({ await js("document.querySelector('textarea').value",in:inputWeb) as? String == "" },2)
        }
        let three=await until({
            guard let view=drawer.bubblePanel?.contentView as? WKWebView else {return false}
            return await js("document.querySelectorAll('.dock-bubble:not([data-leaving])').length",in:view) as? Int == 3
        },18)
        evidence["threeReplies"]=three
        if three,let panel=drawer.bubblePanel,let view=panel.contentView as? WKWebView {
            _=await js("document.body.dispatchEvent(new MouseEvent('mouseenter'));true",in:view)
            evidence["bubbleOrder"]=await js("[...document.querySelectorAll('.dock-bubble:not([data-leaving])')].map(n=>n.dataset.reply)",in:view)
            shot("32-stacked",[composer,panel])
            client.deminiaturize(nil); client.present()
            let mainWidth=min(client.frame.width,evidenceScreen.width-composer.frame.width-65)
            let mainHeight=min(client.frame.height,evidenceScreen.height-50)
            client.setFrame(CGRect(x:composer.frame.maxX+16,y:evidenceScreen.minY+32,width:mainWidth,height:mainHeight),display:true)
            _=await js("FleetClient.openMember({key:'crew-b',name:'演示乙'});true")
            _=await until({await js("document.querySelector('#memberTranscript')?.textContent.includes('三人验收') || false") as? Bool == true},3)
            await pause(200)
            evidence["comparisonWindows"]=[client.isVisible,panel.isVisible,composer.isVisible]
            shot("33-member-comparison",[client,composer,panel])
            client.miniaturize(nil)
            _=await js("document.body.dispatchEvent(new MouseEvent('mouseleave'));true",in:view)
        }
        if !DisplayEnvironment.layoutStore.isMoveMode { session.toggleMoveMode() }
        let group = client.modules.composerGroup.values.map(\.frame).reduce(CGRect.null) { $0.union($1) }
        let edgeScreen = composer.screen?.visibleFrame ?? screen
        composer.startDrag?(false)
        // Choose a distant landing spot so the user's pointer can stay where it is.
        let edgeX=NSEvent.mouseLocation.x < edgeScreen.midX ? edgeScreen.maxX-group.width/2-30 : edgeScreen.minX+group.width/2+30
        composer.drag?(CGPoint(x:edgeX-group.midX,y:edgeScreen.minY-group.minY))
        composer.endDrag?(CGPoint(x:edgeX,y:edgeScreen.minY+2),false)
        session.exitMoveMode();await pause(350)
        let edge = client.modules.screenEdge
        evidence["dockedEdge"] = edge.edge?.rawValue ?? ""
        shot("16-bottom", [composer,quota])
        // The previous demonstration turn can still own the upper surface for five seconds.
        await pause(6000)
        await type("DOCKRAIL 边缘回执 " + run);await focus()
        await pickMember("crew-b")
        _ = await delivered()
        await type("待继续的草稿")
        await dismiss()
        client.deminiaturize(nil); client.present()
        await pause(350)
        _ = await js("document.querySelector('textarea').blur();true",in:inputWeb)
        edge.activity()
        let didTuck = await until({edge.tucked && edge.handle?.isVisible == true},9)
        evidence["sleptBeforeReply"] = didTuck
        evidence["restConditions"] = [composer.isKeyWindow, drawer.dockExpanded, composer.frame.contains(NSEvent.mouseLocation),client.modules.editing]
        if didTuck, let handle = edge.handle {
            await pause(280)
            // Capture the actual 4-point handle against a small transparent margin.
            shot("17-tucked",[handle])
        }
        let woke = await until({
            guard !edge.tucked, let content = drawer.bubblePanel?.contentView as? WKWebView else { return false }
            return await js("document.querySelector('.dock-bubble')?.textContent.includes('边缘回执') || false",in:content) as? Bool == true
        },32)
        evidence["edgeTrace"] = await js("window.dockTrace.slice(-30)")
        evidence["wakeOnReply"] = didTuck && woke
        if woke { await pause(280);shot("18-reply-wake",[composer,quota,drawer.bubblePanel].compactMap{$0}) }
        evidence["edgeRetainedDraft"] = await js("document.querySelector('textarea').value",in:inputWeb)
        evidence["receipts"] = await js("window.resultTrace")
        await type(""); await dismiss()
        if !DisplayEnvironment.layoutStore.isMoveMode { session.toggleMoveMode() }
        composer.startDrag?(false)
        composer.drag?(CGPoint(x: 0, y: 190))
        client.miniaturize(nil); await pause(250)
        composer.endDrag?(CGPoint(x:composer.frame.midX,y:composer.frame.midY),false)
        drawer.dockBar.dragToSide?(CGPoint(x:composer.frame.minX-8,y:composer.frame.midY),true)
        session.exitMoveMode()
        let display=composer.screen?.visibleFrame ?? screen
        composer.nudge?(CGPoint(x:display.midX-composer.frame.midX,y:display.midY-composer.frame.midY))
        await type(" ");await focus()
        evidence["leftRail"] = drawer.isVisible && abs(drawer.frame.maxX-composer.frame.minX)<1 && drawer.dockSide == .left
        shot("21-left",[composer,drawer])
        if !DisplayEnvironment.layoutStore.isMoveMode { session.toggleMoveMode() }
        drawer.dockBar.dragToSide?(CGPoint(x:composer.frame.maxX+8,y:composer.frame.midY),true)
        session.exitMoveMode();await type((1...9).map{"第\($0)行 演示输入"}.joined(separator:"\n"))
        await focus()
        evidence["rightHeight"] = [composer.frame.height,drawer.frame.height]
        shot("22-right-tall",[composer,drawer])
        shot("23-move-button",[composer])
        _ = await js("document.querySelector('.desktop-move').click();true",in:inputWeb)
        _ = await until { session.previewBanner?.isVisible == true }
        if let banner=session.previewBanner {
            let host=NSScreen.screens.first{$0.frame.contains(NSEvent.mouseLocation)}
            evidence["bannerCentered"] = abs(banner.frame.midX-(host?.visibleFrame.midX ?? 0)) <= 1 && abs(banner.frame.midY-(host?.visibleFrame.midY ?? 0)) <= 1
            shot("24-center",[composer,drawer,banner])
        }
        let quotaStart=quota.frame
        quota.startDrag?(true); quota.drag?(CGPoint(x:composer.frame.midX-quota.frame.midX,y:composer.frame.midY-quota.frame.midY))
        quota.endDrag?(CGPoint(x:composer.frame.midX,y:composer.frame.midY),false)
        evidence["rejectRestored"] = quota.frame == quotaStart
        shot("25-outside",[composer,quota,client.modules.dropNotice].compactMap{$0})
        // Compare the same empty editor and recipient on both sides of the relaunch.
        // The isolated test WebKit store is intentionally ephemeral.
        await type("");await pause(350)
        pressBanner("保存为我的布局"); await pause(220)
        pressBanner("全部复位"); await pause(500)
        evidence["savedSurvivesReset"] = session.hasPersonalLayout && client.modules.placements.isEmpty
        pressBanner("恢复我的布局")
        _ = await until { client.modules.panels["composer"] != nil && client.modules.panels["quota"] != nil }
        session.exitMoveMode()
        if let restored=client.modules.panels["composer"], let q=client.modules.panels["quota"] {
            await pause(350); shot("20-restored",[restored,q,drawer])
            describeLayout()
            restored.returnHome?()
        }
        await pause(350)
        evidence["returnedToEdge"] = drawer.composer == nil && drawer.contentView !== drawer.dockBar
        session.restorePersonalLayout(); await pause(600); record()
    }
}

/// Measure the production drag callback against actual display refreshes, separately
/// from screenshot capture, which intentionally stops between keyframes.
@MainActor
private final class DockAnimationProbe: NSObject {
    private var intervals:[Double]=[]
    private var first:Double=0, last:Double=0
    private var step:((Double)->Void)?
    private var link:CADisplayLink?
    private var continuation:CheckedContinuation<[Double],Never>?
    func sample(in view:NSView, step:@escaping (Double)->Void) async -> [Double] {
        self.step=step
        let link=view.displayLink(target:self,selector:#selector(tick(_:)))
        self.link=link
        link.preferredFrameRateRange=CAFrameRateRange(minimum:60,maximum:60,preferred:60)
        return await withCheckedContinuation { continuation in
            self.continuation=continuation;link.add(to:.main,forMode:.common)
            Task { [weak self] in
                try? await Task.sleep(for:.seconds(2))
                self?.finish()
            }
        }
    }
    @objc private func tick(_ link:CADisplayLink) {
        let time=link.timestamp
        if first==0 {first=time}
        if last>0 {intervals.append((time-last)*1000)}
        last=time
        let progress=min(1,(time-first)/0.64)
        step?(progress)
        if progress>=1 {finish()}
    }
    private func finish() {
        link?.invalidate();link=nil;step=nil
        continuation?.resume(returning:intervals);continuation=nil
    }
}
