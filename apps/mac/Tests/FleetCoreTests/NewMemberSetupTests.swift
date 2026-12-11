import Foundation
import Testing
@testable import FleetCore

@Suite("首次创建舰队成员")
struct NewMemberSetupTests {
    @Test("从名字生成小写编号并顺序去重")
    func key() {
        #expect(NewMemberDraft.key(name: "借还小组", used: []).range(of: "^[a-z0-9-]+$", options: .regularExpression) != nil)
        #expect(NewMemberDraft.key(name: "  Café Support  ", used: ["cafe-support", "cafe-support-2"]) == "cafe-support-3")
        #expect(NewMemberDraft.key(name: "🎒", used: ["member"]) == "member-2")
    }

    @Test("启动命令使用所选程序并引用带空格的程序路径")
    func command() {
        #expect(AgentProgram.allCases.map { $0.launchCommand() } ==
            ["claude", "codex", "cursor-agent", "agy", "opencode"])
        #expect(AgentProgram.claude.launchCommand(path: "/Example Tools/claude") == "'/Example Tools/claude'")
        #expect(AgentProgram.codex.launchCommand(path: "/Example/codex") == "/Example/codex")
    }

    @Test("创建表单必填名字、程序和职责，舰员也要选舰长")
    func creationRules() {
        var draft = NewMemberDraft()
        #expect(draft.issue(captains: []) != nil)
        draft.program = .codex
        draft.command = "codex"
        draft.name = "示例"
        #expect(draft.issue(captains: []) != nil)
        draft.brief = "汇总借还记录"
        #expect(draft.issue(captains: []) == nil)
        draft.role = .crew
        #expect(draft.issue(captains: ["lead"]) != nil)
        draft.captain = "lead"
        #expect(draft.issue(captains: ["lead"]) == nil)
        draft.command = " "
        #expect(draft.issue(captains: ["lead"]) != nil)
    }

    @Test("首句按角色填登记命令，特殊字符不会被 shell 执行")
    @MainActor
    func welcomeRegistration() async throws {
        let fm = FileManager.default
        let root = fm.temporaryDirectory.appendingPathComponent("fleet test ' ` \(UUID().uuidString)")
        let scripts = root.appendingPathComponent("scripts")
        let skill = root.appendingPathComponent("skill")
        let home = root.appendingPathComponent("fleet ' $(printf wrong)")
        try fm.createDirectory(at: scripts, withIntermediateDirectories: true)
        try fm.createDirectory(at: skill, withIntermediateDirectories: true)
        try fm.createDirectory(at: home, withIntermediateDirectories: true)
        defer { try? fm.removeItem(at: root) }

        let repo = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
            .deletingLastPathComponent().deletingLastPathComponent()
        for file in ["SKILL.md", "SKILL.en.md", "onboarding-first-message.md", "onboarding-first-message.en.md"] {
            try fm.copyItem(at: repo.appendingPathComponent("skill/\(file)"), to: skill.appendingPathComponent(file))
        }
        for file in ["onboarding-first-message.md", "onboarding-first-message.en.md"] {
            let template = try String(contentsOf: skill.appendingPathComponent(file), encoding: .utf8)
            #expect(template.contains("{{join}}"))
            #expect(template.contains("{{list}}"))
            #expect(template.contains("{{checkin}}"))
        }

        let createScript = """
        import os, sys
        if sys.argv[1] == 'welcome':
            with open(os.path.join(os.environ['FLEET_HOME'], 'welcome.txt'), 'w', encoding='utf-8') as out:
                out.write(sys.stdin.read())
        """
        try createScript.write(to: scripts.appendingPathComponent("fleet-create-session.py"), atomically: true, encoding: .utf8)
        let memberScript = """
        import json, os, sys
        print(json.dumps({'args': sys.argv[1:], 'home': os.environ['FLEET_HOME']}))
        """
        try memberScript.write(to: scripts.appendingPathComponent("fleet-member.py"), atomically: true, encoding: .utf8)
        let env = try FleetEnv.load(["FLEET_HOME": home.path, "FLEET_SCRIPTS_DIR": scripts.path, "FLEET_TMUX": "/bin/sh"])
        let memberName = "Crew ' `$(printf wrong)`"
        let leadName = "Lead ' `$(printf wrong)`"

        for (role, main) in [(Member.Role.secretary, false), (.captain, false), (.captain, true), (.crew, false)] {
            var draft = NewMemberDraft()
            draft.name = memberName
            draft.brief = "Handle the assigned task"
            draft.program = .codex
            draft.command = "codex"
            draft.role = role
            draft.main = main
            draft.captain = role == .crew ? "lead-key" : nil
            let setup = NewMemberSetup(env: env, key: "member-key", draft: draft, captainName: leadName)
            let progress = setup.progress()
            await progress.advance {}
            #expect(progress.failure == nil)
            #expect(progress.next == nil)

            let message = try String(contentsOf: home.appendingPathComponent("welcome.txt"), encoding: .utf8)
            #expect(!message.contains("{{"))
            let command = try #require(message.split(separator: "\n").first {
                $0.hasPrefix("FLEET_HOME=") && $0.contains(" join ")
            }).description
            let process = Process()
            process.executableURL = URL(fileURLWithPath: "/bin/bash")
            process.arguments = ["-c", command]
            let output = Pipe()
            process.standardOutput = output
            try process.run()
            let data = output.fileHandleForReading.readDataToEndOfFile()
            process.waitUntilExit()
            #expect(process.terminationStatus == 0)
            let call = try #require(JSONSerialization.jsonObject(with: data) as? [String: Any])
            let args = try #require(call["args"] as? [String])
            var expected = ["join", "--role", role.rawValue, "--name", memberName]
            if role == .crew { expected += ["--captain", leadName] }
            if main { expected += ["--main"] }
            #expect(args == expected)
            #expect(call["home"] as? String == home.path)
        }
    }

    /// Scripts, skill and fleet folders under one temporary root with the repository templates; the caller removes `root`.
    private func onboardingFixture() throws -> (root: URL, skill: URL, env: FleetEnv) {
        let fm = FileManager.default
        let root = fm.temporaryDirectory.appendingPathComponent("fleet checkin ' \(UUID().uuidString)")
        let scripts = root.appendingPathComponent("scripts"), skill = root.appendingPathComponent("skill")
        let home = root.appendingPathComponent("fleet ' $(printf wrong)")
        for dir in [scripts.appendingPathComponent("relay"), skill, home] {
            try fm.createDirectory(at: dir, withIntermediateDirectories: true)
        }
        let repo = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
            .deletingLastPathComponent().deletingLastPathComponent()
        for file in ["SKILL.md", "SKILL.en.md", "onboarding-first-message.md", "onboarding-first-message.en.md"] {
            try fm.copyItem(at: repo.appendingPathComponent("skill/\(file)"), to: skill.appendingPathComponent(file))
        }
        let env = try FleetEnv.load(["FLEET_HOME": home.path, "FLEET_SCRIPTS_DIR": scripts.path, "FLEET_TMUX": "/bin/sh"])
        return (root, skill, env)
    }

    private func setup(_ env: FleetEnv, name: String) -> NewMemberSetup {
        var draft = NewMemberDraft()
        draft.name = name
        draft.brief = "Handle the assigned task"
        draft.program = .codex
        draft.command = "codex"
        return NewMemberSetup(env: env, key: "member-key", draft: draft, captainName: nil)
    }

    @Test("欢迎话给出现成的报到命令，中英各一，收件人和正文拆成参数")
    func welcomeCheckin() throws {
        let fixture = try onboardingFixture()
        defer { try? FileManager.default.removeItem(at: fixture.root) }
        let relay = """
        import json, os, sys
        print(json.dumps({'args': sys.argv[1:], 'home': os.environ['FLEET_HOME']}))
        """
        try relay.write(to: fixture.env.scriptsDir.appendingPathComponent("relay/local-say.py"), atomically: true, encoding: .utf8)
        // Braces in a name are data, not template: the brace check covers only the template.
        let name = "Crew ' `$(printf wrong)` a{b}c }{"
        let member = setup(fixture.env, name: name)
        for (english, text) in [(false, "\(name) 已就位，开始读上任指南"), (true, "\(name) is ready and reading the onboarding guide")] {
            let message = try member.welcome(english: english)
            #expect(!message.contains("{{"))
            let placeholder = english ? "<your reply>" : "<你的回复>"
            let command = try #require(message.split(separator: "\n").first {
                $0.hasPrefix("FLEET_HOME=") && $0.contains("local-say.py") && !$0.contains(placeholder)
            }).description
            let process = Process()
            process.executableURL = URL(fileURLWithPath: "/bin/bash")
            process.arguments = ["-c", command]
            let output = Pipe()
            process.standardOutput = output
            try process.run()
            let data = output.fileHandleForReading.readDataToEndOfFile()
            process.waitUntilExit()
            #expect(process.terminationStatus == 0)
            let call = try #require(JSONSerialization.jsonObject(with: data) as? [String: Any])
            #expect(call["args"] as? [String] == ["--from", name, "--to", "负责人", text])
            #expect(call["home"] as? String == fixture.env.fleetHome.path)
        }
    }

    @Test("欢迎话模板有不认识的占位或多余的花括号就不发", arguments: ["{{bogus}}", "{{name}}}", "{{{name}}", "{", "}"])
    func welcomeRefusesUnfilled(_ broken: String) throws {
        let fixture = try onboardingFixture()
        defer { try? FileManager.default.removeItem(at: fixture.root) }
        for file in ["onboarding-first-message.md", "onboarding-first-message.en.md"] {
            try "{{role}} {{name}}\n\(broken)\n{{checkin}}\n"
                .write(to: fixture.skill.appendingPathComponent(file), atomically: true, encoding: .utf8)
        }
        let member = setup(fixture.env, name: "Sample")
        for english in [false, true] {
            #expect(throws: OnboardingCommandError.self) { try member.welcome(english: english) }
        }
    }

    @Test("按登记、启动、等待、发送、发布顺序执行")
    @MainActor
    func createSuccess() async {
        var attempted: [NewMemberStep] = []
        let progress = NewMemberProgress(run: { attempted.append($0); return true }, undo: {})
        await progress.advance {}
        #expect(attempted == NewMemberStep.allCases)
        #expect(progress.next == nil)
        #expect(progress.failure == nil)
    }

    @Test("失败停在原步骤，撤销调用清理")
    @MainActor
    func createFailure() async {
        var attempted: [NewMemberStep] = []
        var cleaned = false
        let progress = NewMemberProgress(run: {
            attempted.append($0)
            if $0 == .ready { throw OnboardingCommandError("提示符没有出现") }
            return true
        }, undo: { cleaned = true })
        await progress.advance {}
        #expect(attempted == [.register, .launch, .ready])
        #expect(progress.next == .ready)
        #expect(progress.failure == "提示符没有出现")
        await progress.cancel {}
        #expect(cleaned && progress.undone)
    }

    @Test("发送无法确认时不自动重发，人工确认后直接登记完成")
    @MainActor
    func uncertainDelivery() async {
        var sends = 0
        let progress = NewMemberProgress(run: {
            if $0 == .welcome { sends += 1; return false }
            return true
        }, undo: {})
        await progress.advance {}
        #expect(progress.uncertain)
        await progress.advance {}
        #expect(sends == 1)
        await progress.confirmWelcome {}
        #expect(progress.next == nil)
        #expect(sends == 1)
    }
}
