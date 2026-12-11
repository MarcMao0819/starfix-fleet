"""Publish one private discovery record and retire it when its board exits."""
from contextlib import contextmanager
import fcntl
import json
import os
import stat
import uuid


RECORD = ".fleet-board.json"


def owned_record(info):
    return (stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
            and info.st_nlink == 1)


def private_file(info):
    return owned_record(info) and stat.S_IMODE(info.st_mode) == 0o600


def legacy_public_record(fd, info):
    # Older launchers could leave public port/pid/instance metadata under the
    # caller's umask. Recognize it only for replacement, never for attachment.
    if (not owned_record(info) or stat.S_IMODE(info.st_mode) not in (0o640, 0o604, 0o644)
            or not 0 < info.st_size <= 4096):
        return False
    data = os.pread(fd, info.st_size + 1, 0)
    if len(data) != info.st_size:
        return False
    try:
        record = json.loads(data)
    except (ValueError, RecursionError):
        return False
    return (isinstance(record, dict) and record.keys() == {"port", "pid", "instance"}
            and type(record["port"]) is int and 1 <= record["port"] <= 65535
            and type(record["pid"]) is int and record["pid"] > 0
            and isinstance(record["instance"], str) and bool(record["instance"]))


@contextmanager
def directory_lock(directory):
    # The native launcher holds its own start lock while waiting for publication.
    # Lock the opened directory itself, which also stays pinned across renames.
    fcntl.flock(directory, fcntl.LOCK_EX)
    try:
        yield
    finally:
        fcntl.flock(directory, fcntl.LOCK_UN)


def check_previous(directory):
    try:
        fd = os.open(RECORD, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY,
                     dir_fd=directory)
    except FileNotFoundError:
        return
    try:
        info = os.fstat(fd)
        if not private_file(info) and not legacy_public_record(fd, info):
            raise PermissionError("Invalid board discovery file")
    finally:
        os.close(fd)


def unlink_ours(directory, name, handle):
    try:
        current = os.stat(name, dir_fd=directory, follow_symlinks=False)
    except FileNotFoundError:
        return
    own = os.fstat(handle.fileno())
    if os.path.samestat(own, current) and (name != RECORD or private_file(own)):
        os.unlink(name, dir_fd=directory)


@contextmanager
def published(home, record):
    if not home:
        yield
        return
    directory = os.open(home, os.O_RDONLY | os.O_DIRECTORY)
    try:
        temp = ".board-" + uuid.uuid4().hex
        fd = os.open(temp, os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW, 0o600, dir_fd=directory)
        with os.fdopen(fd, "w+b") as handle:
            data = json.dumps(record).encode("ascii")
            try:
                with directory_lock(directory):
                    if not private_file(os.fstat(fd)):
                        raise PermissionError("Invalid private board file")
                    handle.write(data)
                    handle.flush()
                    check_previous(directory)
                    if not os.path.samestat(os.stat(home), os.fstat(directory)):
                        raise OSError("Board directory changed")
                    os.replace(temp, RECORD, src_dir_fd=directory, dst_dir_fd=directory)
                yield
            finally:
                with directory_lock(directory):
                    # Keep the descriptor open so an unlinked inode cannot be reused.
                    # A legacy writer may have rewritten the same inode in place.
                    unlink_ours(directory, temp, handle)
                    if private_file(os.fstat(fd)) and os.pread(fd, len(data) + 1, 0) == data:
                        unlink_ours(directory, RECORD, handle)
    finally:
        os.close(directory)
