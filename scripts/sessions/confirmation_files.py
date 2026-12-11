"""Read a test target's native transcript without discovering other sessions."""
import contextlib
from datetime import datetime, timedelta
import importlib.util
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile

from lib import isolation_guard

HEAD_BYTES = 64 * 1024
CANDIDATE_LIMIT = 20
ROLLOUT_NAME = re.compile(
    r"rollout-(\d{4}-\d\d-\d\dT\d\d-\d\d-\d\d)-"
    r"([\da-f]{8}(?:-[\da-f]{4}){3}-[\da-f]{12})\.jsonl", re.I)


def private_path(home, path):
    return isolation_guard.record_path(path, dict(os.environ, FLEET_HOME=str(home)))


def iterm_tty(session):
    """Resolve only the tty of the one allow-listed session."""
    child = """import contextlib, sys, iterm2
tty = None
async def read(connection):
    global tty
    app = await iterm2.async_get_app(connection)
    session = app.get_session_by_id(sys.argv[1])
    if session is not None:
        tty = await session.async_get_variable('tty')
with contextlib.redirect_stdout(sys.stderr):
    iterm2.run_until_complete(read)
if tty:
    print(tty)
"""
    if importlib.util.find_spec("iterm2") is not None:
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            result = subprocess.run([sys.executable, "-B", "-c", child, session], stdin=subprocess.DEVNULL,
                                    capture_output=True, text=True, timeout=3)
            if result.returncode == 0 and re.fullmatch(r"/dev/tty[\w.-]+", result.stdout.strip()):
                return result.stdout.strip()
    script = """on run argv
    if application "iTerm2" is not running then return ""
    tell application "iTerm2"
        repeat with w in windows
            repeat with t in tabs of w
                repeat with s in sessions of t
                    if (id of s) is item 1 of argv then return tty of s
                end repeat
            end repeat
        end repeat
    end tell
    return ""
end run
"""
    result = subprocess.run(["/usr/bin/osascript", "-", session], input=script,
                            capture_output=True, text=True, timeout=3)
    tty = result.stdout.strip()
    return tty if result.returncode == 0 and re.fullmatch(r"/dev/tty[\w.-]+", tty) else None


def descriptors(pid):
    """Yield named regular files and identity from actual descriptors of this PID."""
    result = subprocess.run(["lsof", "-nP", "-a", "-p", str(pid), "-F0pftDin"], stdin=subprocess.DEVNULL,
                            capture_output=True, text=True, errors="replace", timeout=3)
    if result.returncode:
        return
    owner, fields = "", {}
    for raw in [*result.stdout.split("\0"), "f"]:
        field = raw.lstrip("\n")
        if not field:
            continue
        key, value = field[0], field[1:]
        if key in ("p", "f"):
            if owner == str(pid) and fields.get("f", "").isdigit() and fields.get("t") == "REG":
                try:
                    yield fields["n"], int(fields["D"], 0), int(fields["i"])
                except (KeyError, ValueError):
                    pass
            fields = {}
            if key == "p":
                owner = value
        fields[key] = value


def native_root(proc, vendor):
    from fleet_session_catalog import roots
    from sessions.iterm_process import process_codex_home

    root = roots()[vendor]
    if vendor == "codex" and (home := process_codex_home(proc.pid)):
        root = home / "sessions"
    return root.resolve()


def opened_record(proc, vendor, root):
    from sessions import codex_cli
    from sessions.member_transcript import fleet_import

    found = set()
    for name, dev, ino in descriptors(proc.pid):
        path = Path(name)
        if not path.is_absolute() or path.suffix != ".jsonl":
            continue
        if vendor == "codex" and not codex_cli.ROLLOUT.fullmatch(path.name):
            continue
        path = path.resolve()
        if root not in path.parents or not fleet_import.file_session(vendor, [path], codex_root=root):
            continue
        found.add((path, dev, ino))
    return found.pop() if len(found) == 1 else None


