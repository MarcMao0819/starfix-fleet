"""FLEET_ASK_INBOX is honoured only when it resolves under FLEET_HOME: the apply loop never consumes
another fleet's inbox, and the ask panel never appends an answer to it."""
import contextlib
import io
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.append(str(SCRIPTS / "tests" / "fixtures"))
sys.path.append(str(SCRIPTS))
import override_probes  # noqa: E402
from steward import _fleet_paths  # noqa: E402
APPLY = SCRIPTS / "ask-inbox-apply.sh"
PANEL = SCRIPTS / "askpanel" / "main.swift"
ANSWER = '{"qid":"Q-iso","answer":"A"}\n'


def private_env(home, **extra):
    return {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": os.environ.get("HOME", str(home)),
            "TMPDIR": os.environ.get("TMPDIR", "/tmp"), "LANG": "en_US.UTF-8",
            "FLEET_HOME": str(home), **extra}


class Roots:
    """A fleet root and a sibling fleet root, plus the three ways out of the root the review found."""

    def __init__(self, test):
        tmp = tempfile.TemporaryDirectory()
        test.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name) / "fleet"
        self.other = Path(tmp.name) / "fleet-other"
        (self.other / "sub").mkdir(parents=True)
        self.home.mkdir()
        self.foreign = self.other / "ask-inbox.jsonl"
        self.foreign.write_text("old\n")
        (self.home / "link.jsonl").symlink_to(self.foreign)
        (self.home / "alias").symlink_to(self.other / "sub")
        self.dangling = self.other / "new.jsonl"
        (self.home / "dangling.jsonl").symlink_to(self.dangling)

    def loops(self):
        """(label, FLEET_ASK_INBOX) that cannot be resolved component by component: symlink loops, also
        followed by a '..' that must not be folded away first, and a '..' after a missing directory."""
        for name, target in (("loop.jsonl", "loop.jsonl"), ("loopdir", "loopdir"), ("ping", "pong"), ("pong", "ping")):
            (self.home / name).symlink_to(self.home / target)
        return (("file-loop", self.home / "loop.jsonl"), ("dir-loop", self.home / "loopdir" / "inbox.jsonl"),
                ("dir-loop-dotdot", f"{self.home}/loopdir/../custom.jsonl"),
                ("mutual-dotdot", f"{self.home}/ping/../custom.jsonl"),
                ("missing-dotdot", f"{self.home}/missing/../custom.jsonl"))

    def case_alias(self, test):
        """The root spelled in upper case, on a case-insensitive volume (the macOS default)."""
        alias = self.home.parent / self.home.name.upper()
        if not alias.exists() or not os.path.samefile(alias, self.home):
            test.skipTest("volume is case-sensitive")
        return alias

    def escapes(self):
        """(label, FLEET_HOME, FLEET_ASK_INBOX, the file outside the root it really names)."""
        return (("sibling", self.home, self.foreign, self.foreign),
                ("file-symlink", self.home, self.home / "link.jsonl", self.foreign),
                ("alias-dotdot", self.home, f"{self.home}/alias/../ask-inbox.jsonl", self.foreign),
                ("dangling-symlink", self.home, self.home / "dangling.jsonl", self.dangling),
                ("missing-root", self.home.parent / "not-yet", self.foreign, self.foreign))


@contextlib.contextmanager
def apply_loop(home, override, **extra):
    """The real apply loop following FLEET_ASK_INBOX=override. Yields an object whose `lines` fill with its
    output while it runs; `err` holds its stderr once the loop has been stopped."""
    proc = subprocess.Popen(["/bin/bash", str(APPLY)], env=private_env(home, FLEET_ASK_INBOX=str(override), **extra),
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True,
                            cwd=Path(home).parent)
    loop = types.SimpleNamespace(lines=[], err="")
    reader = threading.Thread(target=lambda: loop.lines.extend(proc.stdout), daemon=True)
    reader.start()
    try:
        time.sleep(1.5)  # tail -n0 -F must be following before anything is appended
        yield loop
    finally:
        os.killpg(proc.pid, signal.SIGTERM)
        proc.wait(timeout=10)
        reader.join(timeout=5)
        proc.stdout.close()
        with proc.stderr:
            loop.err = proc.stderr.read()


