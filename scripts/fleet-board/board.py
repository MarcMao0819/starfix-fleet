# -*- coding: utf-8 -*-
"""把舰队目录里已有的文件收成看板数据。只读，不写任何文件。"""
import matters
import hashlib
import importlib.util
import io
import json
import os
import re
import stat as stat_mod
import sys
import time
from functools import lru_cache
from pathlib import Path
from datetime import datetime, timedelta
from threading import Lock

SCRIPTS = str(Path(__file__).resolve().parents[1])
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)
from sessions import agents
from lib import isolation_guard

CONCLUSIONS = ('PASS', 'FAIL', 'BLOCKED')
RANK = {'施工中': 0, '已交回执待验收': 1, '卡住': 2, '待开工': 3, '已完成': 4}
CREW_ORDER = ['舰员甲', '舰员乙', '舰员丙', '舰员丁', '舰员戊', '舰员己', '舰员庚', '舰员辛', '舰员壬']
_ROLE = {
    'captain': '舰长',
    '主窗': '舰长',
    '主窗口': '舰长',
    'main window': '舰长',
    'crew a': '舰员甲',
    'crew b': '舰员乙',
    'crew c': '舰员丙',
    'crew d': '舰员丁',
    'crew e': '舰员戊',
    'crew f': '舰员己',
    'crew g': '舰员庚',
    'crew h': '舰员辛',
    'crew i': '舰员壬',
}
_REAL = re.compile(r'^(\d{4})-(\d{2})-(\d{2})(?:[ T](\d{2}):(\d{2})(?::(\d{2}))?)?$')
_FICTION = re.compile(r'^(<日期>|<前日>)\s+(\d{1,2}):(\d{2})(?::(\d{2}))?$')
_WRITTEN = re.compile(r'^时间[：:]\s*((?:<日期>|<前日>)\s+\d{1,2}:\d{2}(?::\d{2})?)\s*$')
_LABEL = re.compile(r'^(?:当前)?(?:终态|结论|状态)\s*[：:]\s*')
_CODE = re.compile(r'(PASS|FAIL|BLOCKED)\b', re.IGNORECASE)
_SAFE_DELIVERY_ID = re.compile(r'[A-Za-z0-9._-]{1,80}')
_CHAT_LOCK = Lock()
_CHAT_CACHE = {}