@contextlib.contextmanager
def directory(path):
    """Keep scans and relative opens on the directory we checked."""
    if path.resolve() != path:
        raise PermissionError("confirmation directory is a link")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY)
    try:
        yield fd
    finally:
        os.close(fd)


def claude_project(root, cwd, started, descriptor=None):
    from fleet_session_catalog import SESSION_ID

    project = root / re.sub(r"[^A-Za-z0-9-]", "-", str(cwd))
    with directory(project) as fd:
        born = getattr(os.fstat(fd), "st_birthtime", None)
        if born is None or born <= started.timestamp():
            return None
        if descriptor and descriptor[0].parent == project:
            path, dev, ino = descriptor
            info = os.stat(path.name, dir_fd=fd, follow_symlinks=False)
            if stat.S_ISREG(info.st_mode) and (info.st_dev, info.st_ino) == (dev, ino):
                return descriptor
        found = []
        with os.scandir(fd) as entries:
            for entry in entries:
                name = Path(entry.name)
                if name.suffix != ".jsonl" or not SESSION_ID.fullmatch(name.stem):
                    continue
                info = entry.stat(follow_symlinks=False)
                if stat.S_ISREG(info.st_mode):
                    found.append((project / name, info.st_dev, info.st_ino))
                    if len(found) > 1:
                        return None
    return found[0] if found else None


def rollout_names(folders, started, now, seen):
    names = []
    for day, path, fd in folders:
        with os.scandir(fd) as entries:
            for entry in entries:
                if entry.name in seen:
                    continue
                match = ROLLOUT_NAME.fullmatch(entry.name)
                if not match:
                    continue
                stamp, sid = match.groups()
                try:
                    when = datetime.strptime(stamp, "%Y-%m-%dT%H-%M-%S")
                except ValueError:
                    continue
                if not started <= when <= now or when.date() != day:
                    continue
                names.append((when, path, entry.name, sid, fd))
                if len(seen) + len(names) > CANDIDATE_LIMIT:
                    return None
    return sorted(names, reverse=True)


def head_fields(row):
    # Keep only fields that can prove this file belongs to the selected terminal.
    if row.get("type") == "session_meta" and isinstance(row.get("payload"), dict):
        return {"type": "session_meta", "payload": row["payload"]}
    return {key: row[key] for key in ("cwd", "id") if isinstance(row.get(key), str)}


def codex_header(fd, name, charge):
    with os.fdopen(os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd),
                   "rb", buffering=0) as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode):
            return None, None, 0
        charge(name)
        raw = handle.readline(HEAD_BYTES)
        if not raw.endswith(b"\n"):
            return info, None, 0
        try:
            meta = json.loads(raw, object_hook=head_fields)
        except (ValueError, RecursionError):
            return info, None, 0
    payload = meta.get("payload") if isinstance(meta, dict) and meta.get("type") == "session_meta" else None
    return info, payload if isinstance(payload, dict) else None, len(raw)


def codex_rollout(root, cwd, started, now, proof, persist):
    seen = set(proof["readNames"])

    def charge(name):
        proof["readNames"].append(name)
        proof["headersRead"] = len(proof["readNames"])
        persist()

    days = [now.date()]
    if started.date() < now.date():
        days.append(now.date() - timedelta(days=1))
    with contextlib.ExitStack() as opened:
        folders = []
        for day in days:
            path = root / day.strftime("%Y/%m/%d")
            try:
                fd = opened.enter_context(directory(path))
            except FileNotFoundError:
                continue
            folders.append((day, path, fd))
        names = rollout_names(folders, started, now, seen)
        if names is None:
            proof["result"] = "candidate-limit"
            return None
        for _, path, name, sid, fd in names:
            try:
                info, meta, head_bytes = codex_header(fd, name, charge)
            except OSError:
                continue
            if info is None:
                continue
            work = meta.get("cwd") if meta and meta.get("id") == sid else None
            if isinstance(work, str) and Path(work).is_absolute() and Path(work).resolve() == cwd:
                return (path / name, info.st_dev, info.st_ino), head_bytes
    return None


