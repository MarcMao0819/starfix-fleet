# -*- coding: utf-8 -*-
"""Quota alert tiers for the board: one resident thread, one state file, one fallback push.

The tier judgment is the secretary's ``sec_quota._evaluate_window`` copied line for line: a reading
that crosses several tiers reports only the highest one and marks the lower tiers as reported; a tier
already reported, or a higher one, is not reported again; a reading that falls to 15 or less after a
report clears the tiers and reports a reset once; a missing reading reports nothing, clears nothing
and keeps the reported tiers.

The thread reads the board's cached ``Usage.snapshot()`` every 60 seconds; it starts no process and
fetches nothing itself. Reported tiers live in ``$FLEET_HOME/quota-alert-state.json`` (atomic write),
so a restart does not report the same tier twice. The sample board keeps its state in memory only.

Pushing the secretary is a fallback. While ``captain-secretary/tools/sec-quota-watch.json`` was
modified within 180 seconds the secretary's own sentinel is on duty and this board yields. Only when
that file is missing or older does the board send one line per kind through the same delivery path
as the board's "case-propose" message, to the roster member whose role is ``secretary``. The delivery
word is stored as returned: ``QUEUED`` and ``UNCONFIRMED`` are not deliveries.

The automatic substitution feature registers with
``QuotaAlerts.add_listener(callable)``. The callable receives the list of this pass's events, each
``{kind, account, window, level, pct, reset, cycle, members, at}`` with ``kind`` ``alert`` or
``reset``. The 95 tier is an ``alert`` event with ``level >= 95``; a reset is a ``reset`` event. A
listener must not start another quota poller and must not push the secretary again.
"""
import json
import os
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.dirname(HERE)
for entry in (SCRIPTS, os.path.join(SCRIPTS, 'usage')):
    if entry not in sys.path:
        sys.path.insert(0, entry)

import fleet_features
import quota
from fleet_roster import atomic_write

ZONE = ZoneInfo('Asia/Singapore')
WINDOWS = ('short', 'week')
ALERT = 'alert'
RESET = 'reset'
RESET_THRESHOLD = 15
DEFAULT_THRESHOLDS = {'short': (80, 90, 95), 'week': (85, 95)}
HEARTBEAT_FRESH_SECONDS = 180
STATE_NAME = 'quota-alert-state.json'
HEARTBEAT_PARTS = ('captain-secretary', 'tools', 'sec-quota-watch.json')
PUSHED_KEEP_SECONDS = 7 * 24 * 3600
ALERT_TAG = '【额度告警】'
RESET_TAG = '【额度重置】'
WINDOW_LABEL = {'short': '五小时', 'week': '周'}
TIMING = {'start_delay': 2.0, 'tick': 60}


def evaluate_window(value, prev_tiers, thresholds):
    """``(new_tiers, triggered_tier, is_reset)``; the same rules as the secretary's sentinel."""
    if value is None:
        return list(prev_tiers), None, False
    hit = [tier for tier in thresholds if value >= tier]
    if hit:
        highest = max(hit)
        prev_max = max(prev_tiers) if prev_tiers else 0
        if highest > prev_max:
            return [tier for tier in thresholds if tier <= highest], highest, False
        return sorted(set(prev_tiers) | {tier for tier in thresholds if tier <= highest}), None, False
    if value <= RESET_THRESHOLD and prev_tiers:
        return [], None, True
    return list(prev_tiers), None, False


def parse_thresholds(raw, default):
    """``"80,90,95"`` becomes ``(80, 90, 95)``. Anything else, including one value outside 1–100, is the default."""
    if not isinstance(raw, str) or not raw.strip():
        return tuple(default)
    try:
        values = [int(part) for part in raw.replace('，', ',').strip().split(',')]
    except ValueError:
        return tuple(default)
    if not values or any(not 1 <= value <= 100 for value in values):
        return tuple(default)
    return tuple(sorted(set(values)))


def percent(value):
    """A used percentage on 0–100 as int or float; ``None`` for anything else. Whole floats become ints."""
    if type(value) is int:
        return value if 0 <= value <= 100 else None
    if type(value) is float and value == value and abs(value) != float('inf') and 0 <= value <= 100:
        return int(value) if value.is_integer() else value
    return None


