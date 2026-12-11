import AppKit
import FleetCore
import Testing
@testable import FleetApp

@MainActor
struct MemberOperationEntryTests {
    @Test func workspaceReplyResolvesSelectedDirectoryLink() throws {
        let files = FileManager.default
        let root = files.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let folder = root.appendingPathComponent("workspace")
        let alias = root.appendingPathComponent("selected-link")
        try files.createDirectory(at: folder, withIntermediateDirectories: true)
        defer { try? files.removeItem(at: root) }
        try files.createSymbolicLink(at: alias, withDestinationURL: folder)
        #expect(MemberWorkspacePicker.replyPath(for: alias) == folder.resolvingSymlinksInPath().path)
        #expect(MemberWorkspacePicker.replyPath(for: nil).isEmpty)
    }

    @Test func hoverClosureUsesOnlyManageableMemberRoles() throws {
        let roles: [Member.Role] = [.secretary, .captain, .deputy, .crew]
        let table = FleetTable(members: roles.map {
            Member(key: $0.rawValue, name: $0.rawValue, vendor: "codex", role: $0, backend: "tmux")
        })
        func closable(_ board: Data?) -> Set<String> {
            let state = FleetSnapshot.build(table: table, board: board, usage: nil, liveTmux: nil, lang: "en")
            return Set(state.members.filter(\.canClose).map(\.key))
        }
        #expect(closable(nil) == ["captain", "deputy", "crew"])
        let board = Data(#"{"members":[{"key":"crew","role":"observer"}]}"#.utf8)
        #expect(closable(board) == ["captain", "deputy"])
    }

    @Test func floatingEntriesSendTheSameDialogRequest() throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let env = try FleetEnv.load(["FLEET_HOME":root.path, "FLEET_SCRIPTS_DIR":root.path,
                                     "FLEET_TMUX":"/usr/bin/false", "FLEET_BOARD_DEMO":"1"])
        let domain = "member-entry-" + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: domain))
        defer { defaults.removePersistentDomain(forName: domain) }
        let feed = FleetFeed(env:env)
        let drawer = MemberDrawer(env:env, feed:feed, preferences:DisplayPreferences(defaults))
        defer { drawer.teardown(); feed.stop() }
        let canvas = try #require(drawer.contentView as? RailCanvas)
        var opened: [[String]] = []
        drawer.memberOperation = { action, key in opened.append([action,key]) }
        for action in ["create","close"] {
            canvas.memberOperation?(action,"sample")
            drawer.receiveDock(["memberOperation":action, "key":"sample"])
            #expect(opened.suffix(2) == [[action,"sample"],[action,"sample"]])
        }
    }
}