def _load_fleet_paths():
    path = os.path.abspath(os.path.join(
        os.path.dirname(os.path.abspath(__file__)), '..', 'steward', '_fleet_paths.py'))
    spec = importlib.util.spec_from_file_location('fleet_board_paths', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


fleet_paths = _load_fleet_paths()
expand_path = fleet_paths.expand_path


def text(value):
    if value is None:
        return ''
    return str(value).strip()


def canon_role(name):
    raw = text(name)
    if not raw:
        return ''
    return _ROLE.get(raw.lower(), raw)


def local_now(now):
    """本机钟。naive 的 fromtimestamp 再 astimezone，跟 datetime.now().astimezone() 同一时区。"""
    return datetime.fromtimestamp(float(now)).astimezone()


@lru_cache(maxsize=8192)
def _parse_real_stamp(raw, tz_env, tzname):
    matched = _REAL.match(raw)
    if not matched:
        return None
    year, month, day, hour, minute, second = matched.groups()
    try:
        return datetime(
            int(year), int(month), int(day),
            int(hour or 0), int(minute or 0), int(second or 0),
        ).timestamp()
    except (ValueError, OverflowError, OSError):
        return None


def parse_stamp(value, now):
    """真实时间按本机钟。`<日期>` 是今天，`<前日>` 是昨天。"""
    raw = text(value)
    if not raw:
        return None
    if raw[0].isdigit():
        return _parse_real_stamp(raw, os.environ.get('TZ', ''), time.tzname)
    matched = _FICTION.match(raw)
    if not matched:
        return None
    day_token, hour, minute, second = matched.groups()
    hour, minute, second = int(hour), int(minute), int(second or 0)
    if hour > 23 or minute > 59 or second > 59:
        return None
    parsed = local_now(now).replace(hour=hour, minute=minute, second=second, microsecond=0)
    if day_token == '<前日>':
        parsed -= timedelta(days=1)
    return parsed.timestamp()


def written_stamp(blob, now):
    """演示文件里写明的时间。真实目录不走这里。"""
    for raw in (blob or '').splitlines():
        matched = _WRITTEN.match(raw.strip())
        if matched:
            return parse_stamp(matched.group(1), now)
    return None


def doc_clock(info, now, demo):
    if not info:
        return None
    if demo:
        stamp = written_stamp(info.get('text'), now)
        if stamp is not None:
            return stamp
    return info.get('mtime')


def conclusion_of(blob):
    """只认第一条有字的行：通过、失败、受阻。开头空行跳过。"""
    line = ''
    for raw in (blob or '').splitlines():
        if raw.strip():
            line = raw.strip()
            break
    if not line:
        return ''
    line = line.strip('*_`"\' ')
    line = _LABEL.sub('', line).strip('*_`"\' ')
    matched = _CODE.match(line)
    if matched:
        return matched.group(1).upper()
    if line.startswith('通过'):
        return 'PASS'
    if line.startswith('失败'):
        return 'FAIL'
    if line.startswith('受阻'):
        return 'BLOCKED'
    return ''


def preview_text(blob, limit=8):
    if not blob:
        return ''
    chunk = '\n'.join(blob.splitlines()[:limit])
    if len(chunk) > 600:
        chunk = chunk[:600]
    return chunk


def locate(root, value):
    """路径必须落在舰队目录里面。跑出去的不读，也不把原路径带回页面。"""
    if not root or not isinstance(value, str) or not value.strip():
        return None
    try:
        expanded = expand_path(value.strip(), root)
    except (OSError, TypeError, ValueError):
        return None
    if not isinstance(expanded, str) or not expanded:
        return None
    root_real = os.path.realpath(root)
    full_real = os.path.realpath(expanded)
    try:
        if os.path.commonpath([root_real, full_real]) != root_real:
            return None
    except ValueError:
        return None
    return full_real


def relative_to_root(root, full):
    if not full:
        return ''
    try:
        rel = os.path.relpath(full, os.path.realpath(root))
    except ValueError:
        return ''
    if rel.startswith('..') or os.path.isabs(rel):
        return ''
    return rel


def english_beside(root, full):
    if not full or not full.endswith('.md'):
        return None
    sibling = os.path.realpath(full[:-3] + '.en.md')
    root_real = os.path.realpath(root)
    try:
        if os.path.commonpath([root_real, sibling]) != root_real or not os.path.isfile(sibling):
            return None
        with open(sibling, encoding='utf-8-sig', errors='replace') as handle:
            return handle.read(4096)
    except (OSError, ValueError):
        return None


def _clone_json(value):
    if isinstance(value, dict):
        return {k: _clone_json(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_clone_json(v) for v in value]
    return value


def _stat_sig(path):
    try:
        st = os.stat(path)
    except OSError:
        return None
    if not stat_mod.S_ISREG(st.st_mode):
        return None
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)


@lru_cache(maxsize=512)
def _read_head_version(root_real, full, rel, main_sig, en_full, en_sig):
    empty = {'path': rel, 'text': None, 'mtime': None, 'text_en': None}
    try:
        with open(full, encoding='utf-8-sig', errors='replace') as handle:
            blob = handle.read(4096)
        mtime = os.path.getmtime(full)
    except OSError:
        return empty
    text_en = None
    if en_full and en_sig is not None:
        try:
            with open(en_full, encoding='utf-8-sig', errors='replace') as handle:
                text_en = handle.read(4096)
        except OSError:
            text_en = None
    return {
        'path': rel,
        'text': blob,
        'mtime': mtime,
        'text_en': text_en,
    }


def file_head(root, value):
    full = locate(root, value)
    rel = relative_to_root(root, full)
    empty = {'path': rel, 'text': None, 'mtime': None, 'text_en': None}
    if not full:
        return empty
    main_sig = _stat_sig(full)
    if main_sig is None:
        return empty
    root_real = os.path.realpath(root)
    en_full = None
    en_sig = None
    if full.endswith('.md'):
        candidate = full[:-3] + '.en.md'
        if _stat_sig(candidate) is not None:
            resolved_en = os.path.realpath(candidate)
            try:
                if os.path.commonpath([root_real, resolved_en]) == root_real:
                    en_sig = _stat_sig(resolved_en)
                    if en_sig is not None:
                        en_full = resolved_en
            except ValueError:
                pass
    return dict(_read_head_version(root_real, full, rel, main_sig, en_full, en_sig))


def cached_head(root, cache, value):
    key = value if isinstance(value, str) else ''
    if key not in cache:
        cache[key] = file_head(root, key)
    return cache[key]


@lru_cache(maxsize=512)
def _read_json_version(path_str, sig):
    try:
        with open(path_str, encoding='utf-8-sig') as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError, UnicodeError, TypeError):
        return None
    return data if isinstance(data, dict) else None


def load_json(path):
    if not path:
        return None
    try:
        path_str = os.fspath(path)
    except TypeError:
        return None
    sig = _stat_sig(path_str)
    if sig is None:
        return None
    data = _read_json_version(path_str, sig)
    return _clone_json(data) if data is not None else None


def parse_snapshot(blob):
    rows = []
    for line in (blob or '').splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith('#'):
            continue
        parts = [part.strip() for part in line.split(' | ')]
        if len(parts) < 6:
            continue
        rows.append({
            'seat': parts[0],
            'session': parts[1],
            'name': parts[2],
            'model': parts[3],
            'state': parts[4],
            'clue': ' | '.join(parts[5:]),
        })
    return rows


def attach_window_copy(rows, path):
    if not rows or not path.endswith('.txt'):
        return rows
    alt = path[:-4] + '.en.txt'
    if not os.path.isfile(alt):
        return rows
    try:
        with open(alt, encoding='utf-8-sig', errors='replace') as handle:
            extra = parse_snapshot(handle.read())
    except OSError:
        return rows
    for row, copy in zip(rows, extra):
        row['seat_en'] = copy['seat']
        row['name_en'] = copy['name']
        row['state_en'] = copy['state']
        row['clue_en'] = copy['clue']
    return rows


