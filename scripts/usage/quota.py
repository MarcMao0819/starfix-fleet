"""Read the configured quota feeds and the latest local Codex quota snapshot."""

import argparse
from functools import lru_cache
import json
import math
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import threading
import time
import urllib.request

from config import fleet_features, load_json_by_stat, overlay
import vendor_label
from fleet_roster import member_vendor
from tokens import as_dict

# Cap the snapshot so one huge response cannot stall the board.
_FEED_LIMIT = 4_000_000

# Where Starfix keeps the fleet directory it saved, and the name of its default directory.
# Same file and key as SettingsStore.swift (settings.json, fleet_home) and FleetFolder.swift,
# so quota.py looks where LaunchPlan.swift resolves saved.fleetHome.
_SAVED_SETTINGS_PATH = ('Library', 'Application Support', 'org.multi-agent-commander.fleet', 'settings.json')
_SAVED_FLEET_HOME_KEY = 'fleet_home'
_DEFAULT_FLEET_DIRECTORY = 'fleet-data'
_FLEET_MARKER_FILES = ('config.json', 'fleet-table.json')

# One line for the handoff kick. A slow or broken feed must never hold up the handoff.
LINE_TIMEOUT = 3.0
UNREAD_LINE = '额度这次没读到'
FLEET_UNREAD_LINE = '舰队额度这次没读到'
SEAT_LABELS = {
    'Claude': 'Claude',
    'Claude 2': 'Claude 第二个账号',
    'Codex': 'Codex',
    'GLM': 'GLM',
    'MiniMax': 'MiniMax',
    'opencode': 'opencode',
    'Cursor': 'Cursor',
    'agy': 'agy',
}
SEAT_ALIASES = {
    'claude': 'Claude', 'claude2': 'Claude 2', 'claude 2': 'Claude 2',
    'claude 第二个账号': 'Claude 2', 'codex': 'Codex', 'glm': 'GLM',
    'minimax': 'MiniMax', 'opencode': 'opencode', 'cursor': 'Cursor',
    'cursor-agent': 'Cursor', 'agy': 'agy',
}
VENDOR_SEATS = {
    'claude': 'Claude', 'codex': 'Codex', 'glm': 'GLM', 'minimax': 'MiniMax',
    'cursor': 'Cursor', 'cursor-agent': 'Cursor', 'agy': 'agy', 'opencode': 'opencode',
}


def rows(value, source):
    if not isinstance(value, list):
        raise ValueError(f'{source} must contain a JSON array')
    for row in value:
        row = as_dict(row)
        name = row.get('name')
        if isinstance(name, str) and name.strip():
            yield dict(name=name.strip(), week=percent(row.get('week')), short=percent(row.get('short')),
                       reset=string(row.get('reset')), short_reset=string(row.get('short_reset')),
                       note=note_text(row.get('note')))


def string(value):
    return value if isinstance(value, str) else ''


def note_text(value):
    """Keep a short human note. Drop paths and anything long enough to be an error dump."""
    text = string(value).strip()
    if not text or len(text) > 80 or '/' in text or '\\' in text:
        return ''
    return text


def percent(value):
    if type(value) in (int, float) and 0 <= value <= 100:
        return value
    return None


def time_text(ts):
    if type(ts) in (int, float) and ts > 0 and math.isfinite(ts):
        try:
            return time.strftime('%m-%d %H:%M', time.localtime(ts))
        except (OverflowError, OSError, ValueError):
            pass
    return ''


def reverse_lines(path):
    """Look back from EOF without loading the entire session."""
    with path.open('rb') as handle:
        pos = handle.seek(0, os.SEEK_END)
        suffix = b''
        while pos:
            size = min(pos, 64 * 1024)
            pos -= size
            handle.seek(pos)
            suffix, *lines = (handle.read(size) + suffix).split(b'\n')
            yield from reversed(lines)
        yield suffix


