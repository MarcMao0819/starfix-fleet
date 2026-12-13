import AppKit
import Foundation
import Testing
import FleetCore
@testable import FleetApp

/// Draws a view off screen into a PNG. Set PEER_SEC_SHOTS to keep the images.
@MainActor
enum OffscreenShot {
    /// Draws a view that already sits in a window (or a backdrop) onto the window background colour.
    static func render(_ view: NSView, dark: Bool) -> Data? {
        let appearance = NSAppearance(named: dark ? .darkAqua : .aqua)!
        if let window = view.window { window.appearance = appearance } else { view.appearance = appearance }
        view.needsLayout = true
        view.layoutSubtreeIfNeeded()
        guard let rep = view.bitmapImageRepForCachingDisplay(in: view.bounds) else { return nil }
        appearance.performAsCurrentDrawingAppearance { view.cacheDisplay(in: view.bounds, to: rep) }
        let image = NSImage(size: view.bounds.size)
        image.lockFocus()
        appearance.performAsCurrentDrawingAppearance {
            NSColor.windowBackgroundColor.setFill()
            NSRect(origin: .zero, size: view.bounds.size).fill()
        }
        rep.draw(in: NSRect(origin: .zero, size: view.bounds.size))
        image.unlockFocus()
        guard let tiff = image.tiffRepresentation, let bitmap = NSBitmapImageRep(data: tiff) else { return nil }
        return bitmap.representation(using: .png, properties: [:])
    }

    static func png(_ view: NSView, dark: Bool) -> Data? {
        let backdrop = NSView(frame: view.bounds)
        backdrop.addSubview(view)
        defer { view.removeFromSuperview() }
        return render(backdrop, dark: dark)
    }

    static func write(_ data: Data?, name: String) {
        guard let data else { return }
        #expect(data.count > 1000, "\(name) rendered nothing")
        guard let folder = ProcessInfo.processInfo.environment["PEER_SEC_SHOTS"], !folder.isEmpty else { return }
        let directory = URL(fileURLWithPath: folder)
        try? FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        try? data.write(to: directory.appendingPathComponent(name + ".png"))
    }

    static func save(_ view: NSView, name: String) {
        for dark in [false, true] { write(png(view, dark: dark), name: "\(name)-\(dark ? "dark" : "light")") }
    }
}

@Suite @MainActor
struct UpdatePushTests {
    @MainActor final class Rig {
        static let fingerprint = "SHA256:/" + String(repeating: "A", count: 42)
        static let inboxName = "SHA256-fc" + String(repeating: "0", count: 62)
        static let packageBytes = Data("fixture package".utf8)
        let home: URL
        let boardHome: URL
        var now = Date(timeIntervalSince1970: 915_235_200) // 1999-01-02
        var local: Int? = 1070
        var auto: Set<String> = []
        var prompts: [UpdatePushCoordinator.Prompt] = []
        var resultAtPresent: [String: Any]?
        var choose: ((UpdatePushChoice) -> Void)?
        var dismissed = 0
        var timers: [(TimeInterval, @MainActor () -> Void)] = []
        var cancelledTimers = 0
        var installs: [UpdatePushRequest] = []
        var installedBytes: Data?
        var stagedPath: URL?
        var controller: UpdateController?
        var verifiedCount = 0
        var installOutcome = "installing"
        var callVerified = true
        lazy var coordinator = UpdatePushCoordinator(home: home, dependencies: .init(
            now: { [unowned self] in self.now },
            localBuild: { [unowned self] in self.local },
            localVersion: { nil },
            autoInstall: { [unowned self] in self.auto.contains($0) },
            present: { [unowned self] prompt, choose in
                self.resultAtPresent = UpdatePushFiles.readResult(home: self.home)
                self.prompts.append(prompt)
                self.choose = choose
                return { [unowned self] in self.dismissed += 1 }
            },
            after: { [unowned self] delay, action in
                self.timers.append((delay, action))
                return { [unowned self] in self.cancelledTimers += 1 }
            },
            install: { [unowned self] request, package, verified in
                self.installs.append(request)
                self.stagedPath = package.zip
                self.installedBytes = try? Data(contentsOf: package.zip)
                let record: @MainActor () -> Void = { [unowned self] in
                    self.verifiedCount += 1
                    verified()
                }
                if let controller = self.controller { return controller.installPushed(package, build: request.build, verified: record) }
                if self.callVerified { record() }
                return self.installOutcome
            }))