@lru_cache(maxsize=32)
def _read_windows_version(path_str, main_sig, alt_str, alt_sig):
    try:
        with open(path_str, encoding='utf-8-sig', errors='replace') as handle:
            rows = parse_snapshot(handle.read())
    except OSError:
        return None
    if rows and alt_str and alt_sig is not None:
        try:
            with open(alt_str, encoding='utf-8-sig', errors='replace') as handle:
                extra = parse_snapshot(handle.read())
            for row, copy in zip(rows, extra):
                row['seat_en'] = copy['seat']
                row['name_en'] = copy['name']
                row['state_en'] = copy['state']
                row['clue_en'] = copy['clue']
        except OSError:
            pass
    return tuple(rows)


def load_windows(path):
    if not path:
        return None
    try:
        path_str = os.fspath(path)
    except TypeError:
        return None
    main_sig = _stat_sig(path_str)
    if main_sig is None:
        return None
    alt_str = (path_str[:-4] + '.en.txt') if path_str.endswith('.txt') else None
    alt_sig = _stat_sig(alt_str) if alt_str else None
    rows = _read_windows_version(path_str, main_sig, alt_str, alt_sig)
    return [dict(row) for row in rows] if rows is not None else None


def handoff_context(info):
    model = info.get('model')
    if isinstance(model, dict):
        model = model.get('id')
    window = info.get('window')
    if type(window) is float and window.is_integer():
        window = int(window)
    # A Claude statusline may report a display budget. Use the known model variant.
    claude_model = isinstance(model, str) and model.strip().lower().rsplit('/', 1)[-1].startswith('claude-')
    if claude_model or type(window) is not int or window <= 0:
        window = agents.known_model_window(model)
    return window, agents.context_percentage(info.get('tokens'), window)


def load_watermarks(path):
    data = load_json(path)
    if data is None:
        return None
    targets = data.get('targets')
    if not isinstance(targets, dict):
        return {}
    marks = {}
    for key, info in targets.items():
        if not isinstance(info, dict):
            continue
        role = canon_role(info.get('role') or key)
        _, percent = handoff_context(info)
        if role and percent is not None and info.get('estimated') is not True:
            marks[role] = percent
    return marks


def merged_watermarks(steward, universal_steward=None):
    """The configured steward's watermarks, overlaid by a running universal steward's own."""
    marks = load_watermarks(steward) or {}
    if universal_steward:
        marks.update(load_watermarks(universal_steward) or {})
    return marks


def activator_name(path, root):
    full = locate(root, path) if path else None
    if full:
        return relative_to_root(root, full)
    base = os.path.basename(path or '')
    return base


def elapsed(since, now):
    if since is None:
        return None
    return max(0, int(now - since))


def history_rows(task):
    rows = task.get('history')
    if not isinstance(rows, list):
        return []
    return [row for row in rows if isinstance(row, (list, tuple)) and len(row) >= 2]


def entered_at(task, raw_status, now):
    found = None
    for row in history_rows(task):
        if text(row[1]) == raw_status:
            stamp = parse_stamp(row[0], now)
            if stamp is not None:
                found = stamp
    if found is not None:
        return found
    return parse_stamp(task.get('updated'), now) or parse_stamp(task.get('created'), now)


def history_note(task, raw_status):
    note = ''
    for row in history_rows(task):
        if text(row[1]) == raw_status and len(row) >= 3:
            note = text(row[2]) or note
    return note


def display_status(raw, conclusion, blocker):
    if raw == '已完成':
        return '已完成'
    if conclusion in CONCLUSIONS:
        return '已交回执待验收'
    if blocker:
        return '卡住'
    if raw in ('待开工', '施工中'):
        return raw
    return raw or '待开工'


def status_since(task, status, raw, receipt_mtime, now):
    if status == '已交回执待验收':
        if receipt_mtime:
            return receipt_mtime
        return entered_at(task, raw or '施工中', now)
    if status == '卡住':
        return parse_stamp(task.get('updated'), now) or parse_stamp(task.get('created'), now)
    return entered_at(task, raw or status, now)


def stuck_text(status, blocker):
    if blocker and status != '已完成':
        return blocker
    if status == '已交回执待验收':
        return '等舰长验收'
    return ''


def task_ids(item):
    raw = item.get('tasks')
    if not isinstance(raw, list):
        return []
    return [text(one) for one in raw if text(one)]


def sort_tasks(items):
    return sorted(items, key=lambda item: (
        RANK.get(item['status'], 9),
        -(item['elapsed_seconds'] or 0),
        item['id'],
    ))


def brief(item):
    return {
        'id': item['id'],
        'title': item['title'],
        'title_en': item.get('title_en') or '',
        'status': item['status'],
        'conclusion': item['conclusion'],
    }


def copy_en(event, info, title_en='', detail_en=''):
    if title_en:
        event['title_en'] = title_en
    if detail_en:
        event['detail_en'] = detail_en
    blob = (info or {}).get('text_en') if isinstance(info, dict) else None
    if blob:
        event['preview_en'] = preview_text(blob)


