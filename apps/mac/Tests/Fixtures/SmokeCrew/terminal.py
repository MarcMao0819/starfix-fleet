#!/usr/bin/env python3
"""Record terminal exits and simulate one tmux pane, without launching anything."""
import json
import os
import sys
from pathlib import Path

home = Path(os.environ["FLEET_HOME"])
program = Path(sys.argv[0]).name
args = sys.argv[1:]
with (home / "terminal.jsonl").open("a", encoding="utf-8") as log:
    log.write(json.dumps([program, *args]) + "\n")
# macOS temporary paths arrive both as /tmp and /private/tmp, and /var and /private/var.
socket = os.path.realpath(args[1]) if len(args) > 1 else ""
if program != "tmux" or args[:1] != ["-S"] or socket != os.path.realpath(home / "crew.sock"):
    sys.exit(1)

args = args[2:]
if args[:1] == ["-u"]:
    args = args[1:]
command = args[0]
token = home / "session-env"
draft = home / "draft"
tty = str(home / "fixture-tty")
if command == "new-session":
    token.write_text(next(value for value in args if value.startswith("FLEET_IMPORT_TOKEN=")))
    print("42|$1|%1|43|0|0")
elif not token.exists():
    sys.exit("no server running")
elif command == "has-session":
    sys.exit(0 if args[-1] == "=smoke-crew" else 1)
elif command == "list-panes":
    if "=smoke-crew:" not in args:
        sys.exit("can't find session")
    print(f"$1|%1|{tty}|0|0|1|1" if "-s" in args else f"$1|{tty}")
elif command == "show-environment":
    print(token.read_text())
elif command == "if-shell" and "respawn-pane" in args[-1]:
    print("alive")
elif command == "display-message":
    print({"#{pane_current_command}": "python3", "#{pane_id}": "%1",
           "#{pane_tty}": tty, "#{cursor_y} #{cursor_x}": "5 10"}.get(args[-1], ""))
elif command == "capture-pane":
    print("〔smoke-crew〕下一句（同一会话，带上下文；/quit 退出）> " +
          (draft.read_text() if draft.exists() else ""))
elif command == "send-keys" and "-l" in args:
    draft.write_text(args[-1])
elif command == "send-keys" and args[-1] == "Enter":
    draft.write_text("")
elif command != "resize-window":
    sys.exit(1)
