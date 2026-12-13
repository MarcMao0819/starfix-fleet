# -*- coding: utf-8 -*-
"""本机回环上的只读看板。没设 FLEET_HOME 又不带 --demo 就退出。"""
import argparse
import errno
import hashlib
import io
import json
import math
import os
import select
import signal
import socket
import sqlite3
import subprocess
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from bisect import bisect_right
from datetime import datetime
from http.server import ThreadingHTTPServer as _ThreadingHTTPServer
from threading import BoundedSemaphore, Event, Lock, Thread, local
from pathlib import Path
from urllib.parse import parse_qs, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import board
import board_discovery
import owner_stdin
import peer_api
from host_send import BoardTransport, deliver_terminal, marked_demo, PUSH_FEATURE, watch_push_packages
import isolation_guard
USAGE_DIR = os.path.join(os.path.dirname(HERE), 'usage')
if USAGE_DIR not in sys.path:
    sys.path.insert(0, USAGE_DIR)
import quota
import tokens
import quota_alerts
import away_cards

SCRIPTS = os.path.dirname(HERE)
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)
import fleet_features
import fleet_recall
import member_ops
import owner_room_api
from lib import member_rules
from lib.kill_audit import signal_child, signal_pid, summarize_command
from mass_exit import LaunchdExitWatch
import seat_operations
import deferred_send
import send_feed
from sessions.member_activity import MemberActivity, registered_vendor
from sessions.member_transcript import (archived_request, BoardProcesses, MemberTranscript, PROCESS_SECONDS, _iterm_tabs, fleet_import,
                                        full_iterm_id, parse_batch, parse_query, pinned_record, serve_tab_requests)
from sessions.agy_reader import split_after
from sessions.reply_summaries import ReplySummaries
from sessions.send_confirmation import BoardPoll
from sessions.transcript import stream_id
import report


def demo_dir():
    return os.path.join(HERE, 'demo')


def steward_status_path(root):
    override = os.environ.get('STEWARD_DATA_DIR')
    if override:
        return os.path.join(board.expand_path(override, root), 'status.json')
    targets = os.path.join(root, 'steward', 'targets.json')
    if os.path.isfile(targets):
        try:
            with open(targets, encoding='utf-8-sig') as handle:
                cfg = json.load(handle)
            data_dir = cfg.get('data_dir') if isinstance(cfg, dict) else None
            if isinstance(data_dir, str) and data_dir.strip():
                return os.path.join(board.expand_path(data_dir, root), 'status.json')
        except (OSError, json.JSONDecodeError, UnicodeError, TypeError):
            pass
    return os.path.join(root, 'steward', 'data', 'status.json')


def finite_number(value):
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        return None
    return value


def whole_number(value):
    number = finite_number(value)
    if isinstance(number, float) and number.is_integer():
        return int(number)
    return number


def handoff_meter(target):
    """只留这位自己的交接线和用量。管家状态里的路径、会话号不带出去。"""
    if not isinstance(target, dict):
        return {}
    meter = {}
    threshold = target.get('threshold')
    if isinstance(threshold, dict):
        line = {}
        percent = finite_number(threshold.get('percent'))
        tokens = finite_number(threshold.get('tokens'))
        if percent is not None:
            line['percent'] = percent
        if tokens is not None:
            line['tokens'] = tokens
        if line:
            meter['threshold'] = line
    window, used_percentage = board.handoff_context(target)
    used_tokens = finite_number(target.get('tokens'))
    old_percent = target.get('used_percentage')
    if used_percentage is not None or finite_number(old_percent) is not None or (
            'used_percentage' in target and old_percent is None):
        meter['used_percentage'] = used_percentage
    if used_tokens is not None or ('tokens' in target and target['tokens'] is None):
        meter['tokens'] = used_tokens
    if any(key in meter for key in ('tokens', 'used_percentage')) or window is not None:
        meter['estimated'] = used_percentage is None or target.get('estimated') is True
    elif isinstance(target.get('estimated'), bool):
        meter['estimated'] = target['estimated']
    for key in ('swap_mode', 'own_line', 'window_unknown', 'window_conflict'):
        if isinstance(target.get(key), bool):
            meter[key] = target[key]
    for key in ('vendor', 'roster_vendor'):
        value = target.get(key)
        if isinstance(value, str) and value in fleet_import.VENDORS | {'glm', 'minimax'}:
            meter[key] = value
        elif key == 'roster_vendor' and key in target and value is None:
            meter[key] = None
    if 'window' in target or window is not None:
        meter['window'] = window
    idle = target.get('idle_trigger')
    if isinstance(idle, dict):
        minutes = whole_number(idle.get('idle_minutes'))
        minimum = whole_number(idle.get('min_tokens'))
        if minutes is not None and minimum is not None:
            meter['idle_trigger'] = {'idle_minutes': minutes, 'min_tokens': minimum}
    return meter


# 管家没单独设线时的默认。只用来认出谁的线跟全队不一样，回显本身不写死这两个数。
STEWARD_DEFAULT_LINE = {'percent': 85, 'tokens': 400000}


def line_signature(threshold):
    if not isinstance(threshold, dict):
        return None
    percent = whole_number(threshold.get('percent'))
    tokens = whole_number(threshold.get('tokens'))
    if percent is None and tokens is None:
        return None
    signature = {}
    if percent is not None:
        signature['percent'] = percent
    if tokens is not None:
        signature['tokens'] = tokens
    return signature


def own_line_names(members, table, targets, team_percent):
    expected = {'percent': team_percent} if team_percent is not None else dict(STEWARD_DEFAULT_LINE)
    by_key = {}
    by_iterm = {}
    if isinstance(targets, dict):
        for target in targets.values():
            if not isinstance(target, dict):
                continue
            tkey = target.get('key')
            if isinstance(tkey, str) and tkey:
                by_key[tkey] = target
            iterm = full_iterm_id(target.get('iterm'))
            if iterm:
                by_iterm[iterm] = target
    names = []
    for member in members:
        if not isinstance(member, dict):
            continue
        if board.stored_handoff_percent(member.get('handoff_percent')) is not None:
            continue
        mkey = member.get('key')
        row = table.get(mkey) if isinstance(table, dict) else None
        iterm = full_iterm_id(row.get('iterm')) if isinstance(row, dict) else None
        target = by_key.get(mkey) or (by_iterm.get(iterm) if iterm else None)
        actual = line_signature(target.get('threshold')) if isinstance(target, dict) else None
        # New watchers resolve vendor defaults themselves. Keep comparison for legacy status files.
        own = target.get('own_line') if isinstance(target, dict) else None
        if own is False or (own is not True and (not actual or actual == expected)):
            continue
        name = member.get('name') if isinstance(member.get('name'), str) else ''
        name = name.strip() or (mkey if isinstance(mkey, str) else '')
        if name:
            names.append(name)
    return names