def make_event(**kwargs):
    event = {
        'id': '',
        'at': None,
        'direction': 'out',
        'kind': '',
        'who': '',
        'ref': '',
        'title': '',
        'conclusion': '',
        'detail': '',
        'path': '',
        'preview': '',
        'file_missing': False,
    }
    event.update(kwargs)
    return event


def fill_doc(event, root, cache, values):
    remembered = ''
    for value in values:
        if not text(value):
            continue
        info = cached_head(root, cache, value)
        if info['text'] is not None:
            event['path'] = info['path']
            event['preview'] = preview_text(info['text'])
            event['file_missing'] = False
            return info
        if info['path'] and not remembered:
            remembered = info['path']
    event['path'] = remembered
    event['preview'] = ''
    event['file_missing'] = True
    return None


def build_views(tasks, root, cache, now, demo=False):
    views = []
    for task in tasks:
        if not isinstance(task, dict):
            continue
        tid = text(task.get('id'))
        if not tid:
            continue
        raw = text(task.get('status'))
        blocker = text(task.get('blocker'))
        receipt = cached_head(root, cache, task.get('receipt'))
        conclusion = conclusion_of(receipt['text']) if receipt['text'] is not None else ''
        receipt_at = doc_clock(receipt, now, demo) if conclusion else None
        status = display_status(raw, conclusion, blocker)
        stuck = stuck_text(status, blocker)
        views.append({
            'id': tid,
            'title': text(task.get('title')),
            'title_en': text(task.get('title_en')),
            'owner': text(task.get('owner')) or '未指定',
            'status': status,
            'raw': raw,
            'conclusion': conclusion,
            'elapsed_seconds': elapsed(status_since(task, status, raw, receipt_at, now), now),
            'stuck_on': stuck,
            'stuck_on_en': text(task.get('blocker_en')) if stuck and stuck == blocker else '',
            'note': text(task.get('note')),
            'note_en': text(task.get('note_en')),
            'task': task,
        })
    return views


def build_questions(items, now, path_name):
    pending = []
    done = []
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        qid = text(item.get('qid')) or ('ask-%s' % (index + 1))
        answer = text(item.get('answer'))
        unanswered = not answer
        body_parts = [text(item.get('question')), text(item.get('detail')), text(item.get('recommend'))]
        en_parts = [text(item.get('question_en')), text(item.get('detail_en')), text(item.get('recommend_en'))]
        asked = parse_stamp(item.get('asked_at'), now)
        row = {
            'qid': qid,
            'question': text(item.get('question')),
            'question_en': text(item.get('question_en')),
            'body': '\n'.join(part for part in body_parts if part),
            'body_en': '\n'.join(part for part in en_parts if part),
            'who': text(item.get('who')) or 'Owner',
            'tasks': task_ids(item),
            'answer': answer,
            'unanswered': unanswered,
            'elapsed_seconds': elapsed(asked, now) if unanswered else None,
            'path': path_name,
            '_asked': asked if asked is not None else 0,
            '_answered': parse_stamp(item.get('answered_at'), now) or 0,
            '_len': len(task_ids(item)),
        }
        (pending if unanswered else done).append(row)
    pending.sort(key=lambda row: (-row['_len'], row['_asked'], row['qid']))
    done.sort(key=lambda row: (-row['_answered'], row['qid']))
    return pending + done


def remaining_questions(rows, root):
    try:
        answers, _ = matters.owner_state(Path(root) / "matters")
    except (OSError, ValueError, KeyError, TypeError):
        # build_board reports the journal error in matters. Keep the rest of the
        # board and its terminal questions available while the journal is repaired.
        return rows
    # Journal-backed matter ids carry a display prefix. Terminal/activator ids do not.
    return [row for row in rows if not row.get("unanswered", True)
            or row["qid"].removeprefix("matter:") not in answers]


def merge_terminal_questions(bank, terminal, now):
    if not terminal:
        return bank
    waiting = [q for q in bank if q['unanswered']]
    for row in terminal:
        try:
            asked = datetime.fromisoformat(row['asked_at'].replace('Z', '+00:00')).timestamp()
        except (KeyError, TypeError, AttributeError, ValueError, OverflowError, OSError):
            asked = None
        waiting.append(dict(row, elapsed_seconds=elapsed(asked, now)))
    waiting.sort(key=lambda q: (-len(q['tasks']), -(q.get('elapsed_seconds') or 0)))
    return waiting + [q for q in bank if not q['unanswered']]


def public_question(row):
    return {
        'source': 'activator',
        'qid': row['qid'],
        'question': row['question'],
        'question_en': row.get('question_en') or '',
        'body': row['body'],
        'body_en': row.get('body_en') or '',
        'who': row['who'],
        'tasks': row['tasks'],
        'answer': row['answer'],
        'unanswered': row['unanswered'],
        'elapsed_seconds': row['elapsed_seconds'],
        'path': row['path'],
    }


def person_from(role, primary, others, marks, pending_questions=None):
    person = {
        'role': role,
        'task_id': primary['id'] if primary else '',
        'task_title': primary['title'] if primary else '',
        'task_title_en': (primary.get('title_en') or '') if primary else '',
        'status': primary['status'] if primary else '待开工',
        'elapsed_seconds': primary['elapsed_seconds'] if primary else None,
        'stuck_on': primary['stuck_on'] if primary else '',
        'stuck_on_en': (primary.get('stuck_on_en') or '') if primary else '',
        'note': primary['note'] if primary else '',
        'note_en': (primary.get('note_en') or '') if primary else '',
        'conclusion': primary['conclusion'] if primary else '',
        'watermark': (marks or {}).get(canon_role(role)),
        'others': [brief(item) for item in others],
    }
    if pending_questions is not None:
        person['pending_questions'] = pending_questions
    return person


