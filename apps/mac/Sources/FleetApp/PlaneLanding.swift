import AppKit
import WebKit
import FleetCore

/// 送达的纸飞机从网页里交出来，由原生接着飞进成员栏。网页发 `planeLand`（哪架、落到谁头上），这里：
/// 成员栏接不了（没开、设置里关了、没有这个人）就回 `planeStay`，飞机照旧落在主窗口左栏；
/// 接得了就叫网页把那架交出来（`planeLeave` 当场撤掉它、返回它此刻的位置和朝向），从同一个位置接着飞。
extension FleetSession {
    func landPlane(_ body: [String: Any]) {
        guard let client = previewClient, let web = client.bridge.webView,
              let id = body["id"] as? String, id.count <= 120, let key = body["key"] as? String else { return }
        let stay = { client.bridge.invoke("FleetClient", "planeStay", id) }
        // 从浮在桌面上的输入框飞出来的：落点是吸在输入框上的成员条，网页带来那位成员在成员条里的位置。
        let desk = body["view"] as? String == "composer"
        var chip: CGRect?
        var chipViewportWidth: CGFloat?
        if desk, let c = body["chip"] as? [String: Any], let x = c["x"] as? Double, let y = c["y"] as? Double,
           let w = c["width"] as? Double, let h = c["height"] as? Double, w > 0, h > 0 {
            chip = CGRect(x: x, y: y, width: w, height: h)
            if let vw = c["viewportWidth"] as? Double, vw > 0 { chipViewportWidth = CGFloat(vw) }
        }
        guard fleetFeatures.sendPlanes.enabled, let drawer = previewDrawer,
              desk ? (drawer.planeOverlay?.isVisible == true && (chip != nil || drawer.composerOrbFrame?() != nil))
                   : (client.isVisible && client.alphaValue > 0.01 && client.occlusionState.contains(.visible)),
              let target = drawer.beginPlaneLanding(key, chip: chip, chipViewportWidth: chipViewportWidth, desk: desk) else { return stay() }
        Task { @MainActor in
            guard let literal = String(data: (try? JSONEncoder().encode(id)) ?? Data(), encoding: .utf8), !literal.isEmpty,
                  let pose = try? await web.evaluateJavaScript("window.FleetClient && window.FleetClient.planeLeave(\(literal))") as? [String: Any],
                  let x = pose["x"] as? Double, let y = pose["y"] as? Double, let width = pose["width"] as? Double, width > 0,
                  let web = pose["view"] as? String == "composer" ? drawer.planeOverlay?.view : web,
                  let window = web.window else {
                drawer.endPlaneLanding()
                return
            }
            // 网页里的位置换成屏幕上的：网页的 y 朝下，朝向是顺时针的度数。
            let zoom = web.bounds.width / CGFloat(width)
            let local = CGPoint(x: CGFloat(x) * zoom, y: web.isFlipped ? CGFloat(y) * zoom : web.bounds.height - CGFloat(y) * zoom)
            let start = window.convertPoint(toScreen: web.convert(local, to: nil))
            let size = 28 * zoom * CGFloat(pose["s"] as? Double ?? 1)
            let above = NSWindow.Level(rawValue: max(drawer.level.rawValue, NSWindow.Level.floating.rawValue))
            PlaneFlight.fly(from: start, heading: -CGFloat(pose["a"] as? Double ?? 0), size: size, to: target, above: above) {
                drawer.endPlaneLanding()
            }
        }
    }
}