def _iter_jsonl_stats(root):
    stack = [str(root)]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        elif entry.name.endswith('.jsonl'):
                            yield entry.path, entry.stat()
                    except OSError:
                        continue
        except OSError:
            continue


@lru_cache(maxsize=16)
def _read_codex_limits(path_str, dev, ino, size, mtime_ns, tz_key):
    path = Path(path_str)
    for line in reverse_lines(path):
        if b'"rate_limits"' not in line:
            continue
        try:
            record = as_dict(json.loads(line))
        except ValueError:
            continue
        payload = as_dict(record.get('payload', record))
        limits = as_dict(payload.get('rate_limits') or as_dict(payload.get('info')).get('rate_limits'))
        windows = {}
        for key, default in (('primary', 'short'), ('secondary', 'week')):
            limit = as_dict(limits.get(key))
            used = percent(limit.get('used_percent'))
            if used is None:
                continue
            minutes = limit.get('window_minutes')
            slot = default
            if type(minutes) in (int, float) and minutes > 0:
                slot = 'week' if minutes >= 7 * 24 * 60 else 'short'
            windows.setdefault(slot, (used, time_text(limit.get('resets_at'))))
        if windows:
            week, week_reset = windows.get('week', (None, ''))
            short, short_reset = windows.get('short', (None, ''))
            return (week, short, week_reset or short_reset, short_reset)
    return None


def codex_quota(env):
    sessions = Path(env.get('CODEX_HOME') or '~/.codex').expanduser() / 'sessions'
    allow_desktop = fleet_features.allows_backend("codex-desktop")
    newest_path = None
    newest_stat = None
    if allow_desktop:
        newest_mtime = -1
        for path_str, stat in _iter_jsonl_stats(sessions):
            if stat.st_mtime_ns > newest_mtime:
                newest_path, newest_stat, newest_mtime = path_str, stat, stat.st_mtime_ns
    else:
        candidates = list(_iter_jsonl_stats(sessions))
        candidates.sort(key=lambda item: item[1].st_mtime_ns, reverse=True)
        for path_str, stat in candidates:
            try:
                if fleet_features.allows_rollout(Path(path_str)):
                    newest_path, newest_stat = path_str, stat
                    break
            except FileNotFoundError:
                continue
    if newest_path is None or newest_stat is None:
        return None
    try:
        parsed = _read_codex_limits(
            newest_path,
            newest_stat.st_dev,
            newest_stat.st_ino,
            newest_stat.st_size,
            newest_stat.st_mtime_ns,
            (os.environ.get('TZ', ''), time.tzname),
        )
    except FileNotFoundError:
        return None
    if parsed is None:
        return None
    week, short, reset, short_reset = parsed
    return dict(name='Codex', week=week, short=short, reset=reset, short_reset=short_reset, note='')


def feed_items(value):
    """Accept a row array, or the board snapshot shape that already wraps one."""
    if isinstance(value, list):
        return value
    if isinstance(value, dict):
        quota = value.get('quota')
        if isinstance(quota, dict) and isinstance(quota.get('items'), list):
            return quota['items']
        if isinstance(quota, list):
            return quota
        if isinstance(value.get('items'), list):
            return value['items']
    raise ValueError('quota feed must contain a JSON array')


def read_feed(url, timeout=5):
    request = urllib.request.Request(url, headers={'Accept': 'application/json'})
    with urllib.request.urlopen(request, timeout=timeout) as handle:
        raw = handle.read(_FEED_LIMIT + 1)
    if len(raw) > _FEED_LIMIT:
        raise ValueError('quota feed is too large')
    return json.loads(raw.decode('utf-8'))


def remote_rows(url, timeout=5):
    """Return ``(rows, ok)``. A miss is not ok: the caller must not keep older numbers."""
    try:
        return list(rows(feed_items(read_feed(url, timeout)), 'FLEET_QUOTA_URL')), True
    except Exception:
        return [], False