        init() throws {
            home = FileManager.default.temporaryDirectory.appendingPathComponent("push-" + UUID().uuidString)
            try FileManager.default.createDirectory(at: home, withIntermediateDirectories: true)
            // The board resolves the configured home with POSIX realpath before it writes the archive path.
            let resolved = try #require(realpath(home.path, nil))
            defer { free(resolved) }
            boardHome = URL(fileURLWithPath: String(cString: resolved), isDirectory: true)
        }

        func request(id: String = "r1", build: Int = 1076, at: String = "1999-01-02T07:30:00.123456+08:00") throws {
            try makePackage()
            try localRequest(path: package.path, sha256: UpdateChecksum.sha256Hex(Self.packageBytes), id: id, build: build, at: at)
        }

        var inbox: URL { boardHome.appendingPathComponent("peer-inbox/" + Self.inboxName) }
        var package: URL { inbox.appendingPathComponent("r1.zip") }

        func makePackage() throws {
            try FileManager.default.createDirectory(at: inbox, withIntermediateDirectories: true)
            try Self.packageBytes.write(to: package)
        }

        func localRequest(path: String?, sha256: String?, legacy: Bool = false, id: String = "r1", build: Int = 1076,
                          at: String = "1999-01-02T07:30:00.123456+08:00") throws {
            var value: [String: Any] = ["request_id": id, "alias": "隔壁的 Mac", "fingerprint": Self.fingerprint,
                                        "build": build, "requested_at": at]
            value["path"] = path
            value["sha256"] = sha256
            if legacy { value["url"] = "http://example.test/" }
            try JSONSerialization.data(withJSONObject: value).write(to: UpdatePushFiles.request(home: home))
        }

        var result: [String: Any]? { UpdatePushFiles.readResult(home: home) }
        var requestExists: Bool { FileManager.default.fileExists(atPath: UpdatePushFiles.request(home: home).path) }
        var resultMode: Int? {
            try? FileManager.default.attributesOfItem(atPath: UpdatePushFiles.result(home: home).path)[.posixPermissions] as? Int
        }

        deinit { try? FileManager.default.removeItem(at: home) }
    }

    /// The package check finishes on a utility task and only then writes the result
    /// on the main actor. A full suite can hold that actor longer than a few seconds,
    /// so a short wall-clock cap expires before the write is observable. The last yield
    /// lets a completion already queued behind this wait land before the caller asserts.
    private func settle(_ rig: Rig, until: () -> Bool) async throws {
        let limit = Date().addingTimeInterval(60)
        while !until() && Date() < limit { try await Task.sleep(for: .milliseconds(10)) }
        if !until() { try await Task.yield() }
    }

