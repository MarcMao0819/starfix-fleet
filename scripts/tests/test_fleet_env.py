"""The module fixture keeps inherited fleet and tmux variables away from every legacy entry."""
import importlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

TESTS = Path(__file__).resolve().parent
SCRIPTS = TESTS.parent
ROOT = SCRIPTS.parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS / "fleet-board"))
sys.path.insert(0, str(TESTS / "fixtures"))
from fleet_env import (
    VARIABLES, child_env, cleanup_preferences_suite, module_fixture,
    new_preferences_suite, preferences_domain, table_for,
)

setUpModule, tearDownModule = module_fixture()

LEGACY = ("test_agy_composer", "test_claude_queue", "test_codex_queue", "test_delivery_states",
          "test_deferred_send", "test_fleet_member", "test_fleet_recall", "test_host_send")
SENTINEL = {"FLEET_HOME": "/sentinel/home", "FLEET_TABLE": "/sentinel/fleet-table.json",
            "TMUX": "/sentinel/sock,1,0", "TMUX_PANE": "%sentinel", "TMUX_TMPDIR": "/sentinel/tmux",
            "FLEET_PREFERENCES_SUITE": "sentinel-suite",
            "STARFIX_FEATURE_DOMAIN": "org.multi-agent-commander.fleet.sentinel"}
SMOKE = ROOT / "apps/mac/scripts/smoke.sh"


def run(args, env):
    done = subprocess.run(args, env=env, capture_output=True, text=True)
    if done.returncode:
        raise AssertionError(done.stdout + done.stderr)
    return done.stdout


def visible(env):
    """What a fresh interpreter sees of the four variables under `env`."""
    return json.loads(run([sys.executable, "-c", "import json, os; print(json.dumps({k: os.environ.get(k) for k in %r}))" % (VARIABLES,)], env))


class FixtureTests(unittest.TestCase):
    def test_module_scope_clears_the_four_in_process_then_restores_them(self):
        for outer in (SENTINEL, {}):
            with self.subTest(outer=sorted(outer)), patch.dict(os.environ):
                for name in VARIABLES:
                    os.environ.pop(name, None)
                os.environ.update(outer)
                setUp, tearDown = module_fixture()
                setUp()
                try:
                    home = os.environ["FLEET_HOME"]
                    suite = os.environ.get("FLEET_PREFERENCES_SUITE")
                    self.assertTrue(Path(home).is_dir())
                    self.assertEqual(os.environ["FLEET_TABLE"], table_for(home))
                    self.assertTrue(suite)
                    for name in VARIABLES:
                        if name in outer:
                            self.assertNotEqual(os.environ.get(name), outer[name])
                    self.assertIsNone(os.environ.get("TMUX"))
                    self.assertIsNone(os.environ.get("TMUX_PANE"))
                    self.assertIsNone(os.environ.get("STARFIX_FEATURE_DOMAIN"))
                    # A test switching workstations in this process keeps the sentinels out.
                    with patch.dict(os.environ, child_env(home)):
                        self.assertEqual(visible(child_env(home)), {
                            "FLEET_HOME": home, "FLEET_TABLE": table_for(home),
                            "TMUX": None, "TMUX_PANE": None, "TMUX_TMPDIR": home,
                            "FLEET_PREFERENCES_SUITE": suite, "STARFIX_FEATURE_DOMAIN": None,
                        })
                        # Explicit preference tests can still select their own suite.
                        self.assertEqual(
                            visible(child_env(home, FLEET_PREFERENCES_SUITE="explicit-suite"))["FLEET_PREFERENCES_SUITE"],
                            "explicit-suite",
                        )
                finally:
                    tearDown()
                self.assertFalse(Path(home).exists())
                for name in VARIABLES:
                    self.assertEqual(os.environ.get(name), outer.get(name))

    @unittest.skipUnless(sys.platform == "darwin", "reads the macOS preference domain")
    def test_module_fixture_isolates_preference_domain_and_preserves_decoy(self):
        import fleet_features
        import pwd

        decoy_suite = new_preferences_suite("fleet-decoy-")
        decoy_domain = preferences_domain(decoy_suite)
        self.addCleanup(cleanup_preferences_suite, decoy_suite)
        subprocess.run(["/usr/bin/defaults", "write", decoy_domain,
                        "fleet.feature.universalSteward", "-string", "all"], check=True)
        subprocess.run(["/usr/bin/defaults", "write", decoy_domain,
                        "fleet.feature.newHandoff", "-bool", "true"], check=True)
        before = subprocess.run(["/usr/bin/defaults", "read", decoy_domain],
                                capture_output=True, text=True, check=True).stdout

        cases = (
            ("absent", {}),
            ("decoy-suite", {"FLEET_PREFERENCES_SUITE": decoy_suite}),
            ("decoy-legacy-domain", {"STARFIX_FEATURE_DOMAIN": decoy_domain}),
            ("both-set", {"FLEET_PREFERENCES_SUITE": decoy_suite, "STARFIX_FEATURE_DOMAIN": decoy_domain}),
        )
        for label, outer in cases:
            with self.subTest(entry=label), patch.dict(os.environ):
                for name in VARIABLES:
                    os.environ.pop(name, None)
                os.environ.update(outer)
                setUp, tearDown = module_fixture()
                setUp()
                temp_suite = os.environ["FLEET_PREFERENCES_SUITE"]
                temp_domain = preferences_domain(temp_suite)
                try:
                    self.assertNotEqual(temp_suite, decoy_suite)
                    self.assertNotEqual(temp_domain, decoy_domain)
                    self.assertEqual(fleet_features._domain(), temp_domain)
                    self.assertEqual(fleet_features.steward_scope(), "off")
                    self.assertIsNone(fleet_features.choice("newHandoff"))
                    # Child subprocess sees the same exclusive temporary domain.
                    child = json.loads(run([
                        sys.executable, "-B", "-c",
                        "import json, sys; sys.path.insert(0, sys.argv[1]); import fleet_features; "
                        "print(json.dumps([fleet_features._domain(), fleet_features.steward_scope(), "
                        "fleet_features.choice('newHandoff')]))",
                        str(SCRIPTS),
                    ], dict(os.environ)))
                    self.assertEqual(child, [temp_domain, "off", None])
                    # Writing inside the temp domain affects only the temp domain and is cleaned up.
                    subprocess.run(["/usr/bin/defaults", "write", temp_domain,
                                    "fleet.feature.universalSteward", "-string", "non-claude-only"], check=True)
                    self.assertEqual(fleet_features.steward_scope(), "non-claude-only")
                finally:
                    tearDown()
                for name in VARIABLES:
                    self.assertEqual(os.environ.get(name), outer.get(name))
                # Temporary domain and plist were deleted; decoy domain is untouched.
                self.assertNotEqual(
                    subprocess.run(["/usr/bin/defaults", "read", temp_domain], capture_output=True).returncode, 0
                )
                real_plist = Path(pwd.getpwuid(os.getuid()).pw_dir) / "Library" / "Preferences" / (temp_domain + ".plist")
                self.assertFalse(real_plist.exists())
                after = subprocess.run(["/usr/bin/defaults", "read", decoy_domain],
                                       capture_output=True, text=True, check=True).stdout
                self.assertEqual(after, before)

    def test_every_legacy_entry_runs_under_the_fixture(self):
        for name in LEGACY:
            with self.subTest(module=name):
                module = importlib.import_module(name)
                for hook in ("setUpModule", "tearDownModule"):
                    self.assertTrue(getattr(getattr(module, hook, None), "fleet_env_fixture", False), f"{name}.{hook}")


