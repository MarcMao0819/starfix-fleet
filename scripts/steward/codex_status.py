"""Read the native inline and tabbed Codex /status displays."""
import re
import sys
import time
from pathlib import Path

HEADER = re.compile(r"^\s*>_ Session status\s+v\d+\.\d+\.\d+\s*$", re.M)
TABS = re.compile(r"^\s*Overview +Configuration +Session\s*$", re.M)
# A fresh signed-in session can show account usage before it has token usage.
OVERVIEW_USAGE = {"Token usage", "Limits", "Context window", "Weekly limit", "Credits"}
FOOTER = re.compile(r"←/→ tabs · ↑/↓/j/k select · c copy all(?: · u usage settings)? · esc close")
SESSION_ID = r"[\da-fA-F]{8}(?:-[\da-fA-F]{4}){3}-[\da-fA-F]{12}"


def plain(screen):
    """The pane text without the terminal's own escape sequences (links, colours, charsets)."""
    text = re.sub(r'\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)', '', screen or '')
    text = re.sub(r'\x1b\[[0-9;:?]*[ -/]*[@-~]', '', text)
    return re.sub(r'\x1b[()][0-9A-Za-z]', '', text)


def panel(screen):
    """The active tab and its unique Session field, or no live panel."""
    text = plain(screen).rstrip()
    if not text or not FOOTER.fullmatch(text.splitlines()[-1].strip()):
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
    elif "Model" in fields and OVERVIEW_USAGE.intersection(fields):
        return "overview", ""
    return "", ""


def clipped_inline_session(screen):
    """A signed-in inline /status response whose title scrolled above a short pane.

    The caller just submitted /status. Require the consecutive native account fields,
    including faint labels and the reset to normal text at the session value.
    """
    if "Session:" not in screen:
        return ""
    rows = screen.splitlines()
    text = plain(screen).splitlines()
    prompts = [i for i, line in enumerate(text) if re.match(r"^›(?: |$)", line)]
    if not prompts:
        return ""
    start = prompts[-2] + 1 if len(prompts) > 1 else 0
    body = text[start:prompts[-1]]
    session_rows = [i for i, line in enumerate(body) if line.lstrip().startswith("Session:")]
    if len(session_rows) != 1:
        return ""
    if any(">_ " in line for line in body[session_rows[0] + 1:]):
        return ""
    labels = ["Model", "Model provider", "Directory", "Permissions", "Agents.md", "Account",
              "Collaboration mode", "Session"]
    fields = []
    for line in rows[start:prompts[-1]]:
        match = re.fullmatch(r"(?:\x1b\[2m)?  ([A-Za-z. ]+): +\x1b\[0m(.+)", line)
        if not match or match[1] == "Model":
            fields = []
        if not match:
            continue
        name, value = match.groups()
        if name not in ("ChatGPT workspace", "Thread name"):
            fields.append(name)
        if (name == "Session" and fields == labels
                and line.startswith("\x1b[2m") and re.fullmatch(SESSION_ID, value.strip())):
            return value.strip().lower()
    return ""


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
    if sys.argv[1] == "clipped-inline":
        print(clipped_inline_session(sys.stdin.read()))
    elif sys.argv[1] == "wait-session":
        print(wait_session(sys.argv[2], sys.argv[3:]))
    else:
        print(" ".join(filter(None, panel(sys.stdin.read()))))