    @Test func pushStorageRefusesTheSharedTemporaryRoot() {
        #expect(throws: (any Error).self) {
            try UpdatePushPackage.storage(for: URL(fileURLWithPath: "/tmp", isDirectory: true))
        }
    }

    @Test func localPackageIsVerifiedBeforePrompting() async throws {
        let rig = try Rig()
        try rig.makePackage()
        try rig.localRequest(path: rig.package.path, sha256: UpdateChecksum.sha256Hex(Rig.packageBytes))
        rig.coordinator.check()
        try await settle(rig) { rig.result != nil }
        #expect(rig.prompts.count == 1 && rig.result?["code"] as? String == "prompted")
        #expect(rig.installs.isEmpty && rig.requestExists)
    }

    @Test(arguments: ["symlink", "outside", "traversal", "escapingParent", "wrongUpstream", "directory", "missing", "checksum"])
    func unacceptablePackageFailsBeforePrompting(kind: String) async throws {
        let rig = try Rig()
        let files = FileManager.default
        let outside = rig.boardHome.appendingPathComponent("outside.zip")
        try Rig.packageBytes.write(to: outside)
        try rig.makePackage()
        var path = rig.package.path
        var checksum = UpdateChecksum.sha256Hex(Rig.packageBytes)
        switch kind {
        case "symlink":
            try files.removeItem(at: rig.package)
            try files.createSymbolicLink(at: rig.package, withDestinationURL: outside)
        case "outside": path = outside.path
        case "traversal": path = rig.inbox.path + "/../../outside.zip"
        case "escapingParent":
            let outsideDir = outside.deletingLastPathComponent()
            try files.moveItem(at: rig.package, to: outsideDir.appendingPathComponent("r1.zip"))
            try files.removeItem(at: rig.inbox)
            try files.createSymbolicLink(at: rig.inbox, withDestinationURL: outsideDir)
        case "wrongUpstream":
            let otherInbox = rig.inbox.deletingLastPathComponent().appendingPathComponent(Rig.inboxName + "0")
            try files.moveItem(at: rig.inbox, to: otherInbox)
            path = otherInbox.appendingPathComponent("r1.zip").path
        case "directory":
            try files.removeItem(at: rig.package)
            try files.createDirectory(at: rig.package, withIntermediateDirectories: false)
        case "missing": try files.removeItem(at: rig.package)
        case "checksum": checksum = String(repeating: "0", count: 64)
        default: Issue.record("Unknown fixture: \(kind)")
        }
        try rig.localRequest(path: path, sha256: checksum)
        rig.coordinator.check()
        try await settle(rig) { rig.result != nil }
        #expect(rig.result?["code"] as? String == "failed" && rig.result?["reason"] as? String == "bad_package")
        #expect(rig.prompts.isEmpty && rig.installs.isEmpty && !rig.requestExists)
        #expect(try Data(contentsOf: outside) == Rig.packageBytes)
    }

    @Test(arguments: ["legacy", "legacyOnly", "missingPath", "missingChecksum", "malformedChecksum"])
    func unusableRequestFailsBeforePrompting(kind: String) async throws {
        let rig = try Rig()
        try rig.makePackage()
        let legacy = kind.hasPrefix("legacy")
        let path = kind == "missingPath" || kind == "legacyOnly" ? nil : rig.package.path
        let sha = kind == "malformedChecksum" ? "bad" : UpdateChecksum.sha256Hex(Rig.packageBytes)
        let checksum = kind == "missingChecksum" || kind == "legacyOnly" ? nil : sha
        try rig.localRequest(path: path, sha256: checksum, legacy: legacy)
        rig.coordinator.check()
        try await settle(rig) { rig.result != nil }
        #expect(rig.result?["code"] as? String == "failed")
        #expect(rig.result?["reason"] as? String == (legacy ? "unsupported" : "invalid"))
        #expect(rig.prompts.isEmpty && rig.installs.isEmpty && !rig.requestExists)
        #expect(try Data(contentsOf: rig.package) == Rig.packageBytes)
    }

    @Test func alreadyInstalledBuildAnswersUpToDateWithoutPrompt() async throws {
        let rig = try Rig()
        rig.local = 1076
        try rig.request()
        rig.coordinator.check()
        try await settle(rig) { rig.result != nil }
        #expect(rig.prompts.isEmpty)
        #expect(rig.result?["code"] as? String == "up_to_date" && rig.result?["request_id"] as? String == "r1")
        #expect(!rig.requestExists && rig.resultMode == 0o600)
    }

    @Test func requestOlderThanADayFailsAsExpiredWithoutPrompt() throws {
        let rig = try Rig()
        try rig.request(at: "1998-12-31T07:00:00+08:00")
        rig.coordinator.check()
        #expect(rig.prompts.isEmpty)
        #expect(rig.result?["code"] as? String == "failed" && rig.result?["reason"] as? String == "expired")
        #expect(!rig.requestExists)
    }

    @Test func pushedVersionReachesPrompt() async throws {
        let rig = try Rig()
        try rig.request()
        let file = UpdatePushFiles.request(home: rig.home)
        let data = try Data(contentsOf: file)
        var request = try #require(JSONSerialization.jsonObject(with: data) as? [String: Any])
        request["version"] = "3.4.5"
        try JSONSerialization.data(withJSONObject: request).write(to: file)
        rig.coordinator.check()
        try await settle(rig) { rig.result != nil }
        let prompt = try #require(rig.prompts.first)
        #expect(prompt.version == "3.4.5" && prompt.build == 1076)
        rig.choose?(.later)
    }

    @Test func promptedIsWrittenOnlyOnceShownAndLaterKeepsItWithReason() async throws {
        let rig = try Rig()
        try rig.request()
        rig.coordinator.check()
        try await settle(rig) { rig.result != nil }
        #expect(rig.resultAtPresent == nil, "nothing is reported before the prompt is up")
        #expect(rig.prompts == [.init(alias: "隔壁的 Mac", fingerprint: Rig.fingerprint, build: 1076, local: 1070,
                                      automatic: false, deadline: nil)])
        #expect(rig.result?["code"] as? String == "prompted" && rig.result?["reason"] is NSNull)
        #expect(rig.requestExists && rig.timers.isEmpty)
        rig.coordinator.check()
        #expect(rig.prompts.count == 1, "the same request is not shown twice")
        rig.choose?(.later)
        #expect(rig.result?["code"] as? String == "prompted" && rig.result?["reason"] as? String == "later")
        #expect(!rig.requestExists && rig.dismissed == 1 && rig.installs.isEmpty)
        #expect(try Data(contentsOf: rig.package) == Rig.packageBytes, "the board owns the inbox file")
    }

    @Test func confirmedInstallReportsInstallingAfterVerificationAndFailuresWithReason() async throws {
        let rig = try Rig()
        try rig.request()
        rig.coordinator.check()
        try await settle(rig) { rig.result != nil }
        rig.choose?(.install)
        try await settle(rig) { !rig.requestExists }
        #expect(rig.installs.map(\.path) == [rig.package.path])
        #expect(rig.installedBytes == Rig.packageBytes && rig.stagedPath != rig.package)
        #expect(rig.result?["code"] as? String == "installing")

        let failing = try Rig()
        failing.callVerified = false
        failing.installOutcome = "bad_signature"
        try failing.request(id: "r2")
        failing.coordinator.check()
        try await settle(failing) { failing.result != nil }
        failing.choose?(.install)
        try await settle(failing) { failing.coordinator.handling == nil }
        #expect(failing.result?["code"] as? String == "failed" && failing.result?["reason"] as? String == "bad_signature")
        #expect(!failing.requestExists)
    }

    @Test func allowedUpstreamCountsDownAndCancelActsLikeLater() async throws {
        let rig = try Rig()
        rig.auto = [Rig.fingerprint]
        try rig.request()
        rig.coordinator.check()
        try await settle(rig) { rig.result != nil }
        #expect(rig.prompts.first?.automatic == true)
        #expect(rig.prompts.first?.deadline == rig.now.addingTimeInterval(60))
        #expect(rig.timers.map(\.0) == [60])
        rig.timers.first?.1()
        try await settle(rig) { !rig.requestExists }
        #expect(rig.installs.count == 1 && rig.result?["code"] as? String == "installing")

        let cancelled = try Rig()
        cancelled.auto = [Rig.fingerprint]
        try cancelled.request()
        cancelled.coordinator.check()
        try await settle(cancelled) { cancelled.result != nil }
        cancelled.choose?(.later)
        #expect(cancelled.cancelledTimers == 1)
        cancelled.timers.first?.1()
        #expect(cancelled.installs.isEmpty, "the countdown no longer fires after cancel")
        #expect(cancelled.result?["reason"] as? String == "later" && !cancelled.requestExists)
    }

    @Test func answeredRequestIsTidiedAndAnotherRequestIsNeverDeleted() throws {
        let rig = try Rig()
        try rig.request()
        UpdatePushFiles.writeResult(home: rig.home, requestID: "r1", code: "up_to_date", reason: nil, at: rig.now)
        rig.coordinator.check()
        #expect(rig.prompts.isEmpty && !rig.requestExists)

        try rig.request(id: "other")
        UpdatePushFiles.removeRequest(home: rig.home, requestID: "r1")
        #expect(rig.requestExists, "only the same request id may be removed")

        try "{\"request_id\":\"bad\",\"build\":\"x\"}".write(to: UpdatePushFiles.request(home: rig.home), atomically: true, encoding: .utf8)
        rig.coordinator.check()
        #expect(rig.result?["request_id"] as? String == "bad" && rig.result?["reason"] as? String == "invalid")
        #expect(!rig.requestExists)
    }

    @Test func linkedOversizedOrUnreadableRequestsAreOnlyCleared() throws {
        let rig = try Rig()
        let file = UpdatePushFiles.request(home: rig.home)
        // A symbolic link is refused without reading what it points at, and only the link is removed.
        let target = rig.home.appendingPathComponent("elsewhere.json")
        try rig.request(id: "linked")
        try FileManager.default.moveItem(at: file, to: target)
        try FileManager.default.createSymbolicLink(at: file, withDestinationURL: target)
        rig.coordinator.check()
        #expect(rig.prompts.isEmpty && rig.result == nil)
        #expect((try? FileManager.default.destinationOfSymbolicLink(atPath: file.path)) == nil, "the link is gone")
        #expect(FileManager.default.fileExists(atPath: target.path), "the linked file is untouched")
        // Over 64 KB: not parsed at all, so there is no request id to answer.
        let padding = String(repeating: " ", count: UpdatePushFiles.sizeLimit)
        try (#"{"request_id":"big","build":1}"# + padding).write(to: file, atomically: true, encoding: .utf8)
        rig.coordinator.check()
        #expect(rig.prompts.isEmpty && rig.result == nil && !rig.requestExists)
        // Not JSON at all.
        try "not json".write(to: file, atomically: true, encoding: .utf8)
        rig.coordinator.check()
        #expect(rig.result == nil && !rig.requestExists)
        // A request id with bad fields is answered as invalid.
        try #"{"request_id":"half","build":0}"#.write(to: file, atomically: true, encoding: .utf8)
        rig.coordinator.check()
        #expect(rig.result?["request_id"] as? String == "half" && rig.result?["code"] as? String == "failed")
        #expect(rig.result?["reason"] as? String == "invalid" && !rig.requestExists)
    }

    @Test func pushWatchFollowsTheFleetFolderWhenItChanges() throws {
        let first = try Rig(), second = try Rig()
        var home: String? = nil
        let controller = UpdateController { ("zh", home) }
        controller.setAutomatic(false)
        #expect(controller.pushWatch == nil, "no fleet folder yet, nothing to watch")
        home = first.home.path
        controller.syncPushWatch()
        let old = try #require(controller.pushWatch)
        #expect(old.coordinator.home == first.home.standardizedFileURL && old.isListening)
        home = second.home.path
        controller.syncPushWatch()
        #expect(!old.isListening, "the old folder is no longer watched")
        #expect(controller.pushWatch?.coordinator.home == second.home.standardizedFileURL && controller.pushWatch?.isListening == true)
        let current = controller.pushWatch
        controller.syncPushWatch()
        #expect(controller.pushWatch === current, "an unchanged folder keeps the same watch")
        controller.pushWatch?.stop()
    }

    @Test func pushedInstallRejectsInvalidArchiveWithoutTouchingTheApp() async throws {
        let rig = try Rig()
        rig.controller = UpdateController { ("zh", nil) }
        try rig.request()
        rig.coordinator.check()
        try await settle(rig) { rig.result != nil }
        rig.choose?(.install)
        try await settle(rig) { !rig.requestExists }
        #expect(rig.result?["code"] as? String == "failed" && rig.result?["reason"] as? String == "not_an_installer")
        #expect(rig.verifiedCount == 0)
    }

    @Test func confirmedPushUnpacksTheCheckedCopyAndRejectsAnUnsignedApp() async throws {
        let rig = try Rig()
        rig.controller = UpdateController { ("zh", nil) }
        try rig.makePackage()
        let fixture = rig.home.appendingPathComponent("Starfix.app")
        let executable = fixture.appendingPathComponent("Contents/MacOS/FleetApp")
        try FileManager.default.createDirectory(at: executable.deletingLastPathComponent(), withIntermediateDirectories: true)
        try Data("#!/bin/sh\nexit 1\n".utf8).write(to: executable)
        try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: executable.path)
        let zip = Process()
        zip.executableURL = URL(fileURLWithPath: "/usr/bin/ditto")
        zip.arguments = ["-c", "-k", "--keepParent", fixture.path, rig.package.path]
        try FileManager.default.removeItem(at: rig.package)
        try zip.run()
        zip.waitUntilExit()
        try #require(zip.terminationStatus == 0)
        let original = try Data(contentsOf: rig.package)
        try rig.localRequest(path: rig.package.path, sha256: UpdateChecksum.sha256Hex(original))
        rig.coordinator.check()
        try await settle(rig) { rig.result != nil }
        try #require(rig.prompts.count == 1 && rig.result?["code"] as? String == "prompted")

        // The inbox now contains something ditto cannot unpack. Only the checked copy can reach codesign.
        let changed = Data("changed after the prompt".utf8)
        try changed.write(to: rig.package, options: .atomic)
        rig.choose?(.install)
        try await settle(rig) { !rig.requestExists }
        #expect(rig.result?["code"] as? String == "failed" && rig.result?["reason"] as? String == "bad_signature")
        #expect(rig.verifiedCount == 0 && rig.installedBytes == original)
        let staged = try #require(rig.stagedPath)
        #expect(staged != rig.package && !FileManager.default.fileExists(atPath: staged.path))
        #expect(staged.deletingLastPathComponent().deletingLastPathComponent().path == rig.boardHome.path)
        #expect(try Data(contentsOf: rig.package) == changed)
    }

    @Test func promptViewShowsContractWordingInBothLanguages() {
        let fingerprint = "SHA256:Ab12Cd34Ef56Gh78Ij90Kl12Mn34Op56Qr78St90Uv1"
        let manual = UpdatePushCoordinator.Prompt(alias: "隔壁的 Mac", fingerprint: fingerprint, build: 1076, local: 1070,
                                                  automatic: false, deadline: nil)
        let automatic = UpdatePushCoordinator.Prompt(alias: "Desk Mac with a rather long name for the title line", fingerprint: fingerprint,
                                                     build: 1076, local: 1070, automatic: true, deadline: nil)
        var versioned = manual
        versioned.version = "3.4.5"
        versioned.localVersion = "3.4.4"
        let title = UpdatePushCopy.title(versioned, language: "zh")
        #expect(title.contains("3.4.5（1076）") && title.contains("3.4.4（1070）"))
        #expect(UpdatePushCopy.title(versioned, language: "en").contains("3.4.5 (1076)"))
        let zh = UpdatePushPromptView(prompt: manual, language: "zh", remaining: nil)
        #expect(zh.titleLabel.stringValue == "隔壁的 Mac（Ab12Cd34）推送了新版 1076（本机 1070）。")
        #expect(UpdatePushCopy.title(manual, language: "en") == "隔壁的 Mac (Ab12Cd34) pushed a new build 1076 (this Mac: 1070).")
        #expect(!UpdatePushCopy.title(manual, language: "zh").contains("Ab12Cd34E") && !UpdatePushCopy.title(manual, language: "en").contains("SHA256"),
                "only 8 characters of the fingerprint")
        #expect(zh.detailLabel.stringValue == "更新会重启 Starfix，tmux 里的成员会被重新续接。")
        #expect(zh.installButton.title == "现在更新" && zh.laterButton.title == "稍后" && zh.countdownLabel.isHidden)
        var chosen: [UpdatePushChoice] = []
        zh.onChoice = { chosen.append($0) }
        zh.laterButton.performClick(nil)
        zh.installButton.performClick(nil)
        #expect(chosen == [.later, .install])
        let en = UpdatePushPromptView(prompt: automatic, language: "en", remaining: 42)
        #expect(en.countdownLabel.stringValue == "Installing automatically in 42 s." && !en.countdownLabel.isHidden)
        #expect(en.laterButton.title == "Cancel" && en.installButton.title == "Update now")
        OffscreenShot.save(zh, name: "push-prompt-zh")
        OffscreenShot.save(UpdatePushPromptView(prompt: manual, language: "en", remaining: nil), name: "push-prompt-en")
        OffscreenShot.save(UpdatePushPromptView(prompt: automatic, language: "zh", remaining: 60), name: "push-countdown-zh")
        OffscreenShot.save(en, name: "push-countdown-en")
    }
}
