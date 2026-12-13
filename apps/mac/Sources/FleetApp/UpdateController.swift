import AppKit
import Foundation
import FleetCore

@MainActor
final class UpdateController {
    private let context: () -> (language: String, fleetHome: String?)
    private var loop: Task<Void, Never>?
    private(set) var availableRelease: RemoteRelease?
    private var busy = false
    private var automaticRequest: Task<Void, Never>?
    var localUpdateObserved: (() -> Void)?
    var shouldDeferAutomaticUpdate: (() -> Bool)?
    /// 单测固定本机发布编号。正式运行保持空，读正在跑的程序包。
    var testingLocalBuild: Int?
    /// 单测接住点确定后选定的包，避免真下载、真换上。正式运行保持空。
    var testingInstall: ((RemoteRelease, URL, String) -> Void)?

    init(context: @escaping () -> (language: String, fleetHome: String?)) {
        self.context = context
    }

    /// 打开后 1 分钟查一次，之后每 30 分钟。失败不打扰人。
    var automaticScheduled: Bool { loop != nil }

    func setAutomatic(_ enabled: Bool) {
        // Only the long-running session calls this (the one-shot check never does), so pushed updates
        // from a paired upstream are watched from here, whether or not automatic checks are on.
        startPushWatch()
        if enabled { startAutomatic() } else { stop() }
    }

    private(set) var pushWatch: UpdatePushWatch?
    private var pushFollow: Timer?

    private func startPushWatch() {
        syncPushWatch()
        guard pushFollow == nil else { return }
        // The fleet folder can change while the App runs (first-run setup, settings); follow it.
        pushFollow = Timer.scheduledTimer(withTimeInterval: 5, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated { self?.syncPushWatch() }
        }
    }

    /// Watches the current fleet folder: stops the old watch and starts a new one when the folder changed.
    func syncPushWatch() {
        let home = context().fleetHome.flatMap { $0.isEmpty ? nil : URL(fileURLWithPath: $0).standardizedFileURL }
        guard home != pushWatch?.coordinator.home else { return }
        pushWatch?.stop()
        pushWatch = home.map {
            UpdatePushWatch.start(home: $0, updates: self, language: { [weak self] in self?.context().language ?? "zh" })
        }
    }

    /// 推送更新从 App 已核过的副本解包，复用平时的签名校验和换包。
    /// 校验都过了先调 verified，再换包并退出；没换成就回原因码。
    func installPushed(_ package: UpdatePushPackage, build: Int, verified: @escaping @MainActor () -> Void) -> String {
        guard !busy else { return "busy" }
        busy = true
        defer { busy = false }
        do {
            try installPackage(build: build, note: "同事推送 \(build)", isolatedStorage: package.isolatedStorage,
                               beforeHandoff: verified) { _ in package.zip }
            package.discard()
            NSApp.terminate(nil)
            return "installing"
        } catch let error as UpdateFlowError {
            FleetLog.error(FleetLog.update, Self.updateFailure(error))
            return error.code
        } catch {
            return "failed"
        }
    }

    private func startAutomatic() {
        guard loop == nil else { return }
        loop = Task { [weak self] in
            try? await Task.sleep(nanoseconds: 60 * 1_000_000_000)
            guard !Task.isCancelled else { return }
            while !Task.isCancelled {
                if self?.shouldDeferAutomaticUpdate?() == true {
                    try? await Task.sleep(for: .seconds(5))
                    continue
                }
                self?.check(manual: false)
                try? await Task.sleep(for: .seconds(30 * 60))
            }
        }
    }

    func stop() {
        loop?.cancel()
        loop = nil
        availableRelease = nil
        automaticRequest?.cancel()
        automaticRequest = nil
    }

    func shutdown() {
        stop()
        pushFollow?.invalidate()
        pushFollow = nil
        pushWatch?.stop()
        pushWatch = nil
    }

