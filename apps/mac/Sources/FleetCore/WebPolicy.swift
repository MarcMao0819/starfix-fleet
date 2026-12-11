import Foundation

/// 看板取数只许走本机回环的 http。取回来的正文必须是 JSON，才能交给网页。
public enum BoardFetch {
    public static func isAllowed(_ url: URL) -> Bool {
        guard url.scheme?.lowercased() == "http" else { return false }
        guard url.user == nil, url.password == nil else { return false }
        guard let host = url.host?.lowercased() else { return false }
        return host == "127.0.0.1" || host == "localhost"
    }

    /// 解析成功才返回可嵌进脚本的 JSON 文本。解析失败、或不是对象/数组，返回 nil。
    public static func scriptLiteral(from data: Data) -> String? {
        guard let obj = try? JSONSerialization.jsonObject(with: data) else { return nil }
        guard JSONSerialization.isValidJSONObject(obj),
              let encoded = try? JSONSerialization.data(withJSONObject: obj),
              var text = String(data: encoded, encoding: .utf8),
              !text.isEmpty else { return nil }
        text = text.replacingOccurrences(of: "\u{2028}", with: "\\u2028")
        text = text.replacingOccurrences(of: "\u{2029}", with: "\\u2029")
        text = text.replacingOccurrences(of: "</", with: "<\\/")
        return text
    }
}

/// 网页导航：只许打开自带网页目录里的 file 页面。http/https 链接交给系统浏览器。
public enum WebNavigation {
    public enum Decision: Equatable, Sendable {
        case allow
        case cancel
        case openExternally
    }

    public static func decide(url: URL, webDirectory: URL?, userActivatedLink: Bool) -> Decision {
        let scheme = url.scheme?.lowercased() ?? ""
        if scheme == "about" {
            let spec = url.absoluteString.lowercased()
            return (spec == "about:blank" || spec == "about:srcdoc") ? .allow : .cancel
        }
        if url.isFileURL {
            guard let webDirectory, isInside(url, directory: webDirectory) else { return .cancel }
            return .allow
        }
        if scheme == "http" || scheme == "https" {
            return userActivatedLink ? .openExternally : .cancel
        }
        return .cancel
    }

    public static func isInside(_ url: URL, directory: URL) -> Bool {
        let file = url.standardizedFileURL.resolvingSymlinksInPath().path
        var dir = directory.standardizedFileURL.resolvingSymlinksInPath().path
        if !dir.hasSuffix("/") { dir += "/" }
        return file.hasPrefix(dir)
    }
}