def build_captain(views, questions, marks):
    """舰长卡只留两笔数和单号，不把舰员的明细再抄一遍。"""
    awaiting = sorted(item['id'] for item in views if item['status'] == '已交回执待验收')
    pending_ids = [row['qid'] for row in questions if row['unanswered']]
    return {
        'role': '舰长',
        'watermark': (marks or {}).get('舰长'),
        'awaiting_ids': awaiting,
        'pending_questions': len(pending_ids),
        'pending_question_ids': pending_ids,
    }


def build_people(views, questions, marks):
    captain = build_captain(views, questions, marks)
    groups = {}
    for item in views:
        groups.setdefault(item['owner'], []).append(item)

    def crew_key(name):
        if name in CREW_ORDER:
            return (0, CREW_ORDER.index(name), name)
        return (1, 0, name)

    crew = []
    for name in sorted(groups, key=crew_key):
        ordered = sort_tasks(groups[name])
        crew.append(person_from(name, ordered[0], ordered[1:], marks))
    return captain, crew


def build_exchanges(tasks, questions, root, cache, now, path_name, demo=False):
    events = []
    for task in tasks:
        if not isinstance(task, dict):
            continue
        tid = text(task.get('id'))
        if not tid:
            continue
        title = text(task.get('title'))
        title_en = text(task.get('title_en'))
        owner = text(task.get('owner')) or '未指定'
        raw = text(task.get('status'))
        dispatch = make_event(
            id='dispatch:' + tid, direction='out', kind='dispatch', who=owner,
            ref=tid, title=title,
        )
        info = fill_doc(dispatch, root, cache, [task.get('book')])
        dispatch['at'] = doc_clock(info, now, demo) or parse_stamp(task.get('created'), now) or entered_at(task, '待开工', now)
        copy_en(dispatch, info, title_en)
        events.append(dispatch)

        receipt = cached_head(root, cache, task.get('receipt'))
        if receipt['text'] is not None:
            handed = make_event(
                id='receipt:' + tid, at=doc_clock(receipt, now, demo), direction='in', kind='receipt',
                who=owner, ref=tid, title=title, conclusion=conclusion_of(receipt['text']),
                path=receipt['path'], preview=preview_text(receipt['text']), file_missing=False,
            )
            copy_en(handed, receipt, title_en)
            events.append(handed)

        if raw == '已完成':
            detail = text(task.get('evidence')) or text(task.get('note')) or history_note(task, '已完成')
            detail_en = text(task.get('evidence_en')) or text(task.get('note_en'))
            accepted = make_event(
                id='acceptance:' + tid, direction='out', kind='acceptance', who=owner,
                ref=tid, title=title, detail=detail,
                at=parse_stamp(task.get('updated'), now) or entered_at(task, '已完成', now),
            )
            accepted_doc = fill_doc(accepted, root, cache, [task.get('receipt'), task.get('book')])
            copy_en(accepted, accepted_doc, title_en, detail_en)
            events.append(accepted)

    for row in questions:
        asked = make_event(
            id='question:' + row['qid'], at=row.get('_asked') or None,
            direction='out', kind='question', who=row['who'], ref=row['qid'],
            detail=row['body'], path=path_name,
        )
        copy_en(asked, None, detail_en=row.get('body_en') or '')
        events.append(asked)
        if not row['unanswered']:
            events.append(make_event(
                id='answer:' + row['qid'], at=row.get('_answered') or None,
                direction='in', kind='answer', who=row['who'], ref=row['qid'],
                detail=row['answer'], path=path_name,
            ))
    events.sort(key=lambda item: (item['at'] is None, -(item['at'] or 0), item['id']))
    return events


def _parse_chat_chunk(chunk, start_index, now):
    rows = []
    next_index = start_index
    for raw_line in io.StringIO(chunk):
        idx = next_index
        next_index += 1
        stripped = raw_line.strip()
        if not stripped:
            continue
        try:
            item = json.loads(stripped)
        except (json.JSONDecodeError, TypeError, ValueError):
            continue
        if not isinstance(item, dict):
            continue
        # A streaming snapshot is the same reply still being typed. Keep a finished
        # line and an interrupted line; drop only a row that is still streaming.
        if item.get('streaming') is True and item.get('interrupted') is not True:
            continue
        ts_val = text(item.get('ts'))
        entry = {
            'ts': ts_val,
            'from': text(item.get('from')),
            'to': text(item.get('to')),
            'text': str(item.get('text')) if item.get('text') is not None else '',
        }
        if (item.get('from') == '负责人' and isinstance(item.get('deliveryId'), str)
                and isinstance(item.get('recipientKey'), str) and item['recipientKey']):
            entry.update(deliveryId=item['deliveryId'], recipientKey=item['recipientKey'])
        if text(item.get('text_en')):
            entry['text_en'] = str(item.get('text_en'))
        stamp = parse_stamp(ts_val, now)
        sort_key = (0, stamp, ts_val, idx) if stamp is not None else (1, 0.0, ts_val, idx)
        rows.append((sort_key, entry))
    return rows, next_index


