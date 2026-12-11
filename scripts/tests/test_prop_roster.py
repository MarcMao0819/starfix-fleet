#!/usr/bin/env python3
"""Property tests for concurrent roster writers.

Each round builds a fresh roster in a temporary fleet home and runs real writers as separate processes:
fleet-member.py on the command line, the module entries session_binding.align_observed,
fleet_move.ExistingMember.replace, member_transcript.rebind_iterm_window, the create-session finish
and member_restore._revert after a staged session write, and the board's member_ops.Operations.roster
context calling members.remove. The seed fixes the operation plan, every writer's phase and delay, and
a reader process may loop beside the writers.

- no lost rows: the final roster equals what some serial order of the successful operations produces
- no lost fields: writers changing different fields of one member all land
- always parseable: the reader never sees invalid JSON while the writers run

Each property is first run against a stand-in broken inside the child process only (the roster lock
removed, or the atomic replace turned into a torn write) to prove the check can fail. A failing round is
shrunk by dropping one operation at a time; the assertion then reports the seed and the minimal sequence.
Each catch is reported on the original stderr, where the unittest runner's capture of a passing test
cannot swallow it.
STARFIX_PROP_SEEDS=N raises the rounds per property.
"""
from collections import defaultdict
from dataclasses import dataclass, replace
import fcntl
import importlib.util
import json
import multiprocessing
import os
from pathlib import Path
from queue import Empty
import random
import shutil
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import UUID

sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures"))
from fleet_env import child_env, module_fixture

setUpModule, tearDownModule = module_fixture()

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS / "fleet-board"))
import fleet_move
import fleet_roster
import member_ops
from tmux import session_binding

SEED = 1205
ROUNDS = int(os.environ.get("STARFIX_PROP_SEEDS") or "10")
PHASE_GAP = 0.12
JOIN_TIMEOUT = 30
MIN_READS = 10
IGNORED_FIELDS = frozenset({"session_history", "direct_id"})
ABSENT = "<absent>"
READER_LABEL = "@reader"
IMPORT_TOKEN = "token-imp"
CREATE_TOKEN = "token-create"
ITERM_SAVED = "w0t1p1:ABCDEF01"
ITERM_LIVE = "w0t1p1:BBBBBBBB"
WORKER_NAMES = [f"舰员{index}号" for index in range(6)]
RENAMES = [f"改号{index}号" for index in range(6)]

try:
    CTX = multiprocessing.get_context("fork")
except ValueError:
    CTX = multiprocessing.get_context()


def load_sibling(name, filename):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


members = load_sibling("prop_roster_fleet_member", "fleet-member.py")


def sid(number):
    return str(UUID(int=number))


def base_table():
    table = {
        "cap": {"name": "舰长甲", "role": "captain", "backend": "tmux", "cmd": "sleep 1", "agent_session": sid(1)},
        "cap2": {"name": "舰长乙", "role": "captain", "backend": "tmux", "cmd": "sleep 1"},
        "imp": {"name": "接管位", "role": "crew", "captain": "cap", "backend": "tmux", "cmd": "sleep 1",
                "import_token": IMPORT_TOKEN},
        "cas": {"name": "迁移位", "role": "crew", "captain": "cap", "backend": "iterm", "iterm": "w0v0:0.0",
                "agent_session": sid(2)},
        "shared": {"name": "共用位", "role": "crew", "captain": "cap", "backend": "tmux", "cmd": "sleep 1",
                   "agent_session": sid(3)},
        "res": {"name": "还原位", "role": "crew", "captain": "cap", "backend": "tmux", "cmd": "sleep 1",
                "agent_session": sid(4)},
        "iwd": {"name": "窗格位", "role": "crew", "captain": "cap", "backend": "iterm", "iterm": ITERM_SAVED,
                "cmd": "sleep 1"},
        "cap3": {"name": "舰长丙", "role": "captain", "backend": "tmux", "cmd": "sleep 1",
                 "import_token": CREATE_TOKEN},
        "_handoff_percent": 55,
    }
    for index in range(4):
        table[f"pre-{index}"] = {"name": f"老兵{index}号", "role": "crew", "captain": "cap", "backend": "tmux",
                                 "cmd": "sleep 1", "agent_session": sid(10 + index)}
    return table


