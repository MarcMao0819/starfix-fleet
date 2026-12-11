"""Send one handoff action to the selected terminal and classify its receipt."""

import os
from pathlib import Path
import re
import subprocess
import sys

if __package__:
    from . import codex_status
else:
    import codex_status

SCRIPTS = Path(__file__).resolve().parents[1]
LABELS = {'claude': 'Claude', 'codex': 'Codex', 'glm': 'Codex', 'minimax': 'Codex',
          'agy': 'agy', 'cursor-agent': 'Cursor', 'cursor-crew': 'Cursor',
          'cursor': 'Cursor', 'opencode': 'OpenCode'}


def deliver_to_member(root, key, row, vendor, text, *, allow_queue=False, timeout=20):
    if text == '\r':
        # One Enter on the member's own terminal. Callers already decided the screen;
        # this does not open a paste channel.
        from steward import clear_proof
        return clear_proof.press_enter(key, row)
    lines = [line.strip() for line in (text or '').splitlines() if line.strip()]
    if not lines:
        return 'SKIP'
    if not isinstance(row, dict):
        return 'NO_WINDOW'
    row.pop('_handoff_deferred', None)
    row.pop('_status_panel_session', None)
    vendor = (row.get('_handoff_vendor') or vendor).lower()
    label = LABELS.get(vendor)
    if label == 'Cursor' and text.strip() in ('/clear', '/new'):
        return 'UNAVAILABLE'
    backend = row.get('backend')
    if backend == 'wezterm':
        try:
            from wezterm_backend import send_member
            result = send_member(str(root), dict(row, key=key), text)
        except Exception:
            return 'UNCONFIRMED'
        return 'DELIVERED' if result in ('DELIVERED', 'QUEUED', 'ALREADY_DELIVERED') else 'UNCONFIRMED'
    env = dict(os.environ, FLEET_HOME=str(root), FLEET_DISPATCH_SOURCE='steward',
               FLEET_STEWARD_SEND='1', FLEET_TARGET_VENDOR=label or '')
    env.pop('FLEET_DELIVERY_ID', None)
    env.pop('FLEET_ROOM', None)
    if row.get('_handoff_delivery_id'):
        env['FLEET_DELIVERY_ID'] = row['_handoff_delivery_id']
    if row.get('_handoff_data_dir'):
        env['STEWARD_DATA_DIR'] = str(row['_handoff_data_dir'])
    env.setdefault('FLEET_SEND_WAIT', '8')
    live = row.get('_handoff_live') or {}
    env['FLEET_HANDOFF_TTY'] = str(live.get('tty') or '')
    env['FLEET_HANDOFF_PID'] = str(live.get('pid') or '')
    env['FLEET_HANDOFF_STARTED'] = str(live.get('started') or '')
    env.pop('FLEET_HANDOFF_OLD', None)
    if row.get('_handoff_old'):
        env['FLEET_HANDOFF_OLD'] = row['_handoff_old']
    if backend == 'tmux':
        script, target = 'send-to-tmux.sh', row.get('session') or key
    elif backend == 'iterm':
        script, target = 'send-to-session.sh', row.get('iterm')
    else:
        return 'NO_WINDOW'
    if not target:
        return 'NO_WINDOW'
    args = ['bash', str(SCRIPTS / script)]
    if backend == 'iterm':
        args.append('--verbatim')
    if allow_queue and label == 'Codex':
        args.append('--codex')
    elif allow_queue and label in ('Claude', 'OpenCode'):
        args.append('--queue-ok')
    if backend == 'tmux':
        args.append('--')
    args.extend([str(target), text, lines[-1][-48:]])
    try:
        proc = subprocess.run(args, capture_output=True, text=True, env=env, timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError):
        return 'UNCONFIRMED'
    result = (proc.stdout or '').strip().splitlines()
    last = result[-1].strip() if result else ''
    word = last.partition(' ')[0]
    if text == '/status' and label == 'Codex' and row.get('_handoff_old') and not proc.returncode:
        panel = re.fullmatch(r'STATUS_SESSION (' + codex_status.SESSION_ID + r')', last)
        if panel:
            row['_status_panel_session'] = panel[1].lower()
            return 'DELIVERED'
    local = re.fullmatch(r'QUEUED local id=([A-Za-z0-9_.-]+)', last)
    if local and not proc.returncode:
        row['_handoff_deferred'] = local[1]
        return 'UNCONFIRMED'
    if word == 'EMPTY_NEW' and not proc.returncode and row.get('_handoff_old'):
        return word
    if not proc.returncode and word in ('DELIVERED', 'ALREADY_DELIVERED', 'QUEUED') and ' local ' not in last:
        return 'DELIVERED'
    if word in ('SESSION_GONE', 'SESSION_MISMATCH'):
        return 'NO_WINDOW'
    if word == 'TARGET_RATE_LIMITED':
        return 'RATE_LIMITED'
    if word == 'MODEL_UNAVAILABLE':
        return 'UNAVAILABLE'
    if word in ('DRAFT_PRESENT', 'FOLDED_DRAFT_PRESENT') or 'state=DRAFT_PRESENT' in last:
        return 'DRAFT'
    if label == 'OpenCode' and word == 'PASTE_NOT_VERIFIED' and proc.returncode == 2:
        # The sender refused before Enter. The steward can retry once the box is clear.
        return 'DRAFT'
    if not row.get('_handoff_old') and proc.returncode == 2 and word in ('PASTE_NOT_VERIFIED', 'KW_MISMATCH_ABORT'):
        return 'REFUSED'
    if word in ('COMPOSER_BUSY_ABORT', 'TARGET_WORKING', 'TARGET_INTERACTIVE', 'CURSOR_TURN'):
        return 'BUSY'
    return 'UNCONFIRMED'