    func check(manual: Bool, whenFinished: (@MainActor () -> Void)? = nil) {
        if busy {
            if manual {
                let language = context().language
                inform(UpdateCopy.busy(language: language), language: language)
            }
            whenFinished?()
            return
        }
        busy = true
        let request = Task { [weak self] in
            await self?.perform(manual: manual)
            self?.busy = false
            self?.automaticRequest = nil
            whenFinished?()
        }
        if !manual { automaticRequest = request }
    }

    private func perform(manual: Bool) async {
        let snapshot = context()
        let language = snapshot.language
        let decision = await inspect(fleetHome: snapshot.fleetHome)
        guard !Task.isCancelled, manual || loop != nil else { return }
        switch decision {
        case .noAddress:
            if manual { inform(UpdateCopy.noAddress(language: language), language: language) }
        case .badAddress:
            if manual { inform(UpdateCopy.badAddress(language: language), language: language) }
        case .unknownLocal:
            if manual { inform(UpdateCopy.unknownLocal(language: language), language: language) }
        case .upToDate:
            availableRelease = nil
            if manual {
                let current = LocalVersion.label(info: Bundle.main.infoDictionary ?? [:], language: language)
                inform(UpdateCopy.upToDate(language: language, current: current), language: language)
            }
        case .unreachable:
            if manual { inform(UpdateCopy.unreachable(language: language), language: language) }
        case .malformed:
            if manual { inform(UpdateCopy.malformed(language: language), language: language) }
        case .newer(let release, let manifest):
            let snoozed = UpdateSnooze.load(homeDirectory: HomeDirectory.current())
            guard UpdatePrompt.shouldOffer(automatic: !manual, remoteBuild: release.build, snoozedBuild: snoozed) else {
                availableRelease = nil
                return
            }
            guard manual else {
                availableRelease = release
                return
            }
            availableRelease = nil
            let local = testingLocalBuild ?? UpdateVersion.parse(Bundle.main.object(forInfoDictionaryKey: "CFBundleVersion") as? String) ?? release.build
            let notes = await loadNotes(manifest: manifest, local: local, remote: release.build, language: language)
            guard confirm(release, language: language, notes: notes) else {
                try? UpdateSnooze.save(build: release.build, homeDirectory: HomeDirectory.current())
                return
            }
            automaticRequest = nil  // The owner has now approved the installation.
            // 弹框可以挂几个小时。下载前再查一次，装现在的最新版，不再问第二次。
            let chosen = await refreshedInstall(offered: release, manifest: manifest, fleetHome: snapshot.fleetHome)
            if let testingInstall {
                testingInstall(chosen.release, chosen.manifest, chosen.note)
                return
            }
            do {
                try await install(chosen.release, manifest: chosen.manifest, note: chosen.note)
                NSApp.terminate(nil)
            } catch let error as UpdateFlowError {
                FleetLog.error(FleetLog.update, Self.updateFailure(error))
                inform(error.text(language: language), language: language)
            } catch {
                FleetLog.error(FleetLog.update, "换包失败")
                inform(UpdateCopy.failed(language: language), language: language)
            }
        }
    }

    private struct ChosenInstall {
        var release: RemoteRelease
        var manifest: URL
        var note: String
    }

    /// 查到比本机新的，就装这一份（比弹框更高、相同或更低都算这次查到的）。
    /// 连不上、清单坏了，或这次没有比本机更新的，就装弹框那版。
    private func refreshedInstall(offered: RemoteRelease, manifest: URL, fleetHome: String?) async -> ChosenInstall {
        let fresh = await inspect(fleetHome: fleetHome)
        if case .newer(let latest, let latestManifest) = fresh {
            let note = "弹框时是 \(offered.build)，点确定时最新是 \(latest.build)，装 \(latest.build)"
            return ChosenInstall(release: latest, manifest: latestManifest, note: note)
        }
        let note = "弹框时是 \(offered.build)，点确定时查不到，装 \(offered.build)"
        return ChosenInstall(release: offered, manifest: manifest, note: note)
    }