def _ordered_chat_entries(path_str, sig, now):
    local_dt = local_now(now)
    day_key = (local_dt.year, local_dt.month, local_dt.day, local_dt.utcoffset())
    path_key = os.path.realpath(path_str)
    with _CHAT_LOCK:
        cached = _CHAT_CACHE.get(path_key)
        if cached is not None and cached['sig'] == sig and cached['day_key'] == day_key:
            return cached['ordered'], cached['owners']
        if (cached is not None and cached['sig'][0] == sig[0] and cached['sig'][1] == sig[1]
                and sig[2] > cached['sig'][2] and cached['day_key'] == day_key and cached['ended_nl']):
            old_size = cached['sig'][2]
            hasher = hashlib.blake2s()
            delta_bytes = None
            try:
                with open(path_str, 'rb') as handle:
                    remaining = old_size
                    while remaining > 0:
                        piece = handle.read(min(65536, remaining))
                        if not piece:
                            break
                        hasher.update(piece)
                        remaining -= len(piece)
                    if remaining == 0 and hasher.digest() == cached['prefix_digest']:
                        delta_bytes = handle.read()
            except OSError:
                return None, None
            if delta_bytes is not None:
                hasher.update(delta_bytes)
                new_rows, next_index = _parse_chat_chunk(
                    delta_bytes.decode('utf-8', errors='replace'), cached['next_index'], now)
                parsed_rows = list(cached['parsed_rows'])
                parsed_rows.extend(new_rows)
                parsed_rows.sort(key=lambda pair: pair[0])
                ordered = tuple(pair[1] for pair in parsed_rows)
                owners = {k: set(v) for k, v in cached['owners'].items()}
                for _, entry in new_rows:
                    if isinstance(entry.get('deliveryId'), str) and isinstance(entry.get('recipientKey'), str):
                        owners.setdefault(entry['deliveryId'], set()).add(entry['recipientKey'])
                _CHAT_CACHE[path_key] = {
                    'sig': sig,
                    'day_key': day_key,
                    'prefix_digest': hasher.digest(),
                    'ended_nl': delta_bytes.endswith(b'\n'),
                    'next_index': next_index,
                    'parsed_rows': parsed_rows,
                    'ordered': ordered,
                    'owners': owners,
                }
                return ordered, owners
    try:
        with open(path_str, 'rb') as handle:
            raw_bytes = handle.read()
    except OSError:
        return None, None
    parsed_rows, next_index = _parse_chat_chunk(
        raw_bytes.decode('utf-8-sig', errors='replace'), 0, now)
    parsed_rows.sort(key=lambda pair: pair[0])
    ordered = tuple(pair[1] for pair in parsed_rows)
    owners = {}
    for entry in ordered:
        if isinstance(entry.get('deliveryId'), str) and isinstance(entry.get('recipientKey'), str):
            owners.setdefault(entry['deliveryId'], set()).add(entry['recipientKey'])
    with _CHAT_LOCK:
        if len(_CHAT_CACHE) >= 16 and path_key not in _CHAT_CACHE:
            _CHAT_CACHE.pop(next(iter(_CHAT_CACHE)), None)
        _CHAT_CACHE[path_key] = {
            'sig': sig,
            'day_key': day_key,
            'prefix_digest': hashlib.blake2s(raw_bytes).digest(),
            'ended_nl': raw_bytes.endswith(b'\n'),
            'next_index': next_index,
            'parsed_rows': parsed_rows,
            'ordered': ordered,
            'owners': owners,
        }
    return ordered, owners


def _roster_path(path, root, entry):
    if not path:
        return None
    env = dict(os.environ, FLEET_HOME=os.fspath(root)) if root else None
    return isolation_guard.roster_path(path, entry, env)


