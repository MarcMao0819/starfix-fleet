"""Temporarily authorize just the loopback test forward. Never print key material."""
import contextlib
import os
import stat


@contextlib.contextmanager
def locked_file(path, create=False):
    import fcntl
    flags = os.O_RDWR | os.O_NOFOLLOW
    if create:
        flags |= os.O_CREAT
    with os.fdopen(os.open(path, flags, 0o600), "r+b", buffering=0) as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise RuntimeError("test authorization path is not a regular file")
        yield stream


@contextlib.contextmanager
def test_forward(path, backup, public, port, *, loopback_v6=False, command="/usr/bin/false"):
    addresses = "127.0.0.1,::1" if loopback_v6 else "127.0.0.1"
    line = (f'restrict,port-forwarding,permitopen="127.0.0.1:{port}",'
            f'from="{addresses}",command="{command}" {public}\n').encode()
    created = not path.exists()
    with locked_file(path, create=True) as stream:
        before = stream.read()
        with os.fdopen(os.open(backup, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as saved:
            saved.write(before)
            saved.flush()
            os.fsync(saved.fileno())
        prefix = b"\n" if before and not before.endswith(b"\n") else b""
        stream.write(prefix + line)
        os.fsync(stream.fileno())
    try:
        yield
    finally:
        if path.exists():
            with locked_file(path) as stream:
                current = stream.read()
                kept = b"".join(row for row in current.splitlines(keepends=True) if row != line)
                if current == before + prefix + line:
                    kept = before
                if kept != current:
                    # Leave the common prefix in place, including any independent edits.
                    offset = current.index(line)
                    if kept == before:
                        offset = min(offset, len(before))
                    stream.seek(offset)
                    stream.write(kept[offset:])
                    stream.truncate(len(kept))
                    os.fsync(stream.fileno())
                if created and not kept:
                    path.unlink()
