import Foundation

/// 一条已发布的更新说明。中英条数相同，新版本排在前面。
struct ChangelogEntry: Equatable {
    var build: Int
    var zh: [String]
    var en: [String]

    func lines(language: String) -> [String] {
        language == "en" ? en : zh
    }
}

struct ChangelogNotes: Equatable {
    var lines: [String]
    var more: Int

    static let none = ChangelogNotes(lines: [], more: 0)
}

struct Changelog: Equatable {
    var entries: [ChangelogEntry]

    static func parse(_ data: Data) -> Changelog? {
        guard let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let rows = object["entries"] as? [[String: Any]] else { return nil }
        var entries: [ChangelogEntry] = []
        for row in rows {
            guard let build = wholeNumber(row["build"]),
                  let zh = strings(row["zh"]),
                  let en = strings(row["en"]) else { return nil }
            entries.append(ChangelogEntry(build: build, zh: zh, en: en))
        }
        return Changelog(entries: entries)
    }

    /// 本机版本之后、到新版本为止（含新版本）的条目。新的在前，最多 limit 条。
    func visibleNotes(local: Int, remote: Int, language: String, limit: Int = 8) -> ChangelogNotes {
        let lines = entries
            .filter { $0.build > local && $0.build <= remote }
            .sorted { $0.build > $1.build }
            .flatMap { $0.lines(language: language) }
        guard lines.count > limit else { return ChangelogNotes(lines: lines, more: 0) }
        return ChangelogNotes(lines: Array(lines.prefix(limit)), more: lines.count - limit)
    }

    /// 格式不对时返回原因。空数组表示可以随包发出。
    func problems() -> [String] {
        var found: [String] = []
        if entries.isEmpty { found.append("没有条目") }
        let builds = entries.map(\.build)
        if Set(builds).count != builds.count { found.append("build 有重复") }
        if zip(builds, builds.dropFirst()).contains(where: { $0 <= $1 }) {
            found.append("build 不是严格降序")
        }
        for entry in entries {
            if entry.zh.isEmpty || entry.en.isEmpty || entry.zh.count != entry.en.count {
                found.append("build \(entry.build) 的中英条数不一致或为空")
            }
            if (entry.zh + entry.en).contains(where: { $0.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }) {
                found.append("build \(entry.build) 有空字符串")
            }
        }
        return found
    }

    static func bundled() -> Changelog? {
        guard let data = bundledData() else { return nil }
        return parse(data)
    }

    static func bundledData() -> Data? {
        guard let url = Bundle.main.url(forResource: "changelog", withExtension: "json") else { return nil }
        return try? Data(contentsOf: url)
    }

    private static func wholeNumber(_ value: Any?) -> Int? {
        guard let number = value as? NSNumber, CFGetTypeID(number) != CFBooleanGetTypeID() else { return nil }
        let whole = number.intValue
        guard number.doubleValue == Double(whole), whole >= 0 else { return nil }
        return whole
    }

    private static func strings(_ value: Any?) -> [String]? {
        guard let rows = value as? [Any] else { return nil }
        var lines: [String] = []
        for row in rows {
            guard let line = row as? String else { return nil }
            lines.append(line)
        }
        return lines
    }
}
