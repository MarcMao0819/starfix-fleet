"""Read the owner-room view of the append-only local journal."""
from bisect import bisect_left
from datetime import datetime
from functools import lru_cache
import json
import os
from pathlib import Path
import shlex
import stat
import sys
from threading import Lock
from urllib.parse import parse_qs

import board
from send_feed import stage_fields
from relay.owner_room import DELIVERY_ID, MEMBER_KEY, ROOM_ID, enabled_members

LOG = '/api/owner-room/log'
FILE = '/api/owner-room/file'
ROUTES = (LOG, FILE)
MAX_IMAGE_BYTES = 10 * 1024 * 1024
IMAGE_EXTENSIONS = {'.png', '.jpg', '.jpeg', '.gif', '.webp'}
OWNER_STATES = {'delivered', 'queued', 'unconfirmed', 'failed', 'recalled'}
QUEUE_STATES = {'delivered': 'delivered', 'queued': 'queued', 'unconfirmed': 'unconfirmed',
                'recalled': 'recalled', 'failed': 'queue-failed',
                'deferred': 'pending-local', 'submitting': 'pending-local'}


def wall_time(value):
    if isinstance(value, str) and len(value) == 19 and value[10] == ' ':
        try:
            return datetime.fromisoformat(value).astimezone().isoformat()
        except (ValueError, OSError, OverflowError):
            pass
    return None


def row_at(raw, rev):
    try:
        item = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    if not isinstance(item, dict) or item.get('room') is not True or not isinstance(item.get('text'), str):
        return None
    if item.get('from') == '负责人' and item.get('recipientKey') is not None:
        role, key, ident = 'owner', item['recipientKey'], item.get('deliveryId')
    elif item.get('to') == '负责人':
        role, key, ident = 'member', item.get('from_key'), item.get('id')
    else:
        return None
    valid_id = DELIVERY_ID if role == 'owner' else ROOM_ID
    if not (isinstance(key, str) and MEMBER_KEY.fullmatch(key)
            and isinstance(ident, str) and valid_id.fullmatch(ident)):
        return None
    state = item.get('deliveryState')
    re = item.get('re')
    attachments = item.get('files')
    streaming = item.get('streaming') is True if role == 'member' else False
    interrupted = item.get('interrupted') is True if role == 'member' else False
    row = {'id': ident, 'rev': rev, 'at': wall_time(item.get('ts')), 'from': role,
           'from_key': key if role == 'member' else None, 'text': item['text'],
           're': re if role == 'member' and isinstance(re, str) else None,
           'files': attachments if role == 'member' and isinstance(attachments, list) else [],
           'delivery': {'id': ident, 'state': state if isinstance(state, str) and state in OWNER_STATES
                        else None, 'reason': None} if role == 'owner' else None}
    if interrupted:
        row['streaming'] = False
        row['interrupted'] = True
    elif streaming:
        row['streaming'] = True
    return key, row


def clock():
    """Wall clock for the 90s stream fallback. Tests replace this instead of sleeping."""
    return datetime.now().astimezone()


def shown_member(row, now):
    """Return a stale streaming row as interrupted. The stored row and the file stay as written."""
    if row.get('streaming') is not True:
        return row
    at = row.get('at')
    if not isinstance(at, str):
        return row
    try:
        stamped = datetime.fromisoformat(at)
    except ValueError:
        return row
    if stamped.tzinfo is None:
        stamped = stamped.replace(tzinfo=now.tzinfo)
    if (now - stamped).total_seconds() > 90:
        return dict(row, streaming=False, interrupted=True)
    return row


class Room:
    def __init__(self):
        self.rows = []
        self.by_id = {}
        self.files_by_id = {}
        self.waiting_start = 0

    def append(self, row):
        if row['from'] == 'member':
            ident = row['id']
            previous = self.by_id.get(ident)
            caught_up = True
            if previous is not None:
                started_rev = previous.get('started_rev', previous['rev'])
                row = dict(row, started_rev=started_rev)
                old_rev = previous['rev']
                idx = bisect_left(self.rows, (old_rev,))
                if idx < len(self.rows) and self.rows[idx][0] == old_rev and self.rows[idx][1]['id'] == ident:
                    del self.rows[idx]
                    if idx < self.waiting_start:
                        self.waiting_start -= 1
                caught_up = self.waiting_start >= len(self.rows)
            self.by_id[ident] = row
            self.rows.append((row['rev'], row))
            if previous is None or caught_up:
                self.waiting_start = len(self.rows)
            if row['files']:
                self.files_by_id[ident] = row['files']
        else:
            self.rows.append((row['rev'], row))