def load_chat(path, limit=200, root=None, roster=None, *, roster_root=None):
    if not path or limit <= 0:
        return []
    try:
        path_str = os.fspath(path)
    except TypeError:
        return []
    sig = _stat_sig(path_str)
    if sig is None:
        return []
    ordered, owners = _ordered_chat_entries(path_str, sig, time.time())
    if ordered is None:
        return []
    recent = [dict(entry) for entry in ordered[-limit:]]
    feed_by_id = None
    for entry in recent:
        ident = entry.get('deliveryId')
        if not (root and isinstance(ident, str) and _SAFE_DELIVERY_ID.fullmatch(ident)):
            continue
        key = entry['recipientKey']
        row = load_json(os.path.join(root, '.send-queue', ident + '.json')) or {}
        if row.get('id') != ident:
            row = {}
        saved_key = row.get('recipientKey')
        status = row.get('status')
        # A withdrawn remote receipt and a Codex/tmux receipt also own their status.
        withdrawn = status == 'recalled' and bool(row.get('dismissed'))
        receipt = (row.get('stage') or 'attempts' in row) and row.get('source') == 'client' and saved_key == key
        if row.get('local') or withdrawn or receipt or (row.get('cli') == 'codex' and row.get('backend') == 'tmux'):
            if not saved_key and row.get('local'):
                # Older local receipts saved their terminal address instead of the roster key.
                if row.get('target'):
                    if roster is None:
                        table_path = _roster_path(Path(root) / 'fleet-table.json', roster_root or root, 'board.load_chat')
                        roster = load_json(table_path) or {}
                    member = roster.get(key) if isinstance(roster, dict) else None
                    if isinstance(member, dict) and member.get('backend') == row.get('backend'):
                        address = member.get('iterm') if row['backend'] == 'iterm' else member.get('session') or key
                        if address == row['target']:
                            saved_key = key
                elif owners.get(ident) == {key}:
                    saved_key = key
            if saved_key != key:
                continue
            delivery = row
        else:
            if saved_key and saved_key != key:
                continue
            if feed_by_id is None:
                import send_feed
                feed_by_id = {event['id']: event for event in send_feed.feed(root, '0')['events']}
            event = feed_by_id.get(ident)
            if event is None or event.get('source') != 'client':
                continue
            recipient = event.get('to')
            if (recipient and recipient != key) or (not recipient and owners.get(ident) != {key}):
                continue
            status = event.get('status')
            delivery = event
        if status in ('deferred', 'submitting', 'queued', 'delivered', 'recalled', 'unconfirmed', 'failed'):
            entry['deliveryStatus'] = {'deferred': 'pending-local', 'submitting': 'pending-local',
                                       'failed': 'queue-failed'}.get(status, status)
            for field, output in (('stage', 'deliveryStage'), ('evidence', 'deliveryEvidence'),
                                  ('queue', 'deliveryQueue')):
                if field in delivery:
                    entry[output] = delivery[field]
    return recent


def stored_handoff_percent(value):
    if type(value) is not int or value < 10 or value > 95:
        return None
    return value


