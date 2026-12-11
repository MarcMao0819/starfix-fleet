"""SIGTERM lifecycle of one peer CLI tunnel. Each stand-in is a real child process."""
import json
import os
from pathlib import Path
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent
PEER = SCRIPTS / "fleet-peer.py"
DRIVER = HERE / "fixtures" / "peer_main_driver.py"
STANDIN = HERE / "fixtures" / "peer_ssh_standin.py"
sys.path.insert(0, str(HERE / "fixtures"))
from fleet_env import child_env, module_fixture

setUpModule, tearDownModule = module_fixture()


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _wait_text(path, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.is_file() and path.stat().st_size:
            return path.read_text(encoding="utf-8")
        time.sleep(0.02)
    raise AssertionError("没有等到 " + path.name)


class PeerProcess:
    def __init__(self, case, home, mode, slow_term=False):
        self.case = case
        self.home = home
        self.mode = mode
        self.report = home / "standin.json"
        self.startup_record = home / "startup.json"
        self.hold = home / "hold"
        self.trace = home / "trace"
        self.term_flag = home / "term" if slow_term else None
        self.wrapper = self._wrapper()
        env = child_env(home, PYTHONDONTWRITEBYTECODE="1")
        for name in list(env):
            if name.startswith("SSH") or name in ("FLEET_SSH_KNOWN_HOSTS", "GIT_SSH", "GIT_SSH_COMMAND"):
                env.pop(name, None)
        env["FLEET_SSH_KNOWN_HOSTS"] = str(home / "known_hosts.fixture")
        self.proc = subprocess.Popen(
            [sys.executable, str(DRIVER), str(PEER), str(self.wrapper), mode, str(self.startup_record),
             "say", "甲", str(case.body)],
            env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        case.procs.append(self.proc)

    def _wrapper(self):
        opts = ["--report", str(self.report), "--hold", str(self.hold), "--trace", str(self.trace)]
        if self.term_flag is not None:
            opts += ["--term-flag", str(self.term_flag)]
        path = self.home / "ssh"
        path.write_text(
            "#!%s\nimport os, sys\n"
            "fd = os.open(os.devnull, os.O_RDWR)\n"
            "os.dup2(fd, 0)\n"
            "os.dup2(fd, 1)\n"
            "os.dup2(fd, 2)\n"
            "os.close(fd)\n"
            "os.execv(sys.executable, [sys.executable, %r, *%r, '--', *sys.argv[1:]])\n"
            % (sys.executable, str(STANDIN), opts),
            encoding="utf-8")
        path.chmod(0o755)
        return path

    def wait_bound(self, timeout=5):
        raw = _wait_text(self.report, timeout)
        data = json.loads(raw)
        self.ssh_pid = int(data["pid"])
        self.socket = data["socket"]
        self.directory = data["directory"]
        self.case.leaks.append(data)
        self.case.assertNotEqual(self.ssh_pid, self.proc.pid)
        self.case.assertTrue(_alive(self.ssh_pid), "替身 PID 还没拿到就没了")
        self.case.assertTrue(stat.S_ISSOCK(os.stat(self.socket).st_mode), "登记的不是已绑定插座")
        self.case.assertTrue(Path(self.directory).name.startswith("fleet-peer-"))
        return data

    def signal(self, signum):
        self.case.assertIsNone(self.proc.poll(), "信号没发出：CLI 已经退出")
        try:
            os.kill(self.proc.pid, signum)
        except ProcessLookupError:
            self.case.fail("信号没发出：CLI 已经退出")

    def finish(self, timeout):
        try:
            code = self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=5)
            self.case.fail("CLI 没有退出")
        out = self.proc.stdout.read()
        err = self.proc.stderr.read()
        self.proc.stdout.close()
        self.proc.stderr.close()
        return code, out, err

    def release(self):
        self.hold.write_text("go\n", encoding="utf-8")


class TunnelSignalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        self.procs = []
        self.leaks = []
        self.addCleanup(self._reap)
        self.key = self.root / "mac"
        subprocess.run(
            ["ssh-keygen", "-q", "-t", "ed25519", "-f", str(self.key), "-N", "", "-C", "peer-signal-key"],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.body = self.root / "body.txt"
        self.body.write_text("同事你好\n", encoding="utf-8")

    def _reap(self):
        for proc in self.procs:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)
        deadline = time.monotonic() + 2
        for item in self.leaks:
            pid = int(item.get("pid") or 0)
            directory = item.get("directory")
            if pid and _alive(pid):
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            while pid and _alive(pid) and time.monotonic() < deadline:
                time.sleep(0.05)
            if directory:
                subprocess.run(["rm", "-rf", directory], check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def _home(self, name):
        home = self.root / name
        home.mkdir()
        public = self.key.with_suffix(".pub").read_text().split()[:2]
        (home / "known_hosts.fixture").write_text("127.0.0.1 " + " ".join(public) + "\n")
        (home / "peers.json").write_text(json.dumps([{
            "id": "one", "alias": "甲", "address": "127.0.0.1", "port": 9,
            "key_path": str(self.key), "peer_secretary": {"key": "sec", "name": "书记"},
        }]), encoding="utf-8")
        return home

    def _pair(self, victim_mode="plain", slow_term=False):
        neighbor = PeerProcess(self, self._home("neighbor"), "plain")
        victim = PeerProcess(self, self._home("victim"), victim_mode, slow_term=slow_term)
        neighbor.wait_bound()
        return victim, neighbor

    def _wait_killed(self, home, timeout):
        path = home / "reap.json"
        deadline = time.monotonic() + timeout
        last = {}
        while time.monotonic() < deadline:
            if path.is_file() and path.stat().st_size:
                try:
                    last = json.loads(path.read_text(encoding="utf-8"))
                except json.JSONDecodeError:
                    last = {}
                if last.get("killed"):
                    return last
            time.sleep(0.05)
        self.fail("没有升级到 KILL：%s" % last)

    def _assert_kill_sent_without_observed_reap(self, cli, code):
        report = json.loads((cli.home / "reap.json").read_text(encoding="utf-8"))
        self.assertEqual(report["waits"], [2, 2], report)
        self.assertTrue(report["killed"], "没有发出 KILL")
        self.assertFalse(report["reaped"], "迟回收被记成已经等到退出")
        self.assertIn(code, (128 + signal.SIGTERM, 128 + signal.SIGINT))
        self.assertFalse(os.path.exists(cli.socket), "原插座还在")
        self.assertFalse(os.path.exists(cli.directory), "私有目录还在")
        self._assert_ssh_audited(cli, "SIGTERM", "SIGKILL")

    def _assert_ssh_audited(self, cli, *signals):
        sent = list(map(json.loads, (cli.home / "before-signal.jsonl").read_text().splitlines()))
        self.assertEqual([row["signal"] for row in sent], list(signals))
        for row in sent:
            audit = row["audit"]
            self.assertIsNotNone(audit, "send_signal entered before the matching audit row was present")
            self.assertEqual(row["pid"], cli.ssh_pid)
            self.assertEqual(audit["signal"], row["signal"])
            self.assertEqual(audit["pids"], [cli.ssh_pid])
            self.assertEqual(audit["script"], "fleet-peer.py")
            self.assertEqual(audit["command"], "ssh -N -T -L [redacted]")
        log = cli.home / ".audit/kill.log"
        text = log.read_text()
        self.assertEqual(len(text.splitlines()), len(signals))
        for private in (str(self.key), cli.socket, "同事你好"):
            self.assertNotIn(private, text)

    def _assert_reaped(self, cli):
        self.assertFalse(_alive(cli.ssh_pid), "SSH PID 还在")
        self.assertFalse(os.path.exists(cli.socket), "本次插座还在")
        self.assertFalse(os.path.exists(cli.directory), "本次目录还在")

    def _assert_neighbor_talks(self, neighbor):
        self.assertIsNone(neighbor.proc.poll(), "邻居 CLI 被牵连退出了")
        self.assertTrue(_alive(neighbor.ssh_pid), "邻居 SSH 被牵连了")
        self.assertTrue(os.path.exists(neighbor.socket), "邻居插座没了")
        self.assertFalse((neighbor.home / ".audit/kill.log").exists())
        started = time.monotonic()
        neighbor.release()
        code, out, err = neighbor.finish(5)
        self.assertEqual(code, 0, err)
        self.assertTrue(out.startswith("DELIVERED "), out)
        self.assertIn("POST /api/remote-send", neighbor.trace.read_text(encoding="utf-8"))
        self.assertLess(time.monotonic() - started, 2)
        self._assert_reaped(neighbor)

    def test_normal_return_reaps_its_standin_and_the_neighbor_still_talks(self):
        victim, neighbor = self._pair()
        victim.wait_bound()
        started = time.monotonic()
        victim.release()
        code, out, err = victim.finish(5)
        self.assertEqual(code, 0, err)
        self.assertTrue(out.startswith("DELIVERED "), out)
        self.assertLess(time.monotonic() - started, 2)
        self._assert_reaped(victim)
        self._assert_neighbor_talks(neighbor)
        self._assert_ssh_audited(victim, "SIGTERM")

    def test_sigterm_to_the_parent_reaps_its_standin_and_the_neighbor_still_talks(self):
        victim, neighbor = self._pair()
        victim.wait_bound()
        started = time.monotonic()
        victim.signal(signal.SIGTERM)
        code, _out, _err = victim.finish(5)
        self.assertEqual(code, 128 + signal.SIGTERM)
        self.assertLess(time.monotonic() - started, 2)
        self._assert_reaped(victim)
        self._assert_neighbor_talks(neighbor)
        self._assert_ssh_audited(victim, "SIGTERM")

    def test_sigint_to_the_parent_reaps_its_standin_and_the_neighbor_still_talks(self):
        victim, neighbor = self._pair()
        victim.wait_bound()
        started = time.monotonic()
        victim.signal(signal.SIGINT)
        code, _out, _err = victim.finish(5)
        self.assertEqual(code, 128 + signal.SIGINT)
        self.assertLess(time.monotonic() - started, 2)
        self._assert_reaped(victim)
        self._assert_neighbor_talks(neighbor)

    def test_second_signal_during_cleanup_still_reaps_only_this_standin(self):
        victim, neighbor = self._pair(slow_term=True)
        victim.wait_bound()
        victim.signal(signal.SIGTERM)
        self.assertEqual(_wait_text(victim.term_flag, 3).strip(), "term")
        self.assertTrue(_alive(victim.ssh_pid), "第二次信号发出前替身已经退出")
        victim.signal(signal.SIGINT)
        code, _out, _err = victim.finish(8)
        self.assertIn(code, (128 + signal.SIGTERM, 128 + signal.SIGINT))
        self._assert_reaped(victim)
        self._assert_neighbor_talks(neighbor)

    def test_signal_before_registration_reaps_the_bound_standin(self):
        victim, neighbor = self._pair(victim_mode="startup")
        started = time.monotonic()
        code, _out, err = victim.finish(5)
        self.assertEqual(code, 128 + signal.SIGTERM, err)
        self.assertLess(time.monotonic() - started, 2)
        data = json.loads(_wait_text(victim.startup_record, 1))
        self.leaks.append(data)
        self.assertTrue(data.get("bound"), "启动窗口里插座还没绑定就发了信号")
        victim.ssh_pid = int(data["pid"])
        victim.socket = data["socket"]
        victim.directory = data["directory"]
        self.assertNotEqual(victim.ssh_pid, victim.proc.pid)
        self._assert_reaped(victim)
        self._assert_neighbor_talks(neighbor)

    def test_delayed_reap_after_kill_is_bounded_when_cleanup_is_signaled_again(self):
        victim = PeerProcess(self, self._home("victim"), "delay", slow_term=True)
        victim.wait_bound()
        started = time.monotonic()
        victim.signal(signal.SIGTERM)
        self.assertEqual(_wait_text(victim.term_flag, 3).strip(), "term")
        self.assertTrue(_alive(victim.ssh_pid), "清场信号还没落到替身")
        victim.signal(signal.SIGINT)
        self._wait_killed(victim.home, 4)
        neighbor = PeerProcess(self, self._home("neighbor"), "plain")
        neighbor.wait_bound()
        code, _out, _err = victim.finish(4)
        elapsed = time.monotonic() - started
        self.assertGreater(elapsed, 3)
        self.assertLess(elapsed, 6)
        self._assert_neighbor_talks(neighbor)
        self._assert_kill_sent_without_observed_reap(victim, code)
        print(f"F3 cleanup: {elapsed:.3f}s, waits [2, 2], exit {code}, neighbor delivered")

    def test_delayed_reap_after_kill_is_bounded_in_the_startup_window(self):
        victim = PeerProcess(self, self._home("victim"), "startup-delay", slow_term=True)
        data = json.loads(_wait_text(victim.startup_record, 5))
        self.leaks.append(data)
        self.assertTrue(data.get("bound"))
        victim.ssh_pid = int(data["pid"])
        victim.socket = data["socket"]
        victim.directory = data["directory"]
        self.assertNotEqual(victim.ssh_pid, victim.proc.pid)
        self._wait_killed(victim.home, 4)
        neighbor = PeerProcess(self, self._home("neighbor"), "plain")
        neighbor.wait_bound()
        code, _out, err = victim.finish(4)
        self.assertFalse(err)
        self.assertEqual(code, 128 + signal.SIGTERM)
        self._assert_neighbor_talks(neighbor)
        self._assert_kill_sent_without_observed_reap(victim, code)
        print(f"F3 registration: waits [2, 2], exit {code}, neighbor delivered")


if __name__ == "__main__":
    unittest.main()