def format_percent(value):
    if value is None:
        return '?'
    if type(value) is int:
        return '%d%%' % value
    return '%g%%' % round(value, 1)


def canonical(name):
    """The quota seat name as the roster spells it, whatever case the feed used."""
    text = str(name or '').strip()
    return quota.SEAT_ALIASES.get(text.casefold(), text)


def cycle_text(reset, now):
    """The reset text names the cycle; without one the local date does."""
    return reset if reset else now.strftime('%Y-%m-%d')


def push_key(event):
    """Account, window, tier and reset cycle tell one report from the same tier in a later cycle."""
    return '|'.join((event['kind'], event['account'], event['window'],
                     '' if event['level'] is None else str(event['level']), event['cycle']))


def fresh_state():
    return dict(version=1, accounts={}, pushed={}, last_push=None, last_delivery=None)


def normalize_state(data):
    state = fresh_state()
    if not isinstance(data, dict) or data.get('version') != 1:
        return state
    accounts = data.get('accounts')
    if isinstance(accounts, dict):
        for name, windows in accounts.items():
            if not isinstance(name, str) or not isinstance(windows, dict):
                continue
            for window in WINDOWS:
                record = windows.get(window)
                if not isinstance(record, dict) or not isinstance(record.get('tiers'), list):
                    continue
                tiers = [tier for tier in record['tiers'] if type(tier) is int]
                if not tiers:
                    continue
                level = record.get('level')
                state['accounts'].setdefault(name, {})[window] = dict(
                    tiers=tiers, level=level if type(level) is int else max(tiers), pct=percent(record.get('pct')),
                    since=str(record.get('since') or ''), cycle=str(record.get('cycle') or ''),
                    reset=str(record.get('reset') or ''),
                    members=[key for key in record.get('members') or [] if isinstance(key, str)])
    pushed = data.get('pushed')
    if isinstance(pushed, dict):
        for key, entry in pushed.items():
            if isinstance(key, str) and isinstance(entry, dict) and type(entry.get('at')) in (int, float):
                state['pushed'][key] = dict(at=entry['at'], result=str(entry.get('result') or 'pending'))
    if type(data.get('last_push')) in (int, float):
        state['last_push'] = data['last_push']
    if isinstance(data.get('last_delivery'), str):
        state['last_delivery'] = data['last_delivery']
    return state


def load_state(path):
    if path is None:
        return fresh_state()
    try:
        with open(path, encoding='utf-8-sig') as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return fresh_state()
    return normalize_state(data)