class Journal:
    def __init__(self, home):
        self.path = home / 'owner-chat.jsonl'
        self.lock = Lock()
        self.version = None
        self.rooms = {}
        self.stream_state = {}
        self.partial = b''
        self.previous_size = None
        self.current_cursors = {}

    @property
    def size(self):
        return self.version[2] if self.version else 0

    def refresh(self):
        sig = board._stat_sig(self.path)
        if sig == self.version:
            return
        if sig is None:
            self.replace(None)
            return
        try:
            with open(self.path, 'rb', opener=lambda path, flags: os.open(path, flags | os.O_NONBLOCK)) as handle:
                info = os.fstat(handle.fileno())
                if not stat.S_ISREG(info.st_mode):
                    return
                version = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)
                if version == self.version:
                    return
                growing = (self.version is not None and version[:2] == self.version[:2]
                           and version[2] > self.size)
                offset = self.size if growing else 0
                handle.seek(offset)
                delta = handle.read(info.st_size - offset)
        except OSError:
            return

        if not growing:
            self.replace(version)
        position = offset - len(self.partial)
        complete = (self.partial + delta).split(b'\n')
        self.partial = complete.pop()
        for raw in complete:
            position += len(raw) + 1
            parsed = row_at(raw, position)
            if parsed is not None:
                key, row = parsed
                if row['from'] == 'member' and not self.accept_member(key, row):
                    continue
                if key not in self.rooms:
                    self.rooms[key] = Room()
                self.rooms[key].append(row)
        self.version = (*version[:2], offset + len(delta), version[3])

    def replace(self, version):
        if self.version is not None:
            self.previous_size = max(self.previous_size or 0, self.size)
            self.current_cursors.clear()
        self.version = version
        self.rooms.clear()
        self.stream_state.clear()
        self.partial = b''

    def page(self, key, since):
        with self.lock:
            self.refresh()
            reset = since is not None and since > self.size
            if self.previous_size is not None:
                issued = self.current_cursors.get(key)
                if since is not None and (issued is None or (0 < since <= self.previous_size and since not in issued)):
                    reset = True
                issued = self.current_cursors.setdefault(key, set())
                if self.size <= self.previous_size:
                    issued.add(self.size)
            room = self.rooms.get(key)
            if room is None:
                return self.size, reset, [], []
            start = -200 if since is None or reset else bisect_left(room.rows, (since + 1,))
            # Rows only grow. A request keeps its original end even if another request reads an append.
            waiting = (room.rows[index] for index in range(room.waiting_start, len(room.rows)))
            return self.size, reset, room.rows[start:], waiting

    def accept_member(self, key, row):
        """Same id stays with its first member. A finished line cannot be replaced; an interrupted one can."""
        ident = row['id']
        finalized = row.get('streaming') is not True and row.get('interrupted') is not True
        state = self.stream_state.get(ident)
        if state is None:
            self.stream_state[ident] = {'key': key, 'open': not finalized}
            return True
        if state['key'] != key or not state['open']:
            return False
        if finalized:
            state['open'] = False
        return True

    def file(self, key, ident, index):
        with self.lock:
            self.refresh()
            room = self.rooms.get(key)
            files = room.files_by_id.get(ident, []) if room else []
            return file_entry(files[index], index) if index < len(files) else None


@lru_cache(maxsize=16)
def journal(home):
    return Journal(home)


def file_entry(item, index):
    if not isinstance(item, dict):
        return None
    name, path = item.get('name'), item.get('path')
    if not (isinstance(name, str) and isinstance(path, str) and os.path.isabs(path) and '\0' not in path):
        return None
    ext = os.path.splitext(name)[1].lower()
    kind = 'image' if ext in IMAGE_EXTENSIONS else 'html' if ext in ('.html', '.htm') else 'other'
    return {'i': index, 'name': name, 'path': path, 'kind': kind, 'ok': os.path.isfile(path)}


def delivery(home, key, member, row):
    initial = row['delivery']
    ident = initial['id']
    receipt = board.load_json(home / '.send-queue' / (ident + '.json')) or {}
    status = receipt.get('status')
    recipient = receipt.get('recipientKey')
    backend = receipt.get('backend')
    if not recipient and receipt.get('local') and receipt.get('target') and member.get('backend') == backend:
        address = member.get('iterm') if backend == 'iterm' else member.get('session') or key
        if address == receipt['target']:
            recipient = key
    if receipt.get('id') == ident and recipient == key and isinstance(status, str) and status in QUEUE_STATES:
        reason = receipt.get('reason')
        return {'id': ident, 'state': QUEUE_STATES[status],
                'reason': reason if isinstance(reason, str) else None, **stage_fields(receipt)}
    return initial


def room_members(handler):
    root = (handler.paths or {}).get('root')
    if (not root or handler.demo_read_only() or not handler.app_host()
            or os.environ.get('FLEET_HOST_SEND') == '1' or not handler.local_host()):
        return {}
    return enabled_members(root)


