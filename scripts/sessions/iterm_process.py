"""Read the terminal identity of a local macOS process."""

import ctypes
import os
from pathlib import Path
import re
import struct
import sys

from fleet_session_catalog import UUID


def _env_from_args(data, key):
    header = struct.calcsize("=i")
    argc, = struct.unpack_from("=i", data)
    offset = data.index(b"\0", header) + 1
    while data[offset] == 0:
        offset += 1
    for _ in range(argc):
        offset = data.index(b"\0", offset) + 1
    for entry in data[offset:].split(b"\0"):
        if not entry:
            break
        if entry.startswith(key):
            return entry[len(key):]
    return None


def _session_from_args(data):
    value = _env_from_args(data, b"ITERM_SESSION_ID=")
    if value:
        session = value.rsplit(b":", 1)[-1].decode("ascii")
        return session if re.fullmatch(UUID, session) else None
    return None


def _process_value(pid, select):
    # Project one field locally. Never log or cache the environment block.
    if sys.platform != "darwin":
        return None
    query = (ctypes.c_int * 3)(1, 49, pid)  # CTL_KERN, KERN_PROCARGS2, pid
    size = ctypes.c_size_t()
    sysctl = ctypes.CDLL(None).sysctl
    if sysctl(query, 3, None, ctypes.byref(size), None, 0) or not size.value:
        return None
    buffer = ctypes.create_string_buffer(size.value)
    if sysctl(query, 3, buffer, ctypes.byref(size), None, 0):
        return None
    try:
        return select(buffer[:size.value])
    except (IndexError, ValueError, struct.error):
        return None


def process_iterm_session(pid):
    return _process_value(pid, _session_from_args)


def process_codex_home(pid):
    value = _process_value(pid, lambda data: _env_from_args(data, b"CODEX_HOME="))
    if value and os.path.isabs(value):
        return Path(os.fsdecode(value))
    return None