def unread_row():
    return dict(name='额度', week=None, short=None, reset='', short_reset='', note='读不到')


def _home_directory(environ):
    return Path(environ.get('HOME') or '~').expanduser()


def saved_fleet_home(environ):
    """The fleet directory Starfix saved in its settings, or '' when it saved none or the file is broken."""
    path = _home_directory(environ).joinpath(*_SAVED_SETTINGS_PATH)
    try:
        data = json.loads(path.read_text(encoding='utf-8-sig'))
    except (OSError, UnicodeError, ValueError):
        return ''
    value = data.get(_SAVED_FLEET_HOME_KEY) if isinstance(data, dict) else None
    return value.strip() if isinstance(value, str) else ''


def default_fleet_home(environ):
    """``~/fleet-data`` once it holds a config or a fleet table, else ''."""
    root = _home_directory(environ) / _DEFAULT_FLEET_DIRECTORY
    if any((root / name).is_file() for name in _FLEET_MARKER_FILES):
        return str(root)
    return ''


def fleet_environment(environ=None):
    """A copy of ``environ`` whose ``FLEET_HOME`` is the fleet directory Starfix itself would use.

    ``FLEET_HOME`` wins. Without it the directory Starfix saved comes next, then ``~/fleet-data``
    when it already holds a config or a fleet table. With none of the three the copy is unchanged,
    so the caller keeps reading only the local Codex snapshot.
    """
    env = dict(os.environ if environ is None else environ)
    current = env.get('FLEET_HOME')
    if isinstance(current, str) and current.strip():
        return env
    root = saved_fleet_home(env) or default_fleet_home(env)
    if root:
        env['FLEET_HOME'] = root
    return env


def read_quota(environ=None, timeout=5):
    env = overlay(fleet_environment(environ))
    result = {}
    command = env.get('FLEET_QUOTA_CMD')
    if command:
        raw = subprocess.run(command, shell=True, env=env, capture_output=True, text=True,
                             check=True, timeout=timeout).stdout
        for row in rows(json.loads(raw), 'FLEET_QUOTA_CMD'):
            result.setdefault(row['name'], row)
    url = env.get('FLEET_QUOTA_URL')
    if isinstance(url, str) and url.strip():
        # The snapshot is the whole list. Do not fill gaps from the file or a local session,
        # and do not keep a previous reading when this fetch fails.
        fetched, ok = remote_rows(url.strip(), timeout)
        if not ok:
            return list(result.values()) or [unread_row()]
        for row in fetched:
            result.setdefault(row['name'], row)
        return list(result.values())
    root = env.get('FLEET_HOME')
    if root:
        try:
            for row in rows(load_json_by_stat(Path(root).expanduser() / 'quota.json'), 'quota.json'):
                result.setdefault(row['name'], row)
        except FileNotFoundError:
            pass
    if 'Codex' not in result:
        codex = codex_quota(env)
        if codex:
            result[codex['name']] = codex
    return list(result.values())


def member_row(member, environ=None):
    """The fleet-table row for a member key. A missing or broken table means an unknown seat."""
    if not isinstance(member, str) or not member.strip():
        return {}
    env = overlay(fleet_environment(environ))
    root = env.get('FLEET_HOME')
    if not isinstance(root, str) or not root.strip():
        return {}
    try:
        table = load_json_by_stat(Path(root).expanduser() / 'fleet-table.json')
    except (OSError, UnicodeError, ValueError):
        return {}
    row = table.get(member.strip()) if isinstance(table, dict) else None
    return dict(row) if isinstance(row, dict) else {}


def _tokens(command):
    try:
        return shlex.split(command)
    except ValueError:
        return command.split()