def reset_terminal(root, key, row, vendor, old_sid, *, deliver=deliver_to_member):
    """Called once for a persisted READY attempt. Only EMPTY_NEW permits a kick before a new record."""
    from sessions.agents import AGENTS, reset_command, transport_vendor
    vendor = row.get('_handoff_vendor') or vendor
    label = LABELS.get(vendor.lower())
    backend = row.get('backend')
    if not old_sid or transport_vendor(vendor) not in AGENTS or backend not in ('tmux', 'iterm', 'wezterm'):
        return 'UNAVAILABLE'
    if label == 'Cursor':
        if backend == 'wezterm':
            return 'UNAVAILABLE'
        from steward.cursor_restart import restart
        return restart(root, key, row, old_sid, deliver)
    if not label or backend == 'wezterm':
        return deliver(root, key, row, vendor, reset_command(vendor), allow_queue=False)
    target = dict(row, _handoff_old=old_sid)
    cmd = reset_command('codex' if label == 'Codex' else vendor.lower())
    result = deliver(root, key, target, vendor, cmd, allow_queue=False)
    if target.get('_handoff_deferred'):
        row['_handoff_deferred'] = target['_handoff_deferred']
    if result == 'DELIVERED' and label == 'Codex':
        # The new rollout is lazy. A fresh /status frame can identify it before its first turn.
        proof = deliver(root, key, target, vendor, '/status', allow_queue=False)
        if target.get('_status_panel_session'):
            row['_status_panel_session'] = target['_status_panel_session']
        if proof == 'EMPTY_NEW':
            return proof
    return result


def opencode_box(screen):
    """Read the contiguous input gutter of the full or mini TUI, excluding its model footer."""
    state, draft, _ = _opencode_box(screen)
    return state, draft


def _opencode_box(screen):
    lines = screen.rstrip().splitlines()
    # The mini slash picker temporarily replaces the model footer.
    if lines and re.fullmatch(r'\s*/new\s+start a new session\s*', lines[-1], re.I):
        draft = next((line for line in reversed(lines[:-1]) if line.strip()), '')
        if re.fullmatch(r'\s*┃\s*/new\s*', draft):
            return 'DRAFT_PRESENT', '/new', None
        return 'BUSY', '', None
    end = next((i for i in range(len(lines)-1, -1, -1)
                if re.match(r'^\s*(?:┃\s+)?(?:Build|Plan)(?: auto)? · ', lines[i])), None)
    if end is None:
        return 'BUSY', '', None
    footer = [line.strip() for line in lines[end + 1:] if line.strip()]
    if any(not (line.startswith('╹') or 'shift+tab agents' in line and 'ctrl+p commands' in line
                or re.fullmatch(r'\d+\.\d+\.\d+', line)) for line in footer):
        return 'BUSY', '', None
    area = lines[:end]
    while area and not area[-1].strip():
        area.pop()
    body = []
    last_input_row = None
    while area and area[-1].lstrip().startswith('┃'):
        line = area.pop().lstrip()[1:].strip()
        if line and last_input_row is None:
            last_input_row = len(area)
        body.append(line)
    if not body:
        return 'BUSY', '', None
    draft = '\n'.join(reversed(body)).strip()
    if draft == 'Ask anything, / for commands, @ for context…' or re.fullmatch(r'Ask anything… "[^"\n]+"', draft):
        draft = ''
    recent = '\n'.join(area[-12:])
    if re.search(r'Free limit reached|used today.s free messages|rate limit exceeded|usage limit reached', recent, re.I):
        return 'TARGET_RATE_LIMITED', draft, last_input_row
    if re.search(r'^\s*Model unavailable:', recent, re.M):
        return 'MODEL_UNAVAILABLE', draft, last_input_row
    if re.search(r'\b(?:esc to interrupt|esc interrupt)\b', screen[-500:], re.I):
        return 'WORKING', draft, last_input_row
    return ('DRAFT_PRESENT' if draft else 'IDLE'), draft, last_input_row


