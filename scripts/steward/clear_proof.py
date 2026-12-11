# -*- coding: utf-8 -*-
"""Prove from the target terminal itself that a lazy handoff really moved the member.

A lazy vendor's new rollout only lands after its first turn, so the roster can never
be the evidence that the switch happened. The product's own status display names the
new session, and the old record must have stopped growing. A welcome page, a uuid
quoted in the old chat, an unchanged old file or a bare delivery receipt never
confirm a switch.
"""

import importlib.util
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.dirname(HERE)
LIB = os.path.join(SCRIPTS, 'lib')
for _path in (SCRIPTS, LIB):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from claude_composer import tmux_rows
from codex_composer import EXAMPLES as CODEX_EXAMPLES
from sessions.tmux_activity import tmux_command
from steward import codex_status
from steward.handoff_terminal import CODEX_SESSION_LINE, card_labels, codex_card, plain, vendor_label

# The Codex family writes its new rollout only after the first turn.
LAZY_VENDORS = ('codex', 'glm', 'minimax')
SESSION_ID = re.compile(r'[\da-fA-F]{8}(?:-[\da-fA-F]{4}){3}-[\da-fA-F]{12}')
ITERM_SCRIPT = """on run argv
tell application "iTerm2"
repeat with w in windows
repeat with t in tabs of w
repeat with s in sessions of t
if (id of s) is (item 1 of argv) then return (contents of s)
end repeat
end repeat
end repeat
end tell
end run
"""
_FLEET_MEMBER = None
_WORKTREE_QUESTION = 'Where should the new conversation run?'
# The choice line itself, optionally followed by the product's own description. Extra words are not it.
_WORKTREE_CHOICE = re.compile(
    r'^\s*›\s*1\.\s+Use current Git worktree'
    r'(?:\s+Keep using the current working directory)?\s*$')
_WORKTREE_MENU = re.compile(
    r'^\s*(?:2\.\s+Create new Git worktree\b.*|enter select\s*·\s*esc back)\s*$', re.I)
ENTER_SCRIPT = """on run argv
tell application "iTerm2"
repeat with w in windows
repeat with t in tabs of w
repeat with s in sessions of t
if (id of s) is (item 1 of argv) then
tell s to write text (character id 13) newline NO
return "OK"
end if
end repeat
end repeat
end repeat
end tell
end run
"""


def tmux_pane_tty(session):
    """The tty of the pane this session shows now, or '' when it cannot be read."""
    argv = tmux_command() + ['display-message', '-p', '-t', '=%s:' % session, '#{pane_tty}']
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return ''
    if proc.returncode:
        return ''
    return os.path.basename((proc.stdout or '').strip())


def tmux_screen(session, expect_tty=''):
    """One pane capture with the terminal's own colour codes kept.

    The pane must still be the member's own: when the foreground tty is known and
    the pane cannot be shown to sit on it, nothing is read.
    """
    if expect_tty and tmux_pane_tty(session) != os.path.basename(str(expect_tty)):
        return ''
    argv = tmux_command() + ['capture-pane', '-e', '-p', '-J', '-S', '-60', '-t', '=%s:' % session]
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=15, check=False)
    except (OSError, subprocess.SubprocessError):
        return ''
    return proc.stdout if proc.returncode == 0 else ''


