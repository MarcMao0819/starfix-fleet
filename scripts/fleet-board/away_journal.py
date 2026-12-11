# -*- coding: utf-8 -*-
"""The board's answer protocol in Python, for the away card thread.

``answer_lock`` is the per-question lock ``matters/.answer-locks/<sha256(id)>``, ``owner_update`` is
``MatterJournal.update`` (one flock on ``matters/owner.jsonl``) and ``file_copy`` is ``AnswerCopy.append``, so a card
answer and a board answer queue on the same files.
"""
import fcntl
import hashlib
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ZONE = ZoneInfo('Asia/Singapore')
COPY_LABEL = {'delivered': '送到', 'queued': '排队', 'failed': '失败', 'unconfirmed': '送达未确认'}


def utc_stamp(now):
    return datetime.fromtimestamp(now, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def answer_lock(root, qid):
    """The board's per-question answer lock, taken without waiting; None while another writer holds it."""
    folder = Path(root, 'matters', '.answer-locks')
    folder.mkdir(parents=True, exist_ok=True)
    fd = os.open(folder / hashlib.sha256(qid.encode()).hexdigest(),
                 os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return None
    return fd


def lock_until(handle, deadline):
    """Exclusive flock. Without a deadline wait as long as it takes; with one (a ``time.monotonic()`` value) retry
    without blocking and raise TimeoutError once it passes."""
    if deadline is None:
        fcntl.flock(handle, fcntl.LOCK_EX)
        return
    while True:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            if time.monotonic() >= deadline:
                raise TimeoutError('the journal stayed locked past the deadline')
            time.sleep(0.05)


def owner_update(root, make, now, deadline=None):
    """``MatterJournal.update`` in Python: one flock on ``owner.jsonl``, strict rows, at most one appended row.

    ``make(rows)`` returns the row to append (``at`` is added here) or None to append nothing. Returns the rows read.
    With ``deadline`` the journal lock is not waited for past it (see ``lock_until``).
    """
    folder = Path(root, 'matters')
    folder.mkdir(parents=True, exist_ok=True)
    fd = os.open(folder / 'owner.jsonl', os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    with os.fdopen(fd, 'r+b') as handle:
        lock_until(handle, deadline)
        try:
            handle.seek(0)
            data = handle.read()
            if data and not data.endswith(b'\n'):
                raise ValueError('owner journal ends mid-line')
            rows = []
            for line in data.split(b'\n'):
                if line:
                    row = json.loads(line)
                    if not isinstance(row, dict):
                        raise ValueError('owner journal row is not an object')
                    rows.append(row)
            row = make(rows)
            if row is not None:
                row['at'] = utc_stamp(now)
                handle.write(json.dumps(row, ensure_ascii=False, separators=(',', ':')).encode() + b'\n')
                handle.flush()
                os.fsync(handle.fileno())
            return rows
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def decision(rows, qid):
    found = None
    for row in rows:
        if row.get('id') == qid and row.get('kind') in ('answer', 'dismiss'):
            found = row
    return found


def file_copy(root, at, copy_id, name, key, question, answer, outcome):
    """``AnswerCopy.append`` in Python. The copy id marker makes a repeated call a no-op."""
    moment = datetime.fromtimestamp(at, ZONE)
    day = moment.strftime('%m%d')
    folder = Path(root, 'captain-secretary', 'inbox-cc')
    folder.mkdir(parents=True, exist_ok=True)
    fd = os.open(folder / ('FLEET-ANSWERS-%s.md' % day),
                 os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'r+b') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            marker = '<!-- %s -->\n' % copy_id
            handle.seek(0)
            existing = handle.read()
            if marker.encode() in existing:
                return
            entry = '' if existing else '# Fleet 答题抄送 · %s\n' % day
            if existing and not existing.endswith(b'\n'):
                entry += '\n'

            def line(text):
                return ' '.join(part for part in str(text).splitlines() if part)

            entry += '- %s · %s（%s）· %s → %s · %s %s' % (
                moment.strftime('%H:%M'), line(name), line(key), line(question), line(answer),
                COPY_LABEL.get(outcome, outcome), marker)
            handle.write(entry.encode())
            handle.flush()
            os.fsync(handle.fileno())
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)
