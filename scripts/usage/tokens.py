"""Collect today's local token usage, or use a compatible external snapshot."""

from collections import Counter
from datetime import datetime, time as day_time, timedelta
import json
import os
from pathlib import Path
import re
import time
from urllib.request import urlopen

from config import fleet_features, load_json_by_stat, overlay

ACTIVE_SECONDS = 90
SPARK_MINUTES = 30
TOTAL_KEYS = ('inp', 'cache_read', 'cache_write', 'out')
ZERO = (0, 0, 0, 0)
SESSION_SUFFIX = re.compile(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$', re.I)
ACTION_TEXT = {
    'thinking': '思考中…', 'replying': '写回复…', 'shell': '跑命令…',
    'reading': '读文件…', 'editing': '改文件…', 'searching': '搜代码…',
    'web': '查网页…', 'delegating': '派子代理…', 'waiting': '等待中…',
    'planning': '列清单…', 'tool': '用工具…',
}
TOOLS = {
    'bash': 'shell', 'shell': 'shell', 'exec': 'shell', 'exec_command': 'shell',
    'read': 'reading', 'write': 'editing', 'edit': 'editing', 'multiedit': 'editing',
    'notebookedit': 'editing', 'apply_patch': 'editing', 'grep': 'searching', 'glob': 'searching',
    'websearch': 'web', 'webfetch': 'web', 'agent': 'delegating', 'task': 'delegating',
    'spawn_agent': 'delegating', 'wait_agent': 'waiting', 'sleep': 'waiting',
    'askuserquestion': 'waiting', 'todowrite': 'planning', 'update_plan': 'planning',
}


def as_dict(value):
    return value if isinstance(value, dict) else {}


def epoch(value):
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace('Z', '+00:00')).timestamp()
        except (ValueError, OSError, OverflowError):
            pass
    return None


def fields(usage, keys):
    return tuple(max(value, 0) if type(value) is int else 0
                 for value in (usage.get(key) for key in keys))


def _today_jsonl_files(root, day, tomorrow):
    matched = []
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
                            stat = entry.stat()
                            if day <= stat.st_mtime < tomorrow:
                                matched.append((Path(entry.path), stat))
                    except OSError:
                        continue
        except OSError:
            continue
    matched.sort(key=lambda item: item[0])
    return matched


def member_sessions(root, table_file=None):
    if not root and not table_file:
        return {}
    try:
        path = Path(table_file).expanduser() if table_file else Path(root).expanduser() / 'fleet-table.json'
        table = load_json_by_stat(path)
    except (OSError, UnicodeError, ValueError):
        return {}
    result = {}
    for key, entry in as_dict(table).items():
        if not key or key.startswith('_'):
            continue
        entry = as_dict(entry)
        if 'import_token' in entry or not fleet_features.allows_backend(entry.get('backend')):
            continue
        session = entry.get('agent_session') or entry.get('session')
        if isinstance(session, str) and session.strip():
            name = entry.get('name')
            result.setdefault(session.strip(), (key, name if isinstance(name, str) and name else key))
    return result