@contextlib.contextmanager
def rollout_ledger(home, ident, owner):
    """Keep the search budget before there is a submitted receipt to attach it to."""
    from fleet_recall import SAFE_ID, queue_dir, sender_lock

    if not SAFE_ID.fullmatch(ident or ""):
        raise PermissionError("confirmation has no delivery id")
    local = Path(home) / ".send-queue" / (ident + ".rollout")
    if private_path(home, local) is None or private_path(home, Path(home) / ".send-drafts") is None:
        raise PermissionError("confirmation ledger is outside the test instance")
    folder = queue_dir(home)
    with sender_lock(home, "rollout-lookup:" + ident, wait=2):
        try:
            fd = os.open(local, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            proof = {"owner": owner, "method": "rollout-header", "result": "no-record",
                     "readNames": [], "headersRead": 0}
        else:
            with os.fdopen(fd, encoding="utf-8") as handle:
                if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                    raise PermissionError("confirmation ledger is not a file")
                try:
                    proof = json.load(handle)
                except (ValueError, RecursionError) as exc:
                    raise PermissionError("confirmation ledger is unreadable") from exc
        if not isinstance(proof, dict):
            raise PermissionError("confirmation ledger is not an object")
        seen = proof.get("readNames")
        if (proof.get("owner") != owner or not isinstance(seen, list) or len(seen) > CANDIDATE_LIMIT
                or any(not isinstance(name, str) or not ROLLOUT_NAME.fullmatch(name) for name in seen)
                or len(set(seen)) != len(seen) or len(seen) != proof.get("headersRead")
                or "result" not in proof):
            raise PermissionError("confirmation ledger does not match this delivery")

        def persist():
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=folder, delete=False) as handle:
                tmp = Path(handle.name)
                try:
                    json.dump(proof, handle)
                    handle.flush()
                    tmp.replace(local)
                finally:
                    tmp.unlink(missing_ok=True)

        yield proof, persist


def codex_worker(home, proc, processes):
    raw, files = processes.files(proc.pid)
    cwd = private_path(home, raw) if raw and Path(raw).is_absolute() else None
    worker = {"pid": proc.pid, "started": proc.started, "tty": Path(proc.tty).name,
              "cwd": str(cwd) if cwd and cwd.is_dir() else None}
    return worker, files


def cached_rollout(root, worker, files, proof):
    from sessions import codex_cli
    from sessions.member_transcript import fleet_import

    saved = proof["match"]
    if not isinstance(saved, dict) or worker != saved.get("worker"):
        return None
    saved_path = saved.get("path")
    if not isinstance(saved_path, str):
        return None
    path = Path(saved_path)
    if root not in path.parents or path.name != proof.get("file") or path.resolve() != path:
        return None
    expected = fleet_import.file_session("codex", [path], codex_root=root)
    writers, _ = codex_cli.writer_records(fleet_import, root, files)
    if not expected or (writers and writers != {expected}):
        return None
    info = path.lstat()
    identity = info.st_dev, info.st_ino
    if not stat.S_ISREG(info.st_mode) or identity != (saved.get("dev"), saved.get("ino")):
        return None
    return path, *identity


