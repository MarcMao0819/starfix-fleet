import FleetCore
import Foundation
import Testing
import WebKit

/// Runs only inside the paired-board harness with its private roster and tmux server.
@MainActor
enum MemberOperationPair {
    /// The app under test starts the paired board itself from the harness's scripts, so the owner token stays in the app.
    /// The harness always names tmux: its private server in member runs, otherwise a command that always fails
    /// with a socket path that does not exist. There is no fallback here, so nothing from outside the harness is used.
    static func environment(home: URL) throws -> FleetEnv {
        let process = ProcessInfo.processInfo.environment
        return try FleetEnv.load(["FLEET_HOME": home.path, "FLEET_SCRIPTS_DIR": try #require(process["STARFIX_TEST_SCRIPTS_DIR"]),
                                  "FLEET_BOARD_PORT": "0", "FLEET_TMUX": try #require(process["STARFIX_PAIR_TMUX"]),
                                  "FLEET_TMUX_SOCKET": try #require(process["STARFIX_TEST_TMUX_SOCKET"])])
    }

    static func exercise(view: WKWebView, local: URL, home: URL, socket: String) async throws {
        let file = home.appendingPathComponent("fleet-table.json")
        func roster() throws -> [String: Any] {
            try #require(JSONSerialization.jsonObject(with: Data(contentsOf: file)) as? [String: Any])
        }
        func request(_ path: String, _ fields: [String: String]? = nil, expected: Int = 200) async throws -> [String: Any] {
            let result = try await view.callAsyncJavaScript("""
                const response = await BoardRequest.fetch(url, body ? {method:'POST',body:JSON.stringify(body)} : {});
                return {status:response.status,data:await response.json()};
                """, arguments: ["url": local.absoluteString + "/api/" + path, "body": fields as Any? ?? NSNull()],
                in: nil, contentWorld: .page)
            let reply = try #require(result as? [String: Any])
            let status = reply["status"] as? Int
            try #require(status == expected, "Unexpected HTTP status for member operation")
            return try #require(reply["data"] as? [String: Any])
        }
        func submit(_ action: String, _ fields: [String: String]) async throws {
            let id = UUID().uuidString
            _ = try await request("member-" + action, fields.merging(["request_id":id]) { _, new in new }, expected: 202)
            for _ in 0..<150 {
                let op = try await request("member-operation?request_id=" + id)
                if op["state"] as? String == "done" {
                    let code = op["code"] as? String
                    try #require(code == "OK", "Member operation did not finish successfully")
                    return
                }
                try await Task.sleep(for: .milliseconds(300))
            }
            Issue.record("Timed out waiting for the original member operation")
        }
        func preview(_ key: String) async throws -> [String: Any] { try await request("member-close-preview?member=" + key) }
        func close(_ key: String, level: String) async throws {
            let p = try await preview(key)
            try #require(p["allowed"] as? Bool == true && p["confirmation"] as? String == level)
            let ticket = try #require(p["preview_id"] as? String)
            try await submit("close", ["member":key,"confirmation":level,"preview_id":ticket])
            let rows = try roster()
            #expect(rows[key] == nil)
        }
        var expectedRemaining: Set<String> = ["sample-lead"]
        if ProcessInfo.processInfo.environment["STARFIX_PAIR_ITERM_FALLBACK"] == "1" {
            let key = "sample-iterm"
            let row = try #require(try roster()[key] as? [String: String])
            try #require(row["backend"] == "iterm" && row["iterm"] == nil)
            let p = try await preview(key)
            #expect(p["allowed"] as? Bool == false && p["reason"] as? String == "binding_unknown")
            #expect(p["backend"] as? String == "iterm" && p["preview_id"] is NSNull)
            let refusal = try await request("member-close", [
                "request_id": UUID().uuidString, "member": key, "confirmation": "single", "preview_id": ""
            ], expected: 409)
            #expect(refusal["error"] as? String == "stale_preview")
            #expect(try roster()[key] as? [String: String] == row)
            expectedRemaining.insert(key)
        }
        let options = try await request("member-options")
        try #require((options["roles"] as? [String])?.contains("crew") == true)
        try await submit("create", ["name":"Lead","role":"captain","vendor":"claude"])
        for key in ["calibration","records"] {
            try await submit("create", ["name":key,"role":"crew","captain":"lead","vendor":"claude"])
            let rows = try roster()
            let row = try #require(rows[key] as? [String: Any])
            #expect(row["cwd"] as? String == home.appendingPathComponent("workspaces/" + key).path)
        }
        let blocked = try await preview("lead")
        try #require(blocked["reason"] as? String == "has_children" && blocked["allowed"] as? Bool == false)
        let children = try #require(blocked["children"] as? [[String:Any]])
        #expect(Set(children.compactMap { $0["key"] as? String }) == ["calibration","records"])
        try await close("calibration", level:"single")

        // Send text only to the disposable pane on the driver's private socket.
        let process = Process()
        process.executableURL = URL(fileURLWithPath: try #require(ProcessInfo.processInfo.environment["STARFIX_PAIR_TMUX"]))
        process.arguments = ["-S",socket,"send-keys","-t","=records:","-l","sample draft"]
        try process.run()
        process.waitUntilExit()
        try #require(process.terminationStatus == 0)
        let draft = try await preview("records")
        try #require(draft["live"] as? String == "draft" && draft["confirmation"] as? String == "double")
        // The decoy agent echoes the sample progress line in this same pane.
        let marker = Process()
        marker.executableURL = process.executableURL
        marker.arguments = ["-S",socket,"send-keys","-t","=records:","Enter","esc to interrupt","Enter"]
        try marker.run()
        marker.waitUntilExit()
        try #require(marker.terminationStatus == 0)
        let busy = try await preview("records")
        try #require(busy["live"] as? String == "busy")
        try await close("records", level:"double")
        try await close("lead", level:"double")
        let remaining = try roster()
        #expect(Set(remaining.keys.filter { !$0.hasPrefix("_") }) == expectedRemaining)
    }
}
