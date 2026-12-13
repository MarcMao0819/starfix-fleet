# -*- coding: utf-8>
"""通用交接管家的 I/O 助手：卡片手写段、名单 JSON 原子写、阈值与额度、会话号、用量水位、投递。

只放不碰管家状态的常量与纯函数；管家状态机在 universal_steward.py。
"""

import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.dirname(HERE)
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)

import fleet_features
from vendor_label import codex_options
from sessions import agents, opencode_catalog
from sessions.transcript import (
    context as read_exact_context,
    cursor_meter,
    rollout_meter,
    estimate_context_from_messages,
    read_page,
    session_settings,
)

SEP = '<!-- ===== 以下为机械快照，脚本每次覆盖；以上为舰长手写判断 ===== -->'
CARD_TEMPLATE_MARK = '<舰长在自动建卡占位段填写>'
QUOTA_SCRIPT = os.environ.get('STEWARD_QUOTA') or os.path.join(SCRIPTS, 'usage', 'quota.py')
QUOTA_TIMEOUT = 3.5
UNREAD_QUOTA = '舰队额度这次没读到'

DEFAULT_THRESHOLD = {'percent': 85, 'tokens': 400_000}
MIN_MANUAL_CHARS = 100


def atomic_write(path, value):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = '%s.tmp.%d.%d' % (path, os.getpid(), threading.get_ident())
    with open(tmp, 'w', encoding='utf-8') as stream:
        json.dump(value, stream, ensure_ascii=False, indent=1)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(tmp, path)


def read_json(path):
    try:
        with open(path, encoding='utf-8-sig') as stream:
            return json.load(stream)
    except (OSError, ValueError):
        return None


def manual_section(path):
    try:
        with open(path, encoding='utf-8') as stream:
            return stream.read().split(SEP, 1)[0]
    except (OSError, UnicodeDecodeError):
        return None


def manual_digest(path):
    text = manual_section(path)
    return '' if text is None else hashlib.sha256(text.encode('utf-8')).hexdigest()


def card_written(path, baseline, min_chars=MIN_MANUAL_CHARS):
    text = manual_section(path)
    if text is None or CARD_TEMPLATE_MARK in text or len(text.strip()) < min_chars:
        return False
    return hashlib.sha256(text.encode('utf-8')).hexdigest() != baseline


def stored_percent(value):
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if 10 <= value <= 95 else None


def positive_tokens(value):
    return value if type(value) is int and value > 0 else None


def member_tokens(row, vendor):
    tokens = positive_tokens(row.get('handoff_tokens'))
    return None if vendor == 'agy' and tokens is not None and tokens > 150_000 else tokens


def own_line(row, *, vendor=None):
    return isinstance(row, dict) and (stored_percent(row.get('handoff_percent')) is not None
                                     or member_tokens(row, vendor or agents.effective_vendor(None, row=row)) is not None)


def _threshold_decision(row, table, *, vendor=None, model=None, window=None):
    """Same numbers as resolve_threshold used to compute inline.

    The last flag is true only when Claude or Codex fell through to the catalog
    window because the caller did not pass a measured one.
    """
    row = row if isinstance(row, dict) else {}
    table = table if isinstance(table, dict) else {}
    if not vendor and not model:
        model = codex_options(row.get('cmd')).get('model') or row.get('model')
    vendor = agents.effective_vendor(vendor, model=model, row=row if not vendor else None)
    member_pct = stored_percent(row.get('handoff_percent'))
    pct = member_pct
    if pct is None and vendor == 'claude':
        pct = stored_percent(table.get('_handoff_percent'))
    team_tokens = table.get('_handoff_tokens_by_vendor')
    member_tok = member_tokens(row, vendor)
    tokens = member_tok
    team_tok = None
    if tokens is None and isinstance(team_tokens, dict):
        team_tok = positive_tokens(team_tokens.get(vendor))
        tokens = team_tok
    if member_pct is not None or member_tok is not None:
        source = 'member'
    elif pct is not None or team_tok is not None:
        source = 'team'
    else:
        source = 'vendor_default'
    if vendor == 'agy':
        tokens = min(tokens or 150_000, 150_000)
    if pct is not None or tokens is not None:
        return pct, tokens, source, vendor, False
    if vendor in ('glm', 'minimax', 'cursor-agent', 'opencode'):
        return 75, None, source, vendor, False
    if vendor in ('claude', 'codex'):
        supplied = positive_tokens(window)
        window = supplied or agents.model_context_window(vendor, model)
        if window >= 1_000_000:
            return 65, 400_000, source, vendor, supplied is None
        return 75, 150_000, source, vendor, supplied is None
    return DEFAULT_THRESHOLD['percent'], DEFAULT_THRESHOLD['tokens'], source, vendor, False


def resolve_threshold(row, table, *, vendor=None, model=None, window=None, window_unknown=False):
    pct, tokens, source, resolved, _catalog = _threshold_decision(
        row, table, vendor=vendor, model=model, window=window)
    if window_unknown and resolved == 'claude' and source == 'vendor_default':
        return {}
    return {k: v for k, v in (('percent', pct), ('tokens', tokens)) if v is not None}


