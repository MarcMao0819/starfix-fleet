"""Resolve a live Codex CLI rollout from a verified terminal process."""
import json
import os
from pathlib import Path
import re
import subprocess
import threading
import time

import fleet_session_catalog as catalog
from fleet_roster import agent_workers
from sessions.transcript import iso_ns

MULTIPLE = "找到多份可能的 Codex 聊天记录，无法确认哪份属于这位成员"
COMPETING = "有多个 Codex 进程可能使用这份聊天记录，无法确认属于这位成员"
NO_CWD = "读不到 Codex 进程的工作目录，无法核对聊天记录"
NO_MATCH = "Codex 会话目录里没有找到与这位成员匹配的聊天记录"
NO_TERMINAL = "没有可核对的终端登记。请在 Starfix 开的窗口或已登记的 iTerm2 标签中使用 Codex"
NO_PROCESS = "没有在登记的窗口找到正在运行的 Codex CLI"
ROLLOUT = re.compile(rf"rollout-.*-({catalog.UUID})\.jsonl$")

_INDEX_LOCK = threading.Lock()
_ROLLOUT_INDEX = {}
_MAX_ROOTS = 16


def _dir_sig(path_str):
    st = os.stat(path_str)
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


def _iter_rollout_entries(root):
    stack = [str(root)]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        elif entry.name.startswith("rollout-") and entry.name.endswith(".jsonl"):
                            yield entry
                    except OSError:
                        continue
        except OSError:
            continue


def rollout_header(path, sid):
    """Read only the session header and require it to name the expected rollout."""
    if path.is_symlink() or not path.is_file():
        return None
    with path.open("rb") as handle:
        row = json.loads(handle.readline(262144))
    meta = row.get("payload") if isinstance(row, dict) and row.get("type") == "session_meta" else None
    return row if isinstance(meta, dict) and meta.get("id") == sid else None


def possible_rollouts(root, cwd, started):
    """Only new interactive session headers in this workspace, never a recently edited old file."""
    for entry in _iter_rollout_entries(root):
        match = ROLLOUT.fullmatch(entry.name)
        if not match:
            continue
        try:
            if entry.is_symlink():
                continue
            stat = entry.stat(follow_symlinks=False)
            if stat.st_mtime < started or getattr(stat, "st_birthtime", started) < started:
                continue
            path = Path(entry.path)
            row = rollout_header(path, match[1])
            if not row:
                continue
            meta = row["payload"]
            source = meta.get("source")
            if source not in ("cli", "codex_tui") and not (
                    source is None and meta.get("originator") == "codex_cli_rs"):
                continue
            when = iso_ns(meta.get("timestamp") or row.get("timestamp"))
            work = meta.get("cwd")
            if when < started * 1_000_000_000 or not isinstance(work, str):
                continue
            if Path(work).is_absolute() and Path(work).resolve() == cwd:
                yield path.resolve()
        except (OSError, RuntimeError, ValueError, OverflowError):
            continue


def _build_rollout_index(root):
    root_str = str(root)
    if not root.is_dir():
        return (), {}
    dir_sigs = []
    by_sid = {}
    stack = [root_str]
    while stack:
        current = stack.pop()
        try:
            dir_sigs.append((current, _dir_sig(current)))
            with os.scandir(current) as entries:
                for entry in entries:
                    name = entry.name
                    if len(name) >= 51 and name[0] in ("r", "R") and name[-43] == "-" and name[-6:].casefold() == ".jsonl":
                        folded = name.casefold()
                        if folded.startswith("rollout-"):
                            by_sid.setdefault(folded[-42:-6], []).append(entry.path)
                            continue
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                    except OSError:
                        continue
        except OSError:
            continue
    return tuple(dir_sigs), by_sid


def _index_valid(dir_sigs):
    if not dir_sigs:
        return False
    try:
        for path_str, expected in dir_sigs:
            if _dir_sig(path_str) != expected:
                return False
    except OSError:
        return False
    return True


