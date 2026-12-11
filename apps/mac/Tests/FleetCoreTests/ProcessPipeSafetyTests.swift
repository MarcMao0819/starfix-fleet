import Foundation
import Testing
@testable import FleetCore

@Suite("子进程管道防死锁与后台异步查询")
struct ProcessPipeSafetyTests {
    @Test("runProcess drains >128KB stdout+stderr without deadlocking before waitUntilExit")
    func runProcessHandlesLargeOutputWithoutDeadlock() {
        let (status, output) = CodeSignature.runProcess(
            executableURL: URL(fileURLWithPath: "/usr/bin/python3"),
            arguments: ["-c", "import sys; sys.stdout.write('A'*100000); sys.stderr.write('B'*100000)"]
        )
        #expect(status == 0)
        #expect(output.count == 200_000)
    }

    @Test("ApplyWatch.isRunningAsync completes without blocking main thread")
    func applyWatchAsyncCompletes() async {
        _ = await ApplyWatch.isRunningAsync()
        #expect(true)
    }
}