    private func inspect(fleetHome: String?) async -> Decision {
        let bundled = UpdateVersion.parse(Bundle.main.object(forInfoDictionaryKey: "CFBundleVersion") as? String)
        guard let local = testingLocalBuild ?? bundled else {
            return .unknownLocal
        }
        guard let address = Self.resolvedAddress(fleetHome: fleetHome) else { return .noAddress }
        guard let manifest = UpdateLocation.manifestURL(from: address) else { return .badAddress }
        let data: Data
        do {
            data = try await fetch(manifest, timeout: 5)
        } catch {
            return .unreachable
        }
        switch ReleaseManifest.parse(data) {
        case .failure:
            return .malformed
        case .success(let release):
            if UpdateVersion.isNewer(remote: release.build, local: local) {
                return .newer(release, manifest)
            }
            return .upToDate
        }
    }

    static func resolvedAddress(fleetHome: String?) -> String? {
        let home = fleetHome
        let config: Data?
        if let home, !home.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            config = try? Data(contentsOf: FleetFileConfig.configURL(home: home))
        } else {
            config = nil
        }
        let plist = Bundle.main.object(forInfoDictionaryKey: "FleetUpdateURL") as? String
        return UpdateAddress.resolve(plistValue: plist, configJSON: config)
    }

    private func install(_ release: RemoteRelease, manifest: URL, note: String) async throws {
        guard let zipURL = UpdateLocation.payloadURL(manifest: manifest, fileName: release.zipName) else {
            throw UpdateFlowError.failed
        }
        let data: Data
        do {
            data = try await fetch(zipURL, timeout: 60)
        } catch {
            throw UpdateFlowError.unreachable
        }
        guard UpdateChecksum.matches(data, expected: release.checksum) else {
            throw UpdateFlowError.badChecksum
        }
        try installPackage(build: release.build, commit: release.commit, note: note) { root in
            let zip = root.appendingPathComponent(release.zipName)
            try data.write(to: zip, options: .atomic)
            return zip
        }
    }

    private func installPackage(build: Int, commit: String? = nil, note: String,
                                isolatedStorage: URL? = nil,
                                beforeHandoff: (@MainActor () -> Void)? = nil,
                                archive: (URL) throws -> URL) throws {
        let files = FileManager.default
        let root = (isolatedStorage ?? files.temporaryDirectory).appendingPathComponent("fleet-update-\(UUID().uuidString)")
        try files.createDirectory(at: root, withIntermediateDirectories: false, attributes: [.posixPermissions: 0o700])
        var handedOff = false
        defer { if !handedOff { try? files.removeItem(at: root) } }
        let unpack = root.appendingPathComponent("unpack")
        try files.createDirectory(at: unpack, withIntermediateDirectories: false)
        let app = try unpackedApp(zip: archive(root), directory: unpack)
        guard CodeSignature.matches(candidate: app, reference: Bundle.main.bundleURL) else {
            throw UpdateFlowError.badSignature
        }
        guard isolatedStorage == nil else {
            FileHandle.standardError.write(Data("TEST_ISOLATION_BLOCKED exit=UpdateController.installPushed target=app\n".utf8))
            throw UpdateFlowError.failed
        }
        let revision = commit ?? Self.versionPart("FleetCommit", in: Bundle(url: app))
        beforeHandoff?()
        try handoff(verifiedApp: app, cleanup: root, version: "\(build)/\(revision)", note: note)
        handedOff = true
    }

    static func locateUnpackedApp(in directory: URL) -> URL? {
        let fm = FileManager.default
        for name in ["Starfix.app", "Fleet.app"] {
            let candidate = directory.appendingPathComponent(name)
            if fm.isExecutableFile(atPath: candidate.appendingPathComponent("Contents/MacOS/FleetApp").path) {
                return candidate
            }
        }
        return nil
    }

    private func unpackedApp(zip: URL, directory: URL) throws -> URL {
        let status = try run("/usr/bin/ditto", ["-x", "-k", zip.path, directory.path])
        guard status == 0 else { throw UpdateFlowError.notAnInstaller }
        guard let app = Self.locateUnpackedApp(in: directory) else {
            throw UpdateFlowError.notAnInstaller
        }
        return app
    }

    private func handoff(verifiedApp: URL, cleanup: URL, version: String, note: String) throws {
        let candidateInstaller = verifiedApp.appendingPathComponent("Contents/Resources/scripts/install-app.sh")
        let fallbackInstaller = Bundle.main.resourceURL?.appendingPathComponent("scripts/install-app.sh")
        let installer: URL?
        if FileManager.default.isExecutableFile(atPath: candidateInstaller.path) {
            installer = candidateInstaller
        } else if let fallbackInstaller, FileManager.default.isExecutableFile(atPath: fallbackInstaller.path) {
            installer = fallbackInstaller
        } else {
            installer = nil
        }
        guard let bundled = installer else {
            throw UpdateFlowError.missingTool
        }
        let copy = FileManager.default.temporaryDirectory.appendingPathComponent("fleet-install-\(UUID().uuidString).sh")
        try FileManager.default.copyItem(at: bundled, to: copy)
        try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: copy.path)
        let target = Bundle.main.bundleURL.deletingLastPathComponent().path
        try DetachedShell.run(
            script: copy,
            arguments: [
                "--source", verifiedApp.path,
                "--target-dir", target,
                "--wait-pid", String(ProcessInfo.processInfo.processIdentifier),
                "--exec",
                "--cleanup", cleanup.path,
            ],
            fromVersion: Self.runningVersionMark(),
            toVersion: version,
            note: note
        )
    }

    private static func updateFailure(_ error: UpdateFlowError) -> String {
        switch error {
        case .unreachable: return "换包失败 连不上"
        case .badChecksum: return "换包失败 校验不对"
        case .badSignature: return "换包失败 签名不对"
        case .notAnInstaller: return "换包失败 不是安装包"
        case .missingTool: return "换包失败 缺少换包工具"
        case .failed: return "换包失败 没换上"
        }
    }

    /// 本机发布编号和提交号。缺了就写「未知」，不拿别的字段凑。
    private static func runningVersionMark() -> String {
        "\(versionPart("CFBundleVersion", in: .main))/\(versionPart("FleetCommit", in: .main))"
    }

    private static func versionPart(_ key: String, in bundle: Bundle?) -> String {
        let raw = (bundle?.object(forInfoDictionaryKey: key) as? String)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        return raw.isEmpty ? "未知" : raw
    }

    private func fetch(_ url: URL, timeout: TimeInterval) async throws -> Data {
        let config = URLSessionConfiguration.ephemeral
        config.timeoutIntervalForRequest = timeout
        config.timeoutIntervalForResource = timeout
        config.waitsForConnectivity = false
        config.requestCachePolicy = .reloadIgnoringLocalCacheData
        let session = URLSession(configuration: config)
        defer { session.finishTasksAndInvalidate() }
        var request = URLRequest(url: url, timeoutInterval: timeout)
        request.cachePolicy = .reloadIgnoringLocalCacheData
        defer {
            if LocalPermission.isLocalUpdate(url) { localUpdateObserved?() }
        }
        let (data, response) = try await session.data(for: request)
        guard let http = response as? HTTPURLResponse, (200..<300).contains(http.statusCode) else {
            throw UpdateFlowError.unreachable
        }
        return data
    }

    private func run(_ path: String, _ arguments: [String]) throws -> Int32 {
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: path)
        proc.arguments = arguments
        proc.standardOutput = FileHandle.nullDevice
        proc.standardError = FileHandle.nullDevice
        try proc.run()
        proc.waitUntilExit()
        return proc.terminationStatus
    }

    private static var demoOutputURL: URL? {
        guard DisplayEnvironment.suite != nil else { return nil }
        let raw = (ProcessInfo.processInfo.environment["FLEET_UPDATE_DEMO_OUT"] ?? "")
            .trimmingCharacters(in: .whitespacesAndNewlines)
        return raw.isEmpty ? nil : URL(fileURLWithPath: raw)
    }

    private func recordDemoDialog(kind: String, text: String, confirmTitle: String? = nil, dismissTitle: String? = nil, notes: ChangelogNotes = .none) {
        guard let url = Self.demoOutputURL else { return }
        var obj: [String: Any] = ["kind": kind, "text": text]
        if let confirmTitle { obj["confirm"] = confirmTitle }
        if let dismissTitle { obj["dismiss"] = dismissTitle }
        if kind == "confirm" {
            obj["notes"] = notes.lines
            obj["more"] = notes.more
        }
        if let data = try? JSONSerialization.data(withJSONObject: obj, options: [.prettyPrinted, .sortedKeys]) {
            try? data.write(to: url, options: .atomic)
        }
    }

    /// 和 latest.json 同目录。两秒内取不到或解析不了，就当没有，确认框保持原样。
    private func loadNotes(manifest: URL, local: Int, remote: Int, language: String) async -> ChangelogNotes {
        let url = manifest.deletingLastPathComponent().appendingPathComponent("changelog.json")
        let data: Data
        do {
            data = try await fetch(url, timeout: 2)
        } catch {
            return .none
        }
        guard let changelog = Changelog.parse(data) else { return .none }
        return changelog.visibleNotes(local: local, remote: remote, language: language)
    }

    private func confirm(_ release: RemoteRelease, language: String, notes: ChangelogNotes = .none) -> Bool {
        let label = UpdateVersion.display(release.version, build: release.build, language: language)
        let copy = UpdateCopy.available(language: language, builtAt: release.builtAt, mark: release.commit, versionLabel: label)
        let text = Self.confirmText(copy: copy, notes: notes, language: language)
        if Self.demoOutputURL != nil {
            recordDemoDialog(kind: "confirm", text: text, confirmTitle: copy.confirm, dismissTitle: copy.dismiss, notes: notes)
            return ProcessInfo.processInfo.environment["FLEET_UPDATE_DEMO_ACTION"] != "dismiss"
        }
        NSApp.activate()
        let alert = Self.makeConfirmAlert(copy: copy, language: language, notes: notes)
        return alert.runModal() == .alertFirstButtonReturn
    }

    static func confirmText(copy: (title: String, detail: String, build: String, confirm: String, dismiss: String), notes: ChangelogNotes, language: String) -> String {
        var lines = [copy.title, copy.detail]
        lines.append(contentsOf: notes.lines)
        if notes.more > 0 {
            lines.append(L("还有 \(notes.more) 条，见更新日志", "\(notes.more) more in Release Notes", language))
        }
        return lines.joined(separator: "\n")
    }

    /// 标题和说明仍在警告框上。下面同时放原来的「版本详情」和这次的日志，都只读。
    static func makeConfirmAlert(copy: (title: String, detail: String, build: String, confirm: String, dismiss: String), language: String, notes: ChangelogNotes) -> NSAlert {
        let alert = NSAlert()
        alert.messageText = copy.title
        alert.informativeText = copy.detail
        alert.accessoryView = confirmAccessory(build: copy.build, language: language, notes: notes)
        alert.addButton(withTitle: copy.confirm)
        alert.addButton(withTitle: copy.dismiss)
        return alert
    }

    private static func confirmAccessory(build: String, language: String, notes: ChangelogNotes) -> NSView? {
        let stack = NSStackView()
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 6
        if !build.isEmpty {
            let detail = NSPopUpButton(frame: .zero, pullsDown: true)
            detail.addItems(withTitles: [L("版本详情", "Version details", language), build])
            detail.controlSize = .small
            stack.addArrangedSubview(detail)
        }
        if !notes.lines.isEmpty {
            let field = NSTextField(wrappingLabelWithString: notes.lines.joined(separator: "\n"))
            field.isEditable = false
            field.isSelectable = true
            field.preferredMaxLayoutWidth = 360
            stack.addArrangedSubview(field)
        }
        if notes.more > 0 {
            let extra = NSTextField(labelWithString: L("还有 \(notes.more) 条，见更新日志", "\(notes.more) more in Release Notes", language))
            extra.textColor = .secondaryLabelColor
            stack.addArrangedSubview(extra)
        }
        guard !stack.arrangedSubviews.isEmpty else { return nil }
        let width: CGFloat = 360
        stack.frame = NSRect(x: 0, y: 0, width: width, height: stack.fittingSize.height)
        return stack
    }

    private func inform(_ text: String, language: String) {
        if Self.demoOutputURL != nil {
            recordDemoDialog(kind: "inform", text: text, confirmTitle: UpdateCopy.acknowledge(language: language))
            return
        }
        NSApp.activate()
        let alert = NSAlert()
        alert.messageText = text
        alert.addButton(withTitle: UpdateCopy.acknowledge(language: language))
        alert.runModal()
    }

    private enum Decision {
        case noAddress
        case badAddress
        case unknownLocal
        case upToDate
        case unreachable
        case malformed
        case newer(RemoteRelease, URL)
    }
}