@dataclass(frozen=True)
class Op:
    label: str
    kind: str
    effect: tuple
    phase: int
    delay: float
    argv: tuple = ()
    spec: tuple = ()


@dataclass
class Outcome:
    final: object
    parse_error: object
    results: dict
    reads: int
    read_errors: list


def cli(label, argv, effect, phase, delay):
    return Op(label, "cli", effect, phase, delay, tuple(argv))


def module(label, kind, spec, effect, phase, delay):
    return Op(label, kind, effect, phase, delay, (), tuple(spec))


def add_op(key, name, phase, delay):
    argv = ("add", "--key", key, "--name", name, "--role", "crew", "--captain", "cap", "--cmd", "sleep 1")
    return cli(f"add {key}", argv, ("add", key, argv), phase, delay)


def finish_plan(ops):
    return tuple(replace(op, label=f"#{index} {op.label}") for index, op in enumerate(ops))


def plan_no_lost_rows(seed, workdir):
    rng = random.Random(seed)
    base = base_table()
    ops = [add_op(f"w{index}", WORKER_NAMES[index], 0, rng.uniform(0, 0.03)) for index in range(6)]
    for index in rng.sample(range(6), 2):
        ops.append(add_op("dup", f"撞键{index}号", rng.choice((0, 1)), rng.uniform(0, 0.03)))
    late = rng.choice((1, 2))
    for _ in range(2):
        ops.append(cli("finish-import imp", ("finish-import", "imp", "--import-token", IMPORT_TOKEN),
                       ("finish", "imp"), late, rng.uniform(0, 0.03)))
    for value in rng.sample(range(10, 96), 2):
        ops.append(cli(f"team handoff {value}", ("set", "--team-handoff-percent", str(value)),
                       ("team", value), late, rng.uniform(0, 0.03)))
    rebind_key = f"pre-{rng.randrange(4)}"
    for offset in (0, 1):
        new = sid(5000 + (seed % 100000) * 2 + offset)
        ops.append(module(f"rebind {rebind_key}", "align", (rebind_key, base[rebind_key]["agent_session"], new),
                          ("align", rebind_key, new), late, rng.uniform(0, 0.03)))
    for version in (0, 1):
        new_row = {**base["cas"], "backend": "tmux", "cwd": f"cas-{version}"}
        ops.append(module(f"replace cas v{version}", "replace", ("cas", base["cas"], new_row),
                          ("replace", "cas", new_row), late, rng.uniform(0, 0.03)))
    ops.append(module("iterm rebind iwd", "iterm", ("iwd", ITERM_SAVED, ITERM_LIVE), ("iterm", "iwd", ITERM_LIVE),
                      rng.choice((1, 2)), rng.uniform(0, 0.03)))
    ops.append(module("create finish cap3", "create-finish", ("cap3", CREATE_TOKEN),
                      ("create-finish", "cap3", CREATE_TOKEN), rng.choice((1, 2)), rng.uniform(0, 0.03)))
    ops.append(module("restore revert res", "revert", ("res", sid(7000 + (seed % 100000) * 3)),
                      ("revert", "res", base["res"]["agent_session"]), rng.choice((1, 2)), rng.uniform(0, 0.03)))
    victim = f"pre-{rng.randrange(4)}"
    remove_phase = rng.choice((1, 2))
    ops.append(cli(f"remove {victim}", ("remove", victim), ("remove", victim), remove_phase, rng.uniform(0, 0.03)))
    ops.append(module(f"board remove {victim}", "board-remove", (victim,), ("remove", victim),
                      remove_phase, rng.uniform(0, 0.03)))
    others = [f"pre-{index}" for index in range(4) if f"pre-{index}" != victim]
    ops.append(cli(f"remove {others[0]}", ("remove", others[0]), ("remove", others[0]),
                   rng.choice((1, 2)), rng.uniform(0, 0.03)))
    racer, setter = rng.sample(range(6), 2)
    ops.append(cli(f"set w{racer} seat", ("set", f"w{racer}", "--seat", "pro"),
                   ("set", f"w{racer}", {"seat": "pro"}), rng.choice((0, 1, 2)), rng.uniform(0, 0.03)))
    ops.append(cli(f"set w{setter} auto-handoff", ("set", f"w{setter}", "--auto-handoff", "on"),
                   ("set", f"w{setter}", {"auto_handoff": True}), rng.choice((1, 2)), rng.uniform(0, 0.03)))
    ops.append(cli(f"reparent {others[1]}", ("set", others[1], "--role", "crew", "--captain", "cap2"),
                   ("set", others[1], {"captain": "cap2"}), rng.choice((1, 2)), rng.uniform(0, 0.03)))
    ops.append(cli(f"rename w{racer}", ("set", f"w{racer}", "--name", RENAMES[racer]),
                   ("set", f"w{racer}", {"name": RENAMES[racer]}), rng.choice((1, 2)), rng.uniform(0, 0.03)))
    ops.append(cli(f"set {others[2]} cwd", ("set", others[2], "--cwd", workdir),
                   ("set", others[2], {"cwd": workdir}), rng.choice((1, 2)), rng.uniform(0, 0.03)))
    return finish_plan(ops)


