import Testing

/// 主线程忙完时，条件可能早已成立。每次恢复都先检查条件，再判超时。
/// 只用于等待夹具、界面或回调就绪。产品耗时另行计时和断言。
@MainActor
enum AppTestWait {
    static func until(timeout: Duration = .seconds(30),
                      now: @MainActor () -> ContinuousClock.Instant = { .now },
                      pause: @MainActor () async throws -> Void = { try await Task.sleep(for: .milliseconds(50)) },
                      _ condition: @MainActor () async throws -> Bool) async throws -> Bool {
        let deadline = now() + timeout
        while try await !condition() {
            guard now() < deadline else { return false }
            try await pause()
        }
        return true
    }
}

@MainActor
struct AppTestWaitTests {
    @Test func delayedCallbackAndMissingCallback() async throws {
        func wait(step: Int, readyAt: Int?) async throws -> (arrived: Bool, polls: Int, elapsed: Duration) {
            let start = ContinuousClock.now
            var time = start
            var polls = 0
            let arrived = try await AppTestWait.until(now: { time }, pause: { time += .seconds(step) }) {
                polls += 1
                guard let readyAt else { return false }
                return time >= start + .seconds(readyAt)
            }
            return (arrived, polls, start.duration(to: time))
        }

        let delayed = try await wait(step: 13, readyAt: 26)
        #expect(delayed.arrived && delayed.polls == 3)

        // 恰好到期和一次暂停跨过截止时刻，恢复时都必须先检查已经到达的回调。
        let atDeadline = try await wait(step: 10, readyAt: 30)
        #expect(atDeadline.arrived && atDeadline.polls == 4)
        let pastDeadline = try await wait(step: 31, readyAt: 31)
        #expect(pastDeadline.arrived && pastDeadline.polls == 2)

        let missing = try await wait(step: 10, readyAt: nil)
        #expect(!missing.arrived && missing.elapsed == .seconds(30))
        #expect(missing.polls == 4)
    }
}