def iterm_running():
    """Whether iTerm2 is up. The read must never start it."""
    try:
        proc = subprocess.run(['osascript', '-e', 'application "iTerm2" is running'],
                              capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    return 'true' in (proc.stdout or '').lower()


def iterm_screen(iterm_id):
    """One iTerm session's text, or '' when it cannot be read.

    Same read the sender uses, so the steward never needs the iterm2 module.
    """
    if not iterm_id or not iterm_running():
        return ''
    try:
        proc = subprocess.run(['osascript', '-', str(iterm_id)], input=ITERM_SCRIPT,
                              capture_output=True, text=True, timeout=20, check=False)
    except (OSError, subprocess.SubprocessError):
        return ''
    return proc.stdout if proc.returncode == 0 else ''


def screen_reader(root, key, row):
    """The target terminal's own screen; '' when it cannot be read."""
    if not isinstance(row, dict):
        return ''
    if row.get('backend') == 'tmux':
        session = row.get('session') or key
        live = row.get('_handoff_live') or {}
        return tmux_screen(session, live.get('tty') or '') if session else ''
    if row.get('backend') == 'iterm':
        from sessions.member_transcript import full_iterm_id
        return iterm_screen(full_iterm_id(row.get('iterm')))
    return ''


def composer_state(vendor, screen):
    """The state of the visible composer: IDLE, DRAFT_PRESENT, WORKING or BUSY."""
    label = vendor_label(vendor)
    if not screen:
        return 'BUSY', ''
    if label == 'Codex':
        if codex_status.panel(screen)[0]:
            return 'BUSY', ''
        from lib.composer_state import sender_inspection
        state, body = sender_inspection('codex', tmux_rows(screen))
        if state == 'DRAFT_PRESENT' and body.strip() in CODEX_EXAMPLES:
            # An unstyled prompt can follow a coloured /status card. A styled
            # prompt has already distinguished the placeholder from typed text.
            prompt = next((line for line in reversed(screen.splitlines()) if plain(line).startswith('› ')), '')
            if '\x1b[' not in prompt:
                return 'IDLE', ''
        return state, body
    return 'BUSY', ''


_ZERO_CONTEXT_FOOTER = re.compile(
    r'\b(?:Context\s+(?:100%\s+left|0%\s+used)|(?:100%\s+context\s+left|0%\s+context\s+used))\b', re.I)
_NONZERO_CONTEXT_FOOTER = re.compile(
    r'\bContext\s+(?:(?!100%)\d+%\s+left|(?!0%)\d+%\s+used)\b', re.I)


def fresh_context_screen(vendor, screen):
    """True when a Codex-family terminal is idle and its live footer shows zero context used.

    Only the footer below the live composer prompt counts: chat scrollback quoting
    zero context, a bare welcome page without a context readout, a non-zero footer,
    a draft in the composer, a worktree picker, or another vendor never counts.
    """
    if vendor_label(vendor) != 'Codex' or not screen:
        return False
    if worktree_prompt(vendor, screen):
        return False
    if composer_state(vendor, screen)[0] != 'IDLE':
        return False
    lines = plain(screen).splitlines()
    prompt = next((i for i in range(len(lines) - 1, -1, -1) if re.match(r'^›(?: |$)', lines[i])), None)
    if prompt is None:
        return False
    footer = '\n'.join(lines[prompt + 1:])
    if not footer.strip():
        return False
    return bool(_ZERO_CONTEXT_FOOTER.search(footer)) and not bool(_NONZERO_CONTEXT_FOOTER.search(footer))


def session_ids(screen):
    """Every session id a screen shows, lower-cased; only ids are kept, never the text."""
    return sorted({sid.lower() for sid in SESSION_ID.findall(plain(screen))})


def status_shape(screen):
    """Why a screen gave no session, without any of its text: header, session lines, card labels."""
    card = codex_card(screen)
    return {'header': bool(card), 'session_lines': len(re.findall(CODEX_SESSION_LINE, card, re.M)),
            'labels': card_labels(card)}


def record_size(path):
    """The size of the record file; None when it cannot be measured."""
    try:
        return os.path.getsize(str(path))
    except OSError:
        return None


def _fleet_member():
    """The roster's own captain rule, taken from the one place that owns it."""
    global _FLEET_MEMBER
    if _FLEET_MEMBER is None:
        spec = importlib.util.spec_from_file_location(
            'fleet_member', os.path.join(SCRIPTS, 'fleet-member.py'))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _FLEET_MEMBER = module
    return _FLEET_MEMBER


def direct_captain(row, members):
    """The member's own captain. Never the member itself, never above it."""
    captain = _fleet_member().captain_of(row, members)
    return captain if isinstance(captain, str) and captain else None


def worktree_prompt(vendor, screen):
    """True when a Codex-family terminal is asking to keep the current git worktree.

    The question and one highlighted first choice sit on the live tail. The choice text is
    that line, and the product's own description may follow it. A buried question, any other
    tail line, a different highlight, or any other vendor is not accepted.
    """
    if vendor_label(vendor) != 'Codex' or not screen:
        return False
    lines = plain(screen).splitlines()
    # A pane capture keeps the blank rows under the picker. They are not later content.
    while lines and not lines[-1].strip():
        lines.pop()
    question_at = next((i for i in range(len(lines) - 1, -1, -1)
                        if lines[i].strip() == _WORKTREE_QUESTION), None)
    if question_at is None or len(lines) - question_at > 16:
        return False
    choices = 0
    for line in lines[question_at + 1:]:
        if not line.strip():
            continue
        if _WORKTREE_CHOICE.match(line):
            choices += 1
            continue
        if _WORKTREE_MENU.match(line):
            continue
        return False
    return choices == 1


def press_enter(key, row):
    """Press Enter on the member's own terminal, the same address the screen reader uses."""
    if not isinstance(row, dict):
        return 'NO_WINDOW'
    if row.get('backend') == 'tmux':
        return _tmux_enter(key, row)
    if row.get('backend') == 'iterm':
        return _iterm_enter(row)
    return 'NO_WINDOW'


def _tmux_enter(key, row):
    session = row.get('session') or key
    if not session:
        return 'NO_WINDOW'
    expect = (row.get('_handoff_live') or {}).get('tty') or ''
    if expect and tmux_pane_tty(session) != os.path.basename(str(expect)):
        return 'NO_WINDOW'
    argv = tmux_command() + ['send-keys', '-t', '=%s:' % session, 'Enter']
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return 'UNCONFIRMED'
    return 'DELIVERED' if proc.returncode == 0 else 'UNCONFIRMED'


def _iterm_enter(row):
    from sessions.member_transcript import full_iterm_id
    iterm_id = full_iterm_id(row.get('iterm'))
    if not iterm_id or not iterm_running():
        return 'NO_WINDOW'
    try:
        proc = subprocess.run(['osascript', '-', str(iterm_id)], input=ENTER_SCRIPT,
                              capture_output=True, text=True, timeout=20, check=False)
    except (OSError, subprocess.SubprocessError):
        return 'UNCONFIRMED'
    return 'DELIVERED' if proc.returncode == 0 and (proc.stdout or '').strip() == 'OK' else 'UNCONFIRMED'
