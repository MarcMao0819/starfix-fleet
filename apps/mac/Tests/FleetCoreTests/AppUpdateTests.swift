import Foundation
import Testing
@testable import FleetCore

@Suite("检查更新")
struct AppUpdateTests {
    @Test("一次性检查不打开主界面，查完就结束")
    func oneShotDoesNotStayOpen() {
        #expect(!UpdateLaunch.presentsInterface(checkOnLaunch: true, parallel: false))
        #expect(!UpdateLaunch.presentsInterface(checkOnLaunch: false, parallel: true))
        #expect(UpdateLaunch.presentsInterface(checkOnLaunch: false, parallel: false))
        #expect(UpdateLaunch.endsWhenCheckFinishes(checkOnLaunch: true))
        #expect(!UpdateLaunch.endsWhenCheckFinishes(checkOnLaunch: false))
    }

    @Test("偏好套件名和正式的分开")
    func preferenceSuiteStaysSeparate() {
        #expect(PreferenceDomain.suiteName(in: [:]) == nil)
        #expect(PreferenceDomain.suiteName(in: ["FLEET_PREFERENCES_SUITE": "  "]) == nil)
        #expect(PreferenceDomain.suiteName(in: ["FLEET_PREFERENCES_SUITE": "sample-suite"]) == "sample-suite")
        #expect(PreferenceDomain.suiteName(in: ["FLEET_PREFERENCES_SUITE": "no/slash"]) == nil)
    }

    @Test("版本只认更大的整数")
    func versionComparison() {
        #expect(UpdateVersion.parse("12") == 12)
        #expect(UpdateVersion.parse(" 0 ") == 0)
        #expect(UpdateVersion.parse("") == nil)
        #expect(UpdateVersion.parse("12a") == nil)
        #expect(UpdateVersion.parse("1.5") == nil)
        #expect(UpdateVersion.isNewer(remote: 5, local: 4))
        #expect(!UpdateVersion.isNewer(remote: 4, local: 4))
        #expect(!UpdateVersion.isNewer(remote: 3, local: 4))
    }