class QuotaAlerts:
    """The resident thread behind ``quota_alerts`` in ``/api/usage``."""

    def __init__(self, paths, usage, *, deliver=None, roster=None, timing=None, choice=None, text=None, now=None):
        self.paths = paths
        self.demo = bool(paths.get('demo'))
        self.root = paths.get('root') or ''
        self.usage = usage
        self.environ = dict(getattr(usage, 'environ', {}) or {})
        self.deliver = deliver
        self.roster = roster or (lambda: {})
        self.t = dict(TIMING, **(timing or {}))
        self.choice = choice or fleet_features.choice
        self.text = text or fleet_features.text
        self.now = now or time.time
        self.lock = threading.Lock()
        self.note = ''
        self.last_error = ''
        self.listeners = []
        self.state_path = None if self.demo or not self.root else Path(self.root) / STATE_NAME
        self.state = load_state(self.state_path)
        heartbeat = Path(self.root).joinpath(*HEARTBEAT_PARTS) if self.root else None
        self.heartbeat_path = heartbeat
        self._stop = threading.Event()
        self._thread = None

    def enabled(self):
        """A bool setting. A value of another type counts as missing, and the alerts stay on."""
        if self._read(self.text, 'quotaAlert.enabled') is not None:
            return True
        return self._read(self.choice, 'quotaAlert.enabled') is not False

    def thresholds(self):
        return {window: parse_thresholds(self._read(self.text, 'quotaAlert.' + window), default)
                for window, default in DEFAULT_THRESHOLDS.items()}

    def _read(self, reader, name):
        try:
            return reader(name)
        except Exception as error:
            self.last_error = repr(error)
            return None

    def push_mode(self, age):
        if self._read(self.text, 'quotaAlert.push') == 'off':
            return 'off'
        if age is not None and age <= HEARTBEAT_FRESH_SECONDS:
            return 'yield'
        return 'self'

    def heartbeat_age(self):
        if self.heartbeat_path is None:
            return None
        try:
            modified = os.stat(self.heartbeat_path).st_mtime
        except OSError:
            return None
        return max(0, int(self.now() - modified))

    def add_listener(self, listener):
        self.listeners.append(listener)

    def start(self):
        if self._thread is not None and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._run, name='starfix-quota-alerts', daemon=True)
        self._thread.start()

    def close(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)

    def _run(self):
        if self._stop.wait(self.t['start_delay']):
            return
        while not self._stop.is_set():
            try:
                delay = self.pass_once()
            except Exception as error:
                self.last_error = repr(error)
                delay = self.t['tick']
            if self._stop.wait(delay):
                break

    def _quota_rows(self):
        try:
            snapshot = self.usage.snapshot()
        except Exception as error:
            self.last_error = repr(error)
            return {}
        rows = snapshot.get('quota') if isinstance(snapshot, dict) else None
        result = {}
        for row in rows if isinstance(rows, list) else []:
            if isinstance(row, dict) and isinstance(row.get('name'), str) and row['name'].strip():
                result.setdefault(row['name'].strip(), row)
        return result

    def _members_by_account(self):
        try:
            table = self.roster()
        except Exception as error:
            self.last_error = repr(error)
            return {}
        result = {}
        for key, row in table.items():
            if key.startswith('_') or not isinstance(row, dict):
                continue
            try:
                seat = quota.seat_name(row, self.environ)
            except Exception as error:
                self.last_error = repr(error)
                seat = ''
            if seat:
                result.setdefault(canonical(seat), []).append(key)
        return {seat: sorted(keys) for seat, keys in result.items()}

    def _secretary(self):
        try:
            table = self.roster()
        except Exception as error:
            self.last_error = repr(error)
            return None
        for key, row in table.items():
            if isinstance(row, dict) and row.get('role') == 'secretary':
                return self.root, key, row
        return None

    def pass_once(self):
        """One judgment over the cached quota; returns the seconds to wait before the next one."""
        if not self.enabled():
            with self.lock:
                self.note = ''
            return self.t['tick']
        stamp = self.now()
        now = datetime.fromtimestamp(stamp, ZONE)
        rows = self._quota_rows()
        thresholds = self.thresholds()
        members = self._members_by_account()
        events = []
        to_push = []
        with self.lock:
            accounts = self.state['accounts']
            for name, row in rows.items():
                windows = accounts.setdefault(name, {})
                seated = members.get(canonical(name), [])
                for window in WINDOWS:
                    record = windows.get(window)
                    record = record if isinstance(record, dict) else None
                    value = percent(row.get(window))
                    new_tiers, tier, is_reset = evaluate_window(
                        value, list(record['tiers']) if record else [], thresholds[window])
                    reset = row.get('short_reset' if window == 'short' else 'reset')
                    reset = reset.strip() if isinstance(reset, str) else ''
                    cycle = cycle_text(reset, now)
                    if is_reset:
                        windows.pop(window, None)
                    elif tier is not None:
                        windows[window] = dict(tiers=new_tiers, level=tier, pct=value,
                                               since=now.isoformat(timespec='seconds'), cycle=cycle,
                                               reset=reset, members=seated)
                    elif record:
                        record['tiers'] = new_tiers
                        if value is not None:
                            record['pct'] = value
                        if reset:
                            record['reset'] = reset
                        record['members'] = seated
                    if tier is not None or is_reset:
                        events.append(dict(kind=ALERT if tier is not None else RESET, account=name, window=window,
                                           level=tier, pct=value, reset=reset, cycle=cycle, members=list(seated),
                                           at=now.isoformat(timespec='seconds')))
                if not windows:
                    accounts.pop(name, None)
            if events:
                for event in events:
                    key = push_key(event)
                    if key in self.state['pushed']:
                        event['push'] = 'duplicate'
                        continue
                    self.state['pushed'][key] = dict(at=stamp, result='pending')
                    event['push'] = 'pending'
                    to_push.append(event)
                self._save()
        self._notify(events)
        if to_push:
            self._push(to_push, stamp)
        return self.t['tick']

    def _notify(self, events):
        for listener in list(self.listeners):
            try:
                listener([dict(event) for event in events])
            except Exception as error:
                self.last_error = repr(error)

    def _push(self, events, stamp):
        if self.demo:
            self._settle(events, 'demo', stamp, note='demo')
            return
        mode = self.push_mode(self.heartbeat_age())
        if mode != 'self':
            self._settle(events, mode, stamp, note='')
            return
        secretary = self._secretary()
        if secretary is None:
            self._settle(events, 'no-secretary', stamp, note='no-secretary')
            return
        root, key, row = secretary
        for kind, tag in ((ALERT, ALERT_TAG), (RESET, RESET_TAG)):
            group = [event for event in events if event['kind'] == kind]
            if not group:
                continue
            try:
                word = self.deliver(root, key, row, self._message(kind, group, tag))
            except Exception as error:
                self.last_error = repr(error)
                word = None
            self._settle(group, str(word or 'FAILED').upper(), stamp, last=True)

    def _message(self, kind, events, tag):
        parts = []
        for event in events:
            if kind == ALERT:
                piece = '%s %s %s，到 %d%% 档' % (event['account'], WINDOW_LABEL[event['window']],
                                                 format_percent(event['pct']), event['level'])
                if event['reset']:
                    piece += '，%s 重置' % event['reset']
                piece += '，座位上 %d 位成员' % len(event['members'])
            else:
                piece = '%s %s额度已回落至 %s' % (event['account'], WINDOW_LABEL[event['window']],
                                                 format_percent(event['pct']))
            parts.append(piece)
        return tag + '；'.join(parts)

    def _settle(self, events, result, stamp, *, note=None, last=False):
        with self.lock:
            for event in events:
                entry = self.state['pushed'].get(push_key(event))
                if entry is not None and entry.get('result') == 'pending':
                    entry['result'] = result
                    event['push'] = result
            if note is not None:
                self.note = note
            if last:
                self.note = ''
                self.state['last_push'] = stamp
                self.state['last_delivery'] = result
            cutoff = stamp - PUSHED_KEEP_SECONDS
            for key in [key for key, entry in self.state['pushed'].items() if entry.get('at', stamp) < cutoff]:
                del self.state['pushed'][key]
            self._save()

    def _save(self):
        if self.state_path is None:
            return
        try:
            os.makedirs(self.state_path.parent, exist_ok=True)
            atomic_write(self.state_path, (json.dumps(self.state, ensure_ascii=False, indent=1) + '\n').encode('utf-8'))
        except OSError as error:
            self.last_error = repr(error)
            print(json.dumps({'quota_alert_state': 'unwritable'}), flush=True)

    def view(self):
        """The ``quota_alerts`` object of ``/api/usage``; ``active`` is empty while the switch is off."""
        on = self.enabled()
        thresholds = self.thresholds()
        age = self.heartbeat_age()
        with self.lock:
            state = self.state
            active = []
            if on:
                for account, windows in state['accounts'].items():
                    for window in WINDOWS:
                        record = windows.get(window)
                        if isinstance(record, dict) and record['tiers']:
                            active.append(dict(account=account, window=window, level=record['level'],
                                               pct=record['pct'], reset=record['reset'], since=record['since'],
                                               members=list(record['members'])))
            last_push = state['last_push']
            last_delivery = state['last_delivery']
            note = self.note
        active.sort(key=lambda item: (-item['level'], item['account'], item['window']))
        pushed = datetime.fromtimestamp(last_push, ZONE).isoformat(timespec='seconds') if last_push else None
        return dict(enabled=on,
                    thresholds={'short': list(thresholds['short']), 'week': list(thresholds['week'])},
                    active=active,
                    push=dict(mode='demo' if self.demo else self.push_mode(age), heartbeat_age=age, last_push=pushed,
                              last_delivery=last_delivery, note=note))


def idle_view(usage):
    """The view for a board that runs no thread yet: settings, heartbeat and whatever the state file holds."""
    root = usage.environ.get('FLEET_HOME') or '' if isinstance(getattr(usage, 'environ', None), dict) else ''
    return QuotaAlerts({'root': root, 'demo': bool(getattr(usage, 'demo', False))}, usage).view()