def wait_for(lines, needles, seconds=15):
    """Wait until any of `needles` shows in `lines`, then one more second for anything that follows."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline and not any(n in l for l in lines for n in needles):
        time.sleep(0.1)
    time.sleep(1)


class ApplyLoopTests(unittest.TestCase):
    def watch(self, home, override, foreign, **extra):
        """Start the loop, append one answer to `foreign` and one to the default inbox, return output."""
        default = Path(home) / "ask-inbox.jsonl"
        if Path(home).is_dir():
            default.touch()
        with apply_loop(home, override, **extra) as loop:
            with open(foreign, "a") as handle:
                handle.write(ANSWER.replace("Q-iso", "Q-other"))
            if Path(home).is_dir():
                with open(default, "a") as handle:
                    handle.write(ANSWER.replace("Q-iso", "Q-home"))
            wait_for(loop.lines, ("Q-home", "Q-other"), 15 if Path(home).is_dir() else 3)
        return "".join(loop.lines), loop.err

    def test_inbox_outside_the_root_is_not_read(self):
        roots = Roots(self)
        for label, home, override, target in roots.escapes():
            with self.subTest(case=label):
                out, err = self.watch(home, override, target)
                self.assertNotIn("Q-other", out)
                if Path(home).is_dir():
                    self.assertIn("Q-home", out)
                self.assertIn("FLEET_ASK_INBOX", err)

    def test_inbox_through_a_symlink_loop_falls_back_to_the_default(self):
        roots = Roots(self)
        for label, override in roots.loops():
            with self.subTest(case=label):
                out, err = self.watch(roots.home, override, roots.other / "unused.jsonl")
                self.assertIn("Q-home", out)
                self.assertIn("FLEET_ASK_INBOX", err)
                self.assertFalse(os.path.lexists(roots.home / "custom.jsonl"))

    def test_inbox_the_kernel_rejects_falls_back_to_the_default(self):
        roots = Roots(self)
        cases = override_probes.kernel_rejected(str(roots.home))
        if cases is None:
            self.skipTest("this kernel follows 33 links")
        for label, override in cases:
            with self.subTest(case=label):
                out, err = self.watch(roots.home, override, roots.other / "unused.jsonl")
                self.assertIn("Q-home", out)
                self.assertIn("FLEET_ASK_INBOX", err)
                for name in override_probes.PLAIN:
                    self.assertEqual((roots.home / name).stat().st_size, 0)

    def test_relative_fleet_home_keeps_an_inbox_inside_it(self):
        roots = Roots(self)
        mine = roots.home / "custom.jsonl"
        for override in ("custom.jsonl", mine):
            with self.subTest(override=str(override)):
                out, err = self.watch(roots.home, override, mine, FLEET_HOME="./" + roots.home.name)
                self.assertIn("Q-other", out)  # the override, inside the relative root
                self.assertNotIn("Q-home", out)
                self.assertNotIn("FLEET_ASK_INBOX", err)

    def test_inbox_that_still_fails_to_open_reads_the_default(self):
        """The open-time net of the reader the loop starts with (`_fleet_paths.py pick`): the rule is made
        to accept a path the kernel cannot open."""
        roots = Roots(self)
        (roots.home / "regular.jsonl").touch()
        blocked = str(roots.home / "regular.jsonl" / "inbox.jsonl")
        err = io.StringIO()
        with mock.patch.object(_fleet_paths, "own_override", return_value=blocked), contextlib.redirect_stderr(err):
            chosen = _fleet_paths.pick_for_reading("FLEET_ASK_INBOX", "ask-inbox.jsonl",
                                                   {"FLEET_HOME": str(roots.home), "FLEET_ASK_INBOX": blocked})
        self.assertEqual(chosen, str(roots.home / "ask-inbox.jsonl"))
        self.assertIn("FLEET_ASK_INBOX", err.getvalue())

    def test_case_alias_of_the_root_is_inside(self):
        roots = Roots(self)
        alias = roots.case_alias(self)
        for name, existing in (("custom.jsonl", True), ("fresh.jsonl", False)):
            with self.subTest(file=name):
                if existing:
                    (roots.home / name).touch()
                out, err = self.watch(roots.home, alias / name, alias / name)
                self.assertIn("Q-other", out)  # the override, read through the alias spelling
                self.assertNotIn("Q-home", out)
                self.assertNotIn("FLEET_ASK_INBOX", err)

    def test_inbox_under_fleet_home_is_used(self):
        roots = Roots(self)
        mine = roots.home / "mine.jsonl"
        out, err = self.watch(roots.home, mine, mine)
        self.assertIn("Q-other", out)  # the override itself, which lies inside this fleet
        self.assertNotIn("Q-home", out)
        self.assertNotIn("FLEET_ASK_INBOX", err)


@unittest.skipUnless(shutil.which("swiftc"), "needs swiftc")
class PanelDriver(unittest.TestCase):
    """Stand-in: the panel's real path block from main.swift, compiled with a driver that appends the
    answer through the panel's own appendLine (ASKPANEL_TEST_FORCE_INBOX stands in for a path the rule
    wrongly accepted). Sources without appendLine get the panel's old append
    replayed, so a red run still shows each case. The window itself is not opened."""

    @classmethod
    def setUpClass(cls):
        source = PANEL.read_text(encoding="utf-8")
        start, end = source.index("let fleetHome ="), source.index("let ownerName =")
        cls.tmp = tempfile.TemporaryDirectory()
        driver = Path(cls.tmp.name) / "driver.swift"
        if "func appendLine(" in source:
            append = 'appendLine(s, to: ProcessInfo.processInfo.environment["ASKPANEL_TEST_FORCE_INBOX"] ?? inboxPath)\n'
        else:
            append = ("if let h = FileHandle(forWritingAtPath: inboxPath) { h.seekToEndOfFile(); "
                      'h.write((s + "\\n").data(using: .utf8)!); h.closeFile() }\n'
                      'else { try? (s + "\\n").write(toFile: inboxPath, atomically: true, encoding: .utf8) }\n')
        driver.write_text("import Foundation\n" + source[start:end] + 'let s = "{\\"qid\\":\\"Q-iso\\"}"\n'
                          + append + "print(inboxPath)\n", encoding="utf-8")
        cls.binary = Path(cls.tmp.name) / "driver"
        subprocess.run(["swiftc", "-module-cache-path", str(Path(cls.tmp.name) / "cache"), "-o", str(cls.binary),
                        str(driver)], check=True, capture_output=True, timeout=300)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def answer(self, home, **extra):
        return subprocess.run([str(self.binary)], env=private_env(home, **extra), capture_output=True,
                              text=True, timeout=30, cwd=Path(home).parent)


class AskPanelPathTests(PanelDriver):
    def test_answer_is_not_written_outside_the_root(self):
        roots = Roots(self)
        for label, home, override, target in roots.escapes():
            for name in ("FLEET_ASK_INBOX", "ASK_INBOX"):
                with self.subTest(case=label, variable=name):
                    done = self.answer(home, **{name: str(override)})
                    self.assertEqual(done.returncode, 0, done.stderr)
                    self.assertEqual(roots.foreign.read_text(), "old\n")
                    self.assertFalse(roots.dangling.exists())
                    if Path(home).is_dir():
                        self.assertIn("Q-iso", (Path(home) / "ask-inbox.jsonl").read_text())
                    self.assertIn("FLEET_ASK_INBOX", done.stderr)

    def test_answer_through_a_symlink_loop_goes_to_the_default(self):
        roots = Roots(self)
        for label, override in roots.loops():
            with self.subTest(case=label):
                (roots.home / "ask-inbox.jsonl").unlink(missing_ok=True)
                done = self.answer(roots.home, FLEET_ASK_INBOX=str(override))
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertIn("Q-iso", (roots.home / "ask-inbox.jsonl").read_text())
                self.assertIn("FLEET_ASK_INBOX", done.stderr)
                self.assertFalse(os.path.lexists(roots.home / "custom.jsonl"))

    def test_answer_the_kernel_rejects_goes_to_the_default(self):
        roots = Roots(self)
        cases = override_probes.kernel_rejected(str(roots.home))
        if cases is None:
            self.skipTest("this kernel follows 33 links")
        for label, override in cases:
            with self.subTest(case=label):
                (roots.home / "ask-inbox.jsonl").unlink(missing_ok=True)
                done = self.answer(roots.home, FLEET_ASK_INBOX=override)
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertIn("Q-iso", (roots.home / "ask-inbox.jsonl").read_text())
                self.assertIn("FLEET_ASK_INBOX", done.stderr)
                for name in override_probes.PLAIN:
                    self.assertEqual((roots.home / name).stat().st_size, 0)

    def test_answer_under_a_relative_fleet_home_uses_the_override(self):
        roots = Roots(self)
        mine = roots.home / "custom.jsonl"
        for override in ("custom.jsonl", str(mine)):
            with self.subTest(override=override):
                mine.unlink(missing_ok=True)
                (roots.home / "ask-inbox.jsonl").unlink(missing_ok=True)
                done = self.answer(roots.home, FLEET_HOME="./" + roots.home.name, FLEET_ASK_INBOX=override)
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertIn("Q-iso", mine.read_text())
                self.assertFalse((roots.home / "ask-inbox.jsonl").exists())
                self.assertEqual(done.stderr, "")

    def test_answer_that_still_fails_to_open_goes_to_the_default(self):
        roots = Roots(self)
        (roots.home / "regular.jsonl").touch()
        done = self.answer(roots.home, ASKPANEL_TEST_FORCE_INBOX=str(roots.home / "regular.jsonl" / "inbox.jsonl"))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("Q-iso", (roots.home / "ask-inbox.jsonl").read_text())
        self.assertIn("FLEET_ASK_INBOX", done.stderr)
        self.assertEqual((roots.home / "regular.jsonl").stat().st_size, 0)

    def test_answer_through_a_case_alias_of_the_root_uses_the_override(self):
        roots = Roots(self)
        alias = roots.case_alias(self)
        for name, existing in (("custom.jsonl", True), ("fresh.jsonl", False)):
            with self.subTest(file=name):
                if existing:
                    (roots.home / name).write_text("")
                done = self.answer(roots.home, FLEET_ASK_INBOX=str(alias / name))
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertIn("Q-iso", (roots.home / name).read_text())
                self.assertFalse((roots.home / "ask-inbox.jsonl").exists())
                self.assertEqual(done.stderr, "")

    def test_answer_under_fleet_home_uses_the_override(self):
        roots = Roots(self)
        for override in (roots.home / "inbox" / "mine.jsonl", "$FLEET_HOME/inbox/mine.jsonl", "inbox/mine.jsonl"):
            with self.subTest(override=str(override)):
                inside = roots.home / "inbox" / "mine.jsonl"
                inside.parent.mkdir(exist_ok=True)
                inside.unlink(missing_ok=True)
                done = self.answer(roots.home, FLEET_ASK_INBOX=str(override))
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertIn("Q-iso", inside.read_text())
                self.assertFalse((roots.home / "ask-inbox.jsonl").exists())
                self.assertEqual(done.stderr, "")


class ApplyMeetsPanelTests(PanelDriver):
    """The panel answers while the real apply loop runs: whatever file the panel ends up writing, the loop
    consumes the answer."""

    def test_answer_through_a_dangling_directory_link_reaches_the_loop(self):
        roots = Roots(self)
        (roots.home / "pending").symlink_to(roots.home / "yet-to-exist")
        override = roots.home / "pending" / "reply.jsonl"
        with apply_loop(roots.home, override) as loop:
            done = self.answer(roots.home, FLEET_ASK_INBOX=str(override))
            wait_for(loop.lines, ("Q-iso",))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("Q-iso", (roots.home / "ask-inbox.jsonl").read_text())
        self.assertIn("Q-iso", "".join(loop.lines))
        self.assertIn("FLEET_ASK_INBOX", done.stderr)
        self.assertIn("FLEET_ASK_INBOX", loop.err)
        self.assertFalse(os.path.lexists(roots.home / "yet-to-exist"))


if __name__ == "__main__":
    unittest.main()