def for_session(root, sid, diagnosis=None):
    if not isinstance(sid, str) or not re.fullmatch(catalog.UUID, sid):
        return None
    root = Path(root).resolve()
    root_key = str(root)
    target = sid.casefold()
    with _INDEX_LOCK:
        cached = _ROLLOUT_INDEX.get(root_key)
    if cached is not None and _index_valid(cached[0]):
        by_sid = cached[1]
    else:
        dir_sigs, by_sid = _build_rollout_index(root)
        if dir_sigs:
            with _INDEX_LOCK:
                if len(_ROLLOUT_INDEX) >= _MAX_ROOTS:
                    _ROLLOUT_INDEX.clear()
                _ROLLOUT_INDEX[root_key] = (dir_sigs, by_sid)
    matches = []
    for raw_path in by_sid.get(target, ()):
        try:
            resolved = Path(raw_path).resolve()
            if root in resolved.parents and resolved.is_file():
                matches.append(resolved)
        except (OSError, RuntimeError):
            continue
    if len(matches) > 1:
        if diagnosis is not None:
            diagnosis.update(reason=MULTIPLE, ambiguous=True)
        return None
    return matches[0] if len(matches) == 1 else None


def writer_records(tools, root, files):
    """A writer lock may identify the session before the first rollout exists."""
    ids, rollouts = set(), set()
    for name in files:
        if not str(name).endswith((".jsonl", ".lock")):
            continue
        path = Path(name)
        if path.suffix == ".lock" and path.parent == root.parent / "thread-writer-locks":
            if re.fullmatch(catalog.UUID, path.stem):
                ids.add(path.stem)
        elif path.suffix == ".jsonl" and path.name.startswith("rollout-"):
            sid = tools.file_session("codex", [name], codex_root=root)
            if sid:
                ids.add(sid)
                rollouts.add(path.resolve())
    return ids, rollouts


def live_record(tools, proc, processes, procs, row, root, diagnosis):
    try:
        cwd, files = processes.files(proc.pid)
    except (OSError, subprocess.SubprocessError, tools.ImportErrorDetail):
        cwd, files = None, []
    ids, opened = writer_records(tools, root, files)
    if len(ids) > 1 or len(opened) > 1:
        diagnosis.update(reason=MULTIPLE, ambiguous=True)
        return None
    if opened:
        path = opened.pop()
        if path.is_file():
            return path
    _, launch, args = tools.agent_args(proc)
    sid = (next(iter(ids), None) or tools.explicit_session("codex", args)
           or row.get("agent_session") or row.get("session"))
    if isinstance(sid, str) and re.fullmatch(catalog.UUID, sid):
        return for_session(root, sid, diagnosis)
    if row.get("agent_session") or len(launch) != 1:
        return None
    registered = row.get("cwd")
    if cwd and registered and (not isinstance(registered, str) or Path(registered).resolve() != Path(cwd).resolve()):
        diagnosis["reason"] = "Codex 进程的工作目录与成员登记不一致"
        return None
    return closed_record(tools, proc, cwd, root, procs, processes, diagnosis)


def closed_record(tools, proc, cwd, root, procs, processes, diagnosis):
    if not cwd or not Path(cwd).is_absolute():
        diagnosis["reason"] = NO_CWD
        return None
    try:
        started = time.mktime(time.strptime(proc.started, catalog.LSTART))
    except (ValueError, OverflowError):
        diagnosis["reason"] = "读不到 Codex 进程的启动时间，无法核对聊天记录"
        return None
    cwd = Path(cwd).resolve()
    matches = possible_rollouts(root, cwd, started)
    path = next(matches, None)
    if path is None:
        return None
    if next(matches, None):
        diagnosis.update(reason=MULTIPLE, ambiguous=True)
        return None
    workers = agent_workers(procs, tools.agent_args)
    for peer in procs:
        if peer.pid == proc.pid or workers.get(peer.pid) != "codex":
            continue
        other, _ = processes.files(peer.pid)
        if not other or Path(other).resolve() == cwd:
            diagnosis.update(reason=COMPETING, ambiguous=True)
            return None
    return path