def effective_handoff(row, table, *, vendor=None, model=None, window=None):
    """The line a board row can show. None when the vendor is missing, the measured
    window a Claude or Codex default needs is missing, or the line cannot be computed.
    """
    try:
        pct, tokens, source, resolved_vendor, catalog = _threshold_decision(
            row, table, vendor=vendor, model=model, window=window)
    except (TypeError, ValueError, ArithmeticError):
        return None
    if not resolved_vendor or catalog or source not in ('member', 'team', 'vendor_default'):
        return None
    if pct is None and tokens is None:
        return None
    result = {'percent': pct, 'tokens': tokens, 'source': source}
    if source == 'member':
        cleared = ({k: v for k, v in row.items() if k != 'handoff_percent'}
                   if isinstance(row, dict) else {})
        try:
            fb_pct, fb_tokens, fb_source, fb_vendor, fb_catalog = _threshold_decision(
                cleared, table, vendor=vendor, model=model, window=window)
        except (TypeError, ValueError, ArithmeticError):
            fb_vendor = None
        if (fb_vendor and not fb_catalog and fb_source in ('team', 'vendor_default')
                and (fb_pct is not None or fb_tokens is not None)):
            result['fallback'] = {'percent': fb_pct, 'tokens': fb_tokens, 'source': fb_source}
    return result


def quota_line():
    if fleet_features.choice('handoffQuota') is False:
        return ''
    try:
        result = subprocess.run(
            [sys.executable, QUOTA_SCRIPT, 'line', '--fleet'],
            capture_output=True, text=True, timeout=QUOTA_TIMEOUT, check=False,
        )
        lines = (result.stdout or '').strip().splitlines()
        return lines[0].strip() if lines and lines[0].strip() else UNREAD_QUOTA
    except Exception:
        return UNREAD_QUOTA


def reply_has_token(messages, after_count, token):
    """True when an assistant text message after after_count contains a standalone token line."""
    if not isinstance(messages, list):
        return False
    start = max(0, int(after_count or 0))
    pattern = re.compile(r'^\s*(?:⏺\s*)?[`*]*' + re.escape(token) + r'[`*]*[\s。.]*$')
    for msg in messages[start:]:
        if not isinstance(msg, dict):
            continue
        if msg.get('role') != 'assistant' or msg.get('type') != 'text':
            continue
        for line in (msg.get('text') or '').splitlines():
            if pattern.match(line):
                return True
    return False


def session_id_of(vendor, path, row, extra=()):
    if extra and isinstance(extra[0], str) and extra[0]:
        return extra[0]
    if vendor == 'claude':
        return Path(path).stem
    if vendor == 'agy':
        return Path(path).stem
    if vendor == 'codex':
        name = Path(path).stem
        # rollout-YYYY-MM-DDTHH-MM-SS-<uuid>
        match = re.search(r'([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})$', name)
        return match.group(1) if match else name
    sid = row.get('agent_session') if isinstance(row, dict) else None
    return sid if isinstance(sid, str) and sid else Path(path).stem


def read_usage(vendor, path, *, session=None, model=None, member=None, row=None, argv=None):
    """Read provider input for this request. Preserve a measured window even without usage."""
    transport = agents.transport_vendor(vendor)
    try:
        if transport == 'codex':
            sample = rollout_meter(path)
        elif transport == 'cursor-agent':
            sample = cursor_meter(member, session) or {}
        else:
            sample = read_exact_context(transport, path, session=session) or {}
            settings = session_settings(transport, path, session=session) or {}
            model = sample.get('model') or settings.get('model') or model
    except (OSError, ValueError, sqlite3.Error):
        sample = {}
    model = sample.get('model') or model
    vendor = agents.effective_vendor(vendor, model=model or sample.get('provider'))
    measured = sample.get('used')
    if type(measured) is not int or measured < 0:
        measured = None
    used = measured
    window = positive_tokens(sample.get('window'))
    estimated = used is None
    if used is None:
        try:
            page = read_page(transport, path, limit=200, session=session)
            estimate = estimate_context_from_messages(page.get('messages'), vendor=vendor, model=model)
        except (OSError, ValueError, sqlite3.Error):
            estimate = None
        if estimate:
            used = estimate['used']
        elif window is None and model is None:
            return None
    if transport == 'claude':
        confirmed = agents.claude_window(model, row=row, argv=argv)
        if confirmed == 1_000_000 and window and window != confirmed:
            return dict(used=used, measured_tokens=measured, window=None, percent=None, estimated=True,
                        vendor=vendor, model=model, window_conflict=True)
        window = window or confirmed
        estimated = estimated or window is None
    elif window is None:
        if transport == 'opencode':
            window = opencode_catalog.context_limit(model, provider=sample.get('provider'))
        else:
            window = agents.known_model_window(model)
        if window is None:
            window = agents.model_context_window(vendor)
            estimated = True
    return {'used': used, 'measured_tokens': measured,
            'window': window, 'percent': agents.context_percentage(used, window),
            'estimated': estimated, 'vendor': vendor, 'model': model}


def deliver_to_member(root, key, row, vendor, text, *, allow_queue=False, timeout=20):
    """Keep the original entry point for callers of the terminal delivery module."""
    from steward.handoff_terminal import deliver_to_member as deliver
    return deliver(root, key, row, vendor, text, allow_queue=allow_queue, timeout=timeout)