def _command_seat(tokens):
    for index, token in enumerate(tokens):
        name = os.path.basename(token).casefold()
        if name in VENDOR_SEATS:
            return VENDOR_SEATS[name]
        if token in ('exec', '&&', ';', '||') and index + 1 < len(tokens):
            name = os.path.basename(tokens[index + 1]).casefold()
            if name in VENDOR_SEATS:
                return VENDOR_SEATS[name]
    for token in tokens:
        if os.path.basename(token).casefold().startswith('codex-'):
            return 'Codex'
    return ''


def _is_pro(row, command):
    """An explicit roster seat wins over CC_SEAT in the saved command."""
    seat = str(row.get('seat') or '').strip().casefold()
    if seat:
        return seat == 'pro'
    if str(row.get('cc_seat') or '').strip().casefold() == 'pro':
        return True
    return bool(re.search(r'CC_SEAT\s*=\s*["\']?pro', command, re.I))


def seat_name(row, environ=None):
    """Which quota seat this fleet-table member uses; '' when we cannot tell."""
    if not isinstance(row, dict):
        return ''
    command = row.get('cmd') if isinstance(row.get('cmd'), str) else ''
    tokens = _tokens(command) if command else []
    seat = VENDOR_SEATS.get(str(member_vendor(row) or '').strip().casefold(), '') \
        or _command_seat(tokens)
    if seat == 'Codex':
        return vendor_label.identity(row, vendor_label.config_path(environ))[1]
    if seat == 'Claude':
        return 'Claude 2' if _is_pro(row, command) else 'Claude'
    return seat


def _find_row(rows, seat):
    for row in rows:
        if isinstance(row, dict) and SEAT_ALIASES.get(str(row.get('name') or '').strip().casefold()) == seat:
            return row
    return None


def _describe(row):
    week, short = row.get('week'), row.get('short')
    reset = row.get('reset') or ''
    short_reset = (row.get('short_reset') or '').strip()
    parts = []
    if week is not None:
        parts.append('周剩 %g%%' % (100 - week))
    if short is not None:
        parts.append('五小时剩 %g%%' % (100 - short))
    if reset:
        if week is not None:
            parts.append('周额度 %s 重置' % reset)
        elif not short_reset:
            parts.append(('五小时额度 %s 重置' if short is not None else '额度 %s 重置') % reset)
    if short is not None and short_reset:
        parts.append('五小时额度 %s 重置' % short_reset)
    return '，'.join(parts)


def _unreadable(rows):
    if not isinstance(rows, list) or not rows:
        return True
    return all(isinstance(row, dict) and row.get('name') == '额度' and row.get('note') == '读不到' for row in rows)


def _line_now(member, environ=None, timeout=LINE_TIMEOUT):
    rows = read_quota(environ, timeout=max(0.05, min(2.5, timeout * 0.8)))
    if _unreadable(rows):
        return UNREAD_LINE
    seat = seat_name(member_row(member, environ), environ)
    if seat:
        row = _find_row(rows, seat)
        if row is None:
            return UNREAD_LINE
        text = _describe(row)
        return '本座订阅额度（%s）：%s。' % (SEAT_LABELS.get(seat, seat), text) if text else UNREAD_LINE
    listed = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        name = str(row.get('name') or '').strip()
        if not name:
            continue
        text = _describe(row)
        if text:
            listed.append('%s %s' % (SEAT_LABELS.get(SEAT_ALIASES.get(name.casefold()), name), text))
    return '订阅额度（认不出座位，全列）：%s。' % '；'.join(listed) if listed else UNREAD_LINE


