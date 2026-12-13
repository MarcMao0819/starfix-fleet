import CryptoKit
import Foundation

public enum UpdateVersion {
    public static func parse(_ text: String?) -> Int? {
        let raw = (text ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        guard !raw.isEmpty, raw.unicodeScalars.allSatisfy({ $0 >= "0" && $0 <= "9" }), let value = Int(raw) else {
            return nil
        }
        return value
    }

    /// 对外版本只供显示。旧清单或无效的版本字段仍按构建号处理。
    public static func publicVersion(_ text: String?) -> String? {
        guard let text, text.range(of: #"\A[0-9]+\.[0-9]+\.[0-9]+\z"#, options: .regularExpression) != nil else { return nil }
        return text
    }

    public static func display(_ version: String?, build: Int, language: String) -> String {
        guard let version = publicVersion(version) else { return String(build) }
        return language == "en" ? "\(version) (\(build))" : "\(version)（\(build)）"
    }

    /// 只认发布编号比本机大。一样或更小都不是新版本。
    public static func isNewer(remote: Int, local: Int) -> Bool {
        remote > local
    }
}

public enum UpdateAddress {
    /// 舰队文件夹里的地址盖过程序包里的。文件缺失、坏了、或空着，都不盖过。
    public static func resolve(plistValue: String?, configJSON: Data?) -> String? {
        if let configJSON, let fromFile = value(in: configJSON) {
            return fromFile
        }
        return nonempty(plistValue)
    }

    static func value(in data: Data) -> String? {
        var bytes = [UInt8](data)
        if bytes.starts(with: [0xEF, 0xBB, 0xBF]) {
            bytes.removeFirst(3)
        }
        guard let object = try? JSONSerialization.jsonObject(with: Data(bytes)) as? [String: Any] else {
            return nil
        }
        for key in ["update_url", "FLEET_UPDATE_URL"] {
            if let text = nonempty(object[key] as? String) {
                return text
            }
        }
        return nil
    }

    private static func nonempty(_ value: String?) -> String? {
        let text = (value ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        return text.isEmpty ? nil : text
    }
}

public struct RemoteRelease: Equatable, Sendable {
    public var build: Int
    public var version: String?
    public var commit: String
    public var builtAt: String
    public var zipName: String
    public var checksum: String
    public var diskName: String

    public init(build: Int, commit: String, builtAt: String, zipName: String, checksum: String, diskName: String, version: String? = nil) {
        self.version = UpdateVersion.publicVersion(version)
        self.build = build
        self.commit = commit
        self.builtAt = builtAt
        self.zipName = zipName
        self.checksum = checksum
        self.diskName = diskName
    }
}

public enum ReleaseManifestError: Equatable, Error {
    case malformed
    case badBuild
    case missingCommit
    case missingBuiltAt
    case missingZip
    case missingChecksum
    case missingDisk
    case unsafeFileName
}

public enum ReleaseManifest {
    public static func parse(_ data: Data) -> Result<RemoteRelease, ReleaseManifestError> {
        guard let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else {
            return .failure(.malformed)
        }
        guard let build = wholeNumber(object["build"]) else {
            return .failure(.badBuild)
        }
        guard let commit = nonempty(object["commit"]) else {
            return .failure(.missingCommit)
        }
        guard let builtAt = nonempty(object["built_at"]) else {
            return .failure(.missingBuiltAt)
        }
        guard let zipName = nonempty(object["zip"]) else {
            return .failure(.missingZip)
        }
        guard let checksum = nonempty(object["zip_sha256"]) else {
            return .failure(.missingChecksum)
        }
        guard let diskName = nonempty(object["dmg"]) else {
            return .failure(.missingDisk)
        }
        guard ReleaseName.isSafe(zipName, suffix: ".zip"), ReleaseName.isSafe(diskName, suffix: ".dmg") else {
            return .failure(.unsafeFileName)
        }
        return .success(RemoteRelease(
            build: build,
            commit: commit,
            builtAt: builtAt,
            zipName: zipName,
            checksum: checksum,
            diskName: diskName,
            version: object["version"] as? String
        ))
    }

    private static func wholeNumber(_ value: Any?) -> Int? {
        guard let number = value as? NSNumber, CFGetTypeID(number) != CFBooleanGetTypeID() else {
            return nil
        }
        let integer = number.intValue
        guard number.doubleValue == Double(integer), integer >= 0 else { return nil }
        return integer
    }

    private static func nonempty(_ value: Any?) -> String? {
        guard let text = value as? String else { return nil }
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.isEmpty ? nil : trimmed
    }
}

public enum ReleaseName {
    public static func isSafe(_ name: String, suffix: String) -> Bool {
        guard name.hasSuffix(suffix), name.count > suffix.count else { return false }
        guard !name.hasPrefix("."), !name.contains("/"), !name.contains("\\"), !name.contains("..") else {
            return false
        }
        let body = name.dropLast(suffix.count)
        return body.allSatisfy { character in
            character.isLetter || character.isNumber || character == "." || character == "-" || character == "_"
        }
    }
}

public enum UpdateLocation {
    public static func manifestURL(from address: String) -> URL? {
        let text = address.trimmingCharacters(in: .whitespacesAndNewlines)
        guard var parts = URLComponents(string: text),
              let scheme = parts.scheme?.lowercased(),
              scheme == "http" || scheme == "https",
              let host = parts.host, !host.isEmpty else {
            return nil
        }
        parts.query = nil
        parts.fragment = nil
        let last = (parts.path as NSString).lastPathComponent
        if last != "latest.json" {
            if parts.path.isEmpty || parts.path.hasSuffix("/") {
                parts.path = (parts.path.isEmpty ? "/" : parts.path) + "latest.json"
            } else {
                parts.path += "/latest.json"
            }
        }
        return parts.url
    }

    public static func payloadURL(manifest: URL, fileName: String) -> URL? {
        guard ReleaseName.isSafe(fileName, suffix: ".zip") else { return nil }
        return manifest.deletingLastPathComponent().appendingPathComponent(fileName)
    }
}

public enum UpdateChecksum {
    public static func sha256Hex(_ data: Data) -> String {
        SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
    }

    public static func matches(_ data: Data, expected: String) -> Bool {
        let want = expected.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard want.count == 64, want.allSatisfy(\.isHexDigit) else { return false }
        return sha256Hex(data) == want
    }
}

public enum UpdatePrompt {
    /// 自动检查时，说过「以后再说」的那个版本不再弹。手动检查照样问。
    public static func shouldOffer(automatic: Bool, remoteBuild: Int, snoozedBuild: Int?) -> Bool {
        if !automatic { return true }
        return snoozedBuild != remoteBuild
    }
}

public enum UpdateSnooze {
    public static func fileURL(homeDirectory: String) -> URL {
        URL(fileURLWithPath: homeDirectory)
            .appendingPathComponent("Library/Application Support/org.multi-agent-commander.fleet", isDirectory: true)
            .appendingPathComponent("update-snooze.json")
    }

    public static func load(homeDirectory: String) -> Int? {
        let url = fileURL(homeDirectory: homeDirectory)
        guard let data = try? Data(contentsOf: url),
              let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else {
            return nil
        }
        guard let number = object["build"] as? NSNumber, CFGetTypeID(number) != CFBooleanGetTypeID() else {
            return nil
        }
        let value = number.intValue
        guard number.doubleValue == Double(value), value >= 0 else { return nil }
        return value
    }

    public static func save(build: Int, homeDirectory: String) throws {
        let url = fileURL(homeDirectory: homeDirectory)
        let data = try JSONSerialization.data(withJSONObject: ["build": build], options: [.sortedKeys])
        try FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
        try data.write(to: url, options: .atomic)
    }
}

public enum UpdateCopy {
    public static func menuTitle(language: String, availableBuild: Int? = nil, version: String? = nil) -> String {
        if let build = availableBuild {
            if let version {
                let label = UpdateVersion.display(version, build: build, language: language)
                return (language == "en" ? "Update available " : "有新版本 ") + label + "…"
            }
            return language == "en" ? "Update available (\(build))…" : "有新版本（\(build)）…"
        }
        return language == "en" ? "Check for Updates…" : "检查更新…"
    }

    public static func acknowledge(language: String) -> String {
        language == "en" ? "Got it" : "知道了"
    }

    public static func displayTime(_ raw: String) -> String {
        let text = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard text.count >= 16 else { return text }
        let chars = Array(text)
        guard chars[4] == "-", chars[7] == "-", chars[10] == "T" else { return text }
        let day = String(chars.prefix(10))
        let clock = String(chars.dropFirst(11).prefix(5))
        return "\(day) \(clock)"
    }

    public static func available(language: String, builtAt: String, mark: String, versionLabel: String? = nil) -> (title: String, detail: String, build: String, confirm: String, dismiss: String) {
        let date = displayTime(builtAt)
        let en = language == "en"
        let published = date.isEmpty ? "" : (en ? "Released " + date + ". " : "发布于" + date + "。")
        var title = en ? "Update available" : "有可用更新"
        if let versionLabel { title += " " + versionLabel }
        return (title,
                published + (en ? "Starfix will quit and reopen after updating." : "更新时 Starfix 会退出，完成后自动打开。"),
                mark.isEmpty ? "" : (en ? "Revision " : "提交号 ") + mark,
                en ? "Update" : "更新", en ? "Later" : "以后再说")
    }

    public static func upToDate(language: String, current: String? = nil) -> String {
        if let current {
            return language == "en" ? "Starfix \(current) is up to date." : "Starfix \(current) 已经是最新版。"
        }
        return language == "en" ? "This is already the latest version." : "已经是最新版。"
    }

    public static func unreachable(language: String) -> String {
        language == "en" ? "The update could not be reached." : "查不到更新。"
    }

    public static func malformed(language: String) -> String {
        language == "en" ? "The update information is incomplete, so nothing was installed." : "更新信息缺了内容，先不更新。"
    }

    public static func badChecksum(language: String) -> String {
        language == "en"
            ? "The downloaded installer does not match the published record, so it was refused."
            : "下载的安装包和发布记录对不上，已拒绝安装。"
    }

    public static func badSignature(language: String) -> String {
        language == "en"
            ? "The new installer's signature is not the same certificate as the copy you are running, so it was refused."
            : "新安装包的签名和正在使用的这份不是同一张证书，已拒绝安装。"
    }

    public static func noAddress(language: String) -> String {
        language == "en" ? "No update address is set, so nothing was checked." : "还没有更新地址，所以没有检查。"
    }

    public static func unknownLocal(language: String) -> String {
        language == "en" ? "This copy has no version number, so it cannot be compared." : "读不到本机版本，没法比较。"
    }

    public static func badAddress(language: String) -> String {
        language == "en" ? "The update address cannot be used." : "更新地址无法使用。"
    }

    public static func failed(language: String) -> String {
        language == "en" ? "Checking for an update failed. Try again later." : "检查更新时出错了，请稍后再试。"
    }

    public static func busy(language: String) -> String {
        language == "en" ? "A check is already running. Wait a moment." : "正在检查，请稍等。"
    }

    public static func missingTool(language: String) -> String {
        language == "en" ? "The installer tool is missing, so the program was not replaced." : "找不到安装工具，没有更换程序。"
    }

    public static func notAnInstaller(language: String) -> String {
        language == "en" ? "The download does not contain a usable program." : "下载的文件里没有可用的程序。"
    }
}