def watching_index(targets):
    by_key, by_iterm, by_member = {}, {}, {}
    if isinstance(targets, dict):
        for target in targets.values():
            if not isinstance(target, dict) or target.get('auto_handoff') is False:
                continue
            tkey = target.get('key')
            if isinstance(tkey, str) and tkey:
                by_key[tkey] = target
            # The legacy steward's tmux "iterm" holds the member key, not a window.
            backend = target.get('backend')
            tmux = isinstance(backend, str) and backend.strip().lower() == 'tmux'
            iterm = None if tmux else full_iterm_id(target.get('iterm'))
            if iterm:
                by_iterm[iterm] = target
            elif not (isinstance(tkey, str) and tkey):
                # The legacy steward names a member under "member". Callers only look here after the
                # explicit key and the window both miss, so a leftover target never outranks either.
                member = target.get('member')
                if isinstance(member, str) and member:
                    by_member.setdefault(member, target)
    return by_key, by_iterm, by_member


def apply_handoff_status(members, table, path, now, fallback=None):
    """Show each member's handoff watcher. Members the universal steward yields (its status
    names them under "yielded", or "yielding" when it yields everything) show the other
    steward's view from fallback instead."""
    status = board.load_json(path)
    if not isinstance(status, dict):
        return []
    heartbeat = status.get('heartbeat')
    if type(heartbeat) not in (int, float) or not -math.inf < heartbeat < math.inf:
        return []
    stale = heartbeat < now - 4 * 60
    targets = status.get('targets')
    if not stale and not isinstance(targets, dict):
        return []
    is_universal = status.get('mode') == 'universal'
    team_percent = board.stored_handoff_percent(table.get('_handoff_percent')) if isinstance(table, dict) else None
    names = own_line_names(members, table, targets if isinstance(targets, dict) else None, team_percent)
    watching_by_key, watching_by_iterm, watching_by_member = watching_index(targets)
    yielded = status.get('yielded') if isinstance(status.get('yielded'), dict) else {}
    other = other_stale = None
    if fallback and not stale and is_universal and (yielded or status.get('yielding')):
        other = board.load_json(fallback)
        if isinstance(other, dict):
            other_hb = other.get('heartbeat')
            other_stale = (type(other_hb) not in (int, float) or not -math.inf < other_hb < math.inf
                           or other_hb < now - 4 * 60)
        if not isinstance(other, dict) or other_stale:
            other = None
    other_by_key, other_by_iterm, other_by_member = watching_index(
        other.get('targets') if isinstance(other, dict) else None)
    deliverable = {'tmux', 'iterm', 'wezterm'}
    for member in members:
        mkey = member['key']
        row = table.get(mkey)
        iterm = full_iterm_id(row.get('iterm')) if isinstance(row, dict) else None
        eligible = bool(iterm) or (is_universal and isinstance(row, dict) and row.get('backend') in deliverable)
        if not eligible:
            continue
        if stale:
            member['handoff_status'] = 'stopped'
            continue
        target = (watching_by_key.get(mkey) or (watching_by_iterm.get(iterm) if iterm else None)
                  or watching_by_member.get(mkey))
        if target is None and (mkey in yielded or status.get('yielding')):
            if not isinstance(other, dict):
                member['handoff_status'] = 'stopped'
                continue
            target = (other_by_key.get(mkey) or (other_by_iterm.get(iterm) if iterm else None)
                      or other_by_member.get(mkey))
        if target is None:
            member['handoff_status'] = 'unwatched'
            continue
        member['handoff_status'] = 'window_unknown' if target.get('window_unknown') is True else 'watching'
        member['handoff_meter'] = handoff_meter(target)
    return names


def should_start_universal_steward(paths):
    """A live board always runs the steward watcher; demo never does. While the scope is off the
    watcher only reads the preference, so switching it on in Settings starts the steward on this
    board without a restart."""
    return bool(paths) and not paths.get('demo')


def should_start_quota_alerts(paths):
    """Every board, the sample included, runs the quota alert thread; the switch in Settings is read
    on every pass, so turning the alerts off empties ``active`` without a restart."""
    return bool(paths)


GEMINI_DRAIN_SECONDS = 30.0


def should_start_gemini_drain(paths, env=None):
    """A live board drains queued Gemini background messages; demo, test instances and the opt-out never do."""
    source = os.environ if env is None else env
    if not paths or paths.get('demo') or source.get('STARFIX_GEMINI_NO_AUTO_DRAIN'):
        return False
    from sessions import isolation_guard as sessions_guard
    return not sessions_guard.is_test_isolated(env=source)


def run_gemini_drain(root, stop, interval=GEMINI_DRAIN_SECONDS):
    """Every `interval` seconds deliver queued Gemini messages, so nobody needs the member page open."""
    from sessions import gemini_desktop
    while not stop.wait(interval):
        try:
            gemini_desktop.drain_pending_queues(root)
        except Exception as error:  # the thread must outlive any single pass
            print('gemini-ax-drain: %s: %s' % (type(error).__name__, error), file=sys.stderr, flush=True)


def steward_data_dir_notice(paths):
    """Announce once, when the steward is built, that its writes go elsewhere than the configured read."""
    if paths.get('universal_steward', paths['steward']) == paths['steward']:
        return None

    def announce():
        print(json.dumps({'steward_data_dir': os.path.dirname(paths['steward']),
                          'universal_steward_data_dir': os.path.dirname(paths['universal_steward']),
                          'reason': 'legacy-steward-data-dir'}), flush=True)
    return announce


def runtime_paths(demo):
    home = os.environ.get('FLEET_HOME')
    bundled = demo or os.environ.get('FLEET_BOARD_DEMO') == '1'
    if bundled or marked_demo(home):
        root = demo_dir() if bundled else home
        roster_root = home or root
        return {
            'root': root,
            'activator': os.path.join(root, 'task-activator.json'),
            'snapshot': os.path.join(root, 'fleet-snapshot.txt'),
            'steward': os.path.join(root, 'steward', 'data', 'status.json'),
            'fleet_table': own_table(roster_root) if bundled else None,
            'roster_root': roster_root,
            'demo': True,
        }
    root = home
    if not root:
        return None
    configured = steward_status_path(root)
    return {
        'root': root,
        'activator': os.environ.get('ACTIVATOR_JSON') or os.path.join(root, 'task-activator.json'),
        'snapshot': os.environ.get('FLEET_SNAPSHOT') or os.path.join(root, 'fleet-snapshot.txt'),
        # The configured path stays the board's read of the legacy steward; the universal steward
        # writes to its own directory unless the configured one is free for it.
        'steward': configured,
        'universal_steward': os.path.join(
            board.fleet_paths.universal_data_dir(root, os.path.dirname(configured))[0], 'status.json'),
        'fleet_table': own_table(root),
        'demo': False,
    }


def own_table(root):
    """The configured roster, checked against the instance that supplied it."""
    path = os.environ.get('FLEET_TABLE')
    return isolation_guard.roster_path(path, 'server.runtime_paths', dict(os.environ, FLEET_HOME=root)) if path else None


def board_roster_path(paths):
    """Check the effective roster before opening it, including when the board falls back to its default."""
    configured = paths.get("fleet_table")
    root = paths["root"]
    scope = paths.get("roster_root", root)
    return isolation_guard.roster_path(configured or Path(root) / "fleet-table.json",
                                       "server.board_roster", dict(os.environ, FLEET_HOME=scope))


