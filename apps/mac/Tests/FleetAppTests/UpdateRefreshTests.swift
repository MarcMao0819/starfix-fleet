import Foundation
import Testing
import FleetCore
@testable import FleetApp

@Suite("点确定后装最新版", .serialized) @MainActor
struct UpdateRefreshTests {
    private static let offeredTime = "1999-01-02T03:04:00+0800"
    private static let laterTime = "1999-01-02T05:06:00+0800"
    private static let offeredShown = "1999-01-02 03:04"

    private let offered = Published(
        build: 485,
        commit: "dialog111",
        builtAt: Self.offeredTime,
        checksum: String(repeating: "11", count: 32)
    )

    @Test("点确定时远端已更新，装新的")
    func installsTheReleaseCurrentAtConfirmation() async throws {
        let latest = Published(
            build: 489,
            commit: "later222",
            builtAt: Self.laterTime,
            checksum: String(repeating: "22", count: 32)
        )
        let installed = try await check(second: .manifest(latest))
        #expect(installed.release.build == 489)
        #expect(installed.release.commit == "later222")
        #expect(installed.release.checksum == latest.checksum)
        #expect(installed.release.zipName == "Starfix-489.zip")
        #expect(installed.note == "弹框时是 485，点确定时最新是 489，装 489")
        #expect(installed.dialog.contains("3.4.5（485）"))
        #expect(installed.dialog.contains(Self.offeredShown))
        #expect(!installed.dialog.contains("05:06"))
    }

    @Test("点确定时远端没变，装原来的")
    func installsTheOfferedReleaseWhenNothingNewerArrived() async throws {
        // 发布编号不变。清单仍换成点确定时读到的那份，对话框保持弹框那一版。
        let same = Published(
            build: 485,
            commit: "dialog111",
            builtAt: Self.laterTime,
            checksum: String(repeating: "33", count: 32)
        )
        let installed = try await check(second: .manifest(same))
        #expect(installed.release.build == 485)
        #expect(installed.release.checksum == same.checksum)
        #expect(installed.release.zipName == "Starfix-485.zip")
        #expect(installed.note == "弹框时是 485，点确定时最新是 485，装 485")
        #expect(installed.dialog.contains("3.4.5（485）"))
        #expect(installed.dialog.contains(Self.offeredShown))
        #expect(!installed.dialog.contains("05:06"))
    }

    @Test("二次检查失败，仍装弹框那版")
    func installsTheOfferedReleaseWhenTheSecondCheckFails() async throws {
        let installed = try await check(second: .unreachable)
        #expect(installed.release.build == 485)
        #expect(installed.release.commit == "dialog111")
        #expect(installed.release.checksum == offered.checksum)
        #expect(installed.release.zipName == "Starfix-485.zip")
        #expect(installed.note == "弹框时是 485，点确定时查不到，装 485")
        #expect(installed.dialog.contains("3.4.5（485）"))
        #expect(installed.dialog.contains(Self.offeredShown))
    }