def _fleet_piece(row):
    name = str(row.get('name') or '').strip()
    if not name:
        return ''
    alias = SEAT_ALIASES.get(name.casefold())
    label = SEAT_LABELS.get(alias, name) if alias else name
    week, short = row.get('week'), row.get('short')
    reset = row.get('reset') if isinstance(row.get('reset'), str) else ''
    short_reset = row.get('short_reset') if isinstance(row.get('short_reset'), str) else ''
    parts = []
    if week is not None:
        parts.append('周剩 %g%%' % (100 - week))
    if short is not None:
        parts.append('五小时剩 %g%%' % (100 - short))
    body = '、'.join(parts)
    reset = reset.strip()
    short_reset = short_reset.strip()
    if short_reset and short is not None:
        tail = '五小时 %s 重置' % short_reset
        if reset and week is not None:
            body = body + '（%s 重置，%s）' % (reset, tail) if body else '（%s 重置，%s）' % (reset, tail)
        else:
            body = body + '（%s）' % tail if body else '（%s）' % tail
        return label + body if body.startswith('（') else '%s %s' % (label, body)
    if reset:
        body = body + '（%s 重置）' % reset if body else '（%s 重置）' % reset
    if not body:
        return ''
    return label + body if body.startswith('（') else '%s %s' % (label, body)


def _fleet_now(environ=None, timeout=LINE_TIMEOUT):
    rows = read_quota(environ, timeout=max(0.05, min(2.5, timeout * 0.8)))
    if _unreadable(rows):
        return FLEET_UNREAD_LINE
    listed = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        piece = _fleet_piece(row)
        if piece:
            listed.append(piece)
    return '舰队额度：%s。' % '，'.join(listed) if listed else FLEET_UNREAD_LINE


def _line_timeout():
    raw = os.environ.get('QUOTA_LINE_TIMEOUT')
    if not raw:
        return LINE_TIMEOUT
    try:
        return max(0.05, min(LINE_TIMEOUT, float(raw)))
    except ValueError:
        return LINE_TIMEOUT


def _bounded(work, timeout, fallback):
    if timeout is None:
        timeout = _line_timeout()
    try:
        timeout = max(0.05, min(LINE_TIMEOUT, float(timeout)))
    except (TypeError, ValueError):
        timeout = LINE_TIMEOUT
    box = {}

    def run():
        try:
            box['text'] = work(timeout)
        except Exception:
            box['text'] = fallback

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(timeout)
    return box.get('text') or fallback


def line(member, environ=None, timeout=None):
    """One line for a member's seat. Never raises and never takes longer than the timeout."""
    return _bounded(lambda limit: _line_now(member, environ, limit), timeout, UNREAD_LINE)


def _fleet_with_profiles(environ, limit):
    from api_seats import lines
    env = fleet_environment(environ)
    home = Path(env.get("HOME") or Path.home())
    fleet = Path(env["FLEET_HOME"]) if env.get("FLEET_HOME") else None
    previous = _fleet_now(env, limit)
    try:
        extra = lines(home, fleet)
    except (OSError, ValueError, TypeError):
        return previous
    if not extra:
        return previous
    prefix = previous.removesuffix("。") + "，" if previous != FLEET_UNREAD_LINE else "舰队额度："
    return prefix + "，".join(extra) + "。"


def fleet_line(environ=None, timeout=None):
    """Read both quota sources within one deadline."""
    return _bounded(lambda limit: _fleet_with_profiles(environ, limit), timeout, FLEET_UNREAD_LINE)


def main(argv=None):
    parser = argparse.ArgumentParser(description='Read the configured quota feeds.')
    commands = parser.add_subparsers(dest='command')
    one = commands.add_parser('line', help='print one quota line')
    one.add_argument('--member', default='', help='fleet-table member key')
    one.add_argument('--fleet', action='store_true', help='one line for every subscription')
    given = sys.argv[1:] if argv is None else argv
    try:
        args = parser.parse_args(argv)
    except SystemExit as error:
        if error.code not in (None, 0) and 'line' in given:
            print(FLEET_UNREAD_LINE if '--fleet' in given else UNREAD_LINE)
            return 0
        raise
    if args.command == 'line':
        try:
            print(fleet_line() if args.fleet else line(args.member))
        except Exception:
            print(FLEET_UNREAD_LINE if args.fleet else UNREAD_LINE)
        return 0
    print(json.dumps(read_quota(), ensure_ascii=False))
    return 0


if __name__ == '__main__':
    sys.exit(main())
