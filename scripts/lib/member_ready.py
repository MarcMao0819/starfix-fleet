"""Verify target pane workspace trust dialogs and composer readiness for new members."""
from pathlib import Path
import re
import subprocess
import sys

SCRIPTS = Path(__file__).resolve().parents[1]
LIB = Path(__file__).resolve().parent
for _path in (str(LIB), str(SCRIPTS)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import agy_composer  # noqa: E402
import claude_composer  # noqa: E402
import codex_composer  # noqa: E402
from steward import handoff_terminal  # noqa: E402

ANSI_OSC = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
ANSI_CSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
ANSI_CHARSET = re.compile(r"\x1b[()][0-9A-Za-z]")
SGR_COLOR = re.compile(r"\x1b\[(?:[0-9;]*;)?(?:2|3[0-9]|9[0-7])(?:;|m)")

STARTUP_OR_WORK = re.compile(
    r"starting MCP servers?|MCP startup in progress|waiting for startup|esc to (?:interrupt|in…)|tab to queue",
    re.I,
)
CURSOR_PROMPT = re.compile(r"〔[^〕\n]+〕下一句（同一会话，带上下文；/quit 退出）>\s*$")

TOOL_APPROVAL = re.compile(
    r"Do you want to (?:proceed|allow|run|continue)\b|"
    r"Allow (?:this (?:command|action|tool)|command|execution)\b|"
    r"Allow access to (?:this )?file\?|"
    r"Run (?:this )?command\?|"
    r"Permission required\b|"
    r"Yes,\s*(?:run command|allow)\b",
    re.I,
)

AGY_TRUST_PROMPT = re.compile(r"do you trust the contents of this project\?|do you trust\b.*trust this folder|trust this folder", re.I | re.S)
CLAUDE_TRUST_PROMPT = re.compile(
    r"do you trust the files in this folder\?|"
    r"quick safety check:.*(?:trust|created)|"
    r"yes,\s*i trust this folder",
    re.I | re.S,
)
CODEX_FOLDER_NOTICE = (
    "Trust this folder? Codex can read, edit, and run files here, subject to your permission settings. "
    "Folder settings can run code automatically, even without a model request. "
    "Continue only if you trust these files. Your trust decision will be saved."
)
CODEX_TRUST_PROMPT = re.compile(r"do you trust the contents of this directory\?|trust this folder\?", re.I)


def plain_screen(frame):
    text = ANSI_OSC.sub("", frame or "")
    text = ANSI_CSI.sub("", text)
    text = ANSI_CHARSET.sub("", text)
    return text.replace("\x00", "")


def _rendered_matches(rows, target):
    offsets = {0}
    for index, row in enumerate(rows):
        offsets = {
            pos + len(sep) + len(row)
            for pos in offsets
            for sep in (("", " ") if index else ("",))
            if target.startswith(sep + row, pos)
        }
        if not offsets:
            return False
    return len(target) in offsets


def _expected_forms(expected_cwd):
    raw = Path(expected_cwd).expanduser()
    resolved = raw.resolve()
    forms = {str(raw), str(resolved)}
    home_raw = Path.home()
    home_resolved = home_raw.resolve()
    for path, home in ((raw, home_raw), (resolved, home_resolved)):
        try:
            rel = path.relative_to(home)
        except ValueError:
            continue
        forms.add("~" if str(rel) == "." else "~/" + str(rel))
    return resolved, forms


def _clean_path_line(line):
    return line.strip().strip("│┃").strip()


def path_matches_expected(path_lines, expected_cwd):
    """Require the complete displayed workspace path to resolve identically to expected_cwd."""
    if not expected_cwd or not path_lines:
        return False
    cleaned = [_clean_path_line(line) for line in path_lines]
    cleaned = [line for line in cleaned if line]
    if not cleaned:
        return False
    if not cleaned[0].startswith(("/", "~/")):
        return False
    if any("..." in line or "…" in line for line in cleaned):
        return False
    try:
        expected_resolved, forms = _expected_forms(expected_cwd)
    except OSError:
        return False
    for form in forms:
        if _rendered_matches(cleaned, form):
            return True
    for joined in ("".join(cleaned), " ".join(cleaned)):
        if not joined.startswith(("/", "~/")):
            continue
        if ".." in Path(joined).parts:
            continue
        try:
            if Path(joined).expanduser().resolve() == expected_resolved:
                return True
        except OSError:
            continue
    return False


def _extract_after_heading(lines, heading_re, stop_re):
    for index, line in enumerate(lines):
        if not heading_re.search(line):
            continue
        collected = []
        for follow in lines[index + 1:]:
            stripped = _clean_path_line(follow)
            if not stripped:
                if collected:
                    break
                continue
            if stop_re.search(stripped):
                break
            collected.append(stripped)
        if collected:
            return collected
    return []


def _extract_standalone_path_block(lines, before_index):
    blocks = []
    current = []
    for line in lines[:before_index]:
        stripped = _clean_path_line(line)
        stripped = re.sub(r"^(?:You are in|Folder|Directory|Path|目录|路径)\s*[:：]?\s*", "", stripped, flags=re.I)
        if not stripped:
            if current:
                blocks.append(current)
                current = []
            continue
        if current:
            if re.match(r"^(?:[>❯›]|Do you|Trust|Quick safety|Antigravity|Codex|Claude)", stripped, re.I):
                blocks.append(current)
                current = []
                continue
            current.append(stripped)
        elif stripped.startswith(("/", "~/")):
            current.append(stripped)
    if current:
        blocks.append(current)
    return blocks


def _select_yes_option(lines, yes_pattern, no_pattern):
    yes_sel = re.compile(r"^\s*[│┃]?\s*[>❯›]\s*(?:[12][.)]\s*)?" + yes_pattern, re.I)
    no_sel = re.compile(r"^\s*[│┃]?\s*[>❯›]\s*(?:[12][.)]\s*)?" + no_pattern, re.I)
    yes_opt = re.compile(r"^\s*[│┃]?\s*(?:[>❯›]\s*)?(?:[12][.)]\s*)?" + yes_pattern, re.I)
    if any(yes_sel.match(ln) for ln in lines):
        return "Enter"
    no_idx = next((i for i, ln in enumerate(lines) if no_sel.match(ln)), None)
    yes_idx = next((i for i, ln in enumerate(lines) if yes_opt.match(ln)), None)
    if no_idx is not None and yes_idx is not None and yes_idx != no_idx:
        return "Down" if yes_idx > no_idx else "Up"
    return "refuse"


def _agy_trust(frame, plain, expected_cwd):
    lines = plain.splitlines()
    state, _ = agy_composer.inspect(
        agy_composer.tmux_rows(frame),
        monochrome=not SGR_COLOR.search(frame),
        report_rate_limit=False,
    )
    is_trust = bool(AGY_TRUST_PROMPT.search(plain))
    if not is_trust:
        if state == "DIALOG" or TOOL_APPROVAL.search(plain):
            return "refuse"
        return None
    if TOOL_APPROVAL.search(plain):
        return "refuse"
    path_lines = _extract_after_heading(
        lines,
        re.compile(r"^\s*[│┃]?\s*Accessing workspace:\s*$", re.I),
        re.compile(r"do you trust|trust this folder", re.I),
    )
    if not path_lines:
        question = next((i for i, ln in enumerate(lines) if re.search(r"do you trust|trust this folder", ln, re.I)), len(lines))
        blocks = _extract_standalone_path_block(lines, question)
        if len(blocks) == 1:
            path_lines = blocks[0]
    if not path_matches_expected(path_lines, expected_cwd):
        return "refuse"
    return _select_yes_option(lines, r"Yes,\s*I trust this folder\b", r"No\b")


def _codex_trust(plain, expected_cwd):
    lines = plain.splitlines()
    non_empty = [_clean_path_line(line) for line in lines if _clean_path_line(line)]
    # Format A: Folder access screen (exact notice + options).
    if non_empty and non_empty[0] == "Folder access" and non_empty[-1] == "enter continue · esc back":
        notice_idx = next((i for i, ln in enumerate(non_empty) if ln.startswith("Trust this folder?")), None)
        if notice_idx is None or notice_idx < 2 or len(non_empty) < notice_idx + 4:
            return "refuse"
        path_lines = non_empty[1:notice_idx]
        notice = " ".join(non_empty[notice_idx:-3])
        options = non_empty[-3:-1]
        if notice != CODEX_FOLDER_NOTICE or not path_matches_expected(path_lines, expected_cwd):
            return "refuse"
        if options == ["› 1. Trust and continue", "2. Back to Agent Command Center"]:
            return "Enter"
        if options == ["1. Trust and continue", "› 2. Back to Agent Command Center"]:
            return "Up"
        return "refuse"
    if not CODEX_TRUST_PROMPT.search(plain):
        if TOOL_APPROVAL.search(plain):
            return "refuse"
        return None
    if TOOL_APPROVAL.search(plain):
        return "refuse"
    question = next((i for i, ln in enumerate(lines) if CODEX_TRUST_PROMPT.search(ln)), len(lines))
    blocks = _extract_standalone_path_block(lines, question)
    if len(blocks) != 1 or not path_matches_expected(blocks[0], expected_cwd):
        return "refuse"
    return _select_yes_option(lines, r"(?:Yes|Trust)\b", r"(?:No|Back)\b")


def _claude_trust(frame, plain, expected_cwd):
    lines = plain.splitlines()
    is_trust = bool(CLAUDE_TRUST_PROMPT.search(plain))
    if not is_trust:
        state, _ = claude_composer.inspect(
            claude_composer.tmux_rows(frame),
            monochrome=not SGR_COLOR.search(frame),
            report_rate_limit=False,
        )
        if state == "DIALOG" or TOOL_APPROVAL.search(plain):
            return "refuse"
        return None
    if TOOL_APPROVAL.search(plain):
        return "refuse"
    path_lines = _extract_after_heading(
        lines,
        re.compile(r"^\s*[│┃]?\s*Accessing workspace:\s*$", re.I),
        re.compile(r"quick safety check|do you trust|yes,\s*(?:i trust|proceed)", re.I),
    )
    if not path_lines:
        stop = next(
            (i for i, ln in enumerate(lines) if re.search(r"yes,\s*(?:i trust|proceed)|1\.\s+yes", ln, re.I)),
            len(lines),
        )
        blocks = _extract_standalone_path_block(lines, stop)
        if len(blocks) == 1:
            path_lines = blocks[0]
    if not path_matches_expected(path_lines, expected_cwd):
        return "refuse"
    return _select_yes_option(lines, r"Yes\b.*(?:trust|proceed)", r"No\b")


def trust_decision(vendor, frame, expected_cwd):
    """Classify a workspace trust dialog on the owned pane.

    Returns:
      - None: no trust/approval dialog is shown.
      - 'Enter' / 'Up' / 'Down': verified workspace trust dialog whose complete
        path matches expected_cwd.
      - 'refuse': trust dialog with mismatched/unknown/truncated path, or any
        tool/command approval dialog. Caller must not press any key.
    """
    plain = plain_screen(frame)
    key = (vendor or "").strip().casefold()
    if key == "agy":
        return _agy_trust(frame, plain, expected_cwd)
    if key in ("codex", "glm", "minimax"):
        return _codex_trust(plain, expected_cwd)
    if key == "claude":
        return _claude_trust(frame, plain, expected_cwd)
    if key in ("cursor", "cursor-agent", "cursor-crew"):
        if re.search(r"Workspace Trust Required|Do you trust", plain, re.I):
            return "refuse"
        return None
    if re.search(r"Do you trust|Trust this folder", plain, re.I) or TOOL_APPROVAL.search(plain):
        return "refuse"
    return None


def codex_welcome_can_enter(frame, message=None):
    """The new pane shows a composer with neither a working turn nor an approval."""
    if (trust_decision("codex", frame, None) is not None
            or codex_composer.submit_key(frame, new_member_welcome=True) != "Enter"):
        return False
    if message is None:
        return True
    state, draft = codex_composer.inspect(claude_composer.tmux_rows(frame))
    return state == "DRAFT_PRESENT" and claude_composer.matches(draft, message)


def _legacy_classify(cli, plain):
    proc = subprocess.run(
        ["/bin/bash", "-c", 'source "$1"; classify_composer "$2" "$(cat)"',
         "member-ready", str(LIB / "composer.sh"), cli],
        input=plain, capture_output=True, text=True, timeout=5, check=True,
    )
    return proc.stdout.strip() == "IDLE"


def is_ready(vendor, frame):
    """Return True only when the target vendor's composer is visibly IDLE."""
    plain = plain_screen(frame)
    key = (vendor or "").strip().casefold()
    if key == "agy":
        state, _ = agy_composer.inspect(
            agy_composer.tmux_rows(frame),
            monochrome=not SGR_COLOR.search(frame),
            report_rate_limit=False,
        )
        return state == "IDLE"
    if key in ("cursor", "cursor-agent", "cursor-crew"):
        lines = [line.strip() for line in plain.splitlines() if line.strip()]
        return bool(lines and CURSOR_PROMPT.fullmatch(lines[-1]))
    if key == "opencode":
        state, _ = handoff_terminal.opencode_box(plain)
        if state == "IDLE":
            return True
        if re.search(r"^\s*(?:┃\s+)?(?:Build|Plan)(?: auto)? · ", plain, re.M):
            return False
        return _legacy_classify("opencode", plain)
    if key in ("codex", "glm", "minimax"):
        if STARTUP_OR_WORK.search(plain) or trust_decision(vendor, frame, None) is not None:
            return False
        # Older terminals draw the empty composer with a different chevron.
        if "OpenAI Codex" not in plain and not re.search(r"(?m)^›(?: |$)", plain):
            frame = re.sub(r"(?m)^[❯»][ \t]*$", "› ", frame)
        state, _ = codex_composer.inspect(claude_composer.tmux_rows(frame))
        return state == "IDLE"
    if key == "claude":
        if re.search(r"(?m)^─{4,}\s*$", plain) and re.search(r"(?m)^❯(?:[ \xa0]|$)", plain):
            if STARTUP_OR_WORK.search(plain):
                return False
            state, _ = claude_composer.inspect(
                claude_composer.tmux_rows(frame),
                monochrome=not SGR_COLOR.search(frame),
                report_rate_limit=False,
            )
            return state == "IDLE"
        return _legacy_classify("claude", plain)
    return _legacy_classify(key or "shared-prompt", plain)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--claude-welcome"]:
        frame = sys.stdin.read()
        raise SystemExit(0 if frame.strip() and trust_decision("claude", frame, sys.argv[2]) is None else 1)
    raise SystemExit(0 if codex_welcome_can_enter(sys.stdin.read(), *sys.argv[1:]) else 1)
