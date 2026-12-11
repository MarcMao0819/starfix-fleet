"""Private stable copies for desktop history readers, including pending SQLite WAL pages."""
import atexit
import ctypes
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path

_lock = threading.RLock()
_copies = {}


@atexit.register
def clear_snapshots():
    with _lock:
        for _, _, directory, _ in _copies.values():
            directory.cleanup()
        _copies.clear()


def stamp(path):
    try:
        stat = path.stat()
        head = tail = b""
        if stat.st_size > 0:
            with path.open("rb") as handle:
                head = handle.read(64)
                if stat.st_size > 64:
                    handle.seek(max(0, stat.st_size - 32))
                    tail = handle.read(32)
        return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, head, tail
    except FileNotFoundError:
        return None


def copy_file(source, dest):
    # APFS copy-on-write keeps even multi-GB history snapshots cheap.
    if sys.platform == "darwin":
        if ctypes.CDLL(None).clonefile(os.fsencode(source), os.fsencode(dest), 0) == 0:
            return
    shutil.copyfile(source, dest)


@contextmanager
def database_copy(src):
    name = src.name
    wal = src.with_name(name + "-wal")
    with _lock:
        for _ in range(3):
            version = stamp(src), stamp(wal)
            if version[0] is None:
                raise FileNotFoundError(src)
            cached = _copies.get(src)
            if cached and cached[:2] == (src, version):
                break
            directory = tempfile.TemporaryDirectory(prefix="fleet-desktop-")
            dest = Path(directory.name) / name
            try:
                copy_file(src, dest)
                if version[1]:
                    copy_file(wal, dest.with_name(wal.name))
                if version != (stamp(src), stamp(wal)):
                    directory.cleanup()
                    continue
                if cached:
                    cached[2].cleanup()
                cached = src, version, directory, dest
                _copies[src] = cached
                break
            except FileNotFoundError:
                directory.cleanup()
            except OSError:
                directory.cleanup()
                raise
        else:
            raise OSError("会话库正在变化，请重试")
        conn = sqlite3.connect(cached[3])
        conn.execute("PRAGMA query_only=ON")
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()


def bundle_availability(bundle_id):
    """Read Launch Services and the application index; neither lookup opens an app."""
    if sys.platform != "darwin":
        return "missing"
    running = subprocess.run(["/usr/bin/lsappinfo", "find", f"bundleID={bundle_id}"],
                             capture_output=True, text=True, timeout=4)
    if running.returncode == 0 and running.stdout.strip().startswith("ASN:"):
        return "running"
    installed = subprocess.run(["/usr/bin/mdfind", f"kMDItemCFBundleIdentifier == '{bundle_id}'"],
                               capture_output=True, text=True, timeout=4)
    return "installed" if any(Path(path).is_dir() for path in installed.stdout.splitlines()) else "missing"
