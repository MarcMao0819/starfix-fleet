import AppKit
import Darwin
import Foundation

// 信号回调只能碰这俩整数。不用 SIG_IGN，忽略会随 exec 传给子进程，看板就关不掉。
nonisolated(unsafe) private var fleetTermWrite: Int32 = -1
nonisolated(unsafe) private var fleetIntWrite: Int32 = -1

private let fleetSignalCallback: @convention(c) (Int32) -> Void = { sig in
    let fd = sig == SIGINT ? fleetIntWrite : fleetTermWrite
    guard fd >= 0 else { return }
    var byte: UInt8 = 1
    _ = Darwin.write(fd, &byte, 1)
}

/// SIGTERM / SIGINT 转到正常退出，自己拉起的看板服务会在 applicationWillTerminate 里关掉。
@MainActor
enum QuitSignals {
    private static var sources: [DispatchSourceRead] = []
    private static var installed = false

    static func install() {
        guard !installed else { return }
        installed = true
        watch(SIGTERM) { fleetTermWrite = $0 }
        watch(SIGINT) { fleetIntWrite = $0 }
    }

    private static func watch(_ sig: Int32, store: (Int32) -> Void) {
        var fds = [Int32](repeating: 0, count: 2)
        guard Darwin.pipe(&fds) == 0 else { return }
        for fd in fds {
            _ = fcntl(fd, F_SETFD, FD_CLOEXEC)
        }
        _ = fcntl(fds[1], F_SETFL, O_NONBLOCK)
        store(fds[1])

        var action = sigaction()
        action.sa_flags = 0
        sigemptyset(&action.sa_mask)
        action.__sigaction_u.__sa_handler = fleetSignalCallback
        guard sigaction(sig, &action, nil) == 0 else { return }

        let readFD = fds[0]
        let source = DispatchSource.makeReadSource(fileDescriptor: readFD, queue: .main)
        source.setEventHandler {
            var buf = [UInt8](repeating: 0, count: 16)
            _ = Darwin.read(readFD, &buf, buf.count)
            NSApp.terminate(nil)
        }
        source.resume()
        sources.append(source)
    }
}
