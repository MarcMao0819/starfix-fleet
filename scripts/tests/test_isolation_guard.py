"""Test-instance delivery gate (isolation guard): one judge in scripts/lib/isolation_guard.py, the shell asks it.

Nothing here reaches a real terminal. iTerm and tmux senders are stand-ins that record a call, and the only
tmux server started is a private one whose socket sits inside the test's own temporary directory.
"""
import asyncio
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock
import uuid

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS / "lib"))
sys.path.insert(0, str(SCRIPTS))
import isolation_guard as guard  # noqa: E402

UID = os.getuid()
# Never created: a FLEET_HOME outside every temporary base, standing in for the live one.
LIVE_HOME = "/opt/starfix-isoguard-absent/fleet-data"
REAL_TMUX = f"/private/tmp/tmux-{UID}"
SHELL_GUARD = SCRIPTS / "lib" / "isolation_guard.sh"
SYSTEM_OSASCRIPT = "/usr/bin/osascript"
# Stands for an installed iterm2 package; only compared as a path, never read.
SITE_ITERM2 = "/Library/Python/3.9/site-packages/iterm2/__init__.py"
TMUX_BIN = shutil.which("tmux") or "/opt/homebrew/bin/tmux"


def clean_env(**values):
    """No inherited FLEET_*, TMUX or TMUX_TMPDIR: only what the case names."""
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LANG": "en_US.UTF-8",
           "HOME": values.pop("HOME", tempfile.gettempdir())}
    env.update(values)
    return env


def shell_is_test(env):
    proc = subprocess.run(["bash", "-c", 'source "$1"; fleet_is_test_instance', "guard", str(SHELL_GUARD)],
                          env=env, capture_output=True, text=True)
    return proc.returncode == 0


def shell_tmux_allows(env):
    proc = subprocess.run(["bash", "-c", 'source "$1"; fleet_tmux_guard probe target', "guard", str(SHELL_GUARD)],
                          env=env, capture_output=True, text=True)
    return proc.returncode == 0, proc.stderr