    private func check(second: SecondResponse) async throws -> Installation {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent("update-refresh-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }

        let responses = [(200, offered.body), (200, offered.body)] + second.responses
        let server = try ManifestServer(responses: responses)
        defer { server.stop() }
        #expect(!DemoPorts.protectedRange.contains(server.port))

        let offeredOut = SavedEnv("FLEET_UPDATE_DEMO_OUT")
        let offeredAction = SavedEnv("FLEET_UPDATE_DEMO_ACTION")
        defer {
            offeredOut.restore()
            offeredAction.restore()
        }
        let dialog = root.appendingPathComponent("dialog.json")
        setenv("FLEET_UPDATE_DEMO_OUT", dialog.path, 1)
        setenv("FLEET_UPDATE_DEMO_ACTION", "confirm", 1)
        try #require(ProcessInfo.processInfo.environment["FLEET_UPDATE_DEMO_ACTION"] == "confirm")
        try #require(DisplayEnvironment.suite != nil)

        let config = #"{"update_url":"http://127.0.0.1:\#(server.port)"}"#
        try Data(config.utf8).write(to: FleetFileConfig.configURL(home: root.path))

        let caught = CaughtInstall()
        let controller = UpdateController { ("zh", root.path) }
        controller.testingLocalBuild = 480
        controller.testingInstall = { release, manifest, note in
            caught.release = release
            caught.manifest = manifest
            caught.note = note
        }
        controller.setAutomatic(true)
        defer { controller.stop() }
        await withCheckedContinuation { continuation in
            controller.check(manual: false) { continuation.resume() }
        }
        #expect(controller.availableRelease?.build == offered.build)
        let available = try #require(controller.availableRelease)
        #expect(UpdateCopy.menuTitle(language: "zh", availableBuild: available.build, version: available.version) == "有新版本 3.4.5（485）…")
        #expect(!FileManager.default.fileExists(atPath: dialog.path))
        #expect(caught.release == nil)
        await withCheckedContinuation { (continuation: CheckedContinuation<Void, Never>) in
            controller.check(manual: true) { continuation.resume() }
        }

        #expect(controller.availableRelease == nil)
        let release = try #require(caught.release)
        let manifest = try #require(caught.manifest)
        #expect(manifest.host == "127.0.0.1")
        #expect(manifest.port == server.port)
        #expect(manifest.lastPathComponent == "latest.json")
        let requests = server.requests()
        #expect(requests == ["/latest.json", "/latest.json", "/changelog.json", "/latest.json"])
        let dialogText = try String(contentsOf: dialog, encoding: .utf8)
        let object = try #require(JSONSerialization.jsonObject(with: Data(dialogText.utf8)) as? [String: Any])
        #expect(object["kind"] as? String == "confirm")
        #expect(object["confirm"] as? String == "更新")
        return Installation(
            release: release,
            note: caught.note,
            dialog: try #require(object["text"] as? String)
        )
    }

    @Test("确认框带上日志；版本相同不弹确认；取不到日志就保持原来的两行")
    func confirmDialogUsesRemoteNotes() async throws {
        let data = try changelogSourceData()
        let log = try #require(Changelog.parse(data))
        let newest = try #require(log.entries.first { $0.build == 1056 })
        let body = String(decoding: data, as: UTF8.self)
        let offered = Published(build: 1056, commit: "dialog111", builtAt: Self.offeredTime,
                                checksum: String(repeating: "ab", count: 32)).body
        let withNotes = try await recordedDialog(local: 1012, offered: offered, changelog: body, language: "zh")
        #expect(withNotes.kind == "confirm")
        #expect(withNotes.notes == Array(newest.zh.prefix(8)))
        #expect(withNotes.more == 3)
        #expect(withNotes.text.contains("还有 3 条，见更新日志"))
        #expect(withNotes.text.contains(newest.zh[0]))
        #expect(!withNotes.text.contains(newest.zh[8]))

        let english = try await recordedDialog(local: 1012, offered: offered, changelog: body, language: "en")
        #expect(english.notes == Array(newest.en.prefix(8)))
        #expect(english.text.contains("3.4.5 (1056)"))
        #expect(english.text.contains("3 more in Release Notes"))
        #expect(!english.text.contains(newest.zh[0]))

        let current = try await recordedDialog(local: 1056, offered: offered, changelog: "{}", language: "zh")
        #expect(current.kind == "inform")
        #expect(current.text == "已经是最新版。")

        let missing = try await recordedDialog(local: 1012, offered: offered, changelog: nil, language: "zh")
        #expect(missing.kind == "confirm")
        #expect(missing.notes.isEmpty)
        #expect(missing.more == 0)
        #expect(missing.text == "有可用更新 3.4.5（1056）\n发布于1999-01-02 03:04。更新时 Starfix 会退出，完成后自动打开。")
        #expect(!missing.text.contains("见更新日志"))

        let broken = try await recordedDialog(local: 1012, offered: offered, changelog: "{", language: "zh")
        #expect(broken.kind == "confirm")
        #expect(broken.notes.isEmpty)
        #expect(broken.more == 0)
        #expect(broken.text == "有可用更新 3.4.5（1056）\n发布于1999-01-02 03:04。更新时 Starfix 会退出，完成后自动打开。")

        let started = ContinuousClock().now
        let slow = try await recordedDialog(local: 1012, offered: offered, changelog: body, language: "zh", changelogDelay: 3)
        #expect(started.duration(to: .now) < .seconds(2.5))
        #expect(slow.kind == "confirm")
        #expect(slow.notes.isEmpty)
        #expect(!slow.text.contains("见更新日志"))
    }

    private func recordedDialog(local: Int, offered: String, changelog: String?, language: String, changelogDelay: TimeInterval = 0) async throws -> RecordedDialog {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent("changelog-dialog-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let server = try ManifestServer(responses: [(200, offered), (200, offered)], changelog: changelog, changelogDelay: changelogDelay)
        defer { server.stop() }
        let savedOut = SavedEnv("FLEET_UPDATE_DEMO_OUT")
        let savedAction = SavedEnv("FLEET_UPDATE_DEMO_ACTION")
        defer {
            savedOut.restore()
            savedAction.restore()
        }
        let file = root.appendingPathComponent("dialog.json")
        setenv("FLEET_UPDATE_DEMO_OUT", file.path, 1)
        setenv("FLEET_UPDATE_DEMO_ACTION", "confirm", 1)
        let config = #"{"update_url":"http://127.0.0.1:\#(server.port)"}"#
        try Data(config.utf8).write(to: FleetFileConfig.configURL(home: root.path))
        let controller = UpdateController { (language, root.path) }
        controller.testingLocalBuild = local
        controller.testingInstall = { _, _, _ in }
        await withCheckedContinuation { (continuation: CheckedContinuation<Void, Never>) in
            controller.check(manual: true) { continuation.resume() }
        }
        let recorded = try #require(JSONSerialization.jsonObject(with: Data(contentsOf: file)) as? [String: Any])
        return RecordedDialog(
            kind: try #require(recorded["kind"] as? String),
            text: try #require(recorded["text"] as? String),
            notes: recorded["notes"] as? [String] ?? [],
            more: recorded["more"] as? Int ?? 0
        )
    }
}

private struct RecordedDialog {
    var kind: String
    var text: String
    var notes: [String]
    var more: Int
}

private struct Published {
    var build: Int
    var commit: String
    var builtAt: String
    var checksum: String

    var body: String {
        #"{"version":"3.4.5","build":\#(build),"commit":"\#(commit)","built_at":"\#(builtAt)","zip":"Starfix-\#(build).zip","zip_sha256":"\#(checksum)","dmg":"Starfix-\#(build).dmg"}"#
    }
}

private enum SecondResponse {
    case manifest(Published)
    case unreachable

    var responses: [(Int, String)] {
        switch self {
        case .manifest(let published): return [(200, published.body)]
        case .unreachable: return [(500, "")]
        }
    }
}

private struct Installation {
    var release: RemoteRelease
    var note: String
    var dialog: String
}

private final class CaughtInstall: @unchecked Sendable {
    var release: RemoteRelease?
    var manifest: URL?
    var note = ""
}

struct SavedEnv {
    let key: String
    let value: String?

    init(_ key: String) {
        self.key = key
        value = getenv(key).map { String(cString: $0) }
    }

    func restore() {
        if let value {
            setenv(key, value, 1)
        } else {
            unsetenv(key)
        }
    }
}

/// 只听 127.0.0.1 的临时清单。不占用局域网下载服务那一段端口。
final class ManifestServer: @unchecked Sendable {
    private let lock = NSLock()
    private var queue: [(Int, String)]
    private var seen: [String] = []
    private var stopped = false
    private let listenFD: Int32
    private let done = DispatchSemaphore(value: 0)
    let port: Int

    var changelog: String?
    let changelogDelay: TimeInterval

    init(responses: [(Int, String)], changelog: String? = nil, changelogDelay: TimeInterval = 0) throws {
        queue = responses
        self.changelog = changelog
        self.changelogDelay = changelogDelay
        let fd = socket(AF_INET, SOCK_STREAM, 0)
        guard fd >= 0 else { throw POSIXError(.EIO) }
        var address = sockaddr_in()
        address.sin_len = UInt8(MemoryLayout<sockaddr_in>.size)
        address.sin_family = sa_family_t(AF_INET)
        address.sin_port = 0
        address.sin_addr.s_addr = inet_addr("127.0.0.1")
        let bound = withUnsafePointer(to: &address) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                Darwin.bind(fd, $0, socklen_t(MemoryLayout<sockaddr_in>.size))
            }
        }
        guard bound == 0, Darwin.listen(fd, 8) == 0 else {
            close(fd)
            throw POSIXError(.EIO)
        }
        var boundAddress = sockaddr_in()
        var length = socklen_t(MemoryLayout<sockaddr_in>.size)
        let named = withUnsafeMutablePointer(to: &boundAddress) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                getsockname(fd, $0, &length)
            }
        }
        let chosen = Int(UInt16(bigEndian: boundAddress.sin_port))
        guard named == 0, !DemoPorts.protectedRange.contains(chosen) else {
            close(fd)
            throw POSIXError(.EADDRINUSE)
        }
        listenFD = fd
        port = chosen
        Thread.detachNewThread { [self] in
            self.serve()
        }
    }

    func requests() -> [String] {
        lock.lock()
        defer { lock.unlock() }
        return seen
    }

    func stop() {
        lock.lock()
        if stopped {
            lock.unlock()
            return
        }
        stopped = true
        lock.unlock()
        // 关掉监听口，把卡在 accept 上的线程放出来。只关这一次。
        shutdown(listenFD, SHUT_RDWR)
        close(listenFD)
        done.wait()
    }

    private func serve() {
        defer { done.signal() }
        while true {
            let client = accept(listenFD, nil, nil)
            if client < 0 {
                if errno == EINTR { continue }
                return
            }
            if reply(client) {
                close(client)
            }
        }
    }

    /// 返回 false 表示这条连接交给了慢响应线程，调用方不要关。
    private func reply(_ client: Int32) -> Bool {
        var one: Int32 = 1
        setsockopt(client, SOL_SOCKET, SO_NOSIGPIPE, &one, socklen_t(MemoryLayout<Int32>.size))
        var timeout = timeval(tv_sec: 2, tv_usec: 0)
        setsockopt(client, SOL_SOCKET, SO_RCVTIMEO, &timeout, socklen_t(MemoryLayout<timeval>.size))
        var storage = [UInt8](repeating: 0, count: 2048)
        var incoming = Data()
        let marker = Data("\r\n\r\n".utf8)
        while incoming.range(of: marker) == nil && incoming.count < 8192 {
            let count = storage.withUnsafeMutableBytes { read(client, $0.baseAddress, $0.count) }
            if count <= 0 { break }
            incoming.append(contentsOf: storage.prefix(count))
        }
        let text = String(decoding: incoming, as: UTF8.self)
        let first = text.split(whereSeparator: \.isNewline).first ?? ""
        let path = first.split(separator: " ").dropFirst().first.map(String.init) ?? "/"
        let clean = path.split(separator: "?").first.map(String.init) ?? path
        if clean == "/changelog.json", changelogDelay > 0 {
            Thread.detachNewThread { [self] in
                let deadline = Date().addingTimeInterval(changelogDelay)
                while Date() < deadline {
                    lock.lock()
                    let halt = stopped
                    lock.unlock()
                    if halt { break }
                    Thread.sleep(forTimeInterval: 0.05)
                }
                close(client)
            }
            return false
        }
        let (status, body) = next(clean)
        let reason = status == 200 ? "OK" : "Error"
        let head = "HTTP/1.1 \(status) \(reason)\r\nContent-Length: \(body.utf8.count)\r\nConnection: close\r\n\r\n"
        send(client, Data(head.utf8) + Data(body.utf8))
        return true
    }

    private func next(_ path: String) -> (Int, String) {
        lock.lock()
        defer { lock.unlock() }
        seen.append(path)
        if path == "/changelog.json" {
            if let changelog { return (200, changelog) }
            return (404, "")
        }
        guard path == "/latest.json", !queue.isEmpty else { return (404, "") }
        return queue.removeFirst()
    }

    private func send(_ client: Int32, _ data: Data) {
        data.withUnsafeBytes { raw in
            guard let base = raw.baseAddress else { return }
            var sent = 0
            while sent < raw.count {
                let count = write(client, base.advanced(by: sent), raw.count - sent)
                if count <= 0 { return }
                sent += count
            }
        }
    }
}