def opencode_paste_proof(draft, message, filename=''):
    """Prove an exact readback or a clipped file reference with this attempt's name."""
    shown = ''.join(draft.split())
    expected = ''.join(message.split())
    if not shown or re.search(r'\[Pasted~\d+lines?\]', shown):
        return None
    if shown == expected:
        return 'full'
    if filename and filename in shown and expected.endswith(shown):
        return 'tail'
    return None


def _opencode_tail_at_cursor(frame, draft):
    from ctypes import CDLL, c_int, c_size_t, c_wchar_p

    pos, _, screen = frame.partition('\n')
    if not re.fullmatch(r'\d+ \d+', pos):
        return False
    x, y = map(int, pos.split())
    state, shown, last = _opencode_box(screen)
    if state not in ('DRAFT_PRESENT', 'WORKING') or shown != draft or last != y:
        return False
    line = screen.splitlines()[y].rstrip()
    width = CDLL(None).wcswidth
    width.argtypes = (c_wchar_p, c_size_t)
    width.restype = c_int
    return width(line, len(line)) == x


def new_boundary(vendor, command, old, before, after):
    """Only a newly appearing native new-session/status display authorizes lazy delivery."""
    if not old or not before or not after or before == after:
        return False
    if vendor == 'OpenCode' and command == '/new':
        def home(s):
            return 'Ask anything… "' in s and '█▀▀' in s and opencode_box(s) == ('IDLE', '')
        ids = set(re.findall(r'^\s*new session (ses_[A-Za-z0-9]+)\s*$', after, re.M))
        fresh = {sid for sid in ids if sid != old and sid not in before}
        if ids:
            return len(fresh) == 1 and opencode_box(after) == ('IDLE', '')
        return home(after) and not home(before)
    if vendor == 'Codex' and command == '/status':
        sid = status_session(vendor, after)
        if not sid:
            return False
        return sid.lower() != old.lower() and sid not in before
    return False


CODEX_SESSION_LINE = (r'^\s*[│┃]?\s*Session:\s*(' + codex_status.SESSION_ID + r')'
                       r'\s*[│┃]?\s*$')
# Labels of the Codex /status card. Which optional lines appear depends on the account:
# a custom provider draws a token line, a signed-in account draws account and limit lines.
CODEX_CARD_LABELS = ('Model', 'Model provider', 'Directory', 'Permissions', 'Agents.md', 'Account',
                     'Collaboration mode', 'Server', 'Token usage', 'Context window')


def plain(screen):
    """The pane text without the terminal's own escape sequences (links, colours, charsets)."""
    text = re.sub(r'\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)', '', screen or '')
    text = re.sub(r'\x1b\[[0-9;:?]*[ -/]*[@-~]', '', text)
    return re.sub(r'\x1b[()][0-9A-Za-z]', '', text)


def codex_card(screen):
    """The newest Codex card on a screen as plain text: an older one in the scrollback is history."""
    screen = plain(screen)
    start = screen.rfind('>_ OpenAI Codex')
    # The tabbed overlay hides the composer. Only its close-and-read path
    # may supply that id, even if the old inline card remains in scrollback.
    return screen[start:] if start >= 0 and screen.rfind('>_ Session status') < start else ''


def card_labels(card):
    """The /status card labels a card shows; label names only, never their values."""
    found = set()
    for line in card.splitlines():
        match = re.match(r'^\s*[│┃]?\s*([A-Za-z][A-Za-z. ]*?):\s', line)
        if match and match.group(1) in CODEX_CARD_LABELS:
            found.add(match.group(1))
    return sorted(found)


def vendor_label(vendor):
    """The product label for a vendor key: the codex family is Codex, opencode is OpenCode."""
    key = (vendor or '').lower()
    return LABELS.get(key, vendor or '')


def status_session(vendor, screen):
    """The session id the product itself shows in its own status display.

    Only the product's own status line names a session: a welcome page, a uuid
    quoted in the chat or a delivery receipt never does.
    """
    if not screen or vendor_label(vendor) != 'Codex':
        return None
    card = codex_card(screen)
    ids = set(re.findall(CODEX_SESSION_LINE, card, re.M))
    # One session line inside a real card: a bare quoted "Session:" line is not the card.
    return ids.pop() if len(ids) == 1 and card_labels(card) else None


if __name__ == '__main__':
    if sys.argv[1] == 'composer':
        state, body = opencode_box(sys.stdin.read())
        print(state)
        if body:
            print(body, end='')
    elif sys.argv[1] == 'paste-proof':
        proof = opencode_paste_proof(*sys.argv[2:5])
        if not proof:
            sys.exit(1)
        print(proof)
    elif sys.argv[1] == 'paste-tail':
        sys.exit(0 if _opencode_tail_at_cursor(sys.stdin.read(), sys.argv[2]) else 1)
    elif sys.argv[1] == 'boundary':
        before, _, after = sys.stdin.read().partition('\0')
        sys.exit(0 if new_boundary(*sys.argv[2:5], before, after) else 1)