class SessionLog:
    def __init__(self, path, provider, identity):
        self.identity = identity
        self.offset = 0
        self.total = [0, 0, 0, 0]
        self.minutes = Counter()
        self.recent = Counter()
        self.previous = ZERO
        self.messages = {}
        self.kind = 'sub' if provider == 'claude' and path.parent.name == 'subagents' else provider
        match = SESSION_SUFFIX.search(path.stem) if provider == 'codex' else None
        self.session = match.group() if match else path.stem
        if self.kind == 'sub':
            self.session = path.parent.parent.name
        self.model = 'Codex' if provider == 'codex' else ''
        self.action = ''
        self.start = self.last = None
        self.turn_all = self.turn_out = 0

    def start_turn(self, ts):
        self.start = ts
        self.last = ts
        self.turn_all = self.turn_out = 0
        self.action = ''

    def activity(self, ts, action=''):
        if self.last is None or ts - self.last > ACTIVE_SECONDS:
            self.start_turn(ts)
        if ts >= self.last:
            self.last = ts
            if action:
                self.action = action

    def add(self, ts, counts, now):
        count = sum(counts)
        if not count:
            return
        self.activity(ts)
        for index, value in enumerate(counts):
            self.total[index] += value
        self.turn_all += count
        self.turn_out += counts[-1]
        minute = int(ts // 60)
        if minute > int(now // 60) - SPARK_MINUTES:
            self.minutes[minute] += count
        if ts >= now - 60:
            self.recent[ts] += count

    def claude(self, record, ts, day, now):
        if ts is None or not day <= ts <= now:
            return
        session = record.get('sessionId')
        if isinstance(session, str) and self.kind != 'sub':
            self.session = session or self.session
        message = as_dict(record.get('message'))
        content = message.get('content')
        blocks = [as_dict(block) for block in content] if isinstance(content, list) else []
        if record.get('type') == 'user':
            if (isinstance(content, str) and content) or any(block.get('type') == 'text' for block in blocks):
                self.start_turn(ts)
            return
        if record.get('type') != 'assistant':
            return
        model = message.get('model')
        if isinstance(model, str) and model:
            self.model = next((family.title() for family in ('opus', 'sonnet', 'haiku', 'fable')
                               if family in model.lower()), model)
        if blocks:
            block = blocks[-1]
            action = {'text': 'replying', 'thinking': 'thinking',
                      'redacted_thinking': 'thinking'}.get(block.get('type'))
            if block.get('type') == 'tool_use':
                name = block.get('name')
                action = TOOLS.get(name.lower(), 'tool') if isinstance(name, str) else 'tool'
            if action:
                self.activity(ts, action)
        usage = as_dict(message.get('usage'))
        if not usage:
            return
        current = fields(usage, ('input_tokens', 'cache_read_input_tokens',
                                 'cache_creation_input_tokens', 'output_tokens'))
        key = message.get('id') or record.get('requestId') or record.get('uuid')
        old = self.messages.get(key, ZERO) if isinstance(key, str) else ZERO
        if isinstance(key, str):
            self.messages[key] = tuple(max(a, b) for a, b in zip(current, old))
        self.add(ts, tuple(max(a - b, 0) for a, b in zip(current, old)), now)

    def codex(self, record, ts, day, now):
        kind = record.get('type')
        payload = as_dict(record.get('payload'))
        if kind in ('session_meta', 'turn_context'):
            model = payload.get('model')
            if isinstance(model, str) and model:
                self.model = model.removeprefix('gpt-')
            if kind == 'session_meta' and isinstance(payload.get('id'), str):
                self.session = payload['id'] or self.session
        if ts is None or ts > now:
            return
        event = payload.get('type')
        if kind == 'event_msg' and event == 'token_count':
            usage = as_dict(as_dict(payload.get('info')).get('total_token_usage'))
            if usage:
                inp, cached, out = fields(usage, ('input_tokens', 'cached_input_tokens', 'output_tokens'))
                current = (max(inp - cached, 0), cached, 0, out)
                old = self.previous
                self.previous = current
                if ts >= day:
                    self.add(ts, tuple(max(a - b, 0) for a, b in zip(current, old)), now)
        elif ts >= day and kind == 'event_msg' and event == 'task_started':
            self.start_turn(ts)
        elif ts >= day and kind == 'response_item' and payload.get('role') != 'user':
            action = {'reasoning': 'thinking', 'message': 'replying', 'web_search_call': 'web',
                      'local_shell_call': 'shell'}.get(event)
            if event in ('function_call', 'custom_tool_call'):
                name = payload.get('name')
                action = TOOLS.get(name.lower(), 'tool') if isinstance(name, str) else 'tool'
            if action:
                self.activity(ts, action)

    def read(self, handle, provider, day, now):
        parse = self.codex if provider == 'codex' else self.claude
        handle.seek(self.offset)
        for line in handle:
            if not line.endswith(b'\n'):
                break
            try:
                record = as_dict(json.loads(line))
            except ValueError:
                record = {}
            ts = epoch(record.get('timestamp'))
            if ts is not None and 0 < ts - now <= ACTIVE_SECONDS:
                break  # An event written during the scan is picked up on the next refresh.
            self.offset += len(line)
            parse(record, ts, day, now)

    def live(self, number, members):
        entry = dict(no=number, kind=self.kind, model=self.model, start=self.start, last=self.last,
                     turn_out=self.turn_out, turn_all=self.turn_all, verb=ACTION_TEXT.get(self.action, ''),
                     action=self.action, role=None)
        if self.session in members:
            entry['member'], entry['member_name'] = members[self.session]
            entry['role'] = entry['member_name']
        return entry


class TokenReader:
    """Keep per-file cursors in the server process across requests."""

    def __init__(self):
        self.key = None
        self.logs = {}
        self.version = 0

    def snapshot(self, *, now=None, environ=None):
        env = overlay(os.environ if environ is None else environ)
        url = env.get('FLEET_TOKENS_URL')
        if url:
            with urlopen(url, timeout=4) as response:
                data = json.load(response)
            if not isinstance(data, dict) or not {'total', 'per_min', 'spark', 'agents_today', 'live'} <= data.keys():
                raise ValueError('Invalid token snapshot')
            return data

        now = time.time() if now is None else now
        today = datetime.fromtimestamp(now).date()
        day = datetime.combine(today, day_time.min).timestamp()
        tomorrow = datetime.combine(today + timedelta(days=1), day_time.min).timestamp()
        roots = (
            ('claude', Path(env.get('CLAUDE_CONFIG_DIR') or '~/.claude').expanduser() / 'projects'),
            ('codex', Path(env.get('CODEX_HOME') or '~/.codex').expanduser() / 'sessions'),
        )
        allow_desktop = fleet_features.allows_backend("codex-desktop")
        key = (day, roots, allow_desktop)
        if self.key != key:
            self.key = key
            self.logs.clear()
        self.scan(roots, day, tomorrow, now, allow_desktop)
        members = member_sessions(env.get('FLEET_HOME'), env.get('FLEET_TABLE'))
        return self.summary(now, members)

    def scan(self, roots, day, tomorrow, now, allow_desktop):
        for provider, root in roots:
            for path, stat in _today_jsonl_files(root, day, tomorrow):
                key = (provider, path)
                try:
                    if provider == "codex" and not allow_desktop and not fleet_features.allows_rollout(path):
                        continue
                    log = self.logs.get(key)
                    identity = (stat.st_dev, stat.st_ino)
                    if log and log.identity == identity and stat.st_size == log.offset:
                        continue
                    with path.open('rb') as handle:
                        if log is None or log.identity != identity or stat.st_size < log.offset:
                            log = self.logs[key] = SessionLog(path, provider, identity)
                        before = log.offset
                        log.read(handle, provider, day, now)
                        if log.offset != before:
                            self.version += 1
                except FileNotFoundError:
                    continue

    def summary(self, now, members):
        minute = int(now // 60)
        start = minute - SPARK_MINUTES + 1
        recent_cutoff = now - 60
        minutes = Counter()
        total = dict.fromkeys(TOTAL_KEYS, 0)
        agents = 0
        live = []
        per_min = 0
        for log in self.logs.values():
            for key, count in zip(TOTAL_KEYS, log.total):
                total[key] += count
            if log.minutes:
                if min(log.minutes) < start:
                    log.minutes = Counter({m: count for m, count in log.minutes.items() if m >= start})
                minutes.update(log.minutes)
            if log.recent:
                if min(log.recent) < recent_cutoff:
                    log.recent = Counter({ts: count for ts, count in log.recent.items() if ts >= recent_cutoff})
                per_min += sum(log.recent.values())
            if any(log.total) or log.last is not None:
                agents += 1
                if log.last is not None and now - log.last <= ACTIVE_SECONDS:
                    live.append(log.live(agents, members))
        live.sort(key=lambda agent: -agent['last'])
        total['all'] = sum(total.values())
        return dict(ver=self.version, now=now, total=total, per_min=per_min,
                    spark=[minutes[m] for m in range(start, minute + 1)], agents_today=agents,
                    live=live[:16], live_count=len(live))


if __name__ == '__main__':
    print(json.dumps(TokenReader().snapshot(), ensure_ascii=False))
