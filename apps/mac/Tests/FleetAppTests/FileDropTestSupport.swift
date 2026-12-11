/// Waits shared by the floating and orb file-drop suites.
///
/// Both suites drive real WKWebViews and AppKit drag sessions, so every call is a
/// precondition wait: the caller keeps `#require`-ing the returned flag, and a
/// condition that never arrives still fails the test. The budget is generous because
/// the window server and WebKit are shared with whatever else the machine is doing
/// under load; the poll interval stays short so a met condition proceeds at once.
@MainActor
enum FileDropTestSupport {
    static let preconditionTimeout: Duration = .seconds(30)
    static let pollInterval: Duration = .milliseconds(50)

    static func waitFor(_ condition: () async throws -> Bool,
                        timeout: Duration = preconditionTimeout) async throws -> Bool {
        let deadline = ContinuousClock.now + timeout
        repeat {
            if try await condition() { return true }
            try await Task.sleep(for: pollInterval)
        } while ContinuousClock.now < deadline
        return false
    }
}
