import Testing
import WebKit
@testable import FleetApp

@MainActor
struct QueuedPlaneVisibilityTests {
    @Test func parkedQueueIsVisibleWithoutAnAnimationTick() async throws {
        let directory = try #require(WebResources.locateWebDirectory())
        let css = try String(contentsOf: directory.appendingPathComponent("paper-plane.css"), encoding: .utf8)
        let web = WKWebView(frame: CGRect(x: 0, y: 0, width: 300, height: 200))
        let opacity = try await web.callAsyncJavaScript("""
            const style = document.createElement('style');
            style.textContent = css;
            document.head.appendChild(style);
            const plane = document.createElement('div');
            plane.className = 'pp-plane is-parked';
            plane.dataset.phase = 'queued';
            document.body.appendChild(plane);
            return Number(getComputedStyle(plane).opacity);
            """, arguments: ["css": css], in: nil, contentWorld: .page)
        #expect(opacity as? Double == 1)
    }
}