class ReaderTests(unittest.TestCase):
    def readers(self, env):
        """Keys the three roster readers resolve to under `env`: send_feed, lib.sh, host_send."""
        home = env["FLEET_HOME"]
        feed = run([sys.executable, "-c", "import json, sys; sys.path.insert(0, sys.argv[1]); import send_feed; print(json.dumps(sorted(send_feed.roster(sys.argv[2]))))",
                    str(SCRIPTS), home], env)
        board = run([sys.executable, "-c", "import json, sys; sys.path.insert(0, sys.argv[1]); import host_send; print(json.dumps(sorted(host_send._roster(sys.argv[2]))))",
                     str(SCRIPTS / "fleet-board"), home], env)
        raw = subprocess.run(["bash", "-c", 'source "$1"; fleet_rows', "_", str(SCRIPTS / "tmux/lib.sh")],
                             env=env, capture_output=True, check=True).stdout
        fields = raw.split(b"\0")
        return json.loads(feed), json.loads(board), [fields[i].decode() for i in range(0, len(fields) - 1, 7)]

    def test_sentinels_never_reach_the_roster_readers_or_the_tmux_server(self):
        home = Path(tempfile.mkdtemp(prefix="fleet-env-home-"))
        self.addCleanup(shutil.rmtree, home, True)
        (home / "fleet-table.json").write_text(json.dumps({"probe": {"backend": "tmux", "session": "probe", "cmd": "true"}}))
        bindir = home / "bin"
        bindir.mkdir()
        (bindir / "tmux").write_text("#!/bin/sh\necho \"$*\" >> \"" + str(home / "tmux-calls") + "\"\nexit 1\n")
        (bindir / "tmux").chmod(0o700)
        with patch.dict(os.environ, SENTINEL):
            probe = [sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv[1]); import send_feed; print(repr(send_feed.caller({})))",
                     str(SCRIPTS)]
            fake_path = str(bindir) + os.pathsep + os.environ["PATH"]
            # The inherited socket is refused before the stand-in starts. A private socket reaches it.
            self.assertEqual(run(probe, dict(os.environ, PATH=fake_path, FLEET_TEST_ISOLATED="1")).strip(), "''")
            self.assertFalse((home / "tmux-calls").exists())
            socket = home.resolve() / "probe.sock"
            control = dict(os.environ, PATH=fake_path, FLEET_HOME=str(home), TMUX=f"{socket},1,0",
                           FLEET_TEST_ISOLATED="1")
            self.assertEqual(run(probe, control).strip(), "''")
            self.assertTrue((home / "tmux-calls").exists())
            setUp, tearDown = module_fixture()
            setUp()
            try:
                self.assertEqual(self.readers(child_env(home)), (["probe"], ["probe"], ["probe"]))
                self.assertEqual(self.readers(dict(os.environ)), ([], [], []))
                self.assertEqual(run([sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv[1]); import send_feed; print(repr(send_feed.caller({})))",
                                      str(SCRIPTS)], child_env(home, PATH=str(bindir) + os.pathsep + os.environ["PATH"])).strip(), "''")
            finally:
                tearDown()
        self.assertEqual((home / "tmux-calls").read_text().splitlines(),
                         [f"-S {socket} display-message -p -t %sentinel #{{session_name}}"])