def plan_no_lost_fields(seed):
    rng = random.Random(seed)
    base = base_table()
    enabled = rng.choice((True, False))
    percent = rng.randrange(10, 96)
    seat = rng.choice(("main", "pro"))
    name = rng.choice(("共用甲", "共用乙", "共用丙"))
    new = sid(9000 + rng.randrange(1000))
    argv = ("add", "--key", "bystander", "--name", "旁观舰员", "--role", "crew", "--captain", "cap", "--cmd", "sleep 1")
    return finish_plan([
        cli("shared auto-handoff", ("set", "shared", "--auto-handoff", "on" if enabled else "off"),
            ("set", "shared", {"auto_handoff": enabled}), 0, rng.uniform(0, 0.03)),
        cli("shared percent", ("set", "shared", "--handoff-percent", str(percent)),
            ("set", "shared", {"handoff_percent": percent}), 0, rng.uniform(0, 0.03)),
        cli("shared seat", ("set", "shared", "--seat", seat), ("set", "shared", {"seat": seat}), 0, rng.uniform(0, 0.03)),
        cli("shared name", ("set", "shared", "--name", name), ("set", "shared", {"name": name}), 0, rng.uniform(0, 0.03)),
        module("shared rebind", "align", ("shared", base["shared"]["agent_session"], new),
               ("align", "shared", new), 0, rng.uniform(0, 0.03)),
        cli("bystander add", argv, ("add", "bystander", argv), 0, rng.uniform(0, 0.03)),
    ])


def plan_stand_in_rows():
    return finish_plan([
        add_op("w0", WORKER_NAMES[0], 0, 0.0),
        add_op("w1", WORKER_NAMES[1], 0, 0.0),
        cli("remove pre-0", ("remove", "pre-0"), ("remove", "pre-0"), 0, 0.0),
        cli("set pre-1 seat", ("set", "pre-1", "--seat", "pro"), ("set", "pre-1", {"seat": "pro"}), 0, 0.0),
        add_op("dup", "撞键甲号", 0, 0.0),
        add_op("dup", "撞键乙号", 0, 0.0),
    ])


def plan_stand_in_torn():
    return finish_plan([
        cli("set pre-0 seat", ("set", "pre-0", "--seat", "pro"), ("set", "pre-0", {"seat": "pro"}), 0, 0.0),
        cli("set pre-1 percent", ("set", "pre-1", "--handoff-percent", "40"),
            ("set", "pre-1", {"handoff_percent": 40}), 0, 0.0),
        cli("remove pre-2", ("remove", "pre-2"), ("remove", "pre-2"), 0, 0.0),
    ])


