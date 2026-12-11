"""Real capture-pane -e frames. Omit rotating tips and supply disposable session IDs.

Both standalone binaries ran in private tmux sessions. A loopback Responses provider
held a turn open. The newer installation had one malformed fixture skill to show
the warning footer. Newlines, SGR sequences and input/queue/status rows are preserved.
"""
import json
from pathlib import Path
from uuid import UUID


def codex_screen(version, name):
    source = Path(__file__).with_name("codex-tmux") / (version + ".json")
    frame = json.loads(source.read_text(encoding="utf-8"))[name]
    return frame.replace("{old_session}", str(UUID(int=1))).replace("{new_session}", str(UUID(int=2)))