    @Test("新清单显示版本和构建号，旧清单仍按原构建号比较")
    func publicVersionIsOptional() throws {
        let released = try manifest(extra: #","version":"3.4.5""#)
        #expect(released.version == "3.4.5")
        #expect(released.build == 8)
        #expect(UpdateVersion.display(released.version, build: released.build, language: "en") == "3.4.5 (8)")
        #expect(UpdateCopy.menuTitle(language: "zh", availableBuild: 8, version: released.version) == "有新版本 3.4.5（8）…")
        #expect(UpdateCopy.upToDate(language: "zh", current: "3.4.5（8）").contains("3.4.5（8）"))
        for field in ["", #","version":42"#, #","version":"3.4.5\nextra""#, #","version":"3.4""#] {
            let legacy = try manifest(extra: field)
            #expect(legacy.version == nil)
            #expect(legacy.build == 8)
            #expect(UpdateCopy.menuTitle(language: "zh", availableBuild: legacy.build, version: legacy.version) == "有新版本（8）…")
        }
    }

    @Test("版本说明坏了或缺字段就拒绝")
    func manifestRejectsBrokenPayloads() throws {
        let good = try manifest()
        #expect(good.build == 8)
        #expect(good.zipName == "Starfix.zip")
        #expect(good.diskName == "Starfix.dmg")

        #expect(parse("{}") == .badBuild)
        #expect(parse(#"{"build":"8"}"#) == .badBuild)
        #expect(parse(#"{"build":1.5}"#) == .badBuild)
        #expect(parse(#"{"build":true}"#) == .badBuild)
        #expect(parse("[]") == .malformed)
        #expect(parse("{") == .malformed)
        #expect(parse(json(commit: "  ")) == .missingCommit)
        #expect(parse(json(builtAt: "")) == .missingBuiltAt)
        #expect(parse(json(archive: "")) == .missingZip)
        #expect(parse(json(checksum: "")) == .missingChecksum)
        #expect(parse(json(disk: "")) == .missingDisk)
        #expect(parse(json(archive: "../Starfix.zip")) == .unsafeFileName)
        #expect(parse(json(disk: "a/Starfix.dmg")) == .unsafeFileName)
        let extra = try manifest(extra: #", "note": "忽略""#)
        #expect(extra.commit == "abc1234")
    }

    @Test("配置里的地址盖过程序包，坏文件不盖")
    func addressOverrideOrder() {
        let bundled = "http://bundle.test/fleet"
        let file = Data(#"{"update_url":" http://file.test/fleet "}"#.utf8)
        #expect(UpdateAddress.resolve(plistValue: bundled, configJSON: file) == "http://file.test/fleet")
        #expect(UpdateAddress.resolve(plistValue: bundled, configJSON: nil) == bundled)
        #expect(UpdateAddress.resolve(plistValue: bundled, configJSON: Data("not-json".utf8)) == bundled)
        #expect(UpdateAddress.resolve(plistValue: bundled, configJSON: Data(#"{"update_url":"  "}"#.utf8)) == bundled)
        #expect(UpdateAddress.resolve(plistValue: bundled, configJSON: Data(#"{"other":1}"#.utf8)) == bundled)
        #expect(UpdateAddress.resolve(plistValue: "  ", configJSON: nil) == nil)
        #expect(UpdateAddress.resolve(plistValue: nil, configJSON: nil) == nil)

        let alias = Data(#"{"FLEET_UPDATE_URL":"http://alias.test/fleet"}"#.utf8)
        #expect(UpdateAddress.resolve(plistValue: bundled, configJSON: alias) == "http://alias.test/fleet")
        let both = Data(#"{"update_url":"http://file.test/fleet","FLEET_UPDATE_URL":"http://alias.test/fleet"}"#.utf8)
        #expect(UpdateAddress.resolve(plistValue: bundled, configJSON: both) == "http://file.test/fleet")

        var bom = Data([0xEF, 0xBB, 0xBF])
        bom.append(Data(#"{"update_url":"http://bom.test/fleet"}"#.utf8))
        #expect(UpdateAddress.resolve(plistValue: bundled, configJSON: bom) == "http://bom.test/fleet")
    }

    @Test("更新地址拼出版本说明和安装包")
    func locationJoining() {
        let root = UpdateLocation.manifestURL(from: " http://lan.test:8790 ")
        #expect(root?.absoluteString == "http://lan.test:8790/latest.json")
        let direct = UpdateLocation.manifestURL(from: "https://lan.test/latest.json")
        #expect(direct?.absoluteString == "https://lan.test/latest.json")
        #expect(UpdateLocation.manifestURL(from: "ftp://lan.test/fleet") == nil)
        let zip = UpdateLocation.payloadURL(manifest: root!, fileName: "Starfix.zip")
        #expect(zip?.absoluteString == "http://lan.test:8790/Starfix.zip")
        #expect(UpdateLocation.payloadURL(manifest: root!, fileName: "../Starfix.zip") == nil)
    }

    @Test("校验和不对就拒绝")
    func checksumRejectsMismatch() {
        let data = Data("hello".utf8)
        let good = UpdateChecksum.sha256Hex(data)
        #expect(UpdateChecksum.matches(data, expected: good))
        #expect(UpdateChecksum.matches(data, expected: "  \(good.uppercased()) "))
        #expect(!UpdateChecksum.matches(Data("other".utf8), expected: good))
        #expect(!UpdateChecksum.matches(data, expected: String(repeating: "ab", count: 32)))
        #expect(!UpdateChecksum.matches(data, expected: "nope"))
    }

    @Test("说过以后再说的版本，自动检查不再问")
    func snoozeSkipsAutomaticPromptOnly() throws {
        #expect(!UpdatePrompt.shouldOffer(automatic: true, remoteBuild: 5, snoozedBuild: 5))
        #expect(UpdatePrompt.shouldOffer(automatic: false, remoteBuild: 5, snoozedBuild: 5))
        #expect(UpdatePrompt.shouldOffer(automatic: true, remoteBuild: 6, snoozedBuild: 5))
        #expect(UpdatePrompt.shouldOffer(automatic: true, remoteBuild: 5, snoozedBuild: nil))

        let home = FileManager.default.temporaryDirectory.appendingPathComponent("fleet-snooze-\(UUID().uuidString)")
        defer { try? FileManager.default.removeItem(at: home) }
        #expect(UpdateSnooze.load(homeDirectory: home.path) == nil)
        try UpdateSnooze.save(build: 9, homeDirectory: home.path)
        #expect(UpdateSnooze.load(homeDirectory: home.path) == 9)
    }

    @Test("提示语用中英文，不露出字段名")
    func copyIsHuman() {
        let stamp = ["20", "26"].joined() + "-01-02T03:04:05+0800"
        let shown = UpdateCopy.displayTime(stamp)
        #expect(shown.contains(" "))
        #expect(!shown.contains("T"))

        let zh = UpdateCopy.available(language: "zh", builtAt: stamp, mark: "abc1234")
        #expect(zh.title == "有可用更新")
        #expect(zh.detail.contains(shown))
        #expect(zh.detail.contains("自动打开"))
        #expect(zh.build.contains("abc1234"))
        #expect(zh.confirm == "更新")
        #expect(zh.dismiss == "以后再说")
        let en = UpdateCopy.available(language: "en", builtAt: "noon", mark: "abc1234")
        #expect(en.title == "Update available")
        #expect(en.detail.contains("Starfix"))
        #expect(en.confirm == "Update")
        #expect(en.dismiss == "Later")
        #expect(UpdateCopy.menuTitle(language: "zh") == "检查更新…")
        #expect(UpdateCopy.menuTitle(language: "en") == "Check for Updates…")

        let lines = [
            zh.title, en.title, zh.detail, en.detail,
            UpdateCopy.upToDate(language: "zh"), UpdateCopy.upToDate(language: "en"),
            UpdateCopy.unreachable(language: "zh"), UpdateCopy.unreachable(language: "en"),
            UpdateCopy.malformed(language: "zh"), UpdateCopy.malformed(language: "en"),
            UpdateCopy.badChecksum(language: "zh"), UpdateCopy.badChecksum(language: "en"),
            UpdateCopy.badSignature(language: "zh"), UpdateCopy.badSignature(language: "en"),
            UpdateCopy.noAddress(language: "zh"), UpdateCopy.noAddress(language: "en"),
            UpdateCopy.badAddress(language: "zh"), UpdateCopy.badAddress(language: "en"),
            UpdateCopy.failed(language: "zh"), UpdateCopy.failed(language: "en"),
            UpdateCopy.unknownLocal(language: "zh"), UpdateCopy.unknownLocal(language: "en"),
            UpdateCopy.missingTool(language: "zh"), UpdateCopy.missingTool(language: "en"),
            UpdateCopy.notAnInstaller(language: "zh"), UpdateCopy.notAnInstaller(language: "en"),
        ]
        for line in lines {
            let folded = line.lowercased()
            #expect(!folded.contains("sha256"))
            #expect(!folded.contains("json"))
            #expect(!folded.contains("plist"))
            #expect(!folded.contains("http"))
            #expect(!folded.contains("commit"))
            #expect(!line.contains("dmg"))
        }
    }

    @Test("签名不同的包被拒，同一张证书通过（含旧 Fleet.app 升级到 Starfix.app）")
    func signatureGate() throws {
        let hash = try signingHash()
        let same = try makeBundle(executable: "/bin/echo", bundleName: "Fleet")
        let sameCert = try makeBundle(executable: "/bin/cat", bundleName: "Starfix")
        let foreign = try makeBundle(executable: "/bin/echo", bundleName: "Starfix")
        let unsigned = try makeBundle(executable: "/bin/echo", bundleName: "Starfix")
        defer {
            for app in [same, sameCert, foreign, unsigned] {
                try? FileManager.default.removeItem(at: app.deletingLastPathComponent())
            }
        }
        try sign(same, identity: hash)
        try sign(sameCert, identity: hash)
        try sign(foreign, identity: "-")
        #expect(CodeSignature.matches(candidate: sameCert, reference: same))
        #expect(!CodeSignature.matches(candidate: foreign, reference: same))
        #expect(!CodeSignature.matches(candidate: unsigned, reference: same))
    }
}

private func manifest(extra: String = "") throws -> RemoteRelease {
    let text = json(extra: extra)
    let result = ReleaseManifest.parse(Data(text.utf8))
    guard case .success(let release) = result else {
        Issue.record("应该能读出版本说明 \(text)")
        throw TestError.badManifest
    }
    return release
}

private func parse(_ text: String) -> ReleaseManifestError? {
    guard case .failure(let error) = ReleaseManifest.parse(Data(text.utf8)) else { return nil }
    return error
}

private func json(
    build: Int = 8,
    commit: String = "abc1234",
    builtAt: String = "noon",
    archive: String = "Starfix.zip",
    checksum: String = "ab",
    disk: String = "Starfix.dmg",
    extra: String = ""
) -> String {
    """
    {"build":\(build),"commit":"\(commit)","built_at":"\(builtAt)","zip":"\(archive)","zip_sha256":"\(checksum)","dmg":"\(disk)"\(extra)}
    """
}

private func signingHash() throws -> String {
    let proc = Process()
    proc.executableURL = URL(fileURLWithPath: "/usr/bin/security")
    proc.arguments = ["find-identity", "-v", "-p", "codesigning"]
    let pipe = Pipe()
    proc.standardOutput = pipe
    proc.standardError = Pipe()
    try proc.run()
    proc.waitUntilExit()
    let text = String(data: pipe.fileHandleForReading.readDataToEndOfFile(), encoding: .utf8) ?? ""
    for line in text.split(separator: "\n") where line.contains("Fleet 本机签名") {
        if let hash = line.split(separator: " ").first(where: { token in
            token.count == 40 && token.allSatisfy(\.isHexDigit)
        }) {
            return String(hash)
        }
    }
    throw TestError.missingIdentity
}

private func makeBundle(executable: String, bundleName: String = "Starfix") throws -> URL {
    let root = FileManager.default.temporaryDirectory.appendingPathComponent("fleet-sig-\(UUID().uuidString)")
    let app = root.appendingPathComponent("\(bundleName).app")
    let mac = app.appendingPathComponent("Contents/MacOS")
    try FileManager.default.createDirectory(at: mac, withIntermediateDirectories: true)
    try FileManager.default.copyItem(at: URL(fileURLWithPath: executable), to: mac.appendingPathComponent("FleetApp"))
    let plist = """
    <?xml version="1.0" encoding="UTF-8"?>
    <!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
    <plist version="1.0"><dict>
    <key>CFBundleDisplayName</key><string>\(bundleName)</string>
    <key>CFBundleExecutable</key><string>FleetApp</string>
    <key>CFBundleIdentifier</key><string>org.multi-agent-commander.fleet</string>
    <key>CFBundleName</key><string>\(bundleName)</string>
    <key>CFBundlePackageType</key><string>APPL</string>
    <key>CFBundleVersion</key><string>1</string>
    </dict></plist>
    """
    try Data(plist.utf8).write(to: app.appendingPathComponent("Contents/Info.plist"))
    return app
}

private func sign(_ app: URL, identity: String) throws {
    let proc = Process()
    proc.executableURL = URL(fileURLWithPath: "/usr/bin/codesign")
    proc.arguments = ["--force", "--deep", "--timestamp=none", "--sign", identity, app.path]
    let err = Pipe()
    proc.standardError = err
    proc.standardOutput = Pipe()
    try proc.run()
    proc.waitUntilExit()
    if proc.terminationStatus != 0 {
        let text = String(data: err.fileHandleForReading.readDataToEndOfFile(), encoding: .utf8) ?? ""
        Issue.record("签名失败 \(text)")
        throw TestError.signFailed
    }
}

private enum TestError: Error {
    case badManifest
    case missingIdentity
    case signFailed
}