def redirect(error_path):
    fd = os.open(error_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.dup2(fd, 1)
    os.dup2(fd, 2)
    os.close(fd)


def install_stand_in(kind, barrier):
    """Break the writers the way a regression would, inside this child process only."""
    members.fleet_features.choice = lambda name: None
    if kind == "unlocked":
        members.fcntl.flock = lambda *args, **kwargs: None
        real_read = members.read_table

        def read_then_wait(path):
            table, previous = real_read(path)
            if barrier is not None:
                barrier.wait(20)
            return table, previous

        members.read_table = read_then_wait
    elif kind == "torn":
        real_write = fleet_roster.atomic_write

        def torn_write(path, contents):
            if path.name.endswith(".bak"):
                return real_write(path, contents)
            half = len(contents) // 2
            with open(path, "wb") as stream:
                stream.write(contents[:half])
                stream.flush()
                os.fsync(stream.fileno())
            time.sleep(0.08)
            with open(path, "ab") as stream:
                stream.write(contents[half:])
                stream.flush()
                os.fsync(stream.fileno())

        fleet_roster.atomic_write = torn_write


def exec_child(error_path, phase, delay, argv, env):
    redirect(error_path)
    os.environ.clear()
    os.environ.update(env)
    time.sleep(phase * PHASE_GAP + delay)
    os.execv(sys.executable, [sys.executable, str(SCRIPTS / "fleet-member.py"), *argv])


def command_stand_in_child(error_path, label, phase, delay, argv, env, stand_in, barrier, queue):
    redirect(error_path)
    os.environ.clear()
    os.environ.update(env)
    try:
        install_stand_in(stand_in, barrier)
        time.sleep(phase * PHASE_GAP + delay)
        sys.argv = ["fleet-member.py", *argv]
        code = members.main()
        queue.put((label, code == 0, "" if code == 0 else f"exit {code}"))
    except Exception as error:
        queue.put((label, False, f"{type(error).__name__}: {error}"))


def module_child(error_path, label, phase, delay, kind, spec, path, stand_in, queue):
    redirect(error_path)
    try:
        install_stand_in(stand_in, None)
        time.sleep(phase * PHASE_GAP + delay)
        if kind == "align":
            key, old, new = spec
            verdict = session_binding.align_observed(path, key, old, new, lambda row: True)
            queue.put((label, verdict in ("moved", "unchanged"), verdict))
        elif kind == "replace":
            key, old, new = spec
            store = fleet_move.ExistingMember(Path(path), key, old, Path(path).with_suffix(".stage"),
                                              fleet_roster.read_table, fleet_roster.save_table)
            store.replace(old, new)
            queue.put((label, True, "replaced"))
        elif kind == "iterm":
            key, judged, live = spec
            from sessions import member_transcript
            verdict = member_transcript.rebind_iterm_window(path, key, judged, live)
            queue.put((label, verdict == "moved", verdict))
        elif kind == "create-finish":
            create = load_sibling("prop_roster_create_session", "fleet-create-session.py")
            create.finish(Path(path), spec[0], spec[1], True)
            queue.put((label, True, "finished"))
        elif kind == "revert":
            before, after = stage_restore_write(path, spec[0], spec[1])
            from tmux import member_restore
            member_restore._revert(path, spec[0], SimpleNamespace(prior=before, wrote=after))
            queue.put((label, True, "reverted"))
        else:
            operations = member_ops.Operations(path)
            with operations.roster() as (table, previous, rows):
                member_ops.members.remove(SimpleNamespace(key=spec[0], stop=False, import_token=None),
                                          Path(path), table, rows, previous)
            queue.put((label, True, "removed"))
    except Exception as error:
        queue.put((label, False, f"{type(error).__name__}: {error}"))


def stage_restore_write(path, key, staged):
    """Write the session field a restore writes and return the field snapshots its revert compares."""
    from tmux import member_restore

    target = Path(path)
    with target.with_suffix(target.suffix + ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        table, previous = fleet_roster.read_table(target)
        before = member_restore._fields(table[key])
        table[key]["agent_session"] = staged
        fleet_roster.save_table(target, table, previous)
        return before, member_restore._fields(table[key])


def reader_child(path, stop, queue, error_path):
    redirect(error_path)
    reads, errors = 0, []
    while not stop.is_set() and not errors:
        try:
            table, _ = fleet_roster.read_table(Path(path))
            if not isinstance(table, dict):
                errors.append(f"表不是对象：{type(table).__name__}")
        except (ValueError, fleet_roster.MemberError) as error:
            errors.append(f"{type(error).__name__}: {error}")
        reads += 1
    queue.put((READER_LABEL, reads, errors))


def tail(path):
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").strip().splitlines()
    except OSError:
        return ""
    return lines[-1][:160] if lines else ""


def drain(queue, count):
    messages = []
    deadline = time.monotonic() + 10
    while len(messages) < count and time.monotonic() < deadline:
        try:
            messages.append(queue.get(timeout=0.25))
        except Empty:
            continue
    return messages


def run_round(root, name, plan, stand_in=None, reader=False):
    """Run one plan against a fresh roster; writers are real processes unless a stand-in is installed."""
    home = root / name
    home.mkdir()
    (home / "work-a").mkdir()
    path = home / "fleet-table.json"
    fleet_roster.save_table(path, base_table(), None)
    env = child_env(home, TMPDIR=str(root))
    reporting = sum(1 for op in plan if op.kind != "cli" or stand_in is not None)
    command_writers = sum(1 for op in plan if op.kind == "cli")
    barrier = CTX.Barrier(command_writers) if stand_in == "unlocked" and command_writers else None
    queue, stop = CTX.Queue(), CTX.Event()
    reader_process = None
    started = []
    try:
        if reader:
            reader_process = CTX.Process(target=reader_child, args=(str(path), stop, queue, str(root / f"{name}-reader.err")))
            reader_process.start()
        for index, op in enumerate(plan):
            error_path = str(root / f"{name}-{index}.err")
            if op.kind == "cli" and stand_in is None:
                target, args = exec_child, (error_path, op.phase, op.delay, list(op.argv), env)
            elif op.kind == "cli":
                target, args = command_stand_in_child, (error_path, op.label, op.phase, op.delay, list(op.argv),
                                                    env, stand_in, barrier, queue)
            else:
                target, args = module_child, (error_path, op.label, op.phase, op.delay, op.kind, op.spec,
                                              str(path), stand_in, queue)
            started.append((op, CTX.Process(target=target, args=args), Path(error_path)))
        for _, process, _ in started:
            process.start()
        deadline = time.monotonic() + JOIN_TIMEOUT
        for _, process, _ in started:
            process.join(max(0.0, deadline - time.monotonic()))
        for _, process, _ in started:
            if process.is_alive():
                process.terminate()
        for _, process, _ in started:
            process.join(3)
        if reader_process is not None:
            stop.set()
            reader_process.join(5)
        messages = drain(queue, reporting + (1 if reader else 0))
    finally:
        for _, process, _ in started:
            if process.is_alive():
                process.kill()
                process.join(1)
        if reader_process is not None and reader_process.is_alive():
            reader_process.kill()
            reader_process.join(1)
        queue.close()
    results = {label: (bool(ok), str(detail)) for label, ok, detail in messages if label != READER_LABEL}
    reads, read_errors = 0, []
    for label, count, errors in messages:
        if label == READER_LABEL:
            reads, read_errors = count, list(errors)
    for op, process, error_path in started:
        if op.kind == "cli" and stand_in is None:
            ok = process.exitcode == 0
            results[op.label] = (ok, "" if ok else tail(error_path) or f"exit {process.exitcode}")
    for op in plan:
        results.setdefault(op.label, (False, "子进程没交回结果"))
    try:
        final, _ = fleet_roster.read_table(path)
        parse_error = None
    except (ValueError, fleet_roster.MemberError) as error:
        final, parse_error = None, f"{type(error).__name__}: {error}"
    return Outcome(final, parse_error, results, reads, read_errors)


def expected_after(plan, results, ref_row):
    """The roster some serial order of the successful operations leaves, plus every field a writer owns."""
    expected = json.loads(json.dumps(base_table()))
    field_writers = defaultdict(set)
    removed = set()
    for op in plan:
        ok, detail = results[op.label]
        if not ok:
            continue
        effect = op.effect
        kind = effect[0]
        if kind == "add":
            expected[effect[1]] = dict(ref_row(effect[2]))
        elif kind == "set":
            for name, value in effect[2].items():
                field_writers[(effect[1], name)].add(value)
        elif kind == "team":
            field_writers[("_handoff_percent", "value")].add(effect[1])
        elif kind == "remove":
            removed.add(effect[1])
        elif kind == "finish":
            field_writers[(effect[1], "import_token")].add(ABSENT)
        elif kind == "align" and detail == "moved":
            field_writers[(effect[1], "agent_session")].add(effect[2])
        elif kind == "replace":
            expected[effect[1]] = {**expected.get(effect[1], {}), **effect[2]}
        elif kind == "iterm":
            field_writers[(effect[1], "iterm")].add(effect[2])
        elif kind == "create-finish":
            field_writers[(effect[1], "main")].add(True)
            field_writers[(effect[1], "creation_id")].add(effect[2])
            field_writers[(effect[1], "import_token")].add(ABSENT)
            for owner, row in expected.items():
                if owner != effect[1] and isinstance(row, dict) and row.get("role") == "captain":
                    field_writers[(owner, "main")].add(ABSENT)
        elif kind == "revert":
            field_writers[(effect[1], "agent_session")].add(effect[2])
    for key in removed:
        expected.pop(key, None)
    return expected, field_writers


def compare_rosters(final, expected, field_writers):
    violations = []
    extra, missing = sorted(set(final) - set(expected)), sorted(set(expected) - set(final))
    if extra or missing:
        violations.append(f"成员集合不符：多出 {extra}，缺少 {missing}")
    for key in sorted(set(final) & set(expected)):
        row, want = final[key], expected[key]
        if key.startswith("_"):
            allowed = field_writers.get((key, "value"))
            if allowed and row not in allowed:
                violations.append(f"{key}={row!r} 不在成功写者的值 {sorted(allowed)}")
            elif not allowed and row != want:
                violations.append(f"{key}={row!r}，没有写者却变了（原 {want!r}）")
            continue
        written = {name for owner, name in field_writers if owner == key}
        for name in sorted((set(row) | set(want) | written) - IGNORED_FIELDS):
            allowed = field_writers.get((key, name))
            if allowed is not None:
                if ABSENT in allowed and name not in row:
                    continue
                if name in row and row[name] in allowed:
                    continue
                violations.append(f"{key}.{name}={row.get(name, ABSENT)!r} 不在成功写者的值 {sorted(map(repr, allowed))}")
            elif (name in row) != (name in want) or row.get(name) != want.get(name):
                violations.append(f"{key}.{name} 被改成 {row.get(name, ABSENT)!r}，没有写者（原 {want.get(name, ABSENT)!r}）")
    return violations


def check_no_lost_rows(outcome, plan, ref_row):
    if outcome.parse_error:
        return [f"终态不可解析：{outcome.parse_error}"]
    expected, field_writers = expected_after(plan, outcome.results, ref_row)
    return compare_rosters(outcome.final, expected, field_writers)


def check_no_lost_fields(outcome, plan, ref_row):
    violations = [f"{op.label} 没成功：{outcome.results[op.label][1]}"
                  for op in plan if not outcome.results[op.label][0]]
    if outcome.parse_error:
        return violations + [f"终态不可解析：{outcome.parse_error}"]
    expected, field_writers = expected_after(plan, outcome.results, ref_row)
    return violations + compare_rosters(outcome.final, expected, field_writers)


def check_parseable(outcome, plan, ref_row):
    violations = []
    if outcome.parse_error:
        violations.append(f"终态不可解析：{outcome.parse_error}")
    if not outcome.read_errors and outcome.reads < MIN_READS:
        violations.append(f"读者只读到 {outcome.reads} 次，不到 {MIN_READS} 次")
    violations.extend(f"读者读到坏表：{error}" for error in outcome.read_errors)
    return violations


def shrink(plan, run, check):
    """Drop one operation at a time, last first, and keep every drop that still breaks the property."""
    minimal = list(plan)
    index = len(minimal) - 1
    while index >= 0 and len(minimal) > 1:
        candidate = minimal[:index] + minimal[index + 1:]
        if check(run(candidate), candidate):
            minimal = candidate
        index -= 1
    return minimal


class RosterConcurrencyProperties(unittest.TestCase):
    reference_rows = {}

    def setUp(self):
        system_temp = Path(tempfile.gettempdir()).resolve()
        self.root = Path(tempfile.mkdtemp(prefix="prop-roster-")).resolve()
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.assertTrue(self.root.is_relative_to(system_temp), "测试根目录要在系统临时目录下")
        for name in ("FLEET_HOME", "FLEET_TABLE"):
            self.assertTrue(Path(os.environ[name]).resolve().is_relative_to(system_temp), f"{name} 不在临时目录下")
        environment = patch.dict(os.environ, {"TMPDIR": str(self.root)})
        environment.start()
        self.addCleanup(environment.stop)
        (self.root / "work").mkdir()
        self.workdir = str(self.root / "work")
        self.serial = 0

    def play(self, plan, stand_in=None, reader=False):
        self.serial += 1
        return run_round(self.root, f"round-{self.serial}", plan, stand_in=stand_in, reader=reader)

    def ref_row(self, argv):
        """What the real product writes for one add, measured once on a roster copy."""
        if argv not in self.reference_rows:
            home = self.root / f"reference-{len(self.reference_rows)}"
            home.mkdir()
            path = home / "fleet-table.json"
            fleet_roster.save_table(path, base_table(), None)
            error_path = self.root / f"{home.name}.err"
            process = CTX.Process(target=exec_child, args=(str(error_path), 0, 0.0, list(argv), child_env(home, TMPDIR=str(self.root))))
            process.start()
            process.join(JOIN_TIMEOUT)
            if process.exitcode != 0:
                raise AssertionError(f"参照加行失败：{argv} exit {process.exitcode} {tail(error_path)}")
            self.reference_rows[argv] = dict(fleet_roster.read_table(path)[0][argv[argv.index("--key") + 1]])
        return self.reference_rows[argv]

    def assert_property(self, name, seed, plan, run, check, stand_in=None):
        violations = check(run(plan), plan, self.ref_row)
        if not violations:
            if stand_in is not None:
                self.fail(f"{name}：替身 {stand_in} 没被抓到（seed={seed}）")
            return
        minimal = shrink(plan, run, lambda outcome, candidate: check(outcome, candidate, self.ref_row))
        text = "；".join(check(run(minimal), minimal, self.ref_row) or violations)
        sequence = [op.label for op in minimal]
        if stand_in is None:
            self.fail(f"{name}：seed={seed}，最短操作序列 {sequence}：{text}")
        print(f"STAND-IN CAUGHT | {name} | stand-in={stand_in} | seed={seed} | minimal={sequence} | {text}",
              file=sys.__stderr__, flush=True)

    def test_no_lost_rows(self):
        for offset in range(ROUNDS):
            self.assert_property("不丢行", SEED + offset, plan_no_lost_rows(SEED + offset, self.workdir), self.play, check_no_lost_rows)

    def test_no_lost_rows_catches_unlocked_stand_in(self):
        self.assert_property("不丢行", SEED, plan_stand_in_rows(), lambda plan: self.play(plan, stand_in="unlocked"),
                             check_no_lost_rows, stand_in="unlocked")

    def test_no_lost_fields(self):
        for offset in range(ROUNDS):
            self.assert_property("不丢字段", SEED + offset, plan_no_lost_fields(SEED + offset), self.play, check_no_lost_fields)

    def test_no_lost_fields_catches_unlocked_stand_in(self):
        self.assert_property("不丢字段", SEED, plan_no_lost_fields(SEED), lambda plan: self.play(plan, stand_in="unlocked"),
                             check_no_lost_fields, stand_in="unlocked")

    def test_always_parseable(self):
        for offset in range(ROUNDS):
            self.assert_property("始终可解析", SEED + offset, plan_no_lost_rows(SEED + offset, self.workdir),
                                 lambda plan: self.play(plan, reader=True), check_parseable)

    def test_always_parseable_catches_torn_stand_in(self):
        self.assert_property("始终可解析", SEED, plan_stand_in_torn(), lambda plan: self.play(plan, stand_in="torn", reader=True),
                             check_parseable, stand_in="torn")


if __name__ == "__main__":
    unittest.main()
