"""Measure an isolated Starfix app and its private tmux server on macOS."""

import argparse
import collections
import contextlib
import ctypes
import datetime
import hashlib
import json
import os
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.request
import uuid
from pathlib import Path
from urllib.parse import urlencode

HERE = Path(__file__).resolve().parent
CPU_LIMIT = {0: 4, 5: 8, 10: 9}
MEMORY_LIMIT_MB = 800
MB = 1_000_000
MIB = 1_048_576
OBSERVATION_INTERVAL = 0.025


class ProcessTree:
    """Observe forks at the parent, including children that exit between RSS samples."""

    def __init__(self, roots, fixtures=()):
        self.roots = set(roots)
        self.fixtures = set(fixtures)
        self.kernel = ctypes.CDLL(None, use_errno=True)
        base = (ctypes.c_uint32 * 2)()
        if self.kernel.mach_timebase_info(base) != 0:
            raise OSError("mach_timebase_info failed")
        self.seconds = base[0] / base[1] / 1e9
        self.queue = select.kqueue()
        self.watching = set()
        self.child_sets = {}
        self.names = {}
        self.births = []
        self.unnamed = 0
        self.observed_rss = 0
        self.observed_footprint = 0
        self.rss_peak_processes = []
        self.footprint_unavailable = collections.Counter()
        for pid in roots:
            self.attach(pid)
        self.births.clear()

    def children(self, pid):
        size = 32
        while True:
            children = (ctypes.c_int * size)()
            n = self.kernel.proc_listchildpids(pid, children, ctypes.sizeof(children))
            if n < size:
                return children[: max(0, n)]
            size *= 2

    def attach(self, pid):
        if pid in self.watching:
            return
        try:
            self.queue.control(
                [
                    select.kevent(
                        pid,
                        filter=select.KQ_FILTER_PROC,
                        flags=select.KQ_EV_ADD,
                        fflags=select.KQ_NOTE_FORK | select.KQ_NOTE_EXIT,
                    )
                ],
                0,
                0,
            )
        except ProcessLookupError:
            return
        self.watching.add(pid)
        self.process_name(pid)
        children = set(self.children(pid))
        self.child_sets[pid] = children
        for child in children:
            self.new_child(child)

    def new_child(self, pid):
        if pid not in self.watching:
            self.births.append(time.monotonic())
            self.attach(pid)

    def process_name(self, pid):
        name = ctypes.create_string_buffer(256)
        self.kernel.proc_name(pid, name, len(name))
        value = name.value.decode(errors="replace") or self.names.get(pid, str(pid))
        self.names[pid] = value
        return value

    def events(self, timeout):
        for event in self.queue.control(None, 256, max(0, timeout)):
            if event.fflags & select.KQ_NOTE_FORK:
                current = set(self.children(event.ident))
                # Reaped-later zombies can remain on the parent's child list after NOTE_EXIT.
                children = current - self.child_sets.get(event.ident, set())
                self.child_sets[event.ident] = current
                if not children:
                    # Darwin signals the fork even if the child has already been reaped.
                    self.births.append(time.monotonic())
                    self.unnamed += 1
                for pid in children:
                    self.new_child(pid)
            if event.fflags & select.KQ_NOTE_EXIT:
                self.watching.discard(event.ident)
                self.child_sets.pop(event.ident, None)

    def wait_until_sample(self, until):
        next_observation = until - 1 + OBSERVATION_INTERVAL
        # Leave the last half-slot to the original one-second sample.
        observation_end = until - OBSERVATION_INTERVAL / 2
        while (now := time.monotonic()) < until:
            if now < observation_end and next_observation < observation_end:
                if now >= next_observation:
                    self.sample(gate=False)
                    next_observation = now + OBSERVATION_INTERVAL
                else:
                    self.events(next_observation - now)
            else:
                self.events(until - now)

    def sample(self, *, gate=True):
        cpu, rss, footprint = 0, 0, 0
        individual, memory = {}, []
        # rusage_info_v1: UUID then 16 uint64s, including current RSS and footprint.
        buf = (ctypes.c_uint64 * 18)()
        for pid in self.watching - self.fixtures:
            if self.kernel.proc_pid_rusage(pid, 1, ctypes.byref(buf)):
                self.footprint_unavailable[f"{pid}/{self.names.get(pid, 'unknown')}"] += 1
                continue
            resident, physical = buf[8], buf[9]
            rss += resident
            footprint += physical
            memory.append((pid, resident, physical))
            if gate:
                own = (buf[2] + buf[3]) * self.seconds
                cpu += own + (buf[12] + buf[13]) * self.seconds
                individual[(pid, buf[10])] = own
        sampled_at = time.monotonic()
        self.observed_footprint = max(self.observed_footprint, footprint)
        if rss > self.observed_rss:
            self.observed_rss = rss
            top = sorted(memory, key=lambda row: (-row[1], row[0]))[:3]
            self.rss_peak_processes = [
                {"pid": pid, "name": self.process_name(pid), "rss_mb": resident / MB,
                 "footprint_mb": physical / MB}
                for pid, resident, physical in top
            ]
        if not gate:
            return None
        if not self.roots.issubset(self.watching):
            raise RuntimeError("test process tree disappeared")
        return sampled_at, cpu, rss / MIB, individual, footprint

    def memory_observations(self):
        return {
            "observed_peak_rss_mb": self.observed_rss / MB,
            "observed_peak_footprint_mb": self.observed_footprint / MB,
            "rss_peak_processes": self.rss_peak_processes,
            "footprint_unavailable": dict(self.footprint_unavailable),
        }


