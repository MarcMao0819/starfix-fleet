import AppKit
import FleetCore
import WebKit

extension PreviewCapture {
    /// Capture the production hover card and dock web view using only the fixture pointer.
    @MainActor static func captureMemberOperations(session: FleetSession, client: ClientWindow,
                                                   drawer: MemberDrawer, directory: URL) async {
        func pause() async { try? await Task.sleep(for: .milliseconds(150)) }
        session.applyDisplayChoice(.interfaceStyle(.full))
        session.exitMoveMode()
        let engine = drawer.engine
        func captureHover(secretary: Bool, filename: String) async {
            for _ in 0..<25 {
                await pause()
                guard drawer.contentView is RailCanvas else { continue }
                drawer.show()
                guard let row = engine.rows.first(where: { $0.member.isCaptain && $0.member.isSecretary == secretary }) else { continue }
                let frame = engine.windowFrame
                engine.fakeMouse = CGPoint(x: engine.side == .right ? frame.maxX - 38 : frame.minX + 38,
                                           y: frame.maxY - RailEngine.padV - row.top - row.height / 2 + engine.scroll)
                if !engine.isOpen { engine.openImmediately() }
                engine.mouseMoved()
                if engine.cardOn && engine.cardKey == row.id && drawer.isVisible {
                    await pause()
                    captureWindow(drawer.windowNumber, to: directory.appendingPathComponent(filename), noShadow: true)
                    break
                }
            }
        }
        await captureHover(secretary: false, filename: "native-hover.png")
        await captureHover(secretary: true, filename: "native-secretary-hover.png")
        engine.fakeMouse = nil
        engine.close()
        session.applyDisplayChoice(.interfaceStyle(.minimal))
        for _ in 0..<25 {
            if client.modules.panels["composer"] != nil { break }
            await pause()
        }
        guard client.modules.panels["composer"] != nil else { return }
        client.modules.composerOrb.expand(focus:false, animated:false)
        drawer.setDockSide(.left)
        drawer.receiveDock(["mode":"members","membersVisible":true])
        for _ in 0..<25 {
            await pause()
            if let web = drawer.dockBar.memberView,
               (try? await web.evaluateJavaScript("!!document.querySelector('.member-close') && !!document.querySelector('.dock-member-add')")) as? Bool == true,
               drawer.isVisible {
                captureWindow(drawer.windowNumber, to: directory.appendingPathComponent("native-dock.png"), noShadow:true)
                break
            }
        }
    }
}
