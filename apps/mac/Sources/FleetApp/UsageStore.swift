import Foundation
import FleetCore

/// 成员栏排序用的次数，存在本机的偏好设置里，不进舰队文件夹。
@MainActor
final class UsageStore {
    static let shared = UsageStore()
    private static let key = "railUsage"
    private var state: RailUsage
    private var listeners: [UUID: () -> Void] = [:]

    private init() {
        let data = DisplayEnvironment.preferences.defaults.data(forKey: Self.key)
        state = data.flatMap { try? JSONDecoder().decode(RailUsage.self, from: $0) } ?? RailUsage()
    }

    /// 当天定稿的次数换了才通知（一天一次）。点开、发话只加总次数，不改今天的顺序。
    @discardableResult
    func observe(_ listener: @escaping () -> Void) -> UUID {
        let id = UUID()
        listeners[id] = listener
        return id
    }

    func record(_ key: String) {
        state.record(key)
        save()
    }

    func ranking() -> [String: Int] {
        let before = state
        let result = state.ranking(today: RailUsage.dayKey(Date()))
        if state != before {
            save()
            let callbacks = Array(listeners.values)
            for callback in callbacks { callback() }
        }
        return result
    }

    private func save() {
        if let data = try? JSONEncoder().encode(state) {
            DisplayEnvironment.preferences.defaults.set(data, forKey: Self.key)
        }
    }
}