def report(samples, births):
    t0, c0, rss_start, _, footprint_start = samples[0]
    end, cpu, rss_end, _, footprint_end = samples[-1]
    if end - t0 < 60 or cpu < c0 or not any(s[2] > 0 for s in samples):
        raise ValueError("incomplete CPU or memory samples")
    peak = max(100 * (b[1] - a[1]) / (b[0] - a[0]) for a, b in zip(samples, samples[1:]))
    # Maintain the last CPU counter after exit so a short CPU burst is still in the minute.
    last = {}
    history = collections.deque()
    maxima = collections.defaultdict(float)
    single = 0
    upper_bound = 0
    left = 0
    forks = 0
    for i, t in enumerate(births):
        while births[left] <= t - 60:
            left += 1
        forks = max(forks, i - left + 1)
    bins = [0] * max(1, round((end - t0) / 60))
    for t in births:
        bins[min(len(bins) - 1, max(0, int((t - t0) // 60)))] += 1
    for t, family_cpu, _, pids, _ in samples:
        last.update(pids)
        history.append((t, family_cpu, last.copy()))
        boundary = t - 60
        while len(history) > 1 and history[1][0] <= boundary:
            history.popleft()
        start, start_cpu, previous = history[0]
        if start > boundary or len(history) < 2:
            continue
        # The samples straddle the exact left edge of a rolling minute.
        next_time, next_cpu, following = history[1]
        fraction = (boundary - start) / (next_time - start)
        accounted = 0
        largest = 0
        for identity, value in last.items():
            old = previous.get(identity, 0)
            baseline = old + fraction * (following.get(identity, old) - old)
            elapsed = value - baseline
            accounted += elapsed
            percent = elapsed * 100 / 60
            maxima[identity[0]] = max(maxima[identity[0]], percent)
            largest = max(largest, percent)
        single = max(single, largest)
        # A very short-lived PID may be reaped before it has an individual sample.
        # Its final CPU still appears on the parent. Charge all residual CPU to the
        # busiest PID for the threshold, preserving the measured value separately.
        family_delta = family_cpu - (start_cpu + fraction * (next_cpu - start_cpu))
        upper_bound = max(upper_bound, largest + max(0, family_delta - accounted) * 100 / 60)
    return {
        "seconds": end - t0,
        "mean_cpu": (cpu - c0) * 100 / (end - t0),
        "peak_cpu": peak,
        "peak_rss": max(s[2] for s in samples),
        "mean_rss": sum(s[2] for s in samples) / len(samples),
        "peak_footprint_mb": max(s[4] for s in samples) / MB,
        "single_cpu": single,
        "single_cpu_upper": upper_bound,
        "per_pid": dict(maxima),
        "new_pids": len(births),
        "per_minute": bins,
        "peak_new_per_min": forks,
        "rss_growth": 100 * (rss_end / rss_start - 1) if rss_start else None,
        "footprint_growth": 100 * (footprint_end - footprint_start) / footprint_start if footprint_start else None,
    }


def lines(n, data, hour):
    limits = [
        ("mean_cpu", CPU_LIMIT[n]),
        ("single_cpu_upper", 25),
        ("peak_footprint_mb", MEMORY_LIMIT_MB),
        ("peak_new_per_min", 6),
    ]
    if hour:
        limits.append(("footprint_growth", 10))
    verdicts = []
    for key, limit in limits:
        value = data[key]
        display = "unavailable" if value is None else f"{value:.3f}"
        verdicts.append((value is not None and value <= limit, f"{n}-members.{key} {display} <= {limit}"))
    return verdicts


def print_memory_observations(n, data):
    rss = data["observed_peak_rss_mb"]
    print(
        f"OBSERVE {n}-members.peak_rss_mb {rss:.3f} "
        f"sampled_1s_mb={data['peak_rss'] * MIB / MB:.3f} "
        f"observed_peak_footprint_mb={data['observed_peak_footprint_mb']:.3f}",
        flush=True,
    )
    if rss > MEMORY_LIMIT_MB and data["peak_footprint_mb"] <= MEMORY_LIMIT_MB:
        top = json.dumps(data["rss_peak_processes"], separators=(",", ":"))
        print(f"NOTE {n}-members.peak_rss_mb {rss:.3f} > {MEMORY_LIMIT_MB} top3={top}", flush=True)


def tmux_cmd(env, *args):
    return subprocess.check_output(
        [env["FLEET_TMUX"], "-f", "/dev/null", "-S", env["FLEET_TMUX_SOCKET"], *args],
        env=env,
        text=True,
        stderr=subprocess.DEVNULL,
    ).strip()


def records(folder, n, env):
    table, paths, panes = {}, [], []
    projects = folder / "claude" / "projects" / "test"
    statuses = folder / "claude" / "sessions"
    projects.mkdir(parents=True)
    statuses.mkdir()
    for i in range(n):
        sid = str(uuid.uuid4())
        key = "captain" if i == 0 else f"crew-{i}"
        table[key] = {
            "role": "captain" if i == 0 else "crew",
            "captain": "captain",
            "name": f"Test {i + 1}",
            "backend": "tmux",
            "vendor": "claude",
            "cmd": "claude",
            "session": key,
            "agent_session": sid,
        }
        path = projects / (sid + ".jsonl")
        path.write_text(
            json.dumps({"type": "user", "message": {"role": "user", "content": "Start"}}) + "\n"
        )
        paths.append(path)
        info = tmux_cmd(
            env, "new-session", "-d", "-P", "-F", "#{pid} #{pane_pid}", "-s", key, "exec /bin/sleep 86400"
        )
        server, pane = map(int, info.split())
        panes.append((server, pane))
        stamp = subprocess.check_output(
            ["ps", "-p", str(pane), "-o", "lstart="], text=True, env={**env, "LC_ALL": "C"}
        ).strip()
        local = datetime.datetime.strptime(" ".join(stamp.split()), "%a %b %d %H:%M:%S %Y")
        utc = local.astimezone(datetime.timezone.utc).strftime("%a %b %d %H:%M:%S %Y")
        (statuses / f"{pane}.json").write_text(
            json.dumps(
                {
                    "pid": pane,
                    "procStart": utc,
                    "sessionId": sid,
                    "status": "busy",
                    "statusUpdatedAt": int(time.time() * 1000),
                }
            )
        )
    (folder / "fleet-table.json").write_text(json.dumps(table))
    return paths, panes


def append(paths, seq):
    line = (
        json.dumps(
            {
                "type": "assistant",
                "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                "message": {
                    "id": f"bench-{seq}",
                    "role": "assistant",
                    "content": [{"type": "text", "text": f"Working {seq}"}],
                    "usage": {"input_tokens": 512, "output_tokens": 16},
                },
            }
        )
        + "\n"
    )
    for path in paths:
        with path.open("a") as f:
            f.write(line)


def check_board(folder, n, seq):
    record = json.loads((folder / ".fleet-board.json").read_text())
    base = "http://127.0.0.1:" + str(record["port"])
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def get(api):
        with opener.open(base + api, timeout=4) as reply:
            return json.load(reply)

    identity = get("/api/identity")
    home_hash = hashlib.sha256(os.fsencode(folder.resolve())).hexdigest()
    if (
        identity["instance"] != record["instance"]
        or identity["pid"] != record["pid"]
        or identity.get("home") != home_hash
    ):
        raise RuntimeError("test board identity mismatch")
    members = get("/api/board")["members"]
    if len([row for row in members if row.get("live") == "busy"]) != n:
        raise RuntimeError(f"expected {n} busy synthetic members")
    keys = list(json.loads((folder / "fleet-table.json").read_text()))
    pages = get(
        "/api/transcripts?" + urlencode({"batch": json.dumps([{"member": k, "limit": 1} for k in keys])})
    )
    if not all(pages["members"][k]["messages"][-1]["text"] == f"Working {seq}" for k in keys):
        raise RuntimeError("synthetic transcripts did not reach the board")
    return record


def run_case(app, tmux, n, seconds):
    with tempfile.TemporaryDirectory(prefix="starfix-resource-", dir="/tmp") as tmp:
        # TMPDIR is the temporary base, so the fixture needs its own root beneath it.
        folder = Path(tmp) / "fleet"
        folder.mkdir()
        env = {
            "PATH": "/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin:/usr/local/bin",
            "HOME": tmp,
            "CFFIXED_USER_HOME": tmp,
            "TMPDIR": tmp,
            "FLEET_HOME": str(folder),
            "FLEET_TABLE": str(folder / "fleet-table.json"),
            "FLEET_TEST_ISOLATED": "1",
            "TZ": "Asia/Singapore",
            "FLEET_PREFERENCES_SUITE": "LOWSPEC",
            "FLEET_TEST_QUIET_WINDOWS": "1",
            "FLEET_TMUX": tmux,
            "FLEET_TMUX_SOCKET": str(folder / "tmux.sock"),
            "FLEET_BOARD_PORT": "0",
            "CLAUDE_CONFIG_DIR": str(folder / "claude"),
            "LC_ALL": "C",
        }
        proc = None
        tree = None
        try:
            # Override any LAN update URL embedded in a local build.
            (folder / "config.json").write_text(json.dumps({"update_url": "disabled"}))
            paths, panes = records(folder, n, env)
            append(paths, 0)
            proc = subprocess.Popen(
                [str(app / "Contents/MacOS/FleetApp")],
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            time.sleep(10)
            if proc.poll() is not None:
                raise RuntimeError("test app did not stay running")
            # Only the normal openFleet path watches this fixture's table (also with zero members).
            deadline = time.monotonic() + 45
            while True:
                if proc.poll() is not None:
                    raise RuntimeError("test app exited before it was ready")
                try:
                    files = subprocess.check_output(
                        ["/usr/sbin/lsof", "-a", "-p", str(proc.pid), "-Fn"], text=True
                    )
                    if "n" + str((folder / "fleet-table.json").resolve()) not in files.splitlines():
                        raise RuntimeError("test app did not open its isolated fleet table")
                    board = check_board(folder, n, 0) if n else None
                    break
                except (
                    OSError,
                    ValueError,
                    RuntimeError,
                    KeyError,
                    IndexError,
                    subprocess.SubprocessError,
                ):
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(1)
            roots = [proc.pid] + ([panes[0][0]] if panes else [])
            tree = ProcessTree(roots, fixtures=[pane for _, pane in panes])
            samples = [tree.sample()]
            start = samples[0][0]
            seq = 0
            while seq < seconds:
                until = start + seq + 1
                tree.wait_until_sample(until)
                seq += 1
                append(paths, seq)
                samples.append(tree.sample())
                if seq % 60 == 0:
                    print(f"Sampled {n} members for {seq}s", file=sys.stderr, flush=True)
            result = report(samples, tree.births)
            result.update(tree.memory_observations())
            result["unnamed_forks"] = tree.unnamed
            result["per_pid"] = {
                f"{pid}/{tree.names.get(pid, 'exited')}": round(cpu, 3)
                for pid, cpu in result["per_pid"].items()
            }
            if n and check_board(folder, n, seq) != board:
                raise RuntimeError("test board restarted during the run")
            return result
        finally:
            if tree is not None:
                tree.queue.close()
            if proc is not None and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(10)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
            if (folder / "tmux.sock").exists():
                with contextlib.suppress(subprocess.CalledProcessError):
                    tmux_cmd(env, "kill-server")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--minutes", type=int, default=2)
    p.add_argument("--members", type=int, choices=(0, 5, 10), nargs="+", default=(0, 5, 10))
    p.add_argument("--hour", action="store_true", help="one-hour ten-member leak gate")
    p.add_argument("--self-test", action="store_true")
    opts = p.parse_args()
    if opts.self_test:
        import unittest

        import test_resource_check

        result = unittest.TextTestRunner().run(
            unittest.defaultTestLoader.loadTestsFromModule(test_resource_check)
        )
        return 0 if result.wasSuccessful() else 1
    if opts.minutes < 1:
        p.error("--minutes must be positive")
    app = Path(os.environ.get("STARFIX_CHECK_APP") or HERE.parent / "build/Starfix.app").resolve()
    if app.is_relative_to(Path("/Applications")) or not (app / "Contents/MacOS/FleetApp").is_file():
        p.error("use a local test build of Starfix.app")
    tmux = shutil.which("tmux") or next(
        (s for s in ("/opt/homebrew/bin/tmux", "/usr/local/bin/tmux") if os.access(s, os.X_OK)), None
    )
    if not tmux:
        p.error("tmux missing")
    ok = True
    for n in [10] if opts.hour else opts.members:
        try:
            data = run_case(app, tmux, n, 3600 if opts.hour else opts.minutes * 60)
        except (
            OSError,
            ValueError,
            RuntimeError,
            KeyError,
            IndexError,
            subprocess.SubprocessError,
        ) as error:
            print(f"FAIL {n}-members.measurement {error}", flush=True)
            return 2
        print("MEASURE", n, json.dumps(data), flush=True)
        for passed, line in lines(n, data, opts.hour):
            print("PASS" if passed else "FAIL", line, flush=True)
            ok &= passed
        print_memory_observations(n, data)
    return 0 if ok else 1


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(130))
    sys.exit(main())