private enum UpdateFlowError: Error {
    case unreachable
    case badChecksum
    case badSignature
    case notAnInstaller
    case missingTool
    case failed

    /// Reason code written back to a pushing upstream.
    var code: String {
        switch self {
        case .unreachable: return "unreachable"
        case .badChecksum: return "bad_checksum"
        case .badSignature: return "bad_signature"
        case .notAnInstaller: return "not_an_installer"
        case .missingTool: return "missing_tool"
        case .failed: return "failed"
        }
    }

    func text(language: String) -> String {
        switch self {
        case .unreachable: return UpdateCopy.unreachable(language: language)
        case .badChecksum: return UpdateCopy.badChecksum(language: language)
        case .badSignature: return UpdateCopy.badSignature(language: language)
        case .notAnInstaller: return UpdateCopy.notAnInstaller(language: language)
        case .missingTool: return UpdateCopy.missingTool(language: language)
        case .failed: return UpdateCopy.failed(language: language)
        }
    }
}

private enum UpdateInstallLog {
    static let retainedCount = 10

    static func directory() -> URL {
        FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Library/Logs/Starfix", isDirectory: true)
    }

    /// 写好开头并只留最近 10 份。目录建不了或文件打不开时返回 nil，调用方照旧换包。
    static func open(
        directory: URL,
        now: Date,
        fromVersion: String,
        toVersion: String,
        script: URL,
        arguments: [String],
        note: String? = nil
    ) -> URL? {
        let fm = FileManager.default
        do {
            try fm.createDirectory(at: directory, withIntermediateDirectories: true)
        } catch {
            return nil
        }
        let url = directory.appendingPathComponent("install-\(stamp(now)).log")
        let created = !fm.fileExists(atPath: url.path)
        let line = header(now: now, fromVersion: fromVersion, toVersion: toVersion, script: script, arguments: arguments)
        guard append(line, to: url) else {
            if created { try? fm.removeItem(at: url) }
            return nil
        }
        if let note {
            let sentence = oneLine(note).trimmingCharacters(in: .whitespacesAndNewlines)
            if !sentence.isEmpty {
                _ = append(sentence + "\n", to: url)
            }
        }
        prune(directory: directory, keeping: url)
        return url
    }