def attach_capabilities(handler, members):
    enabled = room_members(handler)
    for row in members:
        if row['key'] in enabled:
            row['capabilities'] = ['owner_room']


def log_page(home, key, member, since):
    page = dict(enabled=member is not None, member_key=key, member_name=None, rev=0,
                reset=False, waiting_since=None, reply_template=None, rows=[])
    if member is None:
        return page
    revision, reset, rows, waiting = journal(home).page(key, since)
    deliveries = {}

    def current(row):
        ident = row['id']
        if ident not in deliveries:
            deliveries[ident] = delivery(home, key, member, row)
        return deliveries[ident]

    for _, row in waiting:
        if row['from'] == 'owner' and row['at'] and current(row)['state'] not in ('failed', 'queue-failed', 'recalled'):
            page['waiting_since'] = row['at']
            break
    command = shlex.join([os.path.abspath(sys.executable),
                          str(Path(__file__).absolute().parents[1] / 'relay' / 'local-say.py'),
                          '--room', '--home', str(home), '--from', key, '-'])
    page.update(member_name=member.get('name', key), rev=revision, reset=reset,
                reply_template=command + ' --re {re}')
    now = clock()
    for _, row in rows:
        if row['from'] == 'member':
            row = shown_member(row, now)
        files = [entry for index, item in enumerate(row['files']) if (entry := file_entry(item, index))]
        page['rows'].append(dict(row, files=files, delivery=current(row) if row['from'] == 'owner' else None))
    return page


def open_real_file(path):
    """Open the recorded absolute path without traversing a symlink in any component."""
    canonical = os.path.realpath(path)
    if canonical != path or not stat.S_ISREG(os.lstat(path).st_mode):
        raise FileNotFoundError(path)
    directories = Path(path).parts
    directory_fd = os.open('/', os.O_RDONLY | os.O_DIRECTORY)
    try:
        for name in directories[1:-1]:
            next_fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory_fd)
            os.close(directory_fd)
            directory_fd = next_fd
        fd = os.open(directories[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory_fd)
    finally:
        os.close(directory_fd)
    return os.fdopen(fd, 'rb')


def image_type(data):
    if data.startswith(b'\x89PNG\r\n\x1a\n'):
        return 'image/png'
    if data.startswith(b'\xff\xd8\xff'):
        return 'image/jpeg'
    if data.startswith((b'GIF87a', b'GIF89a')):
        return 'image/gif'
    if data[:4] == b'RIFF' and data[8:12] == b'WEBP':
        return 'image/webp'
    return None


def image_response(item):
    if item is None or item['kind'] != 'image':
        return 404, None, None
    try:
        with open_real_file(item['path']) as handle:
            info = os.fstat(handle.fileno())
            current = os.lstat(item['path'])
            if (not stat.S_ISREG(info.st_mode) or not os.path.samestat(info, current)
                    or os.path.realpath(item['path']) != item['path']):
                return 404, None, None
            if info.st_size > MAX_IMAGE_BYTES:
                return 413, None, None
            data = handle.read(MAX_IMAGE_BYTES + 1)
    except (OSError, ValueError):
        return 404, None, None
    if len(data) > MAX_IMAGE_BYTES:
        return 413, None, None
    content_type = image_type(data)
    return (200, content_type, data) if content_type else (415, None, None)


def nonnegative(value):
    return value.isascii() and value.isdigit() and len(value) <= 20


def serve(handler, url):
    if not handler.local_owner():
        return handler.send_error(403)
    params = parse_qs(url.query, keep_blank_values=True)
    is_log = url.path == LOG
    fields = {'member', 'since'} if is_log else {'member', 'id', 'i'}
    if set(params) - fields or any(len(values) != 1 for values in params.values()):
        return handler._send_json_body({'error': 'invalid_request'}, 400)
    key = params.get('member', [''])[0]
    cursor = params.get('since' if is_log else 'i', [None])[0]
    ident = params.get('id', [''])[0]
    if (not MEMBER_KEY.fullmatch(key) or (cursor is not None and not nonnegative(cursor))
            or (not is_log and (cursor is None or not DELIVERY_ID.fullmatch(ident)))):
        return handler._send_json_body({'error': 'invalid_request'}, 400)
    member = room_members(handler).get(key)
    home = Path(handler.paths['root']).absolute()
    if is_log:
        return handler._send_json_body(log_page(home, key, member, int(cursor) if cursor is not None else None))
    item = journal(home).file(key, ident, int(cursor)) if member is not None else None
    status, content_type, data = image_response(item)
    return handler._send(status, content_type, data) if status == 200 else handler.send_error(status)