class InheritedPathTests(unittest.TestCase):
    """Every outer FLEET_* / STEWARD_* variable and the legacy ASK_INBOX stay out of a test."""
    LIVE = {"FLEET_OWNER_CHAT": "/sentinel/live/chat", "FLEET_ACTIVATOR_JSON": "/sentinel/live/act",
            "STEWARD_TARGETS_JSON": "/sentinel/live/targets", "STEWARD_DATA_DIR": "/sentinel/live/data",
            "ASK_INBOX": "/sentinel/live/inbox", "FLEET_SOMETHING_NEW": "/sentinel/live/new",
            "FLEET_PREFERENCES_SUITE": "sentinel-live-suite"}

    def seen(self, env):
        return json.loads(run([sys.executable, "-c", "import json, os; print(json.dumps(dict(os.environ)))"], env))

    def test_outer_fleet_variables_never_reach_the_module_or_its_children(self):
        with patch.dict(os.environ, self.LIVE):
            setUp, tearDown = module_fixture()
            setUp()
            try:
                home, suite = os.environ["FLEET_HOME"], os.environ["FLEET_PREFERENCES_SUITE"]
                self.assertNotIn("sentinel", json.dumps(dict(os.environ)))
                seen = self.seen(child_env(home))
                self.assertNotIn("sentinel", json.dumps(seen))
                self.assertEqual((seen["FLEET_HOME"], seen["FLEET_TABLE"], seen["FLEET_PREFERENCES_SUITE"]),
                                 (home, table_for(home), suite))
            finally:
                tearDown()
            for name, value in self.LIVE.items():
                self.assertEqual(os.environ.get(name), value)

    def test_child_env_outside_a_module_drops_the_outer_suite_too(self):
        env = dict(os.environ, PYTHONPATH=str(TESTS / "fixtures"), **self.LIVE)
        seen = json.loads(run([sys.executable, "-c", "import json; from fleet_env import child_env; "
                               "print(json.dumps(child_env('/private-home')))"], env))
        self.assertNotIn("sentinel", json.dumps(seen))
        self.assertNotIn("FLEET_PREFERENCES_SUITE", seen)
        self.assertEqual(seen["FLEET_HOME"], "/private-home")


class TeardownTests(unittest.TestCase):
    def test_teardown_returns_every_fleet_key_to_its_state_before_the_module(self):
        outer = {"FLEET_OWNER_CHAT": None, "STEWARD_DATA_DIR": None, "ASK_INBOX": None,
                 "FLEET_SOMETHING_NEW": None, "FLEET_TMUX_SOCKET": "/sentinel/outer-socket"}
        with patch.dict(os.environ):
            for name, value in outer.items():
                os.environ.pop(name, None)
                if value is not None:
                    os.environ[name] = value
            before = dict(os.environ)
            setUp, tearDown = module_fixture()
            setUp()
            # The module adds keys of its own and changes a restored one.
            os.environ.update(FLEET_OWNER_CHAT="/tmp/module-chat", STEWARD_DATA_DIR="/tmp/module-data",
                              ASK_INBOX="/tmp/module-inbox", FLEET_SOMETHING_NEW="1",
                              FLEET_TMUX_SOCKET="/tmp/module-socket")
            tearDown()
            self.assertEqual(dict(os.environ), before)


class SmokeTests(unittest.TestCase):
    def test_source_smoke_starts_from_its_own_roster_only(self):
        text = SMOKE.read_text(encoding="utf-8")
        unset = text.index("unset FLEET_HOME FLEET_TABLE TMUX TMUX_PANE")
        trap = text.index("trap cleanup EXIT")
        self.assertLess(unset, trap)
        self.assertLess(unset, text.index('"$FLEET_TMUX_SH" up'))
        self.assertLess(trap, text.index('export FLEET_HOME="$TMP/home"'))
        self.assertLess(text.index('export FLEET_TABLE="$TMP/home/fleet-table.json"'), text.index("swift build"))
        cleanup = text[text.index("cleanup() {"):trap]
        self.assertIn('FLEET_HOME="$TMP/home" FLEET_TABLE="$TMP/home/fleet-table.json"', cleanup)


if __name__ == "__main__":
    unittest.main()
