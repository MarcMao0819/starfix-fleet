"""Real capture-pane -e frames. Omit rotating tips and supply disposable session IDs.

The older binaries used a loopback Responses provider. The signed-in 0.177.3
capture used an 80x24 private tmux pane in a disposable repository, with a
foreground sleep for the working turn. Paths, account and usage values, links,
model names and clock times are scrubbed.
"""
import json
from pathlib import Path
from uuid import UUID


def codex_screen(version, name):
    source = Path(__file__).with_name("codex-tmux") / (version + ".json")
    frame = json.loads(source.read_text(encoding="utf-8"))[name]
    return frame.replace("{old_session}", str(UUID(int=1))).replace("{new_session}", str(UUID(int=2)))


def account_screen(version, name, session=None):
    """Signed-in account on a detached tmux pane. Only the test supplies the ID."""
    source = Path(__file__).with_name("codex-account") / (version + ".json")
    return json.loads(source.read_text(encoding="utf-8"))[name].replace("{session}", session or str(UUID(int=2)))