    private static let singapore = TimeZone(identifier: "Asia/Singapore")!

    private static func stamp(_ date: Date) -> String {
        format(date, "yyyyMMdd-HHmmss")
    }

    private static func format(_ date: Date, _ pattern: String) -> String {
        let formatter = DateFormatter()
        formatter.calendar = Calendar(identifier: .gregorian)
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.timeZone = singapore
        formatter.dateFormat = pattern
        return formatter.string(from: date)
    }

    private static func header(
        now: Date,
        fromVersion: String,
        toVersion: String,
        script: URL,
        arguments: [String]
    ) -> String {
        let when = "\(format(now, "yyyy-MM-dd HH:mm:ss Z")) Asia/Singapore"
        let rendered = arguments.map { token(oneLine($0)) }.joined(separator: " ")
        return "\(when) 从 \(oneLine(fromVersion)) 换到 \(oneLine(toVersion)) 脚本 \(token(oneLine(script.path))) 参数 \(rendered)\n"
    }

    private static func oneLine(_ text: String) -> String {
        text.replacingOccurrences(of: "\r\n", with: " ")
            .replacingOccurrences(of: "\n", with: " ")
            .replacingOccurrences(of: "\r", with: " ")
    }

    private static func token(_ value: String) -> String {
        let plain = value.range(of: #"^[A-Za-z0-9_./:@+=,-]*$"#, options: .regularExpression) != nil
        if plain && !value.isEmpty { return value }
        return "'" + value.replacingOccurrences(of: "'", with: "'\\''") + "'"
    }

    private static func append(_ line: String, to url: URL) -> Bool {
        let fm = FileManager.default
        if !fm.fileExists(atPath: url.path) {
            guard fm.createFile(atPath: url.path, contents: nil) else { return false }
        }
        do {
            let handle = try FileHandle(forWritingTo: url)
            defer { try? handle.close() }
            _ = try handle.seekToEnd()
            try handle.write(contentsOf: Data(line.utf8))
            return true
        } catch {
            return false
        }
    }

    /// 新写的这一份留下，再留最近的旧日志，一共 10 份。更早的删掉。
    private static func prune(directory: URL, keeping newest: URL) {
        let fm = FileManager.default
        guard let items = try? fm.contentsOfDirectory(at: directory, includingPropertiesForKeys: nil) else { return }
        let others = items
            .filter { isInstallLog($0) && $0.lastPathComponent != newest.lastPathComponent }
            .sorted { $0.lastPathComponent > $1.lastPathComponent }
        for old in others.dropFirst(retainedCount - 1) {
            try? fm.removeItem(at: old)
        }
    }

    private static func isInstallLog(_ url: URL) -> Bool {
        let name = url.lastPathComponent
        guard name.hasPrefix("install-"), url.pathExtension == "log" else { return false }
        var isDirectory: ObjCBool = false
        return FileManager.default.fileExists(atPath: url.path, isDirectory: &isDirectory) && !isDirectory.boolValue
    }
}

enum DetachedShell {
    static func run(
        script: URL,
        arguments: [String],
        fromVersion: String,
        toVersion: String,
        logDirectory: URL? = nil,
        now: Date = Date(),
        note: String? = nil
    ) throws {
        // 日志没写成也不能耽误换包，改接 /dev/null。
        let logPath = UpdateInstallLog.open(
            directory: logDirectory ?? UpdateInstallLog.directory(),
            now: now,
            fromVersion: fromVersion,
            toVersion: toVersion,
            script: script,
            arguments: arguments,
            note: note
        )?.path ?? ""
        let pipe = Pipe()
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
        // 系统拉起的 Python 已经是进程组组长，直接脱离会话会被拒绝。先分出子进程再脱离。
        // argv[1] 是日志路径，只给这段 Python 用，不传给换包脚本。空字符串表示 /dev/null。
        proc.arguments = [
            "-c",
            """
            import os, sys
            log_path = sys.argv[1]
            child_args = sys.argv[2:]
            read_fd, write_fd = os.pipe()
            if os.fork() == 0:
                os.close(read_fd)
                os.setsid()
                os.write(write_fd, b'1')
                os.close(write_fd)
                os.write(1, b'1')
                null_fd = os.open('/dev/null', os.O_RDWR)
                log_fd = null_fd
                if log_path:
                    try:
                        log_fd = os.open(log_path, os.O_WRONLY | os.O_APPEND)
                    except OSError:
                        log_fd = null_fd
                os.dup2(null_fd, 0)
                os.dup2(log_fd, 1)
                os.dup2(log_fd, 2)
                if log_fd != null_fd:
                    os.close(log_fd)
                os.close(null_fd)
                try:
                    os.execv('/bin/bash', ['/bin/bash', *child_args])
                except OSError:
                    os._exit(127)
            os.close(write_fd)
            os.read(read_fd, 1)
            os._exit(0)
            """,
            logPath,
            script.path,
        ] + arguments
        proc.standardOutput = pipe
        proc.standardError = FileHandle.nullDevice
        proc.standardInput = FileHandle.nullDevice
        try proc.run()
        let ready = pipe.fileHandleForReading.readData(ofLength: 1)
        guard ready == Data("1".utf8) else {
            throw UpdateFlowError.failed
        }
    }
}
