import Foundation
import Carbon
import Testing
@testable import FleetApp

struct PermissionGuideTests {
    @Test func systemStatuses() {
        #expect(PermissionState.automation(noErr) == .allowed)
        #expect(PermissionState.automation(OSStatus(errAEEventWouldRequireUserConsent)) == .unasked)
        #expect(PermissionState.automation(OSStatus(errAEEventNotPermitted)) == .denied)
        #expect(PermissionState.automation(OSStatus(procNotFound)) == .deferred)
        #expect(PermissionState.automation(-50) == .unknown)
    }

    @Test func firstLaunchAndUpgrade() {
        let first: [FleetPermission: PermissionState] = [.terminal: .unasked, .network: .unknown]
        #expect(PermissionGuide.missing(first, skipped: [], firstRun: true) == [.terminal, .network])
        #expect(PermissionGuide.missing(first, skipped: [], firstRun: false) == [.terminal])
        #expect(PermissionGuide.missing([.terminal: .allowed, .network: .denied], skipped: [],
                                        firstRun: false) == [.network])
    }

    @Test func skippedItemsAndNewItems() {
        let states: [FleetPermission: PermissionState] = [.terminal: .unasked, .network: .denied]
        #expect(PermissionGuide.missing(states, skipped: [.terminal], firstRun: false) == [.network])
        #expect(PermissionGuide.missing(states, skipped: [.terminal, .network], firstRun: true).isEmpty)
    }

    @Test(arguments: [true, false])
    func grantedAndInapplicableItemsStayQuiet(first: Bool) {
        for terminal: PermissionState in [.allowed, .deferred, .notInstalled] {
            for network: PermissionState in [.allowed, .unnecessary, .offline] {
                #expect(PermissionGuide.missing([.terminal: terminal, .network: network], skipped: [],
                                                firstRun: first).isEmpty)
            }
        }
    }

    @Test func requestOnlyActionableItems() {
        #expect(PermissionState.unasked.canRequest)
        #expect(PermissionState.unknown.canRequest)
        for state: PermissionState in [.denied, .allowed, .deferred, .notInstalled, .unnecessary] {
            #expect(!state.canRequest)
        }
    }

    @Test func loopbackAndExternalUpdatesProveNothingAboutLocalAccess() throws {
        for url in ["http://127.0.0.1:8790", "http://localhost", "https://example.com"] {
            #expect(!LocalPermission.isLocalUpdate(try #require(URL(string: url))))
        }
        let link = LocalPermission.Link(address: 0xc0a80202, mask: 0xffffff00)
        #expect(link.contains(0xc0a80203))
        #expect(!link.contains(0xc0a80202))
        #expect(!link.contains(0xc0a80303))
    }
}