def choose_port(explicit):
    raw = explicit if explicit is not None else os.environ.get('FLEET_BOARD_PORT')
    if raw is None:
        raw = (Path(HERE) / 'default-port').read_text().strip()
    if not str(raw).isascii() or not str(raw).isdigit() or len(str(raw)) > 5:
        sys.stderr.write('FLEET_BOARD_PORT 不是端口号，看板没能启动。\n')
        return None
    port = int(raw)
    if port > 65535 or 8765 <= port <= 8795:
        sys.stderr.write('端口号不在可用范围内，看板没能启动。\n')
        return None
    return port


class UsageCache:
    def __init__(self, load, ttl, error_message):
        self.load = load
        self.ttl = ttl
        self.error_message = error_message
        self.lock = Lock()
        self.until = float('-inf')
        self.result = (None, None)

    def get(self, scope=None):
        with self.lock:
            if getattr(self, "scope", None) != scope:
                self.until = float('-inf')
                self.scope = scope
            if time.monotonic() >= self.until:
                try:
                    value = self.load()
                    json.dumps(value, allow_nan=False)
                    self.result = (value, None)
                except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
                    self.result = (None, self.error_message)
                self.until = time.monotonic() + self.ttl
            return self.result


class Usage:
    def __init__(self, paths):
        self.demo = paths['demo']
        self.environ = dict(os.environ, FLEET_HOME=paths['root'])
        if paths.get('fleet_table'):
            self.environ['FLEET_TABLE'] = paths['fleet_table']
        self.reader = tokens.TokenReader()
        self.quota = UsageCache(self.load_quota, PROCESS_SECONDS, 'Quota data unavailable.')
        self.tokens = UsageCache(self.load_tokens, 5, 'Token data unavailable.')

    def demo_data(self, name):
        with open(os.path.join(self.environ['FLEET_HOME'], name + '.json'), encoding='utf-8') as handle:
            return json.load(handle)

    def load_quota(self):
        return self.demo_data('quota') if self.demo else quota.read_quota(self.environ)

    def load_tokens(self):
        if not self.demo:
            return self.reader.snapshot(environ=self.environ)
        data = self.demo_data('tokens')
        now = time.time()
        shift = now - data['now']
        data['now'] = now
        for agent in data['live']:
            agent['start'] += shift
            agent['last'] += shift
        return data

    def snapshot(self):
        scope = (
            fleet_features.allows_backend("codex-desktop"),
            fleet_features.allows_backend("cursor-desktop"),
            fleet_features.allows_backend("gemini-desktop"),
        )
        quota_rows, quota_error = self.quota.get(scope) if fleet_features.choice("quota") is not False else (None, None)
        token_data, token_error = self.tokens.get(scope) if fleet_features.choice("tokens") is not False else (None, None)
        result = {'quota': quota_rows, 'tokens': token_data}
        errors = [error for error in (quota_error, token_error) if error]
        if errors:
            result['error'] = ' '.join(errors)
        return result


