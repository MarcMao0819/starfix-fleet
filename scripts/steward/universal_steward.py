# -*- coding: utf-8 -*-
"""通用上下文交接管家：跨终端（tmux / iTerm2 / WezTerm）、跨 CLI，随看板自动启停。

核心原则：
1. 投递复用 Starfix 现有跨终端文本投递路径（send-to-tmux.sh / send-to-session.sh / wezterm_backend）。
2. 水位优先读会话记录里的精确 usage，读不到时按对话文本测算兜底。
3. 核对 HANDOFF-READY / TAKEOVER-DONE 与忙闲状态走 Starfix 会话解析层，不绑死单一终端界面。

卡片手写段、名单 JSON、阈值与额度、会话号、用量水位、投递这些不碰管家状态的 I/O 助手在 _handoff_io.py。
"""

import fcntl
import json
import math
import os
import re
import stat
import secrets
import shlex
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.dirname(HERE)
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)

import fleet_features
import fleet_recall
from steward import _fleet_paths
from steward._handoff_io import (
    SEP,
    UNREAD_QUOTA,
    atomic_write,
    card_written,
    deliver_to_member,
    manual_digest,
    manual_section,
    quota_line,
    read_json,
    read_usage,
    own_line,
    reply_has_token,
    resolve_threshold,
    session_id_of,
)
from steward import clear_proof, codex_status, delivery_retry
from steward.handoff_terminal import reset_terminal, status_session
from sessions import agents
from sessions.handoff_target import binding, shares_terminal
from sessions.member_transcript import (
    DELIVERABLE_BACKENDS,
    catalog,
    full_iterm_id,
    supports_handoff,
    transcript_vendor,
)
from sessions.transcript import read_page
from tmux import session_binding

READY_TOKEN = 'HANDOFF-READY'
DONE_TOKEN = 'TAKEOVER-DONE'
CARD_GUIDE = os.path.join(HERE, '交接卡写法.md')

LEGACY_OWNER = 'ctxsteward2'
LEGACY_PID_STALE = LEGACY_OWNER + '-pid-stale'
LEGACY_FRESH_SECONDS = 180
FULL_YIELD_LEGACY = '另一位交接管家在管'
FULL_YIELD_SCOPE = '开关只接非 Claude'

TIMING = {
    'start_delay': 1.0,
    'tick_off': 5,
    'tick_idle': 30,
    'tick_active': 8,
    'remind_after': 600,
    'notified_timeout': 1800,
    'ready_timeout': 1800,
    'clear_confirm': 60,
    'cleared_timeout': 1800,
    'kicked_timeout': 300,
    'retrigger_guard': 600,
    'giveup_cooldown': 1800,
    'retry_cooldown': 60,
    'max_failures': 5,
    # ctxsteward2 writes its heartbeat at the end of a tick. A tick that outruns the
    # 180s live window must not start a notice while that heartbeat is still recent.
    'legacy_hold': 600,
    # After the one matter nag, wait at most this long and then clear anyway.
    'matter_grace': 180,
}
# A handoff line left queued this long is no longer waited out in silence.
CTX_STUCK_SECONDS = 45 * 60

_INFLIGHT_HEAD = re.compile(
    r'^(?:[-*]\s*)?(?:\d+\s*[.、)]\s*)?(?:\*\*|__)?'
    r'在飞(?:的每件事|与各自终态判据|的)?'
    r'(?:\*\*|__)?'
    r'(?:[（(][^）)\n]{0,80}[）)])?'
    r'(?:\s*[：:]\s*(?P<rest>.*)|\s*)$'
)
_NEXT_HEAD = re.compile(
    r'^(?:#{1,6}\s+\S|(?:[-*]\s*)?\d+\s*[.、)]\s+(?:\*\*|__)?(?!在飞)\S|(?:[-*]\s+)?(?:\*\*|__)(?!在飞)\S)'
)


def matters_api():
    board = os.path.join(SCRIPTS, 'fleet-board')
    if board not in sys.path:
        sys.path.insert(0, board)
    import matters
    return matters


def register_clause(home, script):
    """The sentence inserted before the HANDOFF-READY line. Commands use full paths."""
    cmd = 'FLEET_HOME=%s python3 %s' % (home, script)
    return (
        '写卡前先把「在飞的」每件登进或刷进 Fleet 事项：'
        '新事 %s item <标题>，要负责人定的 %s ask <标题>，'
        '还开着的 %s update <编号> --next <下一步>，'
        '办完的 %s update <编号> --status 已完。'
        '登完再回 HANDOFF-READY。'
        % (cmd, cmd, cmd, cmd)
    )


def matter_command(home, script, member):
    return 'FLEET_HOME=%s python3 %s mine --member %s' % (home, script, member)


def inflight_body(manual):
    """Text of the card's in-flight section, above the mechanical snapshot."""
    if not isinstance(manual, str) or '在飞' not in manual:
        return ''
    lines = manual.split(SEP, 1)[0].splitlines()
    body, capturing = [], False
    for line in lines:
        stripped = line.strip()
        if not capturing:
            match = _INFLIGHT_HEAD.match(stripped)
            if not match:
                continue
            capturing = True
            rest = (match.group('rest') or '').strip()
            if rest:
                body.append(rest)
            continue
        if _NEXT_HEAD.match(stripped):
            break
        body.append(line)
    return '\n'.join(body).strip()


def inflight_substantial(manual):
    """True when the in-flight section is not empty, not 无, and not only 看 Fleet 事项."""
    compact = re.sub(r'[\s。．.，,、；;：:（）()【】\[\]「」"\'“”\-—]+', '', inflight_body(manual))
    marker = '看Fleet事项'
    if compact.startswith(marker):
        compact = compact[len(marker):]
    return compact not in ('', '无', '没有', '暂无')


@dataclass(frozen=True)
class LegacyStatus:
    fresh: bool
    reason: str
    recent: bool = False
    missing_pid: bool = False


