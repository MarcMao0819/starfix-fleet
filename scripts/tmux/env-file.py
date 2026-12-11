#!/usr/bin/env python3
"""Load literal KEY=VALUE entries inside the new tmux pane."""

import os
import re
import stat
import sys


def safe_file(info):
    return stat.S_ISREG(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o600 and info.st_uid == os.getuid()


def main():
    path = os.path.expanduser(sys.argv[2])
    if sys.argv[1] == "check":
        if not safe_file(os.lstat(path)):
            raise ValueError
        return
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, encoding="utf-8") as handle:
        if not safe_file(os.fstat(handle.fileno())):
            raise ValueError
        entries = {}
        for line in handle:
            line = line.rstrip("\n")
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            key, sep, value = line.partition("=")
            if not sep or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key) or "\0" in value:
                raise ValueError
            entries[key] = value
    os.execvpe(sys.argv[3], sys.argv[3:], {**os.environ, **entries})


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError):
        sys.exit("env_file 须为当前用户拥有的 600 普通文件，每行使用 KEY=VALUE")