class TranscriptWorker:
    """Read session records in another process so the board can keep answering."""

    DEFAULT_TIMEOUT = 15.0

    def __init__(self, processes=None, timeout=None):
        self.processes = processes
        self.lock = Lock()
        self.proc = None
        self._rx_proc = None
        self._rx_buf = bytearray()
        self.closed = False
        self.state = Lock()
        self.retry_after = 0
        self.timeout = self._resolve_timeout(timeout)

    @classmethod
    def _resolve_timeout(cls, explicit):
        if explicit is not None:
            return max(0.05, float(explicit))
        raw = os.environ.get('FLEET_TRANSCRIPT_WORKER_TIMEOUT')
        if raw:
            try:
                return max(0.05, float(raw))
            except ValueError:
                pass
        return cls.DEFAULT_TIMEOUT

    def _discard(self):
        proc, self.proc = self.proc, None
        self._rx_proc = None
        self._rx_buf.clear()
        if proc is not None:
            command = summarize_command(proc.args[1:], "server.py")
            if proc.poll() is None:
                signal_child(proc, signal.SIGTERM, __file__, command)
            try:
                proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                signal_child(proc, signal.SIGKILL, __file__, command)
                proc.wait()
            try:
                proc.stdin.close()
            except BrokenPipeError:
                pass
            proc.stdout.close()

    def _readline(self, proc, deadline):
        if self._rx_proc is not proc:
            self._rx_proc = proc
            self._rx_buf = bytearray()
        try:
            fd = proc.stdout.fileno()
        except (AttributeError, OSError, ValueError, io.UnsupportedOperation):
            fd = None
        if not isinstance(fd, int) or fd < 0:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError('worker timeout')
            box = []

            def read():
                try:
                    box.append(proc.stdout.readline())
                except (OSError, ValueError):
                    box.append('')

            reader = Thread(target=read, daemon=True)
            reader.start()
            reader.join(remaining)
            if reader.is_alive():
                raise RuntimeError('worker timeout')
            return box[0] if box else ''
        while True:
            nl = self._rx_buf.find(b'\n')
            if nl >= 0:
                raw = bytes(self._rx_buf[:nl + 1])
                del self._rx_buf[:nl + 1]
                return raw.decode('utf-8', errors='replace')
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError('worker timeout')
            try:
                ready, _, _ = select.select([fd], [], [], remaining)
            except InterruptedError:
                continue
            except (OSError, ValueError):
                return ''
            if not ready:
                raise RuntimeError('worker timeout')
            try:
                chunk = os.read(fd, 65536)
            except InterruptedError:
                continue
            except (OSError, ValueError):
                return ''
            if not chunk:
                if self._rx_buf:
                    raw = bytes(self._rx_buf)
                    self._rx_buf.clear()
                    return raw.decode('utf-8', errors='replace')
                return ''
            self._rx_buf.extend(chunk)

    def close(self):
        # Closing the input pipe also ends the child if the board is killed.
        with self.state:
            self.closed = True
            self._discard()

    def ask(self, query, paths, tabs=None, *, single=False, pane_ttys=None):
        message = json.dumps({
            'query': query,
            'single': single,
            'root': paths['root'],
            'fleet_table': paths.get('fleet_table'),
            'demo': bool(paths.get('demo')),
            'tabs': tabs,
            'pane_ttys': pane_ttys if self.processes is not None else None,
        }, ensure_ascii=False)
        deadline = time.monotonic() + self.timeout
        with self.lock:
            try:
                with self.state:
                    if self.closed or time.monotonic() < self.retry_after:
                        raise RuntimeError('worker unavailable')
                    if self.proc is None:
                        # stderr 跟父进程走，traceback 才能进同一份看板日志。
                        self.proc = subprocess.Popen(
                            [sys.executable, os.path.abspath(__file__), '--transcript-worker'],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
                    proc = self.proc
                proc.stdin.write(message + '\n')
                proc.stdin.flush()
                line = self._readline(proc, deadline)
                while line:
                    request = json.loads(line)
                    if sid := request.get('read_question'):
                        try:
                            reply = _iterm_tabs.question(sid)
                        except (OSError, ValueError, subprocess.SubprocessError):
                            reply = None
                    elif request.get('read_processes') and self.processes:
                        vendors, _ = self.processes.agents(need_tabs=False)
                        reply = [vars(p) for p in self.processes.list() if p.pid in vendors
                                 or Path(p.executable).name.casefold() == 'iterm2']
                    elif 'read_files' in request and self.processes:
                        opened = self.processes.open_files(pids=request['read_files'], timeout=request['timeout'])
                        reply = {pid: [cwd, [f for f in files if f.endswith(('.jsonl', '.db'))]]
                                 for pid, (cwd, files) in opened.items()}
                    elif isinstance(request.get('read_screen'), dict):
                        reply = cached_screen(request['read_screen'])
                    else:
                        break
                    proc.stdin.write(json.dumps(reply) + '\n')
                    proc.stdin.flush()
                    line = self._readline(proc, deadline)
                if not line:
                    raise RuntimeError('worker died')
            except (OSError, ValueError, RuntimeError):
                with self.state:
                    if not self.closed and time.monotonic() >= self.retry_after:
                        self.retry_after = time.monotonic() + PROCESS_SECONDS
                        self._discard()
                raise
        response = json.loads(line)
        if not response.get('ok'):
            raise ValueError(response.get('error') or '会话记录暂时读不了')
        return response['payload']


def read_registered_panel(sid):
    if not full_iterm_id(sid):
        return None
    print(json.dumps({'read_question': sid}), flush=True)
    return json.loads(sys.stdin.readline())


class BoardQuestionSource:
    """On a worker cache miss, borrow the board's ps/lsof result over its existing pipe."""
    def list(self):
        print('{"read_processes":true}', flush=True)
        return [fleet_import.Process(**p) for p in json.loads(sys.stdin.readline())]

    def open_files(self, *, pids, timeout):
        print(json.dumps(dict(read_files=pids, timeout=timeout)), flush=True)
        return {int(pid): files for pid, files in json.loads(sys.stdin.readline()).items()}


def cached_screen(spec):
    """Lines already captured for this member. Never starts a new terminal client."""
    if not isinstance(spec, dict):
        return {'lines': None}
    try:
        activity = getattr(Handler, 'member_activity', None)
        if spec.get('backend') == 'tmux' and activity is not None and isinstance(spec.get('target'), str):
            lines, captured_at = activity.tmux.cached_lines_at(spec['target'])
            return {'lines': lines, 'at': captured_at}
        if spec.get('backend') == 'iterm':
            lines, captured_at = _iterm_tabs.peek_screen_at(spec.get('iterm'))
            return {'lines': lines, 'at': captured_at}
    except (OSError, RuntimeError, ValueError, TypeError):
        pass
    return {'lines': None}


def ask_screen(backend, target, iterm):
    print(json.dumps({'read_screen': {'backend': backend, 'target': target, 'iterm': iterm}}), flush=True)
    try:
        payload = json.loads(sys.stdin.readline() or 'null')
    except ValueError:
        return None
    if not isinstance(payload, dict):
        return None
    lines = payload.get('lines')
    if not isinstance(lines, list):
        return None
    captured_at = payload.get('at')
    return {'lines': lines, 'at': captured_at} if isinstance(captured_at, int) else lines


def transcript_worker_main():
    transcript = None
    question_processes = BoardProcesses()
    question_processes.source = BoardQuestionSource()
    for raw in sys.stdin:
        raw = raw.strip()
        if not raw:
            continue
        try:
            request = json.loads(raw)
            if transcript is None:
                transcript = MemberTranscript({
                    'root': request['root'],
                    'fleet_table': request.get('fleet_table'),
                    'demo': bool(request.get('demo')),
                })
            transcript.iterm_question = read_registered_panel
            transcript.screen_lines = ask_screen
            transcript.tab_snapshot = request.get('tabs')
            query = request.get('query') or ''
            if query == 'questions':
                panes = request.get('pane_ttys')
                payload = transcript.pending_questions(panes, question_processes if panes is not None else None)
            elif request.get('single'):
                payload = transcript.page(query)
            else:
                payload = transcript.batch_query(query)
            response = {'ok': True, 'payload': payload}
        except ValueError as error:
            response = {'ok': False, 'error': str(error)}
        except (OSError, TypeError, KeyError, sqlite3.Error, RuntimeError):
            response = {'ok': False, 'error': '会话记录暂时读不了'}
        sys.stdout.write(json.dumps(response, ensure_ascii=False) + '\n')
        sys.stdout.flush()
    return 0


class BoardQuestions:
    """Keep board responses quick while the existing transcript worker reads appended records."""
    IDLE_INTERVAL = 3.0
    ACTIVE_INTERVAL = 1.5

    def __init__(self, worker, paths, *, idle_interval=None, active_interval=None):
        self.worker = worker
        self.paths = paths
        self.executor = ThreadPoolExecutor(max_workers=1)
        self.lock = Lock()
        self.future = None
        self.rows = []
        self.next_read = 0
        self.idle_interval = self.IDLE_INTERVAL if idle_interval is None else max(0.0, float(idle_interval))
        self.active_interval = self.ACTIVE_INTERVAL if active_interval is None else max(0.0, float(active_interval))

    def snapshot(self, table, pane_ttys):
        with self.lock:
            now = time.monotonic()
            if self.future and self.future.done():
                try:
                    self.rows = self.future.result()
                except (ValueError, RuntimeError, OSError):
                    pass
                self.future = None
                cooldown = self.active_interval if self.rows else self.idle_interval
                self.next_read = now + cooldown
            if self.future is None and now >= self.next_read:
                resolved_panes = pane_ttys() if callable(pane_ttys) else pane_ttys
                self.future = self.executor.submit(self.worker.ask, 'questions', self.paths, _iterm_tabs.peek(),
                                                   pane_ttys=resolved_panes)
            return [q for q in self.rows if q['asker_key'] in table and
                    isinstance(table[q['asker_key']], dict) and 'import_token' not in table[q['asker_key']]]

    def close(self):
        self.executor.shutdown(wait=False, cancel_futures=True)


class FileDeliveries:
    """Observe the existing live transcript pull; history pagination never publishes events."""
    DEFAULT_MAX_EVENTS = 2000

    def __init__(self, opened_at=None, max_events=DEFAULT_MAX_EVENTS):
        self.started = opened_at if opened_at is not None else time.time()
        self.max_events = max(1, int(max_events))
        self.lock = Lock()
        self.positions = {}
        self.versions = set()
        self.event_versions = []
        self.events = []
        self.ticks = []

    def baseline_cursor(self, table):
        # Cursor JSONL often lacks a clock. Stat its registered records before the first slow poll.
        for member, row in table.items():
            if not isinstance(row, dict) or member.startswith('_') or 'import_token' in row:
                continue
            if row.get('backend') == 'cursor-desktop' or registered_vendor(row) not in (None, 'cursor-agent'):
                continue
            try:
                record = pinned_record({**row, 'vendor': 'cursor-agent'})
                if record:
                    vendor, path = record
                    stat = path.stat()
                    self.positions[member, stream_id(vendor, path, stat)] = stat.st_size, -1
            except (OSError, RuntimeError, ValueError):
                continue

    def _trim(self):
        excess = len(self.events) - self.max_events
        if excess <= 0:
            return
        dropped = self.event_versions[:excess]
        del self.event_versions[:excess]
        del self.events[:excess]
        del self.ticks[:excess]
        for version in dropped:
            self.versions.discard(version)

    def observe(self, pages):
        with self.lock:
            for member, page in pages.items():
                cursor = page.get('after')
                if not cursor or 'record_created' not in page:
                    continue
                position, _ = split_after(cursor)
                stream, offset, index = position.split(':')
                previous = self.positions.get((member, stream))
                end = int(offset), int(index)
                for msg in page['messages']:
                    if not msg.get('files'):
                        continue
                    _, offset, index = msg['id'].split(':')
                    if (previous is not None and not msg.get('revised')
                            and (end <= previous or (int(offset), int(index)) <= previous)):
                        continue
                    try:
                        at = datetime.fromisoformat(msg['time'].replace('Z', '+00:00')).timestamp()
                    except (AttributeError, ValueError, OverflowError, OSError):
                        # A newly created stream can already contain its first delivery.
                        if previous is None and (page['record_created'] or 0) < self.started:
                            continue
                        at = time.time()
                    if at < self.started:
                        continue
                    for file in msg['files']:
                        version = file['path'], file['mtime']
                        if version in self.versions:
                            continue
                        self.versions.add(version)
                        self.event_versions.append(version)
                        tick = max(time.time_ns(), self.ticks[-1] + 1 if self.ticks else 0)
                        self.ticks.append(tick)
                        self.events.append(dict(member=member, vendor=page['vendor'], path=file['path'],
                                                at=at, tick=tick))
                self.positions[member, stream] = max(end, previous or end)
            self._trim()

    def since(self, tick):
        with self.lock:
            return self.events[bisect_right(self.ticks, tick):]


def notify_secretary(root, key, row, message, *, raw=False, source="case-propose"):
    """Send one line to a roster member through the board's own delivery path. The raw word is the
    sender's verdict (DELIVERED, QUEUED, UNCONFIRMED, FAILED, ...); the mapped word is what the
    case-propose reply shows."""
    backend = row.get("backend") or ("iterm" if row.get("iterm") else None)
    try:
        if backend in ("tmux", "iterm"):
            word, _ = deliver_terminal(root, dict(row, key=key, backend=backend), message,
                                       source, registered_vendor(row))
        elif isinstance(backend, str) and backend.endswith("-desktop"):
            from sessions.desktops import dispatch
            word = dispatch(root, backend[:-8], row.get("agent_session"), message, uuid.uuid4().hex,
                            allow_board_relay=False).upper()
        else:
            return "failed"
    except (OSError, ValueError, subprocess.SubprocessError, RuntimeError) as error:
        if not str(error).startswith(isolation_guard.BLOCKED):
            return "UNCONFIRMED" if raw else "failed"
        word = isolation_guard.BLOCKED
    if raw:
        return str(word).upper()
    return {"QUEUED": "queued", "DELIVERED": "delivered", "ALREADY_DELIVERED": "delivered"}.get(word, "failed")


def board_members(paths):
    """The roster rows the board may act on: the configured table, minus hidden backends."""
    table = fleet_features.visible_rows(board.load_json(board_roster_path(paths)) or {})
    return table if isinstance(table, dict) else {}


def notify_mass_exit(paths, message):
    for key, row in board_members(paths).items():
        if isinstance(row, dict) and row.get("role") == "secretary":
            return notify_secretary(paths["root"], key, row, message, raw=True)
    return "FAILED"


# One local board usually has a handful of in-flight calls (the page poll, a transcript
# read, a few colleague tunnels). 32 leaves that headroom and still stops a stall from
# opening a thread per connection. A GET keeps its slot unless its path is listed in
# LONG_LIVED_GETS. This board has no such route. /api/transcripts is a single JSON
# read, so it keeps a slot. The client's Accept header does not free a slot.
MAX_INFLIGHT = 32
LONG_LIVED_GETS = frozenset()
_request_slot = local()


def is_long_lived(command, path):
    return command == 'GET' and urlparse(path).path in LONG_LIVED_GETS


class ThreadingHTTPServer(_ThreadingHTTPServer):
    """Handle at most MAX_INFLIGHT requests at once. A full board answers 503 and does not queue."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._inflight = BoundedSemaphore(MAX_INFLIGHT)

    def release_request_slot(self):
        release = getattr(_request_slot, 'release', None)
        if release is not None:
            release()

    def process_request(self, request, client_address):
        if not self._inflight.acquire(blocking=False):
            self._reply_busy(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._inflight.release()
            raise

    def process_request_thread(self, request, client_address):
        held = True

        def release():
            nonlocal held
            if held:
                held = False
                self._inflight.release()

        _request_slot.release = release
        try:
            super().process_request_thread(request, client_address)
        finally:
            release()
            _request_slot.release = None

    def _reply_busy(self, request):
        body = b'{"error":"busy"}'
        head = (
            b'HTTP/1.0 503 Service Unavailable\r\n'
            b'Content-Type: application/json; charset=utf-8\r\n'
            b'Content-Length: ' + str(len(body)).encode('ascii') + b'\r\n'
            b'Connection: close\r\n'
            b'Cache-Control: no-store\r\n'
            b'\r\n'
        )
        try:
            request.settimeout(1)
            request.sendall(head + body)
        except OSError:
            pass
        finally:
            self.shutdown_request(request)


class _DeadlineSocketIO(io.RawIOBase):
    """Raw socket reader that enforces one wall-clock deadline across header reads."""

    def __init__(self, sock):
        self._sock = sock
        self.deadline = None

    def readable(self):
        return True

    def readinto(self, b):
        while True:
            deadline = self.deadline
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise socket.timeout('header read deadline exceeded')
                self._sock.settimeout(remaining)
            try:
                return self._sock.recv_into(b)
            except InterruptedError:
                continue


class _ProgressSocketWriter(io.BufferedIOBase):
    """Socket writer whose timeout resets whenever send() makes forward progress."""

    def __init__(self, sock, timeout_getter):
        self._sock = sock
        self._timeout_getter = timeout_getter

    def writable(self):
        return True

    def write(self, b):
        with memoryview(b) as raw:
            view = raw if raw.ndim == 1 and raw.format == 'B' else raw.cast('B')
            total = len(view)
            sent = 0
            previous = self._sock.gettimeout()
            try:
                while sent < total:
                    self._sock.settimeout(self._timeout_getter())
                    try:
                        n = self._sock.send(view[sent:])
                    except InterruptedError:
                        continue
                    if n <= 0:
                        raise BrokenPipeError('socket connection broken')
                    sent += n
            finally:
                try:
                    self._sock.settimeout(previous)
                except OSError:
                    pass
            return total


class Handler(BoardTransport):
    seats = seat_operations.Operations()
    member_ops = None
    paths = None
    deliveries = None
    member_activity = None
    idle_snapshot = deferred_send.BoardIdleSnapshot()
    transcript = None
    usage = None
    quota_alerts = None
    away_cards = None
    worker = None
    questions = None
    reply_summaries = None
    identity = None

    def send_error(self, code, message=None, explain=None):
        if getattr(self, "reading_member_request", False) and code in (400, 403, 415):
            return self._send_json_body({"error": "read_only" if code == 403 else "invalid_field"}, code)
        return super().send_error(code, message, explain)

    def _send_json_body(self, payload, code=200):
        if getattr(self, "reading_member_request", False) and code == 400:
            payload = {"error": "invalid_field"}
        return super()._send_json_body(payload, code)

    def rules_members(self):
        table = board_members(self.paths)
        return {key: row for key, row in table.items() if member_rules.component(key)
                and not key.startswith("_") and isinstance(row, dict) and "import_token" not in row}

    def dismiss_delivery(self, body):
        """Withdraw one untracked delivery by hand.

        The record is read, checked and written under the lock the queue uses, so a
        send or a settlement racing this call cannot turn it into something else.
        Nothing is typed into the member's terminal and no send is repeated.
        """
        ident, key = body.get("id"), body.get("key")
        if not isinstance(ident, str) or not fleet_recall.SAFE_ID.fullmatch(ident) \
                or not isinstance(key, str) or not fleet_recall.SAFE_ID.fullmatch(key):
            return self._send_json_body({"error": "invalid_request"}, code=400)
        result = fleet_recall.dismiss_untracked(self.paths["root"], ident, key)
        outcome = result.get("outcome")
        if outcome == "recalled":
            return self._send_json_body({"id": ident, "status": "recalled",
                                         "text": result.get("text") or ""})
        if outcome == "not_untracked":
            return self._send_json_body({"error": "not_untracked",
                                         "status": result.get("status") or ""}, code=409)
        if outcome == "busy":
            return self._send_json_body({"error": "busy"}, code=503)
        return self._send_json_body({"error": "not_found"}, code=404)

    def setup(self):
        self._raw_rfile = None
        super().setup()
        if self.timeout is not None and hasattr(self.connection, 'settimeout'):
            self.rfile.close()
            self._raw_rfile = _DeadlineSocketIO(self.connection)
            self.rfile = io.BufferedReader(
                self._raw_rfile,
                self.rbufsize if self.rbufsize > 0 else io.DEFAULT_BUFFER_SIZE,
            )
            self.wfile.close()
            self.wfile = _ProgressSocketWriter(self.connection, lambda: self.timeout)

    def _clear_header_timeout(self):
        if getattr(self, '_raw_rfile', None) is not None:
            self._raw_rfile.deadline = None
        if hasattr(self.connection, 'settimeout'):
            try:
                self.connection.settimeout(None)
            except OSError:
                pass

    def handle_one_request(self):
        if getattr(self, '_raw_rfile', None) is not None and self.timeout is not None:
            self._raw_rfile.deadline = time.monotonic() + self.timeout
            try:
                self.connection.settimeout(self.timeout)
            except OSError:
                pass
        try:
            return super().handle_one_request()
        finally:
            self._clear_header_timeout()

    def parse_request(self):
        """Clear the header deadline once headers are in, and free the slot for long-lived GETs."""
        try:
            ready = super().parse_request()
        finally:
            self._clear_header_timeout()
        if ready and is_long_lived(self.command, self.path):
            release = getattr(self.server, 'release_request_slot', None)
            if release is not None:
                release()
        return ready

    def do_POST(self):
        url = urlparse(self.path)
        if url.path in member_ops.POST and self.member_ops is None:
            return self._send_json_body({"error": "roster_unavailable"}, 500)
        if member_ops.dispatch(self, url, write=True):
            return
        route = url.path
        if route not in ("/api/case-propose", "/api/reseat", "/api/delivery-dismiss", "/api/reply-summaries"):
            return super().do_POST()
        body = self.read_local_json(same_origin=True)
        if body is None:
            return
        if route == "/api/reply-summaries":
            service = self.reply_summaries
            return self._send_json_body(service.resolve(body) if service is not None else {"summaries": {}, "pending": []})
        if route == "/api/delivery-dismiss":
            return self.dismiss_delivery(body)
        if route == "/api/reseat":
            return seat_operations.reply(self, self.seats.submit(self.paths, body))
        members = self.rules_members()
        key, name = body.get("member"), body.get("case")
        if not isinstance(key, str) or key not in members:
            return self._send_json_body({"error": "no-member"}, code=404)
        root = self.paths["root"]
        try:
            candidate = member_rules.copy_case(root, key, name)
        except ValueError:
            return self._send_json_body({"error": "bad-case"}, code=400)
        except OSError:
            return self._send_json_body({"error": "candidate-unavailable"}, code=500)
        delivery = "no-secretary"
        for secretary, row in members.items():
            if row.get("role") == "secretary":
                who = members[key].get("name") or key
                message = f"【战例提报】{who}（{key}）提报《{name}》，候选在 {candidate}，请审核；通过请归入公共战例集 INDEX。"
                delivery = notify_secretary(root, secretary, row, message)
                break
        self._send_json_body(dict(candidate=candidate, delivery=delivery))

    def do_GET(self):
        url = urlparse(self.path)
        if url.path == "/api/peer-outbox":
            import peer_outbox
            return peer_outbox.serve(self, url)
        if url.path in peer_api.ROUTES:
            return peer_api.serve(self, url)
        if url.path in owner_room_api.ROUTES:
            return owner_room_api.serve(self, url)
        if url.path in member_ops.GET and self.member_ops is None:
            return self._send_json_body({"error": "roster_unavailable"}, 500)
        if member_ops.dispatch(self, url):
            return
        path = url.path
        # 隔离实例核对日志时才设这个变量。正式启动不设，这条路径什么都不做。
        if path == '/api/log-probe' and os.environ.get('STARFIX_BOARD_LOG_PROBE') == '1':
            raise RuntimeError('看板日志探针')
        if path == "/api/reseat-status":
            if not self.local_owner():
                return self.send_error(403)
            query = parse_qs(url.query, keep_blank_values=True)
            ids = query.get("request_id", [])
            if set(query) != {"request_id"} or len(ids) != 1 or not seat_operations.REQUEST_ID.fullmatch(ids[0]):
                return self._send_json_body({"error": "invalid_request"}, 400)
            return seat_operations.reply(self, self.seats.status(ids[0]))
        if path == '/api/identity' and self.local_host():
            self._send_json_body(self.identity)
            return
        if path == '/favicon.ico':
            self.send_response(204)
            self.end_headers()
            return
        if path == "/api/member-rules":
            if not self.local_host():
                return self.send_error(403)
            key = parse_qs(url.query).get("member", [""])[0]
            member = self.rules_members().get(key)
            if member is None:
                return self._send_json_body({"error": "no-member"}, code=404)
            vendor = None if self.paths.get("demo") else registered_vendor(member)
            return self._send_json_body(member_rules.layers(self.paths["root"], key, vendor))
        if path == '/api/board':
            since = None
            if url.query.startswith('deliveries_after='):
                raw = url.query[len('deliveries_after='):]
                if not self.local_host() or not (raw.isascii() and raw.isdigit() and len(raw) <= 20):
                    self.send_error(400)
                    return
                since = int(raw)
            self._send_json(since)
            return
        if path in ('/api/transcript', '/api/transcripts'):
            if not self.local_host():
                self.send_error(403)
                return
            try:
                if path == '/api/transcripts' and self.worker is not None:
                    items = parse_batch(url.query)
                    viewing = parse_qs(url.query).get('viewing', [None])[0]
                    view = next((item for item in items if item[0] == viewing), None)
                    tabs = self.transcript_tabs(viewing, view[1], None) if view else _iterm_tabs.peek()
                    payload = self.worker.ask(url.query, self.paths, tabs)
                elif path == '/api/transcripts':
                    payload = self.transcript.batch_query(url.query)
                else:
                    key, after, before, _ = parse_query(url.query)
                    tabs = self.transcript_tabs(key, after, before)
                    payload = (self.worker.ask(url.query, self.paths, tabs, single=True)
                               if self.worker is not None else self.transcript.page(url.query))
            except ValueError as error:
                self._send_json_body({'error': str(error), 'reason': '聊天记录读取失败，稍后会重试'}, code=400)
            except (OSError, RuntimeError) as error:
                timeout = isinstance(error, TimeoutError) or str(error) == 'worker timeout'
                reason = '读取聊天记录超时，稍后会重试' if timeout else '聊天记录读取失败，稍后会重试'
                self._send_json_body({'error': reason, 'reason': reason}, code=504 if timeout else 500)
            else:
                if path == '/api/transcripts' and self.deliveries:
                    self.deliveries.observe(payload['members'])
                if path == '/api/transcripts' and 'sends_after' in parse_qs(url.query, keep_blank_values=True):
                    # 脚本发给成员的话（送到、排队、追回），页面拿去画纸飞机；游标是上次给它的那个数。
                    payload['sends'] = send_feed.feed(self.paths['root'], parse_qs(url.query, keep_blank_values=True)['sends_after'][0])
                self._send_json_body(payload)
            return
        if path == '/api/report':
            try:
                payload = report.load(self.paths['root'], url.query, demo=bool(self.paths.get('demo')))
            except ValueError as error:
                self._send_json_body({'error': str(error)}, code=400)
            else:
                self._send_json_body(payload)
            return
        if path == '/api/usage':
            payload = self.usage.snapshot()
            alerts = self.quota_alerts
            payload['quota_alerts'] = alerts.view() if alerts is not None else quota_alerts.idle_view(self.usage)
            self._send_json_body(payload)
            return
        if path in ('/', '/index.html'):
            self._send_file(os.path.join(HERE, 'index.html'), 'text/html; charset=utf-8')
            return
        self.send_error(404)

    def transcript_tabs(self, key, after=None, before=None):
        if not self.paths.get('demo'):
            rows, _ = self.transcript.entries()
            row = (rows or {}).get(key)
            if isinstance(row, dict) and 'import_token' not in row and row.get('backend') == 'iterm' and row.get('iterm'):
                if not archived_request(rows, key, after, before):
                    return _iterm_tabs.get()
        return _iterm_tabs.peek()

    def _send_json(self, since=None):
        paths = self.paths
        now_ts = time.time()
        # The universal steward's own status drives the board while fresh; the configured path
        # (the legacy steward's when data_dir points there) keeps feeding the watermark beneath it.
        universal_path = paths.get('universal_steward') or paths.get('steward')
        u_status = board.load_json(universal_path) if universal_path and not paths.get('demo') else None
        u_hb = u_status.get('heartbeat') if isinstance(u_status, dict) else None
        u_fresh = isinstance(u_hb, (int, float)) and not isinstance(u_hb, bool) and u_hb >= now_ts - 4 * 60
        table_path = board_roster_path(paths)
        payload = board.build_board(
            paths['root'], paths['activator'], paths['snapshot'], paths['steward'],
            demo=bool(paths.get('demo')), fleet_table=table_path or '', roster_root=paths.get('roster_root'),
            universal_steward=universal_path if u_fresh else None)
        table = board.load_json(table_path)
        if not isinstance(table, dict):
            table = {}
        table = fleet_features.visible_rows(table)
        payload['members'] = [member for member in payload['members'] if member['key'] in table]
        owner_room_api.attach_capabilities(self, payload['members'])
        if not paths.get('demo'):
            legacy_path = board.fleet_paths.legacy_status_path(paths['root'], os.path.dirname(paths['steward']))
            status_path = universal_path if u_fresh else (legacy_path if os.path.isfile(legacy_path) else universal_path)
            fixed = apply_handoff_status(payload['members'], table, status_path, now_ts,
                                        fallback=legacy_path if u_fresh and os.path.isfile(legacy_path) else None) if status_path else []
            if fixed:
                payload['handoff_fixed'] = fixed
        # A watched member's meter carries the measured window the catalog fallback must not invent.
        board.attach_handoff_effective(payload['members'], table)
        sampled = time.time_ns()
        seat_bindings = set()
        live_vendors = {}
        activity, iterm_unavailable = {}, False
        try:
            if table_path and not paths.get('demo'):
                activity, iterm_unavailable = self.member_activity.read(
                    table, roster_path=Path(table_path), seat_bindings=seat_bindings, live_vendors=live_vendors)
        except (OSError, subprocess.SubprocessError, ValueError, ImportError):
            pass
        if not paths.get('demo'):
            self.idle_snapshot.publish(paths['root'], table, activity, sampled, _iterm_tabs.peek_screen)
        if self.questions and self.local_host():
            has_tmux = any(isinstance(row, dict) and row.get('backend') == 'tmux' for row in table.values())
            panes = self.member_activity.tmux.ttys if has_tmux else None
            pending = self.questions.snapshot(table, panes)
            payload['questions'] = board.merge_terminal_questions(payload['questions'], pending, time.time())
        payload['questions'] = board.remaining_questions(payload['questions'], paths['root'])
        if since is not None and self.deliveries:
            payload['deliveries'] = self.deliveries.since(since)
        board.apply_member_live(payload, activity, live_vendors)
        seat_operations.project(payload["members"], table, self.local_owner(), seat_bindings)
        if iterm_unavailable:
            payload['iterm_unavailable'] = True
        import host_send
        if os.environ.get("FLEET_HOST_SEND") == "1":
            host_send.attach_host_members(payload, table)
        payload['delivery'] = host_send.delivery_mode()
        # The same reading a pushed update is compared against; left out when it cannot be read.
        build, version = host_send.installed_release()
        if version:
            payload['app_version'] = version
        if build is not None:
            payload['version'] = build
        self._send_json_body(payload)


def board_identity(record, home):
    """/api/identity: this board's port, instance and hashed home; a Mac board adds peer-chat-1."""
    return dict(record, service='fleet-board-v1', home=hashlib.sha256(os.fsencode(os.path.realpath(home))).hexdigest(),
                **peer_api.features())


def main(argv=None):
    # Before anything copies the environment: helpers and members never inherit the switch.
    owner_switch = owner_stdin.take_switch()
    argv = sys.argv[1:] if argv is None else argv
    parser = argparse.ArgumentParser(description='本机回环上的只读舰队看板')
    parser.add_argument('--demo', action='store_true')
    parser.add_argument('--port', type=int)
    parser.add_argument('--parent-pid', type=int, help=argparse.SUPPRESS)
    parser.add_argument('--iterm-tabs-worker', action='store_true', help=argparse.SUPPRESS)
    parser.add_argument('--transcript-worker', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.transcript_worker:
        return transcript_worker_main()
    if args.iterm_tabs_worker:
        try:
            import contextlib
            import iterm2
            with contextlib.redirect_stdout(sys.stderr):
                iterm2.run_until_complete(serve_tab_requests)
        except (ImportError, OSError):
            return 1
        return 0
    paths = runtime_paths(args.demo)
    if paths is None:
        sys.stderr.write('缺少环境变量 FLEET_HOME（舰队工作目录）。见 scripts/README-env.md\n')
        return 1
    port = choose_port(args.port)
    if port is None:
        return 1
    try:
        opened_at = finite_number(float(os.environ.get('FLEET_OPENED_AT', '')))
    except ValueError:
        opened_at = None
    Handler.deliveries = FileDeliveries(opened_at)
    table_path = board_roster_path(paths)
    if not paths.get('demo'):
        table = board.load_json(table_path)
        if isinstance(table, dict):
            Handler.deliveries.baseline_cursor(fleet_features.visible_rows(table))
        Handler.member_ops = member_ops.Operations(table_path) if table_path else None
    Handler.paths = paths
    Handler.member_activity = MemberActivity()
    Handler.transcript = MemberTranscript(paths)
    Handler.worker = TranscriptWorker(Handler.member_activity.processes)
    Handler.questions = None if paths.get('demo') else BoardQuestions(Handler.worker, paths)
    Handler.reply_summaries = ReplySummaries(paths['root'], demo=bool(paths.get('demo')))
    Handler.usage = Usage(paths)
    Handler.quota_alerts = quota_alerts.QuotaAlerts(
        paths, Handler.usage, roster=lambda: board_members(paths),
        deliver=lambda root, key, row, message: notify_secretary(root, key, row, message, raw=True))
    Handler.steward = None
    if should_start_universal_steward(paths) and table_path:
        from steward.universal_steward import BoardSteward
        Handler.steward = BoardSteward(dict(paths, fleet_table=table_path), Handler.transcript, Handler.member_activity,
                                       announce=steward_data_dir_notice(paths))
        Handler.steward.start()
    if should_start_quota_alerts(paths):
        Handler.quota_alerts.start()
    if not paths.get('demo'):
        Handler.away_cards = away_cards.AwayCards(
            paths, roster=lambda: board.load_json(board_roster_path(paths)) or {},
            deliver=lambda root, key, row, message, source: notify_secretary(root, key, row, message, raw=True,
                                                                             source=source))
        Handler.away_cards.start()
    # --port binds exactly once. The configured starting port allows twenty candidates.
    candidates = [port] if args.port is not None or port == 0 else range(port, min(port + 20, 65536))
    for candidate in candidates:
        if 8765 <= candidate <= 8795:
            continue
        try:
            httpd = ThreadingHTTPServer(('127.0.0.1', candidate), Handler)
            break
        except OSError as error:
            if error.errno != errno.EADDRINUSE:
                raise
    else:
        sys.stderr.write('本机回环地址上的端口打不开，看板没能启动。\n')
        return 1
    if not paths.get('demo'):
        deferred_send.resume(paths['root'])
        peer_api.migrate(paths['root'])
    confirmations = None if paths.get('demo') else BoardPoll(Handler.transcript)
    if confirmations:
        httpd.service_actions = confirmations.tick
    httpd.daemon_threads = True
    bound = httpd.server_address[1]
    home = os.environ.get('FLEET_HOME')
    record = dict(port=bound, instance=uuid.uuid4().hex, pid=os.getpid())
    Handler.identity = board_identity(record, home or paths['root'])
    stopping = False
    serving = False

    def stop(_signum, _frame):
        nonlocal stopping
        stopping = True
        if serving:
            raise SystemExit(0)

    previous_signal = signal.signal(signal.SIGTERM, stop)
    exit_watch = None
    gemini_drain_stop = Event()
    try:
        # The app hands over the owner capability on stdin; it never reaches a file.
        token, reason = owner_stdin.receive(owner_switch)
        if reason:
            sys.stderr.write('owner token: none (%s)\n' % reason)
        if home and not paths.get("demo") and os.environ.get("FLEET_HOST_SEND") != "1":
            httpd.owner_token = token
        discovery_home = home if home and (not paths["demo"] or os.path.isdir(home)) else None
        with board_discovery.published(discovery_home, record):
            if not paths["demo"] and PUSH_FEATURE in Handler.identity.get("features", []):
                Thread(target=watch_push_packages, args=(paths["root"],), daemon=True,
                       name="peer-package-cleanup").start()
            if not paths["demo"]:
                exit_watch = LaunchdExitWatch(paths["root"], lambda message: notify_mass_exit(paths, message))
                exit_watch.start()
            if should_start_gemini_drain(paths):
                Thread(target=run_gemini_drain, args=(paths["root"], gemini_drain_stop), daemon=True,
                       name="gemini-ax-drain").start()
            if args.parent_pid:
                def watch_owner():
                    while os.getppid() == args.parent_pid:
                        time.sleep(1)
                    signal_pid(os.getpid(), signal.SIGTERM, __file__,
                               summarize_command([__file__, *argv], "server.py"))
                Thread(target=watch_owner, daemon=True).start()
            try:
                serving = True
                if not stopping:
                    print('PORT %s' % bound, flush=True)
                    print('http://127.0.0.1:%s' % bound, flush=True)
                    httpd.serve_forever()
            finally:
                serving = False
    except KeyboardInterrupt:
        return 0
    finally:
        signal.signal(signal.SIGTERM, previous_signal)
        httpd.server_close()
        if confirmations:
            confirmations.close()
        if exit_watch is not None:
            exit_watch.close()
        gemini_drain_stop.set()
        _iterm_tabs.close()
        if getattr(Handler, 'steward', None):
            Handler.steward.close()
        if getattr(Handler, 'quota_alerts', None):
            Handler.quota_alerts.close()
        if getattr(Handler, 'away_cards', None):
            Handler.away_cards.close()
        if Handler.questions:
            Handler.questions.close()
        if getattr(Handler, 'reply_summaries', None):
            Handler.reply_summaries.close()
        Handler.worker.close()
    return 0


if __name__ == '__main__':
    sys.exit(main())
