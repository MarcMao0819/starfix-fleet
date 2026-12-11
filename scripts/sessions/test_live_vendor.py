import unittest

from sessions import live_vendor
from sessions.member_transcript import fleet_import

ROSTER = {"vendor_live": "", "model_live": "", "vendor_basis": "roster"}


def proc(pid, cmd, *, pgid=None, foreground=None, comm=None, ppid=1):
    pgid = pid if pgid is None else pgid
    return fleet_import.Process(pid, pgid, pgid if foreground is None else foreground, "ttys001", "",
                                cmd.split()[0] if comm is None else comm, cmd, ppid)


def classify(process):
    return fleet_import.agent_args(process)[0]


class LiveVendorTests(unittest.TestCase):
    def test_nothing_named_in_front_stays_on_the_roster(self):
        for processes in ([], [proc(1, "-zsh")], [proc(1, "/bin/sleep 60")]):
            with self.subTest(processes=processes):
                self.assertEqual(live_vendor.identify(processes, classify), ROSTER)

    def test_native_and_wrapped_launches_name_the_regular_vendors(self):
        cases = [
            ("claude", "Claude"),
            ("/opt/cli/bin/claude", "Claude"),
            ("node /usr/local/bin/claude", "Claude"),
            ("bun /opt/claude", "Claude"),
            ("codex", "Codex"),
            ("/opt/cli/bin/codex-aarch64-apple-darwin", "Codex"),
            ("node /usr/local/bin/codex", "Codex"),
            ("agy", "agy"),
            ("/opt/homebrew/Caskroom/antigravity-cli/1.5.14/antigravity --conversation sid", "agy"),
            ("opencode", "opencode"),
            ("cursor-agent --force", "Cursor"),
        ]
        for command, expected in cases:
            with self.subTest(command=command):
                found = live_vendor.identify([proc(1, command)], classify)
                self.assertEqual(found, {"vendor_live": expected, "model_live": "", "vendor_basis": "live"})

    def test_codex_profiles_and_models_name_their_provider(self):
        cases = [
            ("codex -p glm", "GLM", ""),
            ("codex --profile=minimax", "MiniMax", ""),
            ("codex -p zai", "GLM", ""),
            ("codex -p glm-crew", "GLM", ""),
            ("codex -p my-profile", "Codex", ""),
            ("codex -m glm-4.6", "GLM", "glm-4.6"),
            ("codex --model MiniMax-M2 -p minimax", "MiniMax", "MiniMax-M2"),
            ("codex -m gpt-5.2 -p glm", "Codex", "gpt-5.2"),
            ("claude --model sonnet", "Claude", "sonnet"),
            ("claude --model=opus[1m]", "Claude", "opus[1m]"),
            ("claude -p 'print mode is not a profile'", "Claude", ""),
            ("opencode --model x/y/z", "opencode", "x/y/z"),
        ]
        for command, vendor, model in cases:
            with self.subTest(command=command):
                found = live_vendor.identify([proc(1, command)], classify)
                self.assertEqual(found, {"vendor_live": vendor, "model_live": model, "vendor_basis": "live"})

    def test_only_an_explicit_identifier_becomes_the_model(self):
        for value in ("../x", "/opt/cli", "a b", "a=b", "$(cat key)", "-", "x" * 65, ""):
            with self.subTest(model=value):
                found = live_vendor.identify([proc(1, "claude --model '%s'" % value)], classify)
                self.assertEqual(found, {"vendor_live": "Claude", "model_live": "", "vendor_basis": "live"})

    def test_the_group_leader_wins_over_its_children(self):
        leader = proc(1, "claude")
        child = proc(2, "codex -p glm", pgid=1, ppid=1)
        self.assertEqual(live_vendor.identify([child, leader], classify)["vendor_live"], "Claude")

    def test_a_wrapper_that_did_not_exec_still_names_its_single_agent(self):
        wrapper = proc(1, "/bin/zsh /opt/cli/bin/codex -p glm", comm="zsh")
        child = proc(2, "/opt/cli/bin/codex-aarch64-apple-darwin -p glm", comm="codex-aarch64-apple-darwin")
        self.assertEqual(live_vendor.identify([wrapper, child], classify),
                         {"vendor_live": "GLM", "model_live": "", "vendor_basis": "live"})

    def test_two_agents_behind_one_wrapper_are_ambiguous(self):
        wrapper = proc(1, "/bin/sh launcher", comm="sh")
        claude, codex = proc(2, "claude", pgid=1), proc(3, "codex", pgid=1)
        self.assertEqual(live_vendor.identify([wrapper, claude, codex], classify), ROSTER)

    def test_two_codex_clients_of_different_families_behind_one_wrapper_fall_back(self):
        wrapper = proc(1, "/bin/sh launcher", comm="sh")
        glm, minimax = proc(2, "codex -p glm", pgid=1), proc(3, "codex -p minimax", pgid=1)
        self.assertEqual(live_vendor.identify([wrapper, glm, minimax], classify), ROSTER)
        self.assertEqual(live_vendor.identify([wrapper, minimax, glm], classify), ROSTER)
        twins = [proc(2, "node /usr/local/bin/codex -p glm", pgid=1, comm="node"),
                 proc(3, "/usr/local/bin/codex -p glm", pgid=1, comm="codex")]
        self.assertEqual(live_vendor.identify([wrapper, *twins], classify),
                         {"vendor_live": "GLM", "model_live": "", "vendor_basis": "live"})
        # One host that owns the other still names the host.
        host = proc(1, "codex -p glm")
        self.assertEqual(live_vendor.identify([proc(2, "codex -p minimax", pgid=1), host], classify)["vendor_live"],
                         "GLM")

    def test_a_family_without_a_display_word_stays_on_the_roster(self):
        self.assertEqual(live_vendor.identify([proc(1, "gemini")], classify), ROSTER)
        wrapper = proc(1, "/bin/sh launcher", comm="sh")
        gemini, claude = proc(2, "gemini", pgid=1), proc(3, "claude", pgid=1)
        self.assertEqual(live_vendor.identify([wrapper, gemini, claude], classify), ROSTER)

    def test_models_shaped_like_addresses_paths_or_credentials_stay_hidden(self):
        hidden = ["http://127.0.0.1:8000/v1", "https://x.y/z", "localhost:8000", "user@host", "../secret", "./key",
                  "a/../../b", "/etc/passwd", "~/x", "$HOME/key", "file:///tmp/x", "sk-ant-api03-abcdef",
                  "sk-proj-abcdef", "ghp_abc", "AKIAIOSFODNN7EXAMPLE", "x-api-key", "192.0.2.1",
                  "9f8a7b6c5d4e3f2a1b0c9d8e7f6a5b4c", "a b", "a=b", "a\\b", "x?y", "x#y", "-", "--model",
                  "auth.json", "config.yaml", "key.pem", "run.sh", "model.bin"]
        for vendor, command, shown in (("claude", "claude --model '%s'", "Claude"),
                                       ("codex", "codex -p glm -m '%s'", "GLM"),
                                       ("opencode", "opencode --model '%s'", "opencode"),
                                       ("cursor-agent", "cursor-agent --model '%s'", "Cursor"),
                                       ("agy", "agy --model '%s'", "agy")):
            for value in hidden:
                with self.subTest(vendor=vendor, model=value):
                    found = live_vendor.identify([proc(1, command % value)], classify)
                    self.assertEqual(found, {"vendor_live": shown, "model_live": "", "vendor_basis": "live"})

    def test_a_model_is_spelled_the_way_its_vendor_spells_it(self):
        cases = [
            ("claude --model claude-opus-5-5", "Claude", "claude-opus-5-5"),
            ("claude --model claude-sonnet-4-5-20250929", "Claude", "claude-sonnet-4-5-20250929"),
            ("claude --model sonnet[1m]", "Claude", "sonnet[1m]"),
            ("claude --model default", "Claude", "default"),
            ("claude --model gpt-5.2", "Claude", ""),
            ("claude --model openai/gpt-5.2", "Claude", ""),
            ("claude --model us.anthropic.claude-sonnet-4-5-v1:0", "Claude", ""),
            ("codex --model z-ai/glm-4.6 -p glm", "GLM", "z-ai/glm-4.6"),
            ("codex --model sonnet", "Codex", "sonnet"),
            ("codex -m sk-glm-4.6", "Codex", ""),
            ("codex -m gpt-4.1.1", "Codex", "gpt-4.1.1"),
            ("opencode --model anthropic/claude-sonnet-4-5", "opencode", "anthropic/claude-sonnet-4-5"),
            ("cursor-agent --model anthropic/claude-sonnet-4-5", "Cursor", ""),
            ("cursor-agent --model gpt-5.2", "Cursor", "gpt-5.2"),
            ("agy --model gemini-3-pro-preview", "agy", "gemini-3-pro-preview"),
        ]
        for command, vendor, model in cases:
            with self.subTest(command=command):
                self.assertEqual(live_vendor.identify([proc(1, command)], classify),
                                 {"vendor_live": vendor, "model_live": model, "vendor_basis": "live"})

    def test_vendors_outside_the_agreed_words_stay_on_the_roster(self):
        for command in ("gemini", "kimi", "zcode", "dsh", "codex app-server", "codex-code-mode-host", "python3 x.py"):
            with self.subTest(command=command):
                self.assertEqual(live_vendor.identify([proc(1, command)], classify), ROSTER)

    def test_nothing_else_from_the_command_line_is_returned(self):
        command = "codex -p glm --model glm-4.6 --config-key sk-ant-api03-abcdef /opt/cli/secret.json"
        found = live_vendor.identify([proc(1, command)], classify)
        self.assertEqual(found, {"vendor_live": "GLM", "model_live": "glm-4.6", "vendor_basis": "live"})
        self.assertEqual(set(found), {"vendor_live", "model_live", "vendor_basis"})

    def test_two_codex_launches_of_different_families_behind_one_wrapper_keep_the_roster(self):
        wrapper = proc(1, "/bin/sh launch", comm="sh")
        glm, minimax = proc(2, "codex -p glm", pgid=1, ppid=1), proc(3, "codex -p minimax", pgid=1, ppid=1)
        for order in ([wrapper, glm, minimax], [wrapper, minimax, glm]):
            with self.subTest(order=[item.pid for item in order]):
                self.assertEqual(live_vendor.identify(order, classify), ROSTER)

    def test_one_family_launched_twice_keeps_the_family_but_not_a_contested_model(self):
        wrapper = proc(1, "/bin/sh launch", comm="sh")
        first = proc(2, "codex -p glm -m glm-4.6", pgid=1, ppid=1)
        other = proc(3, "codex -p glm -m glm-4.7", pgid=1, ppid=1)
        same = proc(4, "codex -p glm -m glm-4.6", pgid=1, ppid=1)
        self.assertEqual(live_vendor.identify([wrapper, first, other], classify),
                         {"vendor_live": "GLM", "model_live": "", "vendor_basis": "live"})
        self.assertEqual(live_vendor.identify([wrapper, first, same], classify),
                         {"vendor_live": "GLM", "model_live": "glm-4.6", "vendor_basis": "live"})

    def test_the_roster_model_passes_only_as_its_own_vendor_spells_it(self):
        self.assertEqual(live_vendor.roster_model("Claude", "opus"), "opus")
        self.assertEqual(live_vendor.roster_model("codex", "glm-4.6"), "glm-4.6")
        self.assertEqual(live_vendor.roster_model("Cursor", "sonnet"), "sonnet")
        for vendor, value in (("claude", "sk-opus-1"), ("codex", "host:443"), ("claude", "../opus.json"),
                              ("kimi", "kimi-k2"), ("", "opus"), ("claude", None), ("claude", 7)):
            with self.subTest(vendor=vendor, value=value):
                self.assertEqual(live_vendor.roster_model(vendor, value), "")
        self.assertEqual([live_vendor.roster_family(vendor, model) for vendor, model in
                          (("claude", "opus"), ("Codex", "glm-4.6"), ("Codex", None), ("cursor", ""), ("kimi", ""))],
                         ["Claude", "GLM", "Codex", "Cursor", ""])

    def test_keys_addresses_and_files_never_become_the_model(self):
        for value in ("sk-ant-api03-abcdef1234567890", "sk-proj-abc", "ghp_abc", "AKIAIOSFODNN7EXAMPLE",
                      "http://api.example.com/v1", "https://x.y/z", "user@host", "localhost:8080",
                      "192.0.2.1", "../secrets", "./model", "/opt/cli/glm-4.6", "a/../glm",
                      "auth.json", "config.yaml", "key.pem", "run.sh"):
            with self.subTest(model=value):
                found = live_vendor.identify([proc(1, "codex -p glm -m '%s'" % value)], classify)
                self.assertEqual(found, {"vendor_live": "GLM", "model_live": "", "vendor_basis": "live"})
        # A key-shaped word does not name the family either: plain Codex, no model.
        self.assertEqual(live_vendor.identify([proc(1, "codex -m 'sk-glm-4.6'")], classify),
                         {"vendor_live": "Codex", "model_live": "", "vendor_basis": "live"})


if __name__ == "__main__":
    unittest.main()