class UniversalSteward:
    """Per-member context handoff state machine supporting any deliverable terminal & CLI."""

    def __init__(
        self,
        root,
        *,
        table_path=None,
        data_dir=None,
        handoff_dir=None,
        transcript=None,
        activity_reader=None,
        deliver=deliver_to_member,
        usage_reader=read_usage,
        messages_reader=None,
        quota_reader=quota_line,
        now=time.time,
        timing=None,
        scope_reader=None,
        legacy_status_path=None,
        roster_rebind=None,
        reset=reset_terminal,
        screen_reader=None,
    ):
        self.root = str(root)
        self.table_path = str(table_path or os.path.join(self.root, 'fleet-table.json'))
        self.data, self.legacy_status_path, _ = _fleet_paths.steward_dirs(
            self.root, data_dir or os.path.join(self.root, 'steward', 'data'), legacy_status_path)
        self.handoff_dir = str(handoff_dir or os.path.join(self.root, 'handoff'))
        self.transcript = transcript
        self.activity_reader = activity_reader
        self.deliver = deliver
        self.usage_reader = usage_reader
        self.messages_reader = messages_reader or self._default_messages
        self.quota_reader = quota_reader
        self.now = now
        self.t = dict(TIMING, **(timing or {}))
        self.status = {}
        # The scope is read again on every pass so a withdrawn switch stops management at once.
        self.scope_reader = scope_reader or fleet_features.steward_scope
        self.roster_rebind = roster_rebind or session_binding.rebind
        self.reset = reset
        self.screen_reader = screen_reader or clear_proof.screen_reader
        self.view = None

    def _default_messages(self, vendor, path, session=None):
        try:
            return (read_page(vendor, path, limit=200, session=session) or {}).get('messages') or []
        except Exception:
            return []

    def log(self, key, event, **fields):
        try:
            os.makedirs(self.data, exist_ok=True)
            stamp = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(self.now()))
            extra = (' ' + json.dumps(fields, ensure_ascii=False, sort_keys=True)) if fields else ''
            with open(os.path.join(self.data, 'steward.log'), 'a', encoding='utf-8') as stream:
                stream.write('%s [%s] %s%s\n' % (stamp, key, event, extra))
        except OSError:
            pass

    def state_path(self, key):
        safe = re.sub(r'[^A-Za-z0-9_.-]+', '_', str(key))
        return os.path.join(self.data, 'state-%s.json' % safe)

    def load_state(self, key):
        st = read_json(self.state_path(key))
        if not isinstance(st, dict) or st.get('phase') not in ('IDLE', 'NOTIFIED', 'READY', 'CLEARED', 'KICKED'):
            st = {'key': key, 'phase': 'IDLE', 'session_id': None, 'cycle': None}
        return st

    def save_state(self, key, st):
        atomic_write(self.state_path(key), st)

    def alerts(self):
        data = read_json(os.path.join(self.data, 'alerts.json'))
        return data.get('alerts', {}) if isinstance(data, dict) else {}

    def alert(self, key, reason, detail):
        alerts = self.alerts()
        if reason not in alerts.get(key, {}):
            alerts.setdefault(key, {})[reason] = {'since': self.now(), 'detail': detail}
            atomic_write(os.path.join(self.data, 'alerts.json'), {'updated_at': self.now(), 'alerts': alerts})
            self.log(key, 'NEEDS_HUMAN', reason=reason, detail=detail)

    def resolve(self, key, *reasons):
        alerts = self.alerts()
        mine = alerts.get(key, {})
        gone = [r for r in list(mine) if not reasons or r in reasons]
        if gone:
            for reason in gone:
                del mine[reason]
            if not mine:
                alerts.pop(key, None)
            atomic_write(os.path.join(self.data, 'alerts.json'), {'updated_at': self.now(), 'alerts': alerts})
            self.log(key, 'ALERT_RESOLVED', reasons=gone)

    def card_path(self, sid):
        safe = re.sub(r'[^A-Za-z0-9_.-]+', '_', str(sid))
        return os.path.join(self.handoff_dir, 'HANDOFF-%s.md' % safe)

    def to_idle(self, key, st, session_id, guard=0, cooldown=0):
        st.update(phase='IDLE', session_id=session_id, cycle=None, fail_count=0)
        for name in ('cooldown_until', 'guard_until'):
            st.pop(name, None)
        if guard:
            st['guard_until'] = self.now() + guard
        if cooldown:
            st['cooldown_until'] = self.now() + cooldown

    def failed(self, key, st, result):
        if result in ('DRAFT', 'BUSY', 'SKIP'):
            return
        st['fail_count'] = st.get('fail_count', 0) + 1
        st['cooldown_until'] = self.now() + self.t['retry_cooldown']
        self.log(key, 'ATTEMPT_FAILED', phase=st['phase'], result=result, fail_count=st['fail_count'])
        if st['fail_count'] >= self.t['max_failures']:
            self.alert(key, 'DELIVERY_FAILING', '连续 %d 次没能送达（最后一次：%s），阶段 %s' % (
                st['fail_count'], result, st['phase']))
            st['fail_count'] = 0
            st['cooldown_until'] = self.now() + self.t['giveup_cooldown']

    def succeeded(self, key, st):
        st['fail_count'] = 0
        st.pop('cooldown_until', None)
        self.resolve(key, 'DELIVERY_FAILING')

    def _trigger(self, threshold, percent, tokens, *, estimated=False):
        if (not estimated and threshold.get('percent') is not None and percent is not None
                and percent >= threshold['percent']):
            return 'threshold'
        if threshold.get('tokens') is not None and tokens is not None and tokens >= threshold['tokens']:
            return 'threshold'
        return None

    def _member_record(self, key, row):
        if self.transcript is None:
            return None
        vendor = transcript_vendor(row)
        return self.transcript.record(key, {**row, 'vendor': vendor})

    def _member_live(self, table):
        if self.activity_reader is None:
            return {}
        try:
            kwargs = {'processes': self.view.processes} if self.view is not None else {}
            activity, _ = self.activity_reader.read(table, **kwargs)
            return activity if isinstance(activity, dict) else {}
        except Exception:
            return {}

    def legacy_state(self):
        status = self._legacy_status()
        return status.fresh, status.reason

    def _legacy_process_matches(self, pid, heartbeat):
        """只用本轮终端快照，核对入口文件和心跳时进程是否已启动。"""
        proc = getattr(self.view, 'by_pid', {}).get(pid)
        if proc is None or not isinstance(getattr(proc, 'cmd', None), str):
            return False
        try:
            if catalog._local_lstart(proc.started) > heartbeat:
                return False
            args = shlex.split(proc.cmd)
        except (AttributeError, OSError, OverflowError, TypeError, ValueError):
            return False
        if not args or '--dry-run' in args:
            return False
        if re.fullmatch(r'python(?:\d+(?:\.\d+)*)?', Path(args[0]).name.lower()):
            args = args[1:]
            while args and args[0] in ('-B', '-u', '-I', '-O'):
                args = args[1:]
        name = Path(args[0]).name if args else ''
        stem, _, suffix = name.partition('.')
        return name == LEGACY_OWNER or (stem in ('steward2', LEGACY_OWNER) and suffix == 'py')

    def _legacy_status(self):
        """A slow tick can outlast both timeouts. A live owner still holds its seats."""
        if not os.path.isfile(self.legacy_status_path):
            return LegacyStatus(True, LEGACY_OWNER + '-status-missing')
        data = read_json(self.legacy_status_path)
        if not isinstance(data, dict):
            return LegacyStatus(True, LEGACY_OWNER + '-status-unreadable')
        heartbeat, mode = data.get('heartbeat'), data.get('mode')
        if type(heartbeat) not in (int, float) or not math.isfinite(heartbeat):
            return LegacyStatus(True, LEGACY_OWNER + '-heartbeat-missing')
        if not isinstance(mode, str) or not mode:
            return LegacyStatus(True, LEGACY_OWNER + '-mode-missing')
        if mode != 'live':
            return LegacyStatus(False, LEGACY_OWNER + '-mode-' + mode)
        age = self.now() - heartbeat
        pid = data.get('pid')
        has_pid = type(pid) is int and pid > 0
        if age < LEGACY_FRESH_SECONDS:
            return LegacyStatus(True, LEGACY_OWNER + '-live')
        if has_pid and self._legacy_process_matches(pid, heartbeat):
            reason = LEGACY_PID_STALE if age > self.t['legacy_hold'] else LEGACY_OWNER + '-live'
            return LegacyStatus(True, reason)
        return LegacyStatus(False, LEGACY_OWNER + '-heartbeat-stale',
                            recent=age <= self.t['legacy_hold'], missing_pid=not has_pid)

    @staticmethod
    def yield_reason(scope, legacy_fresh, legacy_reason, agent):
        """Why a member is left alone this pass; None when the steward manages it."""
        if agent == 'claude':
            if legacy_fresh:
                return legacy_reason
            if scope == 'non-claude-only':
                return 'scope-non-claude-only'
        return None

    def _set_yield(self, key, reason, previous, st, row, vendor, live):
        """Record a yielded member once per reason change; drop any half-finished cycle it owned."""
        if st['phase'] != 'IDLE':
            self.log(key, 'YIELD_ABORT', phase=st['phase'], reason=reason)
            self._cancel_yielded_handoff(key, row, vendor, live, st)
            if vendor == 'claude' and reason.startswith(LEGACY_OWNER):
                st['legacy_yield'] = {'session': st.get('session_id'), 'reason': reason}
            self.to_idle(key, st, st.get('session_id') or '', guard=self.t['retrigger_guard'])
            self.save_state(key, st)
        if previous != reason:
            self.log(key, 'YIELD', reason=reason)

    def _cancel_yielded_handoff(self, key, row, vendor, live, st):
        """A notice already went out. Tell the member this round will not clear, then yield."""
        cycle = st.get('cycle') or {}
        if st['phase'] not in ('NOTIFIED', 'READY') or cycle.get('clear_sent_at'):
            return
        if not isinstance(row, dict) or not vendor:
            self.log(key, 'YIELD_CANCEL_FAILED', result='NO_TARGET')
            return
        target = dict(row, _handoff_vendor=vendor, _handoff_live=live or {}, _handoff_data_dir=self.data)
        mark = '[CTX#%s]' % secrets.token_hex(3)
        text = '%s 交接取消：这次不清会话，接着干手上的活' % mark
        try:
            result = self.deliver(self.root, key, target, vendor, text, allow_queue=True)
        except Exception as error:
            self.log(key, 'YIELD_CANCEL_FAILED', error='%s: %s' % (type(error).__name__, error))
            return
        if result != 'DELIVERED':
            self.log(key, 'YIELD_CANCEL_FAILED', result=result)
            return
        self.log(key, 'YIELD_CANCEL', phase=st['phase'])

    def _legacy_blocks_new_notice(self, vendor):
        """Recheck ownership at delivery, even if the pass began with a stale heartbeat."""
        if vendor != 'claude':
            return False
        status = self._legacy_status()
        return status.fresh or status.recent

    def _resume(self, key, previous, st, vendor):
        if vendor == 'claude':
            st.pop('legacy_yield', None)
            st['guard_until'] = max(st.get('guard_until', 0), self.now() + self.t['legacy_hold'])
            self.save_state(key, st)
        self.log(key, 'RESUME', reason=previous)

    def _sync_roster(self, key, row, new_sid, info, st, cyc):
        """Follow the observed new session in fleet-table.json under the roster lock."""
        old_sid = cyc['old_session']
        try:
            if cyc.get('empty_agy_registration'):
                def confirm():
                    live = row['_handoff_live']
                    owner = {k: live.get(k) for k in ('pid', 'tty', 'started')}
                    return (self.view is not None and all(owner.values()) and cyc['owner'] == owner
                            and cyc['terminal'] == binding(row, key) and cyc.get('clear_result') == 'DELIVERED'
                            and cyc.get('clear_sent_at') is not None and self._can_send(key, row, st, new_sid))
                result = session_binding.bind_verified_agy(self.table_path, key, old_sid, new_sid,
                                                           cyc['empty_agy_registration'], confirm)
            elif cyc.get('empty_registration'):
                def confirm():
                    live = row['_handoff_live']
                    owner = {k: live.get(k) for k in ('pid', 'tty', 'started')}
                    return (self.view is not None and all(owner.values()) and cyc['owner'] == owner
                            and cyc['terminal'] == binding(row, key) and cyc.get('clear_sent_at') is not None
                            and self._can_send(key, row, st, new_sid))
                result = session_binding.bind_first_session(self.table_path, key, old_sid, new_sid, confirm)
            else:
                result = self.roster_rebind(self.table_path, key, old_sid, new_sid)
        except (OSError, ValueError) as error:
            self.log(key, 'ROSTER_SYNC_FAILED', error=str(error))
            result = 'error'
        info['roster_sync'] = cyc['roster_sync'] = result
        if result == 'moved':
            self.log(key, 'ROSTER_SYNCED', old=old_sid[:8], new=new_sid[:8])
        elif result != 'unchanged':
            self.alert(key, 'ROSTER_SYNC', '清会话后名单没能跟到新会话号（%s），旧号 %s' % (result, old_sid[:8]))
            self.log(key, 'ROSTER_SYNC_SKIPPED', result=result, old=old_sid[:8], new=new_sid[:8])
        return result

    def tick(self):
        """Run one pass across the registered terminal members. Returns True if any handoff is active."""
        scope = self.scope_reader()
        if scope not in fleet_features.STEWARD_SCOPES or scope == 'off':
            return False
        os.makedirs(self.data, exist_ok=True)
        with open(os.path.join(self.data, 'tick.lock'), 'a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return False
            return self._tick(scope)

    def _tick(self, scope):
        raw_table = read_json(self.table_path)
        table = fleet_features.visible_rows(raw_table) if isinstance(raw_table, dict) else {}
        rows = {}
        for key, item in table.items():
            if key.startswith('_') or not isinstance(item, dict) or 'import_token' in item:
                continue
            backend = item.get('backend') or ('iterm' if item.get('iterm') else None)
            if backend in DELIVERABLE_BACKENDS:
                rows[key] = dict(item, backend=backend)
        snapshot = getattr(self.transcript, 'handoff_snapshot', None)
        terminals = {k: r for k, r in rows.items() if r.get('backend') in ('iterm', 'tmux')}
        self.view = snapshot(terminals) if snapshot and terminals else None
        legacy = self._legacy_status()
        if legacy.reason == LEGACY_PID_STALE:
            self.alert(LEGACY_OWNER, 'LEGACY_PID_STALE', '旧管家进程仍在，但心跳已超时，Claude 座位继续让路')
        else:
            self.resolve(LEGACY_OWNER, 'LEGACY_PID_STALE')
        # Restore the previous pass under tick.lock, including across board restarts.
        last_status = read_json(os.path.join(self.data, 'status.json'))
        previous_yields = last_status.get('yielded') if isinstance(last_status, dict) else None
        if not isinstance(previous_yields, dict):
            previous_yields = {}
        cycles = {key: self.load_state(key) for key in rows}
        observations = {}
        shared_ttys = set()
        tty_owners = {}
        for key, row in rows.items():
            if row.get('role') != 'secretary':
                current = cycles[key].get('cycle') or {}
                observations[key] = self._observe(key, row, current or cycles[key].get('last_target') or {},
                                                  recheck=bool(current.get('clear_sent_at')))
        for key, observed in observations.items():
            tty = (observed.get('live') or {}).get('tty')
            if tty:
                tty_owners.setdefault(tty, set()).add(key)
        shared_ttys = {tty for tty, owners in tty_owners.items() if len(owners) > 1}
        activity_rows = {k: r for k, r in rows.items() if k in observations and r.get('auto_handoff') is True}
        for key, observed in observations.items():
            rec = observed.get('record')
            if rec and key in activity_rows:
                sid = session_id_of(rec[0], rec[1], rows[key], rec[2:])
                activity_rows[key] = dict(rows[key], vendor=rec[0], agent_session=sid)
        yielded, targets = {}, {}
        activity = None
        active = False
        for key, row in rows.items():
            st = cycles[key]
            roster = agents.effective_vendor(transcript_vendor(row), row=row)
            observed = observations.get(key, {})
            record = observed.get('record')
            live = observed.get('live') or {}
            transport = observed.get('transport') or (record[0] if record else None)
            vendor = agents.effective_vendor(transport, argv=live.get('argv')) if transport else roster
            if not supports_handoff(row, vendor):
                continue
            if not transport and st['phase'] != 'IDLE' and st.get('cycle'):
                vendor = st['cycle'].get('vendor') or vendor
            previous = previous_yields.get(key)
            reason = self.yield_reason(scope, legacy.fresh, legacy.reason, vendor)
            if row.get('role') == 'secretary':
                reason = 'secretary-first-stage'
            if not reason and vendor == 'claude':
                conflict = st.get('legacy_yield') or {}
                previous = previous or conflict.get('reason')
                if conflict and legacy.missing_pid:
                    sid = session_id_of(record[0], record[1], row, record[2:]) if record else None
                    if not sid or sid == conflict.get('session'):
                        reason = LEGACY_OWNER + '-release-unconfirmed'
                if not reason and previous and legacy.recent:
                    reason = LEGACY_OWNER + '-heartbeat-hold'
            if reason:
                yielded[key] = reason
                self._set_yield(key, reason, previous, st, row, vendor, live)
                continue
            if previous:
                self._resume(key, previous, st, vendor)
            enabled = row.get('auto_handoff') is True
            usage = {}
            if enabled and record:
                usage = self._usage(key, row, record, vendor, live) or {}
                vendor = agents.effective_vendor(usage.get('vendor') or vendor, model=usage.get('model'),
                                                 argv=live.get('argv'))
            swap = bool(roster and vendor != roster and (transport or (st.get('cycle') or {}).get('swap_mode')))
            tokens, window = usage.get('used'), usage.get('window')
            unknown = bool(enabled and record and vendor == 'claude' and not window)
            conflict = usage.get('window_conflict') is True
            threshold = {} if conflict else resolve_threshold(
                row, raw_table, vendor=vendor, model=usage.get('model'), window=window, window_unknown=unknown)
            percent = agents.context_percentage(tokens, window)
            info = dict(key=key, backend=row.get('backend'), role=row.get('role') or 'crew', auto_handoff=enabled,
                        vendor=vendor, roster_vendor=roster, swap_mode=swap, own_line=own_line(row, vendor=vendor),
                        threshold=threshold, used_percentage=percent, tokens=tokens,
                        window=window, estimated=enabled and (percent is None or usage.get('estimated') is True))
            if unknown:
                info['window_unknown'] = True
                if conflict:
                    info['window_conflict'] = True
                event = 'WINDOW_CONFLICT' if conflict else 'WINDOW_UNKNOWN'
                sid = session_id_of(record[0], record[1], row, record[2:])
                if st.get('window_warning') != [event, sid]:
                    self.log(key, event)
                    st['window_warning'] = [event, sid]
            elif window:
                st.pop('window_warning', None)
            if row.get('backend') == 'iterm' and full_iterm_id(row.get('iterm')):
                info['iterm'] = full_iterm_id(row['iterm'])
            targets[key] = info
            if not enabled:
                info['phase'] = 'IDLE'
                continue
            if activity is None:
                activity = self._member_live(activity_rows)
            working = dict(row, _handoff_live=live, _handoff_vendor=vendor, _handoff_swap=swap,
                           _handoff_roster=roster, _handoff_sessions=observed.get('sessions', []),
                           _handoff_data_dir=self.data, _handoff_record=record,
                           _handoff_resumed=bool(previous) and vendor == 'claude',
                           _handoff_shared_ttys=shared_ttys)
            working['_handoff_measured_tokens'] = usage.get('measured_tokens', None if info['estimated'] else info['tokens'])
            successor = (st.get('cycle') or {}).get('successor') or {}
            if successor.get('session') and successor['session'] == observed.get('writer_session'):
                working['_empty_confirmed'] = True
            working['_handoff_writer'] = observed.get('writer_session')
            try:
                if self._cycle_matches(key, working, observed, st, info):
                    self._step(key, working, vendor, record, threshold, activity.get(key), st, info)
            except Exception as error:
                self.log(key, 'ERROR', error='%s: %s' % (type(error).__name__, error))
                self.failed(key, st, 'ERROR')
                info['error'] = type(error).__name__
            self.save_state(key, st)
            info.update(phase=st['phase'], session_id=st.get('session_id'), last_handoff_at=st.get('last_handoff_at'),
                        needs_human=sorted(self.alerts().get(key, {})))
            active = active or st['phase'] != 'IDLE' or bool(self._pending_agy_notice(st))
        self.status = targets

        status = {
            'heartbeat': self.now(),
            'pid': os.getpid(),
            'mode': 'universal',
            'scope': scope,
            'legacy': {'fresh': legacy.fresh, 'reason': legacy.reason},
            'yielded': yielded,
            'targets': self.status,
        }
        if yielded and not self.status:
            status['yielding'] = FULL_YIELD_LEGACY if any(
                reason.startswith(LEGACY_OWNER) for reason in yielded.values()) else FULL_YIELD_SCOPE
        atomic_write(os.path.join(self.data, 'status.json'), status)
        return active

    def _observe(self, key, row, cycle, *, recheck=False):
        if self.view is not None and row['backend'] in ('tmux', 'iterm'):
            try:
                return self.view.resolve(key, row, cycle, recheck=recheck)
            except (OSError, ValueError, RuntimeError):
                return {'reason': 'live_record_unavailable'}
        record = self._member_record(key, row)
        return {'record': record, 'transport': record[0] if record else None}

    def _usage(self, key, row, record, vendor, live):
        transport, path, *extra = record
        sid = session_id_of(transport, path, row, extra)
        if self.usage_reader is read_usage:
            if vendor == 'claude':
                return self.usage_reader(vendor, path, session=sid, row=row, argv=live.get('argv'))
            member = None
            if vendor == 'cursor-agent' and live.get('cwd'):
                member = Path(live['cwd']).name
            return self.usage_reader(vendor, path, session=sid, member=member)
        return self.usage_reader(vendor, path, session=sid)

    def _cycle_matches(self, key, row, observed, st, info):
        cyc = st.get('cycle') or {}
        if observed.get('reason'):
            info['record'] = observed['reason']
        if st['phase'] == 'IDLE' and not self._pending_agy_notice(st):
            return True
        if 'terminal' not in cyc and self.view is not None:
            self.alert(key, 'IDENTITY_CHANGED', '旧周期没有可复核的前台身份，已暂停')
            return False
        live = observed.get('live') or {}
        identity = cyc.get('successor') or cyc.get('owner') or {}
        if not observed.get('transport') and not live:
            info['record'] = 'missing'
            self._missing_timeout(key, st, row)
            return False
        if (cyc.get('terminal', binding(row, key)) != binding(row, key)
                or any(live.get(k) != identity[k] for k in ('tty', 'pid', 'started') if k in identity)
                or cyc.get('vendor', info['vendor']) != info['vendor']
                or cyc.get('swap_mode', info['swap_mode']) != info['swap_mode']):
            self.alert(key, 'IDENTITY_CHANGED', '终端、前台进程或厂商发生变化，已暂停本次交接')
            return False
        return True

    @staticmethod
    def _pending_agy_notice(st):
        cycle = st.get('cycle') or {}
        return (st['phase'] == 'IDLE' and cycle.get('vendor') == 'agy' and cycle.get('notify_marker')
                and not cycle.get('notified_at') and cycle.get('notify_result') in (None, 'DEFERRED', 'UNCONFIRMED'))

    def _agy_received(self, key, row, st, path, sid, marker):
        if not marker or not self._can_send(key, row, st, sid):
            return False
        messages = self.messages_reader('agy', path, session=sid)
        return any(m.get('role') == 'user' and (m.get('text') or '').lstrip().startswith(marker + ' ')
                   for m in messages)

    def _missing_timeout(self, key, st, row=None):
        cyc = st.get('cycle') or {}
        if cyc.get('kicked_at') is not None and self.now() - cyc['kicked_at'] >= self.t['kicked_timeout']:
            self.alert(key, 'TAKEOVER_UNCONFIRMED', '读卡后未能确认新会话和 TAKEOVER-DONE')
        elif cyc.get('clear_sent_at') is not None and self.now() - cyc['clear_sent_at'] >= self.t['clear_confirm']:
            self.alert(key, 'CLEAR_UNCONFIRMED', '已投清换，但暂无法确认唯一的新会话')
            if st['phase'] == 'READY':
                self._notify_captain(key, row, st, cyc)

    def _can_send(self, key, row, st, sid, *, empty=False):
        table = read_json(self.table_path) or {}
        current = table.get(key)
        if sid and session_binding.session_owner(table, key, sid):
            return False
        if any(shares_terminal(row, key, other, other_key) for other_key, other in table.items()
               if key != other_key and not other_key.startswith('_') and isinstance(other, dict)):
            return False
        if isinstance(current, dict) and not current.get('backend') and current.get('iterm'):
            current = dict(current, backend='iterm')
        checked = ('backend', 'iterm', 'session', 'agent_session', 'cmd', 'resume_argv', 'seat', 'cwd', 'role', 'vendor')
        if (not isinstance(current, dict) or current.get('auto_handoff') is not True
                or 'import_token' in current or any(current.get(k) != row.get(k) for k in checked)
                or self.scope_reader() == 'off'):
            return False
        if self.scope_reader() == 'non-claude-only' and row['_handoff_vendor'] == 'claude':
            return False
        if row['_handoff_vendor'] == 'claude' and self.legacy_state()[0]:
            return False
        if not self.view or row['backend'] not in ('tmux', 'iterm'):
            return True
        seen = self._observe(key, row, st.get('cycle') or st.get('last_target') or {}, recheck=True)
        live = seen.get('live', {})
        if not live or live != row['_handoff_live']:
            return False
        record = seen.get('record')
        cycle = st.get('cycle') or {}
        proof_info = cycle.get('clear_proof') or {}
        proved = proof_info.get('session')
        if empty and (row.get('_empty_confirmed') or proof_info):
            successor = cycle.get('successor') or {}
            seen_sid = session_id_of(record[0], record[1], row, record[2:]) if record else seen.get('writer_session')
            if successor and successor.get('session') != seen_sid:
                return False
            if proved and seen_sid and seen_sid.lower() not in (proved.lower(), (cycle.get('old_session') or '').lower()):
                return False
            return not seen_sid or not session_binding.session_owner(table, key, seen_sid)
        if record and session_id_of(record[0], record[1], row, record[2:]) == sid:
            return True
        return False

    def _step(self, key, row, vendor, record, threshold, live_info, st, info):
        now = self.now()
        percent, tokens = info['used_percentage'], info['tokens']
        cyc = st.get('cycle') or {}
        panel_sid = cyc.get('status_panel_session')
        waiting_for_first_turn = panel_sid and st['phase'] in ('READY', 'CLEARED') and not cyc.get('new_session')
        if not record or waiting_for_first_turn:
            if record:
                transport, path, *extra = record
                observed = session_id_of(transport, path, row, extra)
                if observed not in (cyc.get('old_session'), panel_sid):
                    self.alert(key, 'IDENTITY_CHANGED', '当前记录与状态页核实的会话号不符，已暂停')
                    return
            else:
                info.setdefault('record', 'missing')
            if st['phase'] == 'READY' and cyc.get('clear_sent_at'):
                # A lazy vendor may hold only a writer lock for the new session.
                if self._prove_switch(key, row, vendor, None, st, cyc):
                    return
            elif st['phase'] == 'CLEARED' and cyc.get('empty_new') and not cyc.get('new_session'):
                if row.get('_empty_confirmed') or cyc.get('clear_proof'):
                    self._do_kick(key, row, vendor, None, None, st, cyc, now < st.get('cooldown_until', 0))
            self._missing_timeout(key, st, row)
            return
        transport, path, *extra = record
        sid = session_id_of(transport, path, row, extra)
        session = sid
        adoption_guard = self.t['retrigger_guard'] if vendor == 'claude' else 0

        if st['phase'] == 'IDLE':
            if self._pending_agy_notice(st) and sid == cyc.get('old_session'):
                if self._agy_received(key, row, st, path, sid, cyc['notify_marker']):
                    self._notified(key, st, cyc, percent)
                elif self.now() - cyc.get('notify_attempt', self.now()) >= self.t['notified_timeout']:
                    self.alert(key, 'NOTIFY_UNCONFIRMED', '旧会话仍未收到本次写卡通知，已暂停重复投递')
                return
            hold = st.get('external_hold')
            if hold and (hold.get('observed') != sid or hold.get('registered') != row.get('agent_session')):
                st.pop('external_hold', None)
                hold = None
            if hold and hold.get('observed') == sid and hold.get('registered') == row.get('agent_session'):
                return
            if st.get('session_id') and st['session_id'] != sid:
                outcome = self._consider_external(key, row, st['session_id'], sid, st)
                self.log(key, 'SESSION_ADOPTED', old=st['session_id'][:8], new=sid[:8], outcome=outcome)
                if outcome != 'moved':
                    st['external_hold'] = {'registered': self._table_session(key) or row.get('agent_session'),
                                           'observed': sid}
                    return
                self.resolve(key, 'EXTERNAL_SESSION')
                self.to_idle(key, st, sid, guard=adoption_guard)
            st['session_id'] = sid
        elif st['phase'] == 'READY' and cyc.get('clear_sent_at'):
            if sid != cyc.get('old_session') or (vendor == 'claude' and self._measured_drop(
                    cyc, row['_handoff_measured_tokens'], 0.35)):
                if sid != cyc.get('old_session') and not self._adopt_new(key, row, sid, st, info, cyc):
                    return
                cyc.update(new_session=sid, cleared_at=now)
                st.update(phase='CLEARED', session_id=sid)
                self.succeeded(key, st)
                self.resolve(key, 'CLEAR_UNCONFIRMED', 'NO_READY')
                self.log(key, 'CLEARED', old=(cyc.get('old_session') or '')[:8], new=sid[:8])
            elif self._prove_switch(key, row, vendor, path, st, cyc):
                return
        elif st['phase'] in ('NOTIFIED', 'READY') and sid != cyc.get('old_session'):
            if cyc.get('clear_attempt'):
                self.alert(key, 'CLEAR_UNCONFIRMED', '清换投递结果未知，已暂停')
                return
            previous = cyc.get('old_session') or st.get('session_id') or ''
            outcome = self._consider_external(key, row, previous, sid, st)
            self.log(key, 'EXTERNAL_SESSION_CHANGE', phase=st['phase'], old=previous[:8], new=sid[:8], outcome=outcome)
            if outcome == 'moved':
                self.resolve(key, 'EXTERNAL_SESSION')
                self.to_idle(key, st, sid, guard=adoption_guard)
            else:
                st['external_hold'] = {'registered': self._table_session(key) or row.get('agent_session'),
                                       'observed': sid}
                self.to_idle(key, st, previous)
            return
        elif st['phase'] == 'CLEARED' and sid != cyc.get('old_session'):
            if not self._adopt_new(key, row, sid, st, info, cyc):
                return
        elif st['phase'] == 'KICKED' and sid != cyc.get('new_session'):
            if not cyc.get('new_session') and cyc.get('empty_new'):
                messages = self.messages_reader(transport, path, session=session)
                kick_mark = cyc.get('kick_marker')
                received = kick_mark and any(m.get('role') == 'user'
                                            and (m.get('text') or '').lstrip().startswith(kick_mark)
                                            for m in messages)
                if sid == cyc['old_session'] or not received or not self._adopt_new(key, row, sid, st, info, cyc):
                    self._missing_timeout(key, st)
                    return
            else:
                self.log(key, 'EXTERNAL_SESSION_CHANGE', phase='KICKED', old=(cyc.get('new_session') or '')[:8], new=sid[:8])
                self.to_idle(key, st, sid, guard=self.t['retrigger_guard'])
                return

        phase = st['phase']
        cooling = now < st.get('cooldown_until', 0)
        trigger_tokens = row['_handoff_measured_tokens'] if vendor == 'claude' else tokens
        fired = self._trigger(threshold, percent, trigger_tokens, estimated=info['estimated'])
        info['would_trigger'] = bool(fired)

        if phase == 'IDLE':
            if row.get('_handoff_resumed') or (vendor == 'claude' and now < st.get('guard_until', 0)):
                return
            if cyc.get('send_attempts', {}).get('notify'):
                self._do_notify(key, row, vendor, path, session, sid, percent, tokens, st,
                                fired if not cooling else None)
            elif cyc.get('notify_result') in ('DEFERRED', 'UNCONFIRMED'):
                self.alert(key, 'NOTIFY_UNCONFIRMED', '旧会话写卡通知结果待人工核验')
            elif fired and not cooling and now >= st.get('guard_until', 0):
                if not self._can_send(key, row, st, sid):
                    return
                self._do_notify(key, row, vendor, path, session, sid, percent, tokens, st, fired)
            elif not fired:
                self.resolve(key, 'NO_READY', 'DELIVERY_FAILING', 'CLEAR_STUCK', 'CLEAR_UNCONFIRMED')
                st['cycle'] = None
        elif phase == 'NOTIFIED':
            self._wait_ready(key, row, vendor, path, session, st, cyc, row['_handoff_measured_tokens'], cooling)
        elif phase == 'READY':
            self._do_clear(key, row, vendor, path, session, live_info, st, cyc, cooling, info)
        elif phase == 'CLEARED':
            self._do_kick(key, row, vendor, path, session, st, cyc, cooling)
        elif phase == 'KICKED':
            self._wait_takeover(key, transport, path, session, st, cyc)

    def _handoff_status(self, key, row, vendor, cyc, kind):
        attempts = cyc.get('send_attempts', {}).get(kind)
        if not attempts:
            return 'NEW', None
        endpoint = delivery_retry.target(key, row, vendor)
        decision, marker = delivery_retry.decision(self.root, endpoint, attempts, self.now(),
                                                   tty=(row.get('_handoff_live') or {}).get('tty'),
                                                   retries_left=delivery_retry.retry_budget(cyc))
        if decision == 'HOLD':
            self.alert(key, kind.upper() + '_UNCONFIRMED', '交接消息结果待人工核验，已暂停重复投递')
        return decision, marker

    def _send_handoff(self, key, row, vendor, st, cyc, kind, marker, text, *, allow_queue):
        attempts = cyc.setdefault('send_attempts', {}).setdefault(kind, [])
        endpoint = delivery_retry.target(key, row, vendor)
        item = delivery_retry.begin(self.root, endpoint, attempts, marker, self.now(),
                                    tty=(row.get('_handoff_live') or {}).get('tty'))
        self.save_state(key, st)
        target = dict(row, _handoff_delivery_id=item['id'])
        result = self.deliver(self.root, key, target, vendor, text, allow_queue=allow_queue)
        if target.get('_handoff_deferred'):
            item['receipt'] = target['_handoff_deferred']
            result = 'DEFERRED'
        item.update(result=result, finishedAt=self.now())
        if result == 'UNCONFIRMED' and kind in ('notify', 'matter') and self._notice_landed(key, row, vendor, marker):
            # The sender could not prove delivery, but this notice or matter nag is
            # already in the Codex input queue or the session record. That is a delivery.
            result = 'DELIVERED'
            item['result'] = result
        elif result == 'UNCONFIRMED':
            decision, recovered = self._handoff_status(key, row, vendor, cyc, kind)
            if decision == 'DELIVERED':
                cyc[kind + '_marker'] = recovered
                result = 'DELIVERED'
        self.save_state(key, st)
        return result

    def _do_notify(self, key, row, vendor, path, session, sid, percent, tokens, st, fired):
        prior = st.get('cycle') or {}
        action, marker = self._handoff_status(key, row, vendor, prior, 'notify')
        if action == 'DELIVERED':
            # The attempt landed. Drop a stuck alert for it before the phase moves on.
            self._hold_pending_ctx(key, row, st)
            prior['notify_marker'] = marker
            return self._notified(key, st, prior, percent)
        if action not in ('NEW', 'RETRY'):
            # WAIT/HOLD never reaches the send below. A local queue of this same notice
            # still has to age into CTX_STUCK, and must not start another round.
            self._hold_pending_ctx(key, row, st, prior)
            return
        if not fired:
            return
        card = self.card_path(sid)
        messages = self.messages_reader(agents.transport_vendor(vendor), path, session=session)
        cyc = prior or {
            'old_session': sid, 'vendor': vendor, 'roster_vendor': row['_handoff_roster'],
            'swap_mode': row['_handoff_swap'], 'terminal': binding(row, key),
            'owner': {k: row['_handoff_live'][k] for k in ('pid', 'tty', 'started') if k in row['_handoff_live']},
            'card': card,
            'trigger': fired,
            'baseline': manual_digest(card),
            'msg_count_at_notify': len(messages),
        }
        if vendor == 'agy':
            self._remember_empty_agy(key, row, cyc)
        else:
            self._remember_empty_seat(row, cyc)
        amount = ('%g%%' % percent if percent is not None else '') + (
            '（约 %.1f 万 token）' % (tokens / 1e4) if tokens else ''
        )
        mark = '[CTX#%s]' % secrets.token_hex(3)
        cyc['notify_marker'] = mark
        clause = register_clause(self.root, os.path.join(SCRIPTS, 'fleet-matter.py'))
        text = (
            '%s 交接程序（自动消息，照做即可）：本会话上下文已用 %s，到交接线了。'
            '请现在把交接卡手写段定稿：%s（文件没有就新建；先读 %s，照里面的清单写，'
            '分隔线以下的机械快照不用管）。手写段必须在本通知之后有改动。'
            '%s'
            '写完单独回一行 %s（整行只有这一个词），然后停手等我；之后我替你清会话，新会话我会叫它读这张卡。'
            % (mark, amount, card, CARD_GUIDE, clause, READY_TOKEN)
        )
        if not self._can_send(key, row, st, sid):
            return
        if self._hold_pending_ctx(key, row, st) or self._legacy_blocks_new_notice(vendor):
            return
        st['cycle'] = cyc
        cyc['tokens_at_notify'] = tokens
        measured = row['_handoff_measured_tokens']
        if self._positive_reading(measured):
            cyc['first_measured_tokens'] = measured
        if vendor == 'agy':
            cyc['notify_attempt'] = self.now()
            self.save_state(key, st)
        result = self._send_handoff(key, row, vendor, st, cyc, 'notify', mark, text, allow_queue=True)
        cyc['notify_result'] = result
        if result == 'DEFERRED':
            return
        if result != 'DELIVERED':
            return self.failed(key, st, result)
        self._notified(key, st, cyc, percent)

    def _marker_in_codex_queue(self, screen, marker):
        """True when the existing Codex queue reader shows this notice marker."""
        if not screen or not marker:
            return False
        lib = os.path.join(SCRIPTS, 'lib')
        if lib not in sys.path:
            sys.path.insert(0, lib)
        from claude_composer import tmux_rows
        from codex_composer import queue_entries
        lines = [''.join(ch for ch, _ in row).rstrip() for row in tmux_rows(screen)]
        entries, _hint = queue_entries(lines)
        return any(marker in '\n'.join(entry) for entry in entries or [])

    def _notice_landed(self, key, row, vendor, marker):
        """A notify the sender called UNCONFIRMED still landed if the marker is queued or recorded."""
        if not marker:
            return False
        try:
            screen = self.screen_reader(self.root, key, row) or ''
        except Exception:
            screen = ''
        if self._marker_in_codex_queue(screen, marker):
            return True
        record = row.get('_handoff_record')
        path = record[1] if isinstance(record, (list, tuple)) and len(record) > 1 else None
        session = record[2] if isinstance(record, (list, tuple)) and len(record) > 2 else None
        if path is None:
            return False
        try:
            messages = self.messages_reader(agents.transport_vendor(vendor), path, session=session) or []
        except Exception:
            return False
        return any(isinstance(message, dict) and marker in (message.get('text') or '') for message in messages)

    def _notified(self, key, st, cyc, percent):
        sid, vendor = cyc['old_session'], cyc['vendor']
        cyc['notified_at'] = self.now()
        st['phase'] = 'NOTIFIED'
        st.update(swap_mode=cyc['swap_mode'], live_vendor=vendor, session_id=sid)
        if cyc['swap_mode']:
            self.log(key, 'SWAP_HANDOFF', old_session=sid, vendor=vendor, roster_vendor=cyc['roster_vendor'])
        self.succeeded(key, st)
        self.resolve(key, 'NOTIFY_UNCONFIRMED')
        self.log(key, 'NOTIFIED', session=sid[:8], vendor=vendor, used=percent, tokens=cyc.get('tokens_at_notify'))

    def _unbound_seat(self, row, cyc):
        return (not cyc.get('swap_mode') and row.get('agent_session') in (None, '')
                and not (row.get('backend') == 'iterm' and row.get('session')) and self.view is not None
                and all((cyc.get('owner') or {}).get(k) for k in ('pid', 'tty', 'started')))

    def _remember_empty_agy(self, key, row, cyc):
        if self._unbound_seat(row, cyc):
            cyc['empty_agy_registration'] = session_binding.agy_registration(key, row, cyc['old_session'])

    def _remember_empty_seat(self, row, cyc):
        if self._unbound_seat(row, cyc):
            # Only this cycle's verified handoff may write the seat's first session id.
            cyc['empty_registration'] = True

    @staticmethod
    def _ack(messages, cycle, which, token):
        # The most recent page stays at 200 messages as old messages roll off.
        mark = cycle.get(which + '_marker')
        if mark:
            for i, message in enumerate(messages):
                if message.get('role') == 'user' and mark in (message.get('text') or ''):
                    return reply_has_token(messages, i + 1, token)
        before = cycle.get('msg_count_at_' + which, 0)
        if (which == 'kick' and cycle.get('empty_new')) or before >= 200:
            return False
        return reply_has_token(messages, before, token)

    @staticmethod
    def _positive_reading(value):
        return type(value) in (int, float) and math.isfinite(value) and value > 0

    @staticmethod
    def _ctx_text(text):
        return isinstance(text, str) and ('[CTX#' in text or '[CTX2#' in text)

    @staticmethod
    def _clock_seconds(value):
        if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
            return None
        if value >= 10 ** 15:
            return value / 1e9
        if value >= 10 ** 12:
            return value / 1e3
        return float(value)

    def _row_started(self, item):
        # queued_for currently returns id and text. Use a time if one is present; otherwise the caller
        # counts from the first pass that saw this id.
        for name in ('at', 'since', 'created', 'queued_at'):
            if name not in item:
                continue
            stamp = self._clock_seconds(item.get(name))
            if stamp is not None:
                return stamp
        return None

    def _ledger_read_error(self):
        """Tell a missing queue from one that cannot be read.

        ``queued_for`` turns a bad directory, a path that is not a directory, and a
        row that does not parse into an empty list. A directory that is not there
        yet is a real empty queue.
        """
        folder = os.path.join(os.fspath(self.root), '.send-queue')
        env = dict(os.environ, FLEET_HOME=os.fspath(self.root))
        try:
            info = os.stat(folder)
        except FileNotFoundError:
            return None
        except OSError as error:
            return error
        if not stat.S_ISDIR(info.st_mode):
            return OSError('send-queue is not a directory')
        try:
            names = os.listdir(folder)
        except OSError as error:
            return error
        from lib import isolation_guard
        isolated = isolation_guard.is_test_instance(env)
        for name in names:
            if name.startswith('.') or not name.endswith('.json'):
                continue
            path = os.path.join(folder, name)
            if isolated and os.path.islink(path) and isolation_guard.record_path(path, env) is None:
                continue
            try:
                with open(path, encoding='utf-8') as handle:
                    parsed = json.load(handle)
            except (OSError, ValueError) as error:
                return error
            if not isinstance(parsed, dict):
                return ValueError('send-queue row is not an object')
        return None

    def _ctx_rows(self, key, row):
        """Unfinished steward handoff lines, or the exception if the ledger cannot be read."""
        try:
            problem = self._ledger_read_error()
            if problem is not None:
                raise problem
            _, endpoint, _, _ = delivery_retry.target(key, row, row.get('_handoff_vendor') or '')
            waiting = fleet_recall.queued_for(self.root, endpoint)
            if not isinstance(waiting, list):
                raise TypeError('queued_for returned %s' % type(waiting).__name__)
            return [item for item in waiting
                    if isinstance(item, dict) and isinstance(item.get('id'), str) and self._ctx_text(item.get('text'))]
        except Exception as error:
            return error

    def _ctx_ages(self, st, rows):
        now = self.now()
        hold = st.setdefault('ctx_hold', {})
        seen = hold.setdefault('seen', {})
        if not isinstance(seen, dict):
            seen = {}
            hold['seen'] = seen
        current = set()
        ages = []
        for item in rows:
            ident = item['id']
            current.add(ident)
            started = self._row_started(item)
            if started is None:
                started = seen.get(ident) if type(seen.get(ident)) in (int, float) else None
                if started is None:
                    seen[ident] = now
                    started = now
            ages.append((ident, now - started))
        for ident in list(seen):
            if ident not in current:
                del seen[ident]
        return ages

    def _sync_stuck_alert(self, key, row, st, ages):
        overdue = [(ident, age) for ident, age in ages if age > CTX_STUCK_SECONDS]
        overdue_ids = {ident for ident, _ in overdue}
        hold = st.setdefault('ctx_hold', {})
        alerted = hold.setdefault('alerted', [])
        if not isinstance(alerted, list):
            alerted = []
            hold['alerted'] = alerted
        if hold.get('open_id') not in overdue_ids:
            if 'CTX_STUCK' in (self.alerts().get(key) or {}):
                self.resolve(key, 'CTX_STUCK')
            for field in ('open_id', 'captain_notify_attempt', 'captain_notify_result',
                          'captain_notified_at', 'captain_missing'):
                hold.pop(field, None)
        if hold.get('open_id'):
            open_id = hold['open_id']
            open_age = next((age for ident, age in overdue if ident == open_id), CTX_STUCK_SECONDS)
            self._notify_captain_ctx_stuck(key, row, st, hold, open_id, open_age)
            return
        fresh = [(ident, age) for ident, age in overdue if ident not in alerted]
        if not fresh:
            return
        ident, age = max(fresh, key=lambda pair: pair[1])
        self.alert(key, 'CTX_STUCK', '队列 %s 已挂 %d 分钟' % (ident, int(age // 60)))
        alerted.append(ident)
        hold['open_id'] = ident
        self._notify_captain_ctx_stuck(key, row, st, hold, ident, age)

    def _note_ledger_failure(self, key, st):
        now = self.now()
        hold = st.setdefault('ctx_hold', {})
        failed_at = hold.get('ledger_failed_at')
        if type(failed_at) not in (int, float):
            hold['ledger_failed_at'] = now
            return
        if now - failed_at > CTX_STUCK_SECONDS and not hold.get('ledger_alerted'):
            self.alert(key, 'CTX_QUEUE_UNREADABLE', '账本连续 %d 分钟读失败' % int((now - failed_at) // 60))
            hold['ledger_alerted'] = True

    def _clear_ledger_failure(self, key, st):
        hold = st.get('ctx_hold')
        if not isinstance(hold, dict):
            return
        if 'ledger_failed_at' not in hold and not hold.get('ledger_alerted'):
            return
        hold.pop('ledger_failed_at', None)
        hold.pop('ledger_alerted', None)
        self.resolve(key, 'CTX_QUEUE_UNREADABLE')

    def _own_deferred_ctx(self, prior, visible_ids):
        """This round's notice, when the ledger row is missing or not an unfinished status.

        ``queued_for`` only returns queued, deferred and submitting. A local queue that
        never landed, or landed under some other status, still has to reach the same gate.
        """
        attempts = ((prior or {}).get('send_attempts') or {}).get('notify') or []
        if not attempts or not isinstance(attempts[-1], dict):
            return []
        last = attempts[-1]
        if last.get('result') != 'DEFERRED':
            return []
        ident = last.get('receipt') or last.get('id')
        if not isinstance(ident, str) or ident in visible_ids:
            return []
        if not self._ctx_text(last.get('marker')):
            return []
        receipt_id = last.get('receipt')
        if isinstance(receipt_id, str):
            try:
                receipt = fleet_recall.load(self.root, receipt_id)
            except (OSError, ValueError):
                receipt = None
            if isinstance(receipt, dict) and receipt.get('status') in (
                    'queued', 'deferred', 'submitting', 'delivered', 'failed', 'recalled'):
                return []
        started = last.get('finishedAt', last.get('at'))
        item = {'id': ident, 'text': last.get('marker') or ''}
        if type(started) in (int, float):
            item['at'] = started
        return [item]

    def _hold_pending_ctx(self, key, row, st, prior=None):
        found = self._ctx_rows(key, row)
        if isinstance(found, Exception):
            self._note_ledger_failure(key, st)
            self.log(key, 'NOTIFY_HELD', reason='%s: %s' % (type(found).__name__, found))
            return True
        self._clear_ledger_failure(key, st)
        found = list(found) + self._own_deferred_ctx(prior, {item['id'] for item in found})
        self._sync_stuck_alert(key, row, st, self._ctx_ages(st, found))
        if found:
            self.log(key, 'NOTIFY_HELD', pending_ctx=len(found))
            return True
        return False

    @staticmethod
    def _measured_drop(cycle, current, fraction):
        if current is None:
            return False
        # An estimate-triggered or pre-upgrade cycle starts comparing at its first measured sample.
        baseline = cycle.setdefault('first_measured_tokens', current)
        return current < baseline * fraction

    def _matters_logged(self, key, cyc):
        since = cyc.get('notified_at')
        if type(since) not in (int, float):
            return False
        try:
            return matters_api().journal_written_after(os.path.join(self.root, 'matters'), key, since)
        except Exception:
            return False

    def _matter_grace_done(self, cyc, now):
        reminded = cyc.get('matter_reminded_at')
        return type(reminded) in (int, float) and now - reminded >= self.t['matter_grace']

    def _inflight_gap(self, key, cyc):
        """The one mismatch we report: the card lists real in-flight work and the member has none open."""
        try:
            text = manual_section(cyc.get('card') or '')
        except Exception:
            return ''
        if not inflight_substantial(text or ''):
            return ''
        try:
            rows = matters_api().open_member_matters(os.path.join(self.root, 'matters'), key)
        except Exception:
            return ''
        if rows:
            return ''
        return '交接卡在飞的事项清单里一件都没有'

    def _stamp_matter_nag(self, cyc):
        """Grace starts at the first nag attempt, whatever the delivery result was."""
        if type(cyc.get('matter_reminded_at')) in (int, float):
            return
        attempts = (cyc.get('send_attempts') or {}).get('matter') or []
        started = attempts[0].get('at') if attempts and isinstance(attempts[0], dict) else None
        cyc['matter_reminded_at'] = started if type(started) in (int, float) else self.now()

    def _nag_matters(self, key, row, vendor, st, cyc, cooling):
        if type(cyc.get('matter_reminded_at')) in (int, float):
            return
        if cooling or not self._can_send(key, row, st, cyc['old_session']):
            return
        action, _marker = self._handoff_status(key, row, vendor, cyc, 'matter')
        if action == 'DELIVERED':
            self._stamp_matter_nag(cyc)
            self.succeeded(key, st)
            return
        if action not in ('NEW', 'RETRY') or self._hold_pending_ctx(key, row, st):
            if (cyc.get('send_attempts') or {}).get('matter'):
                self._stamp_matter_nag(cyc)
            return
        mark = '[CTX#%s]' % secrets.token_hex(3)
        sentence = '事项还没登：先把在飞的登进 Fleet 事项，再回 HANDOFF-READY'
        extra = self._inflight_gap(key, cyc)
        if extra:
            sentence += '。' + extra
        text = '%s %s' % (mark, sentence)
        result = self._send_handoff(key, row, vendor, st, cyc, 'matter', mark, text, allow_queue=True)
        self._stamp_matter_nag(cyc)
        if result == 'DELIVERED':
            self.succeeded(key, st)
        else:
            self.failed(key, st, result)

    def _matters_allow_ready(self, key, row, vendor, st, cyc, cooling, now):
        if self._matters_logged(key, cyc) or self._matter_grace_done(cyc, now):
            return True
        if not cyc.get('matter_reminded_at'):
            self._nag_matters(key, row, vendor, st, cyc, cooling)
        return False

    def _wait_ready(self, key, row, vendor, path, session, st, cyc, measured, cooling):
        now, t = self.now(), self.t
        # A zero or unreadable sample is not compaction. Only a positive reading below half is.
        if self._positive_reading(measured) and self._measured_drop(cyc, measured, 0.5):
            self.log(key, 'COMPACTED_DURING_HANDOFF', before=cyc['first_measured_tokens'], now=measured)
            return self.to_idle(key, st, cyc['old_session'], guard=t['retrigger_guard'])
        messages = self.messages_reader(agents.transport_vendor(vendor), path, session=session)
        written = card_written(cyc['card'], cyc['baseline'])
        said = self._ack(messages, cyc, 'notify', READY_TOKEN)
        if written and said and self._matters_allow_ready(key, row, vendor, st, cyc, cooling, now):
            cyc['ready_at'] = now
            st['phase'] = 'READY'
            self.resolve(key, 'NO_READY')
            self.log(key, 'READY', session=cyc['old_session'][:8])
            return
        waited = now - cyc['notified_at']
        if waited >= t['notified_timeout']:
            self.alert(key, 'NO_READY', '通知后 %d 分钟没等到交接卡定稿和 %s（卡改过=%s，见到READY=%s）' % (
                waited // 60, READY_TOKEN, written, said))
            return self.to_idle(key, st, cyc['old_session'], cooldown=t['giveup_cooldown'])
        if not (written and said) and waited >= t['remind_after'] and not cyc.get('reminded_at'):
            action, _ = self._handoff_status(key, row, vendor, cyc, 'remind')
            if action == 'DELIVERED':
                cyc['reminded_at'] = now
                self.succeeded(key, st)
                return
            if action not in ('NEW', 'RETRY') or cooling or not self._can_send(key, row, st, cyc['old_session']):
                return
            if self._hold_pending_ctx(key, row, st):
                return
            mark = '[CTX#%s]' % secrets.token_hex(3)
            text = (
                '%s 交接程序催一次（自动消息）：交接卡 %s 的手写段还没见更新，'
                '或者还没见到单独一行 %s 的回复。定稿后请单独回这一行，然后停手等我清会话。'
                % (mark, cyc['card'], READY_TOKEN)
            )
            result = self._send_handoff(key, row, vendor, st, cyc, 'remind', mark, text, allow_queue=True)
            if result == 'DELIVERED':
                cyc['reminded_at'] = now
                self.succeeded(key, st)
            else:
                self.failed(key, st, result)

    def _do_clear(self, key, row, vendor, path, session, live_info, st, cyc, cooling, info):
        now, t = self.now(), self.t
        if (vendor == 'cursor-agent' and not cyc.get('clear_sent_at') and not info.get('would_trigger')
                and (not cyc.get('clear_attempt') or cyc.get('clear_result') in delivery_retry.REFUSED)):
            # A Cursor notice may rest on a turn total. Clear only while this tick's reading still reaches the threshold.
            self.log(key, 'CLEAR_DROPPED', session=cyc['old_session'][:8], used=info.get('used_percentage'),
                     tokens=info.get('tokens'))
            return self.to_idle(key, st, cyc['old_session'])
        if cyc.get('clear_attempt') and not cyc.get('clear_sent_at'):
            if cyc.get('clear_result') not in delivery_retry.REFUSED or not cyc.get('send_attempts', {}).get('clear'):
                self.alert(key, 'CLEAR_UNCONFIRMED', cyc.get('clear_result') or '清换投递结果未知，等待人工核验')
                return
            if self._handoff_status(key, row, vendor, cyc, 'clear')[0] != 'RETRY':
                return
        if now - cyc['ready_at'] >= t['ready_timeout'] and not cyc.get('clear_sent_at'):
            self.alert(key, 'CLEAR_STUCK', 'READY 后 %d 分钟没能清会话' % ((now - cyc['ready_at']) // 60))
            return self.to_idle(key, st, cyc['old_session'], cooldown=t['giveup_cooldown'])
        sent = cyc.get('clear_sent_at')
        if sent:
            if now - sent >= t['clear_confirm']:
                self.alert(key, 'CLEAR_UNCONFIRMED', '发了清会话命令但 60 秒内没检测到新会话或上下文回落')
                self._notify_captain(key, row, st, cyc)
            return
        if cooling:
            return
        live_status = live_info.get('status') if isinstance(live_info, dict) else None
        if live_status in ('busy', 'waiting'):
            return
        registered = row.get('agent_session')
        if cyc.get('empty_agy_registration') and (registered not in (None, '') or
                session_binding.agy_registration(key, row, cyc['old_session']) != cyc['empty_agy_registration']):
            self.alert(key, 'ROSTER_SYNC', '原本未绑定的 agy 成员登记已变化，已暂停清换')
            return
        if not cyc.get('swap_mode') and isinstance(registered, str) and registered and registered != cyc['old_session']:
            # The pane may already be the session this cycle is clearing. Align that before giving up.
            outcome = self._consider_external(key, row, registered, cyc['old_session'], st)
            if outcome != 'moved':
                self._external_alert(key, registered, cyc['old_session'])
                self.log(key, 'ROSTER_CHANGED', phase='READY', registered=registered[:8], cleared=cyc['old_session'][:8])
                st['external_hold'] = {'registered': registered, 'observed': cyc['old_session']}
                info['roster_changed'] = True
                return self.to_idle(key, st, cyc['old_session'], guard=t['retrigger_guard'])
            registered = row.get('agent_session')
        messages = self.messages_reader(agents.transport_vendor(vendor), path, session=session)
        if not (card_written(cyc['card'], cyc['baseline']) and
                self._ack(messages, cyc, 'notify', READY_TOKEN)):
            return
        if not self._can_send(key, row, st, cyc['old_session']):
            return
        if vendor == 'agy' and 'notify_attempt' not in cyc and 'empty_agy_registration' not in cyc:
            # Pre-upgrade notice. The old worker and old session are still verifiable before its first reset.
            self._remember_empty_agy(key, row, cyc)
        cyc['clear_attempt'] = self.now()
        if row.get('_handoff_sessions'):
            cyc['sessions_before'] = row['_handoff_sessions']
        before = self._target_screen(key, row, vendor)
        cyc['clear_before_ids'] = clear_proof.session_ids(before)
        if clear_proof.fresh_context_screen(vendor, before):
            cyc['context_already_fresh'] = True
        cyc['old_record'] = str(path) if path else None
        cyc['old_record_size'] = clear_proof.record_size(path)
        attempts = cyc.setdefault('send_attempts', {}).setdefault('clear', [])
        item = delivery_retry.begin(self.root, delivery_retry.target(key, row, vendor), attempts,
                                    agents.reset_command(vendor), now,
                                    tty=(row.get('_handoff_live') or {}).get('tty'))
        self.save_state(key, st)
        result = self.reset(self.root, key, row, vendor, cyc['old_session'], deliver=self.deliver)
        item.update(result=result, finishedAt=self.now())
        cyc['clear_result'] = result
        if result not in ('DELIVERED', 'EMPTY_NEW'):
            if result not in delivery_retry.REFUSED:
                self.alert(key, 'CLEAR_UNCONFIRMED', result)
            return self.failed(key, st, result)
        cyc['clear_sent_at'] = cyc['clear_attempt']
        if row.get('_status_panel_session'):
            cyc['status_panel_session'] = row['_status_panel_session']
        if result == 'EMPTY_NEW':
            cyc.update(empty_new=True, cleared_at=now)
            successor = row.get('_handoff_next')
            if successor:
                cyc['successor'] = {k: successor[k] for k in ('pid', 'tty', 'started', 'session') if k in successor}
            st['phase'] = 'CLEARED'
        self.succeeded(key, st)
        self.log(key, 'CLEAR_SENT', vendor=vendor, result=result, session=cyc['old_session'][:8])
        if result == 'EMPTY_NEW' and not cyc.get('successor') and vendor != 'cursor-agent':
            row['_empty_confirmed'] = True
            self._do_kick(key, row, vendor, None, None, st, cyc, False)

    def _target_screen(self, key, row, vendor):
        """The target terminal's own screen; '' when it cannot be read.

        Only a lazy vendor can need it: its new rollout lands after its first
        turn, so the roster is never the evidence.
        """
        vendor = (row.get('_handoff_vendor') or vendor or '').lower()
        if vendor not in clear_proof.LAZY_VENDORS:
            return ''
        try:
            return self.screen_reader(self.root, key, row) or ''
        except Exception:
            return ''

    def _prove_switch(self, key, row, vendor, path, st, cyc):
        """Confirm the switch from the target terminal's own status display.

        The new session's rollout lands only after its first turn, so the roster
        cannot be the evidence. The product's own status display names the new
        session and the old record must have stopped growing.
        """
        vendor = (row.get('_handoff_vendor') or vendor or '').lower()
        if vendor not in clear_proof.LAZY_VENDORS:
            return False
        if self.now() - cyc['clear_sent_at'] >= self.t['cleared_timeout']:
            return False
        old = cyc.get('old_session') or ''
        size = clear_proof.record_size(path or cyc.get('old_record'))
        baseline = cyc.get('old_record_size')
        if baseline is None:
            # A cycle cleared before this check existed starts comparing at its first look.
            baseline = cyc.setdefault('old_record_after', size)
        if size is None or baseline is None:
            self._hold(key, cyc, 'CLEAR_PROOF_HELD', 'old_record_unmeasured')
            return False
        if size > baseline:
            self._hold(key, cyc, 'CLEAR_CONTRADICTED', 'old_record_grew', size=size, baseline=baseline)
            return False
        screen = self._target_screen(key, row, vendor)
        table = read_json(self.table_path) or {}
        writer = row.get('_handoff_writer')
        if writer and session_binding.session_owner(table, key, writer):
            self._hold(key, cyc, 'CLEAR_PROOF_HELD', 'writer_belongs_to_another_member', writer=writer[:8])
            return False
        if clear_proof.worktree_prompt(vendor, screen):
            self._accept_worktree_prompt(key, row, vendor, st, cyc)
            return False
        sid = status_session(vendor, screen)
        panel_sid = cyc.get('status_panel_session')
        if panel_sid:
            # A closed status tab or a short inline card supplied this id.
            # Reject a conflicting live display or an occupied composer.
            visible_sid = sid or codex_status.clipped_inline_session(screen)
            if (visible_sid and visible_sid != panel_sid) or clear_proof.composer_state(vendor, screen)[0] != 'IDLE':
                self._hold(key, cyc, 'CLEAR_PROOF_HELD', 'status_panel_changed')
                return False
            sid = panel_sid
        if not sid:
            if not cyc.get('context_already_fresh') and clear_proof.fresh_context_screen(vendor, screen):
                if writer and old and writer.lower() == old.lower():
                    self._hold(key, cyc, 'CLEAR_PROOF_HELD', 'writer_lock_is_old_session', writer=writer[:8])
                    return False
                cyc.update(empty_new=True, cleared_at=self.now(),
                           clear_proof={'source': 'fresh_context'})
                st['phase'] = 'CLEARED'
                self.succeeded(key, st)
                self.resolve(key, 'CLEAR_UNCONFIRMED', 'NO_READY')
                self.log(key, 'CLEARED', old=old[:8], new='', proof='fresh_context')
                self._do_kick(key, row, vendor, None, None, st, cyc, False)
                return True
            composer = clear_proof.composer_state(vendor, screen)[0]
            if ((row.get('backend') == 'tmux' or cyc.get('worktree_prompt_accepted'))
                    and not cyc.get('status_reprobed_at') and composer == 'IDLE'):
                cyc['status_reprobed_at'] = self.now()
                self.save_state(key, st)
                target = dict(row, _handoff_old=old)
                probe = self.deliver(self.root, key, target, vendor, '/status', allow_queue=False)
                if target.get('_status_panel_session'):
                    cyc['status_panel_session'] = target['_status_panel_session']
                self.log(key, 'STATUS_REPROBED', result=probe)
            self._hold(key, cyc, 'CLEAR_PROOF_HELD', 'no_status_session', screen_read=bool(screen),
                       composer=composer, **clear_proof.status_shape(screen))
            return False
        if old and sid.lower() == old.lower():
            self._hold(key, cyc, 'CLEAR_PROOF_HELD', 'status_shows_old_session')
            return False
        if session_binding.session_owner(table, key, sid):
            self._hold(key, cyc, 'CLEAR_PROOF_HELD', 'session_belongs_to_another_member', new=sid[:8])
            return False
        if writer and writer.lower() != sid.lower():
            self._hold(key, cyc, 'CLEAR_PROOF_HELD', 'writer_lock_differs', new=sid[:8], writer=writer[:8])
            return False
        if sid.lower() in cyc.get('clear_before_ids', ()):
            self._hold(key, cyc, 'CLEAR_PROOF_HELD', 'session_quoted_in_old_screen', new=sid[:8])
            return False
        if clear_proof.composer_state(vendor, screen)[0] != 'IDLE':
            self._hold(key, cyc, 'CLEAR_PROOF_HELD', 'composer_not_idle', new=sid[:8])
            return False
        cyc.update(empty_new=True, cleared_at=self.now(),
                   clear_proof={'session': sid, 'source': 'status_display'})
        st['phase'] = 'CLEARED'
        self.succeeded(key, st)
        self.resolve(key, 'CLEAR_UNCONFIRMED', 'NO_READY')
        self.log(key, 'CLEARED', old=old[:8], new=sid[:8], proof='status_display')
        self._do_kick(key, row, vendor, None, None, st, cyc, False)
        return True

    def _accept_worktree_prompt(self, key, row, vendor, st, cyc):
        """Press Enter once when Codex asks to keep the current git worktree.

        The key goes through the same delivery path as every other send. Charging
        the cycle before the send keeps a later pass from pressing again.
        """
        if cyc.get('worktree_prompt_accepted'):
            return
        cyc['worktree_prompt_accepted'] = self.now()
        self.save_state(key, st)
        result = self.deliver(self.root, key, row, vendor, '\r', allow_queue=False)
        self.log(key, 'WORKTREE_PROMPT_ACCEPTED', result=result)

    def _hold(self, key, cyc, event, reason, **fields):
        """Log why a proof is held, once per reason, so a waiting pass does not flood the log."""
        if cyc.get('clear_hold') != reason:
            cyc['clear_hold'] = reason
            self.log(key, event, reason=reason, **fields)

    def _send_captain_notice(self, key, row, st, record, text):
        """Tell the member's direct captain once per incident.

        A send that certainly did not land (a draft or a busy composer) is tried
        again on a later pass; any other outcome is never repeated.
        """
        if row is None or record.get('captain_notify_attempt'):
            return
        table = read_json(self.table_path) or {}
        members = {k: v for k, v in table.items()
                   if k and not k.startswith('_') and isinstance(v, dict)}
        captain_key = clear_proof.direct_captain(row, members)
        if not captain_key or captain_key == key or captain_key not in members:
            if not record.get('captain_missing'):
                record['captain_missing'] = True
                self.log(key, 'CAPTAIN_NOTIFY_SKIPPED', reason='no_direct_captain')
            return
        captain = dict(members[captain_key])
        if not captain.get('backend') and captain.get('iterm'):
            captain['backend'] = 'iterm'
        vendor = agents.effective_vendor(transcript_vendor(captain), row=captain) or 'claude'
        record['captain_notify_attempt'] = self.now()
        self.save_state(key, st)
        result = self.deliver(self.root, captain_key, dict(captain, _handoff_vendor=vendor),
                              vendor, text, allow_queue=True)
        record['captain_notify_result'] = result
        if result in ('DRAFT', 'BUSY', 'SKIP'):
            record.pop('captain_notify_attempt', None)
        else:
            record['captain_notified_at'] = self.now()
        self.log(key, 'CAPTAIN_NOTIFIED' if result == 'DELIVERED' else 'CAPTAIN_NOTIFY_FAILED',
                 captain=captain_key, result=result)

    def _notify_captain(self, key, row, st, cyc):
        if row is None:
            return
        text = ('交接管家：%s 已投清会话，但 %d 秒内没核实到唯一的新会话，读卡首句没有送出，旧绑定保留。'
                '请直接核这位成员的窗口。' % (row.get('name') or key, self.t['clear_confirm']))
        self._send_captain_notice(key, row, st, cyc, text)

    def _notify_captain_ctx_stuck(self, key, row, st, hold, ident, age):
        if row is None:
            return
        text = ('交接管家：%s 的交接通知队列 %s 已挂 %d 分钟，已暂停重复投递。'
                '请直接核这位成员的窗口。' % (row.get('name') or key, ident, int(age // 60)))
        self._send_captain_notice(key, row, st, hold, text)

    def _table_session(self, key):
        current = (read_json(self.table_path) or {}).get(key)
        sid = current.get('agent_session') if isinstance(current, dict) else None
        return sid if isinstance(sid, str) else None

    def _copy_launch(self, key, row):
        current = (read_json(self.table_path) or {}).get(key)
        if not isinstance(current, dict):
            return
        for field in ('agent_session', 'resume_argv', 'cmd'):
            if field in current:
                row[field] = current[field]

    def _external_proven(self, key, row, new_sid, table=None):
        live = row.get('_handoff_live') or {}
        record = row.get('_handoff_record')
        if self.view is None or not record or live.get('tty') in (row.get('_handoff_shared_ttys') or ()):
            return False
        if not all(live.get(name) for name in ('pid', 'tty', 'started')):
            return False
        if session_id_of(record[0], record[1], row, record[2:]) != new_sid:
            return False
        if not Path(record[1]).is_file():
            return False
        table = table if table is not None else (read_json(self.table_path) or {})
        return not session_binding.session_owner(table, key, new_sid)

    def _external_alert(self, key, old_sid, new_sid, reason='EXTERNAL_SESSION', detail='外部换号无法核实，名册保留'):
        pair = [old_sid, new_sid]
        alerts = self.alerts()
        current = alerts.get(key, {}).get(reason)
        if isinstance(current, dict) and current.get('pair') == pair:
            return
        alerts.setdefault(key, {})[reason] = {'since': self.now(), 'detail': detail, 'pair': pair}
        atomic_write(os.path.join(self.data, 'alerts.json'), {'updated_at': self.now(), 'alerts': alerts})
        self.log(key, 'NEEDS_HUMAN', reason=reason, old=(old_sid or '')[:8], new=(new_sid or '')[:8])

    def _consider_external(self, key, row, old_sid, new_sid, st):
        """Align a still-running pane only when both ownerships survive the roster lock."""
        if not old_sid or not new_sid or old_sid == new_sid:
            return 'kept'
        if (self._table_session(key) or row.get('agent_session')) == new_sid:
            self._copy_launch(key, row)
            st.pop('external_hold', None)
            st.pop('external_concurrent', None)
            return 'moved'
        if not self._external_proven(key, row, new_sid):
            self._external_alert(key, old_sid, new_sid)
            return 'kept'

        def confirm(current):
            merged = dict(row)
            for name in ('cwd', 'backend', 'session', 'agent_session'):
                if name in current:
                    merged[name] = current[name]
            return self._external_proven(key, merged, new_sid, read_json(self.table_path) or {})

        try:
            result = session_binding.align_observed(self.table_path, key, old_sid, new_sid, confirm)
        except (OSError, ValueError):
            self._external_alert(key, old_sid, new_sid)
            return 'kept'
        if result in ('moved', 'unchanged'):
            self._copy_launch(key, row)
            st.pop('external_hold', None)
            st.pop('external_concurrent', None)
            return 'moved'
        if result == 'stale':
            pair = [old_sid, new_sid]
            if st.get('external_concurrent') != pair:
                st['external_concurrent'] = pair
                self.log(key, 'EXTERNAL_CONCURRENT', old=old_sid[:8], new=new_sid[:8])
            self._external_alert(key, old_sid, new_sid, reason='EXTERNAL_CONCURRENT',
                                 detail='名册在锁内已换成另一个号，没有覆盖')
            return 'concurrent'
        self._external_alert(key, old_sid, new_sid)
        return 'kept'

    def _adopt_new(self, key, row, sid, st, info, cyc):
        known = cyc.get('new_session') or (cyc.get('successor') or {}).get('session')
        if known and known != sid:
            self.alert(key, 'IDENTITY_CHANGED', '观察到另一个新会话，已暂停')
            return False
        if cyc.get('new_session') == sid:
            return True
        proved = (cyc.get('clear_proof') or {}).get('session')
        if proved and proved.lower() != (sid or '').lower():
            self.alert(key, 'IDENTITY_CHANGED', '新记录不是目标终端状态栏核实的那个新会话，已暂停')
            return False
        table = read_json(self.table_path) or {}
        if session_binding.session_owner(table, key, sid):
            self.alert(key, 'ROSTER_SYNC', '会话已归属另一位成员')
            return False
        if not self._can_send(key, row, st, sid):
            return False
        if not cyc.get('swap_mode'):
            if (row.get('agent_session') == sid
                    and not cyc.get('empty_agy_registration')
                    and not cyc.get('empty_registration')):
                result = info['roster_sync'] = cyc['roster_sync'] = 'unchanged'
            else:
                result = self._sync_roster(key, row, sid, info, st, cyc)
            if result not in ('moved', 'unchanged'):
                return False
            if result == 'unchanged' and row.get('agent_session') != sid:
                self.alert(key, 'ROSTER_SYNC', '名册没有可比较的原会话号')
                return False
            if result == 'moved':
                # Accept only our compare-and-swap edits. A concurrent change must pass the next identity check.
                row['agent_session'] = sid
                if row.get('backend') == 'iterm' and row.get('session') == cyc['old_session']:
                    row['session'] = sid
                argv = row.get('resume_argv')
                if argv:
                    import shlex
                    updated = session_binding.rebound_argv(row, argv, cyc['old_session'], sid,
                                                           first_agy=bool(cyc.get('empty_agy_registration')))
                    if row.get('cmd') == shlex.join(argv):
                        row['cmd'] = shlex.join(updated)
                    row['resume_argv'] = updated
        cyc['new_session'] = st['session_id'] = sid
        if row.get('_handoff_sessions') and row.get('_handoff_live'):
            st['last_target'] = dict(confirmed=sid, sessions=row['_handoff_sessions'],
                                     pid=row['_handoff_live']['pid'], started=row['_handoff_live']['started'])
        self.save_state(key, st)
        return True

    def _do_kick(self, key, row, vendor, path, session, st, cyc, cooling):
        now, t = self.now(), self.t
        action, recovered = self._handoff_status(key, row, vendor, cyc, 'kick')
        if action == 'DELIVERED':
            cyc['kick_marker'] = recovered
            self._kicked(key, st, cyc)
            return
        if cyc.get('kick_attempt'):
            if (vendor == 'agy' and session and session == cyc.get('new_session') and session != cyc['old_session']
                    and self._agy_received(key, row, st, path, session, cyc.get('kick_marker'))):
                self._kicked(key, st, cyc)
                return
            if cyc.get('kick_result') == 'DEFERRED' and now - cyc['kick_attempt'] < t['cleared_timeout']:
                return
            self.alert(key, 'KICK_UNCONFIRMED', cyc.get('kick_result') or '读卡投递结果未知，等待人工核验')
            return
        if action not in ('NEW', 'RETRY'):
            return
        if now - cyc['cleared_at'] >= t['cleared_timeout']:
            self.alert(key, 'KICK_FAILED', '清会话后 %d 分钟没能把读卡的话送进新会话；旧卡在 %s' % (
                (now - cyc['cleared_at']) // 60, cyc['card']))
            return self.to_idle(key, st, cyc.get('new_session') or cyc['old_session'], guard=t['retrigger_guard'])
        if cooling:
            return
        lazy = cyc.get('empty_new') and not cyc.get('new_session')
        if not lazy and session != cyc.get('new_session'):
            return
        confirmed = row.get('_empty_confirmed') or cyc.get('clear_proof')
        if (lazy and not confirmed) or not self._can_send(key, row, st, session, empty=lazy):
            return
        messages = [] if lazy else self.messages_reader(agents.transport_vendor(vendor), path, session=session)
        if not lazy and (row.get('_handoff_vendor') or vendor or '').lower() in clear_proof.LAZY_VENDORS:
            already = self._card_already_sent(messages, cyc)
            if already is not None:
                cyc['msg_count_at_kick'] = already + 1
                cyc['kick_external'] = True
                cyc.pop('empty_new', None)
                cyc['kicked_at'] = now
                st['phase'] = 'KICKED'
                self.succeeded(key, st)
                self.resolve(key, 'KICK_UNCONFIRMED', 'CLEAR_UNCONFIRMED')
                self.log(key, 'KICK_SKIPPED', reason='already_sent',
                         new=(cyc.get('new_session') or '')[:8], card=cyc['card'])
                return
        cyc['msg_count_at_kick'] = len(messages)
        quota = ''
        try:
            quota = self.quota_reader() or ''
        except Exception:
            quota = UNREAD_QUOTA
        tail = (' ' + quota) if quota else ''
        mark = '[CTX#%s]' % secrets.token_hex(3)
        role = row.get('name') or key
        script = os.path.join(SCRIPTS, 'fleet-matter.py')
        try:
            api = matters_api()
            listing = api.matter_notice(
                api.open_member_matters(os.path.join(self.root, 'matters'), key),
                matter_command(self.root, script, key))
        except Exception:
            listing = '事项读不到，跑 %s 看' % matter_command(self.root, script, key)
        text = (
            '%s 交接程序（自动消息，照做即可）：你是「%s」。上一会话上下文到线，已写好交接卡并清了会话。'
            '先看名下事项（列在这条通知里了），再读旧卡 %s 分隔线以上的手写段（分隔线以下是机械快照，要用再看），接着干在飞的事。'
            '读完单独回一行 %s（整行只有这一个词），再往下做。%s\n%s'
            % (mark, role, cyc['card'], DONE_TOKEN, tail, listing)
        )
        if not self._can_send(key, row, st, session, empty=lazy):
            return
        cyc.update(kick_attempt=self.now(), kick_marker=mark)
        self.save_state(key, st)
        result = self._send_handoff(key, row, vendor, st, cyc, 'kick', mark, text, allow_queue=False)
        cyc['kick_result'] = result
        if result == 'DEFERRED':
            return
        if result != 'DELIVERED':
            if result in delivery_retry.REFUSED:
                cyc.pop('kick_attempt', None)
            else:
                self.alert(key, 'KICK_UNCONFIRMED', result)
            return self.failed(key, st, result)
        self._kicked(key, st, cyc)

    @staticmethod
    def _card_already_sent(messages, cyc):
        """Index of a user message that already asked this new session to read the handoff card."""
        card = cyc.get('card') or ''
        card_name = os.path.basename(card) if card else ''
        kick_mark = cyc.get('kick_marker') or ''
        for i, msg in enumerate(messages or ()):
            if not isinstance(msg, dict) or msg.get('role') != 'user':
                continue
            text = msg.get('text') or ''
            if (card and card in text) or (card_name and card_name in text):
                return i
            if kick_mark and kick_mark in text:
                return i
            if DONE_TOKEN in text:
                return i
        return None

    def _kicked(self, key, st, cyc):
        cyc['kicked_at'] = self.now()
        st['phase'] = 'KICKED'
        self.succeeded(key, st)
        self.resolve(key, 'KICK_UNCONFIRMED')
        self.log(key, 'KICKED', new=(cyc.get('new_session') or '')[:8], card=cyc['card'])

    def _wait_takeover(self, key, vendor, path, session, st, cyc):
        messages = self.messages_reader(agents.transport_vendor(vendor), path, session=session)
        done = self._ack(messages, cyc, 'kick', DONE_TOKEN)
        if not done and self.now() - cyc['kicked_at'] >= self.t['kicked_timeout']:
            self.alert(key, 'TAKEOVER_UNCONFIRMED', '新会话没有回复 TAKEOVER-DONE')
            return
        if done:
            # A roster that never followed keeps its alert: this handoff is not complete.
            synced = cyc.get('roster_sync') in (None, 'moved', 'unchanged')
            if synced and not cyc.get('swap_mode') and cyc.get('new_session') != cyc.get('old_session'):
                table = read_json(self.table_path) or {}
                current = table.get(key)
                synced = (isinstance(current, dict) and current.get('agent_session') == cyc['new_session']
                          and not session_binding.session_owner(table, key, cyc['new_session']))
                if not synced:
                    self.alert(key, 'ROSTER_SYNC', '读卡后名册已变化，未确认交接完成')
            self.log(key, 'HANDOFF_COMPLETE' if synced else 'HANDOFF_INCOMPLETE',
                     takeover_done=done, new=cyc['new_session'][:8], roster_sync=cyc.get('roster_sync'))
            if synced:
                st['last_handoff_at'] = self.now()
                self.resolve(key)
            else:
                others = [reason for reason in self.alerts().get(key, {}) if reason != 'ROSTER_SYNC']
                if others:
                    self.resolve(key, *others)
            self.to_idle(key, st, cyc['new_session'], guard=self.t['retrigger_guard'])


class BoardSteward:
    """Background daemon thread running UniversalSteward alongside the Starfix board server.

    A live board always runs it. While the scope is off a pass only reads that preference: no
    steward is built, no roster or legacy status is read, nothing is written. The steward is
    built once, on the first pass that finds the scope switched on in Settings."""

    def __init__(self, paths, transcript, member_activity, *, scope_reader=None, timing=None, announce=None):
        self.paths = paths
        self.transcript = transcript
        self.member_activity = member_activity
        self.scope_reader = scope_reader or fleet_features.steward_scope
        self.t = dict(TIMING, **(timing or {}))
        self.announce = announce
        self.steward = None
        self._stop = threading.Event()
        self._thread = None

    def start(self):
        if self._thread is not None and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._run, name='starfix-steward', daemon=True)
        self._thread.start()

    def _build(self):
        if self.steward is None:
            paths = self.paths
            self.steward = UniversalSteward(
                paths['root'],
                table_path=paths.get('fleet_table') or os.path.join(paths['root'], 'fleet-table.json'),
                data_dir=os.path.dirname(paths['steward']) if paths.get('steward') else None,
                transcript=self.transcript,
                activity_reader=self.member_activity,
                timing=self.t,
                scope_reader=self.scope_reader,
            )
            if self.announce:
                self.announce()

    def pass_once(self):
        """One pass; returns the seconds to wait before the next one."""
        scope = self.scope_reader()
        if scope not in fleet_features.STEWARD_SCOPES or scope == 'off':
            return self.t['tick_off']
        self._build()
        return self.t['tick_active'] if self.steward.tick() else self.t['tick_idle']

    def _run(self):
        # Short initial delay so board startup and HTTP bind finish first.
        if self._stop.wait(self.t['start_delay']):
            return
        while not self._stop.is_set():
            try:
                delay = self.pass_once()
            except Exception:
                delay = self.t['tick_off'] if self.steward is None else self.t['tick_idle']
            if self._stop.wait(delay):
                break

    def close(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