class Workspace(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="isog-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = self.tmp / "fh"
        self.home.mkdir()
        self.tmpdir = str(Path(tempfile.gettempdir()).resolve())
        self.calls = self.tmp / "calls"
        # Outside this test's private directory, so the gate treats them as the real programs; they only record.
        self.outside = Path(tempfile.mkdtemp(prefix="isog-real-")).resolve()
        self.addCleanup(shutil.rmtree, self.outside, True)
        self.real_bin, self.real_stub = self.stand_ins(self.outside)

    def stand_ins(self, directory):
        """A recording osascript and tmux in <directory>/bin, and an iterm2 module in <directory>/stub whose any
        use is recorded and ends the process, so even a broken gate never connects."""
        bin_dir, stub = directory / "bin", directory / "stub"
        bin_dir.mkdir()
        stub.mkdir()
        for name in ("osascript", "tmux"):
            fake = bin_dir / name
            fake.write_text(f'#!/bin/sh\necho "{name} $*" >> "{self.calls}"\nexit 0\n', encoding="utf-8")
            fake.chmod(0o755)
        (stub / "iterm2.py").write_text(
            f"def __getattr__(name):\n    open({str(self.calls)!r}, 'a').write('iterm2.' + name + '\\n')\n"
            "    raise SystemExit(9)\n", encoding="utf-8")
        return bin_dir, stub

    def env_for(self, **values):
        return clean_env(FLEET_HOME=str(self.home), TMPDIR=self.tmpdir, **values)


class JudgeTests(Workspace):
    def cases(self):
        link = self.tmp / "home-link"
        link.symlink_to(LIVE_HOME)
        tlink = self.tmp / "tmpdir-link"
        tlink.symlink_to(self.tmp)
        return {
            "live home, no flag": (clean_env(FLEET_HOME=LIVE_HOME, TMPDIR=self.tmpdir), False),
            "live home, flag set": (clean_env(FLEET_HOME=LIVE_HOME, TMPDIR=self.tmpdir, FLEET_TEST_ISOLATED="1"), True),
            "no FLEET_HOME": (clean_env(TMPDIR=self.tmpdir), False),
            "/tmp": (clean_env(FLEET_HOME="/tmp/isog-case/fh", TMPDIR=self.tmpdir), True),
            "/private/tmp": (clean_env(FLEET_HOME="/private/tmp/isog-case/fh", TMPDIR=self.tmpdir), True),
            "/private/var/folders": (clean_env(FLEET_HOME="/private/var/folders/ab/cd/T/isog/fh", TMPDIR=self.tmpdir), True),
            "/var/folders via symlink": (clean_env(FLEET_HOME="/var/folders/ab/cd/T/isog/fh", TMPDIR=self.tmpdir), True),
            "$TMPDIR outside fixed bases": (clean_env(FLEET_HOME="/opt/starfix-isoguard-absent/T/run/fh",
                                                      TMPDIR="/opt/starfix-isoguard-absent/T"), True),
            "$TMPDIR given through a symlink": (clean_env(FLEET_HOME=str(self.home), TMPDIR=str(tlink)), True),
            "temp-looking path that links to the live home": (clean_env(FLEET_HOME=str(link), TMPDIR=self.tmpdir), False),
        }

    def test_python_and_shell_judge_alike(self):
        for name, (env, expected) in self.cases().items():
            with self.subTest(name):
                self.assertEqual(guard.is_test_instance(env), expected)
                self.assertEqual(shell_is_test(env), expected)

    def test_live_home_without_flag_is_untouched(self):
        env = clean_env(FLEET_HOME=LIVE_HOME, TMPDIR=self.tmpdir, TMUX=f"{REAL_TMUX}/fleet,1,0")
        self.assertIsNone(guard.check_iterm("probe", "sid", env, osascript=SYSTEM_OSASCRIPT, iterm2=SITE_ITERM2))
        self.assertIsNone(guard.check_tmux("probe", "crew", guard.fleet_tmux_options(env), env))
        self.assertTrue(guard.roster_allowed(f"{LIVE_HOME}/fleet-table.json", "probe", env))
        self.assertTrue(shell_tmux_allows(env)[0])

    def test_private_root_is_never_a_temporary_base(self):
        self.assertEqual(guard.private_root(self.env_for()), str(self.tmp))
        self.assertIsNone(guard.private_root(clean_env(FLEET_HOME=self.tmpdir, TMPDIR=self.tmpdir)))
        self.assertIsNone(guard.private_root(clean_env(FLEET_HOME="/tmp", TMPDIR=self.tmpdir)))
        env = clean_env(FLEET_HOME="/tmp", TMPDIR=self.tmpdir)
        self.assertIsNotNone(guard.check_tmux("probe", "crew", ["-S", "/tmp/isog-anything/sock"], env))


class TmuxSocketTests(Workspace):
    def refused(self, options, **values):
        env = self.env_for(**values)
        return guard.check_tmux("probe", "crew", options, env) is not None

    def test_real_tmux_directory_is_refused_however_named(self):
        self.assertTrue(self.refused(["-S", f"{REAL_TMUX}/fleet"]))
        self.assertTrue(self.refused(["-S", f"/tmp/tmux-{UID}/default"]))
        self.assertTrue(self.refused(["-L", "fleet"]))
        self.assertTrue(self.refused([]))
        link = self.tmp / "sock-link"
        link.symlink_to(REAL_TMUX)
        self.assertTrue(self.refused(["-S", str(link / "fleet")]))

    def test_inherited_tmux_counts_like_a_real_client(self):
        self.assertEqual(guard.tmux_socket([], {"TMUX": f"{REAL_TMUX}/fleet,4242,0"}), f"{REAL_TMUX}/fleet")
        self.assertTrue(self.refused([], TMUX=f"{REAL_TMUX}/fleet,4242,0"))
        # -L wins over $TMUX, as in tmux itself.
        self.assertTrue(self.refused(["-L", "fleet"], TMUX=f"{self.tmp}/own.sock,1,0"))
        self.assertFalse(self.refused([], TMUX=f"{self.tmp}/own.sock,1,0"))

    def test_send_to_tmux_default_without_socket_or_tmux_tmpdir_is_the_live_fleet_socket(self):
        env = self.env_for()
        self.assertEqual(guard.fleet_tmux_options(env), ["-L", "fleet"])
        self.assertEqual(guard.tmux_socket(guard.fleet_tmux_options(env), env), f"/tmp/tmux-{UID}/fleet")
        self.assertIsNotNone(guard.check_tmux("probe", "crew", guard.fleet_tmux_options(env), env))
        allowed, stderr = shell_tmux_allows(env)
        self.assertFalse(allowed)
        self.assertIn(guard.BLOCKED, stderr)

    def test_own_sockets_are_allowed_others_are_not(self):
        self.assertFalse(self.refused(["-S", str(self.tmp / "s.sock")]))
        self.assertFalse(self.refused(["-S", str(self.home / "s.sock")]))
        self.assertFalse(self.refused(["-L", "fleet"], TMUX_TMPDIR=str(self.tmp / "x")))
        other = Path(tempfile.mkdtemp(prefix="isog-other-")).resolve()
        self.addCleanup(shutil.rmtree, other, True)
        self.assertTrue(self.refused(["-S", str(other / "s.sock")]))
        self.assertTrue(self.refused(["-S", str(Path(self.tmpdir) / "s.sock")]))

    def test_shell_and_python_agree_on_the_fleet_socket(self):
        cases = [{}, {"FLEET_TMUX_SOCKET": str(self.tmp / "s.sock")}, {"FLEET_TMUX_SOCKET": f"{REAL_TMUX}/fleet"},
                 {"TMUX_TMPDIR": str(self.tmp / "x")}, {"TMUX": f"{REAL_TMUX}/fleet,1,0"}]
        for values in cases:
            for flag in ({}, {"FLEET_TEST_ISOLATED": "1"}):
                env = self.env_for(**values, **flag)
                with self.subTest(values=values, flag=flag):
                    python = guard.check_tmux("probe", "target", guard.fleet_tmux_options(env), env) is None
                    self.assertEqual(shell_tmux_allows(env)[0], python)


class ShellExitTests(Workspace):
    """The two shell senders refuse before any terminal is touched; the stand-in senders record calls."""

    def setUp(self):
        super().setUp()
        self.bin, self.stub = self.real_bin, self.real_stub

    def run_script(self, script, *args, **values):
        env = self.env_for(PATH=f"{self.bin}:{os.environ.get('PATH', '/usr/bin:/bin')}", FLEET_SEND_WAIT="1",
                            FLEET_TMUX=str(self.bin / "tmux"), PYTHONPATH=str(self.stub), **values)
        return subprocess.run(["bash", str(SCRIPTS / script), *args], env=env, capture_output=True, text=True,
                              timeout=60)

    def test_send_to_session_refuses_a_live_secretary_window(self):
        proc = self.run_script("send-to-session.sh", "--verbatim", "--queue-ok",
                               "ISOGUARD-FAKE-SECRETARY-SESSION", "测试回归 ISO-GUARD", "ISO-GUARD")
        self.assertEqual(proc.returncode, 4, proc.stdout + proc.stderr)
        self.assertTrue(proc.stdout.startswith(guard.BLOCKED), proc.stdout)
        self.assertIn(f"{guard.BLOCKED} exit=send-to-session.sh", proc.stderr)
        self.assertFalse(self.calls.exists(), "osascript or the iTerm API was called")

    def test_send_to_tmux_refuses_the_inherited_and_default_live_socket(self):
        for values in ({"TMUX": f"{REAL_TMUX}/fleet,4242,0"}, {}, {"FLEET_TMUX_SOCKET": f"{REAL_TMUX}/default"}):
            with self.subTest(values=values):
                proc = self.run_script("send-to-tmux.sh", "--queue-ok", "--", "crew", "测试回归 ISO-GUARD",
                                       "ISO-GUARD", **values)
                self.assertEqual(proc.returncode, 4, proc.stdout + proc.stderr)
                self.assertTrue(proc.stdout.startswith(guard.BLOCKED), proc.stdout)
                self.assertFalse(self.calls.exists(), "tmux was called")

    def test_default_fleet_socket_is_refused_before_the_sender_lock(self):
        proc = self.run_script("send-to-tmux.sh", "--", "crew", "隔离试句", "隔离", FLEET_TEST_ISOLATED="1")
        self.assertEqual(proc.returncode, 4, proc.stdout + proc.stderr)
        self.assertIn(f"{guard.BLOCKED} exit=send-to-tmux.sh", proc.stderr)
        self.assertIn(str(Path(f"/tmp/tmux-{UID}/fleet").resolve()), proc.stderr)
        self.assertFalse((self.home / ".send-drafts").exists(), "the sender lock was reached")
        self.assertFalse(self.calls.exists(), "tmux was called")

    def test_iterm_channel_never_connects_in_a_test_instance(self):
        env = self.env_for(PYTHONPATH=str(self.stub))
        proc = subprocess.run([sys.executable, "-B", str(SCRIPTS / "lib" / "iterm_channel.py"), "SESSION"],
                              env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 4, proc.stderr)
        self.assertIn(f"{guard.BLOCKED} exit=iterm_channel.py", proc.stderr)
        self.assertFalse(self.calls.exists(), "iTerm API was entered")

    def test_own_stand_ins_pass_the_gate(self):
        self.bin, self.stub = self.stand_ins(self.tmp)
        proc = self.run_script("send-to-session.sh", "--verbatim", "--queue-ok",
                               "ISOGUARD-FAKE-SECRETARY-SESSION", "测试回归 ISO-GUARD", "ISO-GUARD")
        self.assertNotIn(guard.BLOCKED, proc.stdout + proc.stderr)
        self.assertIn("osascript ", self.calls.read_text())
        proc = subprocess.run([sys.executable, "-B", str(SCRIPTS / "lib" / "iterm_channel.py"), "SESSION"],
                              env=self.env_for(PYTHONPATH=str(self.stub)), capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 9, proc.stderr)  # entered the stand-in module, not iTerm
        self.assertNotIn(guard.BLOCKED, proc.stderr)


@unittest.skipUnless(os.access(TMUX_BIN, os.X_OK), "tmux not installed")
class PrivateTmuxTests(Workspace):
    """A test instance still delivers to the tmux it started itself, socket inside its own directory."""

    def test_literal_tilde_socket_is_judged_and_used_from_the_working_directory(self):
        shell_home = self.tmp / "home"
        shell_home.mkdir()
        outside_cwd = self.outside / "cwd"
        outside_cwd.mkdir()
        (outside_cwd / "~").mkdir()
        home_socket = shell_home / "route.sock"
        outside_socket = outside_cwd / "~" / "route.sock"
        client = self.real_bin / "tmux"
        client.write_text(
            f'#!/bin/sh\nprintf "%s\\n" "$2" >> "{self.calls}"\nexit 1\n', encoding="utf-8")
        env = self.env_for(HOME=str(shell_home), FLEET_TEST_ISOLATED="1", FLEET_TMUX=str(client),
                           FLEET_TMUX_SOCKET="~/route.sock")
        sender = ["bash", str(SCRIPTS / "send-to-tmux.sh"), "--", "crew", "synthetic-probe", "probe"]
        blocked = subprocess.run(sender, env=env, cwd=outside_cwd, capture_output=True, text=True, timeout=15)
        with self.subTest(socket=outside_socket):
            self.assertEqual(blocked.returncode, 4, blocked.stdout + blocked.stderr)
            self.assertIn(guard.BLOCKED, blocked.stderr)
            self.assertFalse(self.calls.exists())

        own_cwd = self.tmp / "cwd"
        own_cwd.mkdir()
        (own_cwd / "~").mkdir()
        self.calls.unlink(missing_ok=True)
        allowed = subprocess.run(sender, env=env, cwd=own_cwd, capture_output=True, text=True, timeout=15)
        self.assertNotIn(guard.BLOCKED, allowed.stderr)
        self.assertEqual(self.calls.read_text().splitlines(), [str(own_cwd / "~" / "route.sock")])
        self.assertFalse(home_socket.exists())

    def test_send_to_tmux_delivers_to_a_private_server(self):
        sock = self.tmp / "t.sock"
        env = self.env_for(FLEET_TEST_ISOLATED="1", FLEET_TMUX=TMUX_BIN, FLEET_TMUX_SOCKET=str(sock),
                            FLEET_SEND_WAIT="8")
        subprocess.run([TMUX_BIN, "-S", str(sock), "-f", "/dev/null", "new-session", "-d", "-x", "120", "-y", "30",
                        "-s", "crew", sys.executable, "-u", str(SCRIPTS / "tmux" / "demo-agent.py")],
                       env=env, check=True, capture_output=True)
        self.addCleanup(subprocess.run, [TMUX_BIN, "-S", str(sock), "kill-server"], env=env, capture_output=True)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            screen = subprocess.run([TMUX_BIN, "-S", str(sock), "capture-pane", "-p", "-t", "=crew:"],
                                    env=env, capture_output=True, text=True).stdout
            if "❯" in screen:
                break
            time.sleep(0.05)
        proc = subprocess.run(["bash", str(SCRIPTS / "send-to-tmux.sh"), "--", "crew",
                               "私有会话照常送达 ISO-GUARD-OWN", "ISO-GUARD-OWN"],
                              env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(proc.stdout.split()[0], "DELIVERED", proc.stdout)
        self.assertNotIn(guard.BLOCKED, proc.stderr)


class ITermAllowListTests(Workspace):
    """RSMOKE item 6: the demo instance may type into the one iTerm session it registered and allow-listed.
    The live roster is a stand-in file here; the real one is never read."""

    def setUp(self):
        super().setUp()
        self.sid = str(uuid.uuid5(uuid.NAMESPACE_URL, "isoguard-allow-target"))
        self.other = str(uuid.uuid5(uuid.NAMESPACE_URL, "isoguard-other-target"))
        live = self.tmp / "live"
        live.mkdir()
        self.live = live / "fleet-table.json"
        self.live.write_text(json.dumps({"secretary": {"backend": "iterm", "iterm": "w0t0p0:" + self.other}}),
                             encoding="utf-8")
        patcher = mock.patch.object(guard, "LIVE_ROSTER", str(self.live))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.register(self.sid)

    def register(self, *sids, backend="iterm"):
        rows = {f"rsmoke-{index}": {"backend": backend, "iterm": "w0t0p0:" + sid} for index, sid in enumerate(sids)}
        (self.home / "fleet-table.json").write_text(json.dumps(rows), encoding="utf-8")

    def check(self, allow, target):
        env = self.env_for(FLEET_TEST_ITERM_ALLOW=allow) if allow is not None else self.env_for()
        with contextlib.redirect_stderr(io.StringIO()):
            return guard.check_iterm("probe", target, env, osascript=SYSTEM_OSASCRIPT, iterm2=SITE_ITERM2)

    def test_the_registered_session_and_only_it_is_allowed(self):
        self.assertIsNone(self.check(self.sid, "w0t0p0:" + self.sid))
        self.assertIsNone(self.check("w9t9p9:" + self.sid.upper(), self.sid))
        self.assertIsNotNone(self.check(self.sid, "w0t0p0:" + self.other))
        self.assertIsNotNone(self.check(self.sid, "iTerm"))
        self.assertIsNotNone(self.check(None, self.sid))

    def test_session_missing_from_the_own_roster_is_refused(self):
        self.register(self.other)
        self.assertIsNotNone(self.check(self.sid, self.sid))
        self.register(self.sid, backend="tmux")
        self.assertIsNotNone(self.check(self.sid, self.sid))
        (self.home / "fleet-table.json").unlink()
        outside = Path(tempfile.mkdtemp(prefix="isog-elsewhere-")).resolve()
        self.addCleanup(shutil.rmtree, outside, True)
        (outside / "fleet-table.json").write_text(json.dumps({"t": {"backend": "iterm", "iterm": self.sid}}))
        env = self.env_for(FLEET_TEST_ITERM_ALLOW=self.sid, FLEET_TABLE=str(outside / "fleet-table.json"))
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertIsNotNone(guard.check_iterm("probe", self.sid, env, osascript=SYSTEM_OSASCRIPT,
                                                   iterm2=SITE_ITERM2))

    def test_session_named_in_the_live_roster_is_refused(self):
        self.register(self.sid, self.other)
        self.assertIsNotNone(self.check(self.other, self.other))
        self.assertIsNone(self.check(self.sid, self.sid))

    def test_symlink_to_another_instances_roster_cannot_register_the_demo_session(self):
        own = self.home / "fleet-table.json"
        external = self.outside / "fleet-table.json"
        own.rename(external)
        own.symlink_to(external)
        with mock.patch.object(guard, "_live_roster_names", return_value=False) as check_live:
            self.assertIsNotNone(self.check(self.sid, self.sid))
            check_live.assert_not_called()

    def test_live_roster_matches_literal_and_json_escaped_session_ids(self):
        literal = json.dumps({"secretary": {"iterm": "w1t2p3:" + self.sid.upper()}})
        escaped = literal.replace(self.sid.upper(), fr"\u{ord(self.sid[0].upper()):04x}" + self.sid[1:].upper())
        self.assertNotEqual(literal, escaped)
        self.assertEqual(json.loads(literal), json.loads(escaped))
        for roster in (literal, escaped):
            self.live.write_text(roster, encoding="utf-8")
            with self.subTest(escaped=roster == escaped):
                self.assertIsNotNone(self.check(self.sid, self.sid))

    def test_unreadable_live_roster_refuses_and_a_missing_one_is_empty(self):
        self.live.write_text("{not json", encoding="utf-8")
        self.assertIsNotNone(self.check(self.sid, self.sid))
        self.live.unlink()
        self.live.mkdir()
        self.assertIsNotNone(self.check(self.sid, self.sid))
        self.live.rmdir()
        self.assertIsNone(self.check(self.sid, self.sid))

    def test_anything_but_exactly_one_session_id_counts_as_unset(self):
        for allow in ("", " ", f"{self.sid},{self.other}", f"{self.sid} {self.other}", self.sid[:-1], "iTerm"):
            with self.subTest(allow=allow):
                self.assertIsNotNone(self.check(allow, self.sid))

    def test_live_home_ignores_the_list(self):
        env = clean_env(FLEET_HOME=LIVE_HOME, TMPDIR=self.tmpdir)
        self.assertIsNone(guard.check_iterm("probe", self.other, env, osascript=SYSTEM_OSASCRIPT, iterm2=SITE_ITERM2))


class RsmokeLauncherTests(Workspace):
    """apps/mac/scripts/rsmoke-app.sh hands the allow-list only to the app it starts, and only when it holds.
    Every case here is refused before the live roster would be read."""

    def setUp(self):
        super().setUp()
        self.app = self.tmp / "Starfix.app"
        binary = self.app / "Contents" / "MacOS" / "FleetApp"
        binary.parent.mkdir(parents=True)
        binary.write_text('#!/bin/bash\necho "ALLOW=${FLEET_TEST_ITERM_ALLOW:-<unset>} TABLE=$FLEET_TABLE '
                          'TMUX=${TMUX:-<unset>}"\n', encoding="utf-8")
        binary.chmod(0o755)
        self.sid = str(uuid.uuid5(uuid.NAMESPACE_URL, "isoguard-launcher-target"))

    def launch(self, *args, **values):
        env = self.env_for(FLEET_PREFERENCES_SUITE="RSMOKE-isoguard", TMUX="/private/tmp/tmux-0/fleet,1,0",
                           FLEET_TEST_ITERM_ALLOW=self.sid, FLEET_TABLE="/opt/starfix-isoguard-absent/t.json")
        env.update(values)
        return subprocess.run(["bash", str(SCRIPTS.parent / "apps" / "mac" / "scripts" / "rsmoke-app.sh"),
                               str(self.app), *args], env=env, capture_output=True, text=True, timeout=30)

    def test_without_a_target_the_app_gets_no_allow_list(self):
        proc = self.launch()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn(f"ALLOW=<unset> TABLE={self.home}/fleet-table.json TMUX=<unset>", proc.stdout)

    def test_unregistered_target_does_not_start_the_app(self):
        proc = self.launch(self.sid)
        self.assertEqual(proc.returncode, 2)
        self.assertNotIn("ALLOW=", proc.stdout)
        self.assertIn(f"{guard.BLOCKED} exit=rsmoke-app.sh", proc.stderr)

    def test_only_a_temporary_demo_home_and_suite_start(self):
        for values in ({"FLEET_HOME": LIVE_HOME, "FLEET_TEST_ISOLATED": "1"},
                       {"FLEET_PREFERENCES_SUITE": "org.multi-agent-commander.fleet"}):
            with self.subTest(values=values):
                proc = self.launch(**values)
                self.assertEqual(proc.returncode, 2)
                self.assertNotIn("ALLOW=", proc.stdout)


class StandInTests(Workspace):
    """A test instance types into iTerm only through its own stand-ins, judged on the osascript and the iterm2
    module the sender really runs; a hard-coded or linked-out system path never qualifies."""

    def setUp(self):
        super().setUp()
        self.own_bin, self.own_stub = self.stand_ins(self.tmp)
        self.env = self.env_for()

    def verdict(self, osascript, iterm2, env=None):
        with contextlib.redirect_stderr(io.StringIO()):
            return guard.check_iterm("probe", "sid", env or self.env, osascript=osascript, iterm2=iterm2) is None

    def test_real_osascript_is_refused(self):
        for osascript in (SYSTEM_OSASCRIPT, str(self.real_bin / "osascript"), "", "osascript"):
            with self.subTest(osascript=osascript):
                self.assertFalse(self.verdict(osascript, None))

    def test_hard_coded_system_osascript_is_refused_with_a_stand_in_on_path(self):
        env = dict(self.env, PATH=f"{self.own_bin}:/usr/bin:/bin")
        self.assertFalse(self.verdict(SYSTEM_OSASCRIPT, None, env))
        from sessions import gemini_send
        task = self.tmp / "task.md"
        task.write_text("x", encoding="utf-8")
        with mock.patch.dict(os.environ, env, clear=True), contextlib.redirect_stderr(io.StringIO()), \
                mock.patch.object(gemini_send.subprocess, "run", side_effect=AssertionError("osascript started")), \
                self.assertRaisesRegex(RuntimeError, f"^{guard.BLOCKED} exit=gemini_send.send_file"):
            gemini_send.send_file(task)

    def test_real_iterm2_is_refused(self):
        self.assertFalse(self.verdict(None, SITE_ITERM2))
        self.assertFalse(self.verdict(str(self.own_bin / "osascript"), SITE_ITERM2))
        self.assertFalse(self.verdict(None, ""))  # loaded, but not from a file
        origin = guard.iterm2_origin_in(sys.executable, dict(self.env, PYTHONPATH=str(self.real_stub)))
        self.assertEqual(origin, str(self.real_stub / "iterm2.py"))
        self.assertFalse(self.verdict(None, origin))

    def test_all_stand_ins_pass_and_a_link_out_does_not(self):
        origin = guard.iterm2_origin_in(sys.executable, dict(self.env, PYTHONPATH=str(self.own_stub)))
        self.assertEqual(origin, str(self.own_stub / "iterm2.py"))
        self.assertTrue(self.verdict(str(self.own_bin / "osascript"), origin))
        self.assertTrue(self.verdict(None, origin))
        self.assertTrue(self.verdict(str(self.own_bin / "osascript"), None))
        link = self.tmp / "osascript-link"
        link.symlink_to(SYSTEM_OSASCRIPT)
        self.assertFalse(self.verdict(str(link), None))

    def test_python_and_shell_judge_stand_ins_alike(self):
        python3 = shutil.which("python3", path=self.env["PATH"])
        own = str(self.own_bin / "osascript")
        for osascript in (own, SYSTEM_OSASCRIPT, str(self.real_bin / "osascript"), ""):
            for stub in (self.own_stub, self.real_stub):
                with self.subTest(osascript=osascript, stub=str(stub)):
                    env = dict(self.env, PYTHONPATH=str(stub))
                    python = self.verdict(osascript, guard.iterm2_origin_in(python3, env), env)
                    shell = subprocess.run(["bash", "-c", 'source "$1"; fleet_isolation_guard iterm probe sid "$2"',
                                            "guard", str(SHELL_GUARD), osascript],
                                           env=env, capture_output=True, text=True).returncode == 0
                    self.assertEqual(python, shell)
                    self.assertEqual(python, osascript == own and stub == self.own_stub)


class TmuxRosterTests(Workspace):
    """fleet-tmux.sh lists members through tmux/lib.sh fleet_rows: an inherited FLEET_TABLE outside the test
    instance's private directory counts as unset, so up, ls and stop never see the live roster's sessions."""

    def setUp(self):
        super().setUp()
        outside = Path(tempfile.mkdtemp(prefix="isog-live-")).resolve()
        self.addCleanup(shutil.rmtree, outside, True)
        self.live_table = outside / "fleet-table.json"
        self.live_table.write_text(json.dumps({
            key: {"name": key, "role": "crew", "backend": "tmux", "session": f"{key}-live-session", "cmd": "true",
                  "cwd": str(outside)}
            for key in ("isog-crew-a", "isog-crew-b")}), encoding="utf-8")
        self.log = self.tmp / "tmux-calls"
        self.fake_tmux = self.tmp / "fake-tmux"
        self.fake_tmux.write_text(f'#!/bin/bash\nprintf "%s\\n" "$*" >> "{self.log}"\n'
                                  'echo "no server running on $2" >&2\nexit 1\n', encoding="utf-8")
        self.fake_tmux.chmod(0o755)

    def fleet_tmux(self, env, *args):
        return subprocess.run(["bash", str(SCRIPTS / "tmux" / "fleet-tmux.sh"), *args], env=env,
                              capture_output=True, text=True, timeout=60)

    def env_with(self, **values):
        return clean_env(FLEET_TABLE=str(self.live_table), FLEET_TMUX=str(self.fake_tmux),
                         FLEET_TMUX_SOCKET=str(self.tmp / "tmux.sock"), TMPDIR=self.tmpdir, **values)

    def test_inherited_live_roster_lists_no_sessions(self):
        env = self.env_with(FLEET_HOME=str(self.home))
        for args in (["up"], ["ls"], ["stop", "isog-crew-a"]):
            with self.subTest(args=args):
                proc = self.fleet_tmux(env, *args)
                self.assertNotIn("isog-crew", proc.stdout)
                self.assertIn(f"{guard.BLOCKED} exit=tmux/lib.sh.fleet_rows target={self.live_table}", proc.stderr)
        self.assertEqual(self.fleet_tmux(env, "up").stdout, "NO_TMUX_ROWS\n")
        calls = self.log.read_text() if self.log.exists() else ""
        self.assertNotIn("live-session", calls)
        self.assertNotIn("new-session", calls)
        self.assertNotIn("kill", calls)

    def test_live_home_still_reads_its_configured_roster(self):
        proc = self.fleet_tmux(self.env_with(FLEET_HOME=LIVE_HOME), "ls")
        self.assertEqual(proc.stdout, "isog-crew-a\tdead\nisog-crew-b\tdead\n", proc.stderr)
        self.assertNotIn(guard.BLOCKED, proc.stderr)
        self.assertIn("isog-crew-a-live-session", self.log.read_text())


class PythonExitTests(Workspace):
    """Each Python exit that types into a terminal refuses in a test instance before its sender runs."""

    def setUp(self):
        super().setUp()
        # What a delivery would really reach: an iterm2 outside the private directory (imported here, or by a child
        # interpreter through PYTHONPATH) and desktop channels outside it too.
        patcher = mock.patch.dict(os.environ, self.env_for(
            FLEET_TEST_ISOLATED="1", PYTHONPATH=str(self.real_stub), CODEX_HOME=str(self.outside / "codex"),
            STARFIX_MCP_DIR=str(self.outside / "mcp")), clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        module = type(sys)("iterm2")
        module.__file__ = str(self.real_stub / "iterm2.py")
        modules = mock.patch.dict(sys.modules, {"iterm2": module})
        modules.start()
        self.addCleanup(modules.stop)

    def test_recall_refuses_before_touching_the_terminal(self):
        import fleet_recall
        ident = fleet_recall.record(self.home, "iterm", "w0t0p0:ISOGUARD-FAKE-SECRETARY-SESSION", "claude",
                                    "撤回目标 ISO-GUARD", "test", "isog-recall", status="queued")
        with mock.patch.object(fleet_recall, "run_terminal", side_effect=AssertionError("terminal touched")):
            status, detail = fleet_recall.recall(self.home, ident)
        self.assertEqual(status, fleet_recall.FAILED)
        self.assertTrue(detail.startswith(guard.BLOCKED), detail)

    def test_import_control_and_trust_key_refuse(self):
        spec = importlib.util.spec_from_file_location("fleet_import_isog", SCRIPTS / "fleet-import.py")
        tools = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(tools)
        session = mock.Mock()
        control = mock.Mock(session=mock.Mock(return_value=session))
        with self.assertRaisesRegex(tools.ImportErrorDetail, guard.BLOCKED):
            asyncio.run(tools.ITermControl.send(control, "SID", "x"))
        session.async_send_text.assert_not_called()
        tmux = tools.Tmux()
        with mock.patch.object(tools.Tmux, "call", side_effect=AssertionError("tmux called")):
            with self.assertRaisesRegex(tools.ImportErrorDetail, guard.BLOCKED):
                tmux.send_trust_key("$1", "%1", "a" * 32, "Enter")

    def test_cursor_restart_refuses_both_terminals(self):
        from steward import cursor_restart
        with mock.patch.object(cursor_restart, "rotate", side_effect=AssertionError("terminal bound")), \
                mock.patch.object(cursor_restart.subprocess, "run", side_effect=AssertionError("iTerm helper started")):
            for row in ({"backend": "tmux", "session": "crew"}, {"backend": "iterm", "iterm": "SID"}):
                with self.subTest(row=row):
                    self.assertEqual(cursor_restart.restart(self.home, "crew", row, "old", None), guard.BLOCKED)

    def test_cursor_restart_in_a_live_instance_starts_no_probe(self):
        from steward import cursor_restart
        reply = subprocess.CompletedProcess([], 0, json.dumps({"result": "CURSOR_CREATE_TIMEOUT"}))
        with mock.patch.dict(os.environ, clean_env(FLEET_HOME=LIVE_HOME), clear=True), \
                mock.patch.object(cursor_restart.isolation_guard, "iterm2_origin_in",
                                  side_effect=AssertionError("probe started in a live instance")), \
                mock.patch.object(cursor_restart.subprocess, "run", return_value=reply):
            self.assertEqual(cursor_restart.restart(LIVE_HOME, "seat", {"backend": "iterm", "iterm": "SID"}, "old", None),
                             "CURSOR_CREATE_TIMEOUT")

    def test_desktop_dispatch_refuses_before_the_transport(self):
        from sessions import codex_desktop, desktops, gemini_desktop
        for vendor, adapter in (("codex", codex_desktop), ("gemini", gemini_desktop)):
            with self.subTest(vendor=vendor), \
                    mock.patch.object(adapter, "send", side_effect=AssertionError("desktop transport used")), \
                    self.assertRaisesRegex(ValueError, f"^{guard.BLOCKED} exit=desktops.dispatch target={vendor}:"):
                desktops.dispatch(self.home, vendor, "ISOGUARD-FAKE-DESKTOP-SESSION", "x", "isog-req", True)

    def test_desktop_dispatch_judges_the_root_it_delivers_for(self):
        from sessions import codex_desktop, desktops
        # No TMPDIR here, so the private directory is the first one below /private/tmp: keep the socket off it.
        with mock.patch.dict(os.environ, clean_env(FLEET_HOME=LIVE_HOME, CODEX_HOME=f"{LIVE_HOME}/codex"), clear=True), \
                mock.patch.object(codex_desktop, "send", side_effect=AssertionError("desktop transport used")), \
                contextlib.redirect_stderr(io.StringIO()), self.assertRaisesRegex(ValueError, f"^{guard.BLOCKED}"):
            desktops.dispatch(self.home, "codex", "ISOGUARD-FAKE-DESKTOP-SESSION", "x", "isog-req", True)

    def test_send_desktop_script_exits_with_the_gate_code(self):
        env = self.env_for(FLEET_TEST_ISOLATED="1", CODEX_HOME=str(self.outside / "codex"),
                           STARFIX_MCP_DIR=str(self.outside / "mcp"), PYTHONPATH=str(SCRIPTS))
        for vendor in ("codex", "gemini"):
            with self.subTest(vendor=vendor):
                proc = subprocess.run([sys.executable, "-B", str(SCRIPTS / "send-desktop.py"), vendor,
                                       "ISOGUARD-FAKE-DESKTOP-SESSION", "x", "isog-req"],
                                      env=env, capture_output=True, text=True, timeout=30)
                self.assertEqual(proc.returncode, 4, proc.stderr)
                self.assertTrue(proc.stderr.startswith(f"{guard.BLOCKED} exit=desktops.dispatch"), proc.stderr)
                self.assertNotIn("FAILED", proc.stderr)
        self.assertFalse((self.outside / "codex").exists())
        self.assertFalse((self.outside / "mcp").exists())

    def test_desktop_stand_in_channels_pass_and_an_outside_roster_is_ignored(self):
        from sessions import codex_desktop, desktops, gemini_desktop
        roster = self.outside / "fleet-table.json"
        roster.write_text(json.dumps({"c": {"backend": "codex-desktop", "agent_session": "ISOGUARD-FAKE-DESKTOP-SESSION",
                                            "execution_location": "cloud"}}), encoding="utf-8")
        with mock.patch.dict(os.environ, CODEX_HOME=str(self.tmp / "codex"), STARFIX_MCP_DIR=str(self.tmp / "mcp"),
                             FLEET_TABLE=str(roster)), contextlib.redirect_stderr(io.StringIO()) as stderr:
            for vendor, adapter in (("codex", codex_desktop), ("gemini", gemini_desktop)):
                with self.subTest(vendor=vendor), mock.patch.object(adapter, "send", return_value="queued") as send:
                    self.assertEqual(desktops.dispatch(self.home, vendor, "ISOGUARD-FAKE-DESKTOP-SESSION", "x",
                                                       f"isoguard-{vendor}"),
                                     "queued")
                    self.assertEqual(send.call_args.kwargs["location"], "unknown")
        self.assertIn(f"{guard.BLOCKED} exit=desktops.dispatch target={roster}", stderr.getvalue())

    def test_gemini_keystroke_sender_refuses_before_osascript(self):
        from sessions import gemini_send
        task = self.tmp / "task.md"
        task.write_text("x", encoding="utf-8")
        with mock.patch.object(gemini_send.subprocess, "run", side_effect=AssertionError("osascript started")):
            with self.assertRaisesRegex(RuntimeError, f"^{guard.BLOCKED} exit=gemini_send.send_file"):
                gemini_send.send_file(task)
            with contextlib.redirect_stderr(io.StringIO()) as stderr:
                self.assertEqual(gemini_send.main([str(task)]), 4)
        self.assertTrue(stderr.getvalue().startswith(f"{guard.BLOCKED} exit=gemini_send.send_file"))
        self.assertNotIn("FAILED", stderr.getvalue())

    def test_wezterm_send_text_refuses_before_the_cli(self):
        sys.path.insert(0, str(SCRIPTS / "fleet-board"))
        import wezterm_backend
        with mock.patch.object(wezterm_backend.subprocess, "run", side_effect=AssertionError("wezterm started")):
            for args, text in ((["send-text", "--pane-id", "7"], "x"),
                               (["send-text", "--pane-id", "7", "--no-paste", "--", "\r"], None)):
                with self.subTest(args=args), \
                        self.assertRaisesRegex(OSError, f"^{guard.BLOCKED} exit=wezterm_backend.run_cli"):
                    wezterm_backend.run_cli(args, text)


if __name__ == "__main__":
    unittest.main()