def codex_target(home, proc, processes, diagnosis, lookup_id, owner, recorded):
    from fleet_session_catalog import LSTART

    root = native_root(proc, "codex")
    if private_path(home, root) is not None:
        return None
    if not lookup_id and not recorded:
        return None
    source = (contextlib.nullcontext((recorded, None)) if recorded
              else rollout_ledger(home, lookup_id, owner))
    with source as (proof, persist):
        diagnosis["record_proof"] = proof
        worker, files = codex_worker(home, proc, processes)
        if "match" in proof:
            native = None
            if proof.get("owner") == owner:
                with contextlib.suppress(OSError, ValueError):
                    native = cached_rollout(root, worker, files, proof)
            if native is None:
                diagnosis["record_changed"] = True
            return native
        if persist is None or proof["result"] == "candidate-limit":
            return None
        native = opened_record(proc, "codex", root)
        head_bytes = 0
        if native:
            proof["method"] = "open-descriptor"
        else:
            if not worker["cwd"]:
                proof["result"] = "cwd-unproved"
                persist()
                return None
            default_root = (Path.home() / ".codex/sessions").resolve()
            if root != default_root:
                return None
            started = datetime.strptime(proc.started, LSTART)
            proof["result"] = "no-record"
            found = codex_rollout(root, Path(worker["cwd"]), started, datetime.now(), proof, persist)
            if found:
                native, head_bytes = found
        if native and proc in processes.list() and codex_worker(home, proc, processes)[0] == worker:
            path, dev, ino = native
            proof.update(result="matched", file=path.name,
                         match={"path": str(path), "dev": dev, "ino": ino, "worker": worker, "headBytes": head_bytes})
        else:
            native = None
        persist()
        return native


def target_record(home, proc, vendor, processes, diagnosis, *, lookup_id=None, owner=None, recorded=None):
    from fleet_session_catalog import LSTART

    if vendor == "codex":
        return codex_target(home, proc, processes, diagnosis, lookup_id, owner, recorded)
    root = native_root(proc, vendor)
    descriptor = opened_record(proc, vendor, root)
    if descriptor and private_path(home, descriptor[0]) is not None:
        if proc not in processes.list():
            return None
        diagnosis["record_proof"] = {"method": "open-descriptor", "result": "matched", "file": descriptor[0].name}
        return descriptor
    if private_path(home, root) is not None:
        return None
    default_root = (Path.home() / ".claude/projects").resolve()
    if root != default_root:
        return None
    proof = {"method": "private-project", "result": "no-record"}
    diagnosis["record_proof"] = proof
    cwd, _ = processes.files(proc.pid)
    work = private_path(home, cwd) if cwd and Path(cwd).is_absolute() else None
    if work is None or not work.is_dir():
        proof["result"] = "cwd-unproved"
        return None
    started = datetime.strptime(proc.started, LSTART)
    try:
        native = claude_project(root, work, started, descriptor)
    except OSError:
        return None
    if native and proc in processes.list() and processes.files(proc.pid)[0] == cwd:
        proof.update(result="matched", file=native[0].name)
        return native
    return None


def head_floor(proof):
    return ((proof or {}).get("match") or {}).get("headBytes", 0)


def rollout_bookmark(home, bound, proof):
    """Anchor a proved external file without reading its attribution header again."""
    with open_record(home, bound, verified=bound) as handle:
        stat = os.fstat(handle.fileno())
        size = stat.st_size
        floor = head_floor(proof)
        if size < floor:
            return None
        if size > floor:
            handle.seek(size - 1)
            if handle.read(1) != b"\n":
                return None
    return dict(path=bound["path"], dev=stat.st_dev, ino=stat.st_ino, offset=size, provedRollout=True)


@contextlib.contextmanager
def open_record(home, mark, *, verified=None):
    """Outside a test root accept only a fresh live binding, never one saved in a receipt."""
    guarded = private_path(home, mark["path"])
    if guarded is not None:
        with guarded.open("rb") as handle:
            yield handle
        return
    if (not verified or not verified.get("member")
            or any(mark.get(k) != verified.get(k) for k in ("member", "path", "dev", "ino"))):
        raise PermissionError("confirmation record is outside the test instance")
    path = Path(verified["path"])
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or (info.st_dev, info.st_ino) != (verified["dev"], verified["ino"]):
            raise PermissionError("the target's open record changed")
        yield handle
