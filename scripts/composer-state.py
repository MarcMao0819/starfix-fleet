#!/usr/bin/env python3
"""Report the current composer state for one terminal."""
import argparse
from pathlib import Path
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

from lib.composer_state import CODES, query


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--tmux", metavar="TARGET")
    target.add_argument("--iterm", metavar="SESSION")
    parser.add_argument("--socket", metavar="PATH")
    parser.add_argument("--cli", metavar="VENDOR")
    args = parser.parse_args(argv)
    if args.iterm is not None and args.socket is not None:
        parser.error("--socket requires --tmux")
    try:
        if args.tmux is not None:
            state, detail = query("tmux", args.tmux, socket=args.socket, vendor=args.cli)
        else:
            state, detail = query("iterm", args.iterm, vendor=args.cli)
    except Exception:
        print("composer-state: read failed", file=sys.stderr)
        return 1
    print(state, detail)
    return CODES[state]


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