def _roster_family(command):
    module = getattr(_roster_family, "module", None)
    if module is None:
        path = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "fleet_roster.py"))
        spec = importlib.util.spec_from_file_location("fleet_roster_family", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _roster_family.module = module
    return module.launch_family(command)


def _live_vendor():
    # The one place that spells a model word. server.py already keeps scripts/ on the path for the sessions package.
    module = getattr(_live_vendor, "module", None)
    if module is None:
        from sessions import live_vendor
        module = _live_vendor.module = live_vendor
    return module


def roster_model(row, vendor):
    """The roster's model only as its own vendor spells it; a vendor without a spelling passes nothing."""
    return _live_vendor().roster_model(vendor, row.get("model"))


@lru_cache(maxsize=32)
def _terminal_members_version(path_str, sig):
    table = _read_json_version(path_str, sig) or {}
    members = []
    for key, row in table.items():
        if not key or key.startswith("_") or not isinstance(row, dict) or row.get("import_token"):
            continue
        backend = row.get("backend") or ("iterm" if row.get("iterm") else None)
        if backend not in ("tmux", "iterm") and not str(row.get("backend")).endswith("-desktop"):
            continue
        role = row.get("role") or ("captain" if key == "captain" else "crew")
        item = {
            "key": key,
            "name": text(row.get("name")) or key,
            "role": role,
            "captain": row.get("captain"),
            "backend": backend,
        }
        if str(row.get("backend")).endswith("-desktop"):
            location = row.get("execution_location")
            item["execution_location"] = location if location in ("cloud", "local") else "unknown"
        if role == "captain" and row.get("main") is True:
            item["main"] = True
        if isinstance(row.get("auto_handoff"), bool):
            item["auto_handoff"] = row["auto_handoff"]
        saved = row.get("vendor")
        if isinstance(saved, str) and saved.strip():
            item["vendor"] = saved
        else:
            family = _roster_family(row.get("cmd")) or _roster_family(row.get("original_cmd"))
            if family:
                item["vendor"] = family
        model = roster_model(row, item.get("vendor"))
        if model:
            item["model"] = model
        percent = stored_handoff_percent(row.get("handoff_percent"))
        if percent is not None:
            item["handoff_percent"] = percent
        members.append(item)
    return tuple(members)


def terminal_members(path):
    if not path:
        return []
    try:
        path_str = os.fspath(path)
    except TypeError:
        return []
    sig = _stat_sig(path_str)
    if sig is None:
        return []
    return [dict(item) for item in _terminal_members_version(path_str, sig)]


def _meter_inputs(member):
    """Live vendor and window already resolved by the steward. The roster label is not a vendor."""
    meter = member.get('handoff_meter') if isinstance(member, dict) else None
    if not isinstance(meter, dict):
        return None, None
    vendor = meter.get('vendor') if isinstance(meter.get('vendor'), str) and meter.get('vendor').strip() else None
    return vendor, meter.get('window')


def attach_handoff_effective(members, roster):
    """Add handoff_effective from the steward's threshold function. Leave the row unchanged
    when the vendor, table, or measured window is not enough to compute a line."""
    if not isinstance(roster, dict) or not isinstance(members, list):
        return
    try:
        from steward._handoff_io import effective_handoff
    except (ImportError, OSError):
        return
    for member in members:
        if not isinstance(member, dict):
            continue
        row = roster.get(member.get('key'))
        if not isinstance(row, dict):
            member.pop('handoff_effective', None)
            continue
        vendor, window = _meter_inputs(member)
        try:
            line = effective_handoff(row, roster, vendor=vendor, window=window)
        except (TypeError, ValueError, ArithmeticError, OSError):
            line = None
        if line is None:
            member.pop('handoff_effective', None)
        else:
            member['handoff_effective'] = line


def apply_member_live(payload, activity, live_vendors=None):
    """Attach the status found for each registered member and the agent named in its terminal.

    vendor_live/model_live come only from the member's own bound terminal (vendor_basis "live");
    everything else keeps the roster words with vendor_basis "roster". The roster itself is never written.
    The roster's model (the "model" field) is its own family's: another family in front leaves it out.
    """
    named = {"busy": "busy", "waiting": "waiting", "exited": "exited"}
    for member in payload["members"]:
        local = member.get("execution_location") not in ("cloud", "unknown")
        info = activity.get(member["key"]) if local else None
        status = info.get("status") if info else None
        member["live"] = named.get(status, "idle") if status is not None else None
        hint = info.get("hint") if info else None
        if isinstance(hint, str) and hint:
            member["live_hint"] = hint
        else:
            member.pop("live_hint", None)
        if info and info.get("binding_error"):
            member["live"] = None
            member["binding_error"] = info["binding_error"]
        stamp = info.get("since") if info else None
        member["live_since"] = stamp if type(stamp) is int else None
        if info and info.get("basis") == "screen":
            member["live_basis"] = "screen"
        else:
            member.pop("live_basis", None)
        found = ((live_vendors or {}).get(member["key"]) if local else None) or {}
        running = found.get("vendor_live")
        model = found.get("model_live")
        member["vendor_live"] = running if found.get("vendor_basis") == "live" and isinstance(running, str) else ""
        member["model_live"] = model if member["vendor_live"] and isinstance(model, str) else ""
        member["vendor_basis"] = "live" if member["vendor_live"] else "roster"
        roster = _live_vendor().roster_family(member.get("vendor"), member.get("model"))
        if member["vendor_live"] and member["vendor_live"].casefold() != roster.casefold():
            member.pop("model", None)


def build_board(root, activator, snapshot, steward, now=None, demo=False, chat=None, fleet_table=None,
                universal_steward=None, *, roster_root=None):
    now = time.time() if now is None else float(now)
    data = load_json(activator)
    present = data is not None
    tasks = data.get('tasks') if present else []
    decisions = data.get('decisions') if present else []
    if not isinstance(tasks, list):
        tasks = []
    if not isinstance(decisions, list):
        decisions = []
    cache = {}
    path_name = activator_name(activator, root) if present else ''
    views = build_views(tasks, root, cache, now, demo) if present else []
    questions = build_questions(decisions, now, path_name) if present else []
    captain, crew = build_people(views, questions, merged_watermarks(steward, universal_steward)) if present else (None, [])
    exchanges = build_exchanges(tasks, questions, root, cache, now, path_name, demo) if present else []
    if chat is not None:
        chat_path = chat
    elif demo:
        chat_path = os.path.join(root, 'owner-chat.jsonl') if root else None
    else:
        override = None
        if root and fleet_paths.fleet_root() and fleet_paths.same_dir(root, fleet_paths.fleet_root()):
            override = fleet_paths.own_override(os.environ.get('FLEET_OWNER_CHAT'), root)
        chat_path = os.path.join(root, 'owner-chat.jsonl') if root else None
        if override:
            chat_path = fleet_paths.readable('FLEET_OWNER_CHAT', override, chat_path)
    # None requests the default. The server passes an empty path when its roster guard refuses.
    candidate = os.path.join(root, 'fleet-table.json') if fleet_table is None and root else fleet_table
    table_path = _roster_path(candidate, roster_root or root, 'board.build_board')
    roster = load_json(table_path) if table_path else None
    team_percent = stored_handoff_percent(roster.get('_handoff_percent')) if isinstance(roster, dict) else None
    payload = {
        'activator_present': present,
        'members': terminal_members(table_path) if table_path else [],
        'captain': captain,
        'crew': crew,
        'questions': [public_question(row) for row in questions],
        'exchanges': exchanges,
        'windows': load_windows(snapshot),
        'chat': load_chat(chat_path, root=root, roster=roster if table_path else {}, roster_root=roster_root),
    }
    try:
        model = matters.snapshot(root, roster or {}, now, demo)
        payload['matters'] = model
        # Activator and imported questions may refer to the same legacy id.
        linked = {q.get('legacyId') for q in model['questions'] if q.get('legacyId')}
        payload['questions'] = [q for q in payload['questions'] if q['qid'] not in linked]
        payload['questions'].extend(matters.island(q) for q in model['questions'] if not q.get('answer'))
    except (OSError, ValueError, KeyError, TypeError):
        payload['matters'] = {'error': '事项记录暂时读不了，请检查舰队目录'}
    if team_percent is not None:
        payload['handoff_percent'] = team_percent
    attach_handoff_effective(payload['members'], roster if isinstance(roster, dict) else None)
    return payload
