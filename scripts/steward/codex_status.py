"""Read the tabbed Codex /status overlay on the live end of a terminal screen."""
import re
import sys
import time
from pathlib import Path

HEADER = re.compile(r"^\s*>_ Session status\s+v\d+\.\d+\.\d+\s*$", re.M)
TABS = re.compile(r"^\s*Overview +Configuration +Session\s*$", re.M)
FOOTER = "←/→ tabs · ↑/↓/j/k select · c copy all · esc close"
SESSION_ID = r"[\da-fA-F]{8}(?:-[\da-fA-F]{4}){3}-[\da-fA-F]{12}"


def panel(screen):
    """The active tab and its unique Session field, or no live panel."""
    text = re.sub(r"\x1b\[[\d;:]*m", "", screen).rstrip()
    if not text or text.splitlines()[-1].strip() != FOOTER:
        return "", ""
    headers = list(HEADER.finditer(text))
    if not headers:
        return "", ""
    body = text[headers[-1].end():].strip().splitlines()
    if not body or not TABS.fullmatch(body[0]) or any(line.startswith("›") for line in body):
        return "", ""
    fields = {}
    for line in body[1:-1]:
        if not line.strip():
            continue
        match = re.fullmatch(r"\s*([A-Za-z. ]+?):\s+(.*?)\s*", line)
        if not match:
            # Descriptions and rate-limit bars can wrap on the overview.
            continue
        name, value = match.groups()
        if name in fields:
            return "", ""
        fields[name] = value
    if "Session" in fields:
        sid = fields["Session"]
        if "Collaboration mode" in fields and re.fullmatch(SESSION_ID, sid):
            return "session", sid.lower()
    elif {"Directory", "Permissions"} <= fields.keys():
        return "configuration", ""
    elif "Model" in fields and ("Token usage" in fields or "Limits" in fields):
        return "overview", ""
    return "", ""


def wait_session(target, argv):
    # The caller supplies the tmux client and socket already checked by the sender.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
    from codex_composer import ControlReader
    reader = ControlReader(argv, target)
    try:
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            tab, sid = panel(reader.screen())
            if sid or not tab:
                return sid
            time.sleep(0.08)
        return ""
    finally:
        reader.close()


if __name__ == "__main__":
    if sys.argv[1] == "wait-session":
        print(wait_session(sys.argv[2], sys.argv[3:]))
    else:
        print(" ".join(filter(None, panel(sys.stdin.read()))))
