import FleetCore
import Testing
@testable import FleetApp

@Suite("Secretary BoardServer Startup") @MainActor
struct SecretaryBoardServerTests {
    @Test("BoardServer starts when only a secretary is registered")
    func boardServerStartsForSecretaryOnlyFleet() {
        let empty = FleetTable(members: [])
        #expect(!FleetSession.shouldStartBoardServer(for: empty))

        let crewOnly = FleetTable(members: [
            Member(key: "crew-1", name: "舰员", vendor: "Codex", role: .crew, captain: "sec-1", backend: "tmux")
        ])
        #expect(!FleetSession.shouldStartBoardServer(for: crewOnly))

        let secretaryOnly = FleetTable(members: [
            Member(key: "sec-1", name: "书记", vendor: "Claude", role: .secretary, backend: "tmux")
        ])
        #expect(FleetSession.shouldStartBoardServer(for: secretaryOnly))

        let captainOnly = FleetTable(members: [
            Member(key: "cap-1", name: "舰长", vendor: "Claude", role: .captain, backend: "tmux")
        ])
        #expect(FleetSession.shouldStartBoardServer(for: captainOnly))
    }
}
