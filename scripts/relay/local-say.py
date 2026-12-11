#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""舰长向本机对话信箱追加一条回话（默认 $FLEET_HOME/owner-chat.jsonl）。"""
import argparse
import json
import os
import signal
import stat
import sys
import time
from datetime import datetime
from uuid import uuid4

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'steward'))
from _fleet_paths import fall_back, fleet_root, pick  # noqa: E402


class SayArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        sys.stderr.write('参数错误：%s\n' % message)
        sys.exit(2)


def append(path, line):
    """Create the missing directories as written (the kernel resolves any '..') and append one line."""
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, 'a', encoding='utf-8') as handle:
        handle.write(line)


def legacy_main(argv):
    fleet_home = fleet_root()
    if not fleet_home:
        sys.stderr.write('缺少环境变量 FLEET_HOME（舰队工作目录）。见 scripts/README-env.md\n')
        return 2

    parser = SayArgumentParser(description='往本机对话信箱追加一条消息')
    parser.add_argument('text', help='要写入的正文')
    parser.add_argument('--from', dest='sender', default='舰长', help='发送方显示名')
    parser.add_argument('--to', dest='recipient', default='负责人', help='接收方显示名')
    args = parser.parse_args(argv)

    chat_path = pick('FLEET_OWNER_CHAT', 'owner-chat.jsonl')
    default = os.path.join(fleet_home, 'owner-chat.jsonl')

    record = {
        'ts': datetime.now().astimezone().strftime('%Y-%m-%d %H:%M:%S'),
        'from': args.sender,
        'to': args.recipient,
        'text': args.text,
    }
    line = json.dumps(record, ensure_ascii=False) + '\n'
    try:
        append(chat_path, line)
    except OSError as error:
        if chat_path == default:
            raise
        append(fall_back('FLEET_OWNER_CHAT', default, error), line)

    print('SAID')
    return 0


class RoomArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError('参数不对，请核对回话命令')


BODY_LIMIT = 16_000  # 非端口：正文字节上限
SNAPSHOT_INTERVAL = 0.5
SNAPSHOT_BUDGET = 1024 * 1024
_STREAM_SIGNALS = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)
_EMPTY_BODY = '正文不能为空，且不能超过 16000 字节'  # 非端口：正文字节上限


def room_context(args):
    from owner_room import MEMBER_KEY, enabled_members

    if not os.path.isabs(args.home) or not os.path.isdir(args.home):
        raise ValueError('请用 --home 指定已存在的绝对目录')
    enabled = enabled_members(args.home) if MEMBER_KEY.fullmatch(args.sender) else {}
    member = enabled.get(args.sender)
    if member is None:
        raise ValueError('这个成员没开聊天室')
    return member


def room_files(args):
    """Check --re and attachments after the body, matching the pre-stream order."""
    from owner_room import DELIVERY_ID, attachment

    if args.re is not None and not DELIVERY_ID.fullmatch(args.re):
        raise ValueError('--re 不是有效的投递号')
    if len(args.file) > 10:
        raise ValueError('附件不能超过 10 个')
    return [attachment(path) for path in args.file]


def room_message_id(args, required=False):
    from owner_room import ROOM_ID

    if args.msg_id is not None and not ROOM_ID.fullmatch(args.msg_id):
        raise ValueError('--id 不是有效的聊天室消息号')
    if required and not args.msg_id:
        raise ValueError('--streaming 必须同时给出 --id')
    return args.msg_id or ('room-' + uuid4().hex)


def clip_text(text, limit=BODY_LIMIT):
    raw = text.encode('utf-8')
    if len(raw) <= limit:
        return text
    clipped = raw[:limit]
    while clipped:
        try:
            return clipped.decode('utf-8')
        except UnicodeDecodeError:
            clipped = clipped[:-1]
    return ''


def build_room_row(args, member, body, files, msg_id, *, streaming=None, interrupted=False):
    if not body.strip() or len(body.encode('utf-8')) > BODY_LIMIT:
        raise ValueError(_EMPTY_BODY)
    row = {'ts': datetime.now().astimezone().strftime('%Y-%m-%d %H:%M:%S'),
           'from': member.get('name', args.sender), 'from_key': args.sender, 'to': '负责人',
           'text': body, 'room': True, 'id': msg_id}
    if args.re is not None:
        row['re'] = args.re
    if files:
        row['files'] = files
    if interrupted:
        row['streaming'] = False
        row['interrupted'] = True
    elif streaming is not None:
        row['streaming'] = bool(streaming)
    return row


def room_line(args):
    member = room_context(args)
    body = (sys.stdin.read() if args.text == '-' else args.text).rstrip('\r\n')
    if not body.strip() or len(body.encode('utf-8')) > BODY_LIMIT:
        raise ValueError(_EMPTY_BODY)
    files = room_files(args)
    msg_id = room_message_id(args, required=args.streaming)
    streaming = True if args.streaming else (False if args.msg_id else None)
    return build_room_row(args, member, body, files, msg_id, streaming=streaming)


def append_room_row(home, row):
    data = (json.dumps(row, ensure_ascii=False) + '\n').encode('utf-8')
    fd = os.open(os.path.join(home, 'owner-chat.jsonl'),
                 os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o666)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode) or os.write(fd, data) != len(data):
            raise OSError('room journal append failed')
    finally:
        os.close(fd)
    return len(data)


class StreamSession:
    """One --stream-stdin reply. Intermediate lines are throttled; the last line is final or interrupted."""

    def __init__(self, args, member, files, msg_id, flush_interval, clock, stdin):
        self.args = args
        self.member = member
        self.files = files
        self.msg_id = msg_id
        self.home = args.home
        self.flush_interval = flush_interval
        self.clock = clock
        self.stdin = stdin
        self.chunks = []
        self.last_sent = ''
        self.last_flush = 0.0
        self.snapshot_bytes = 0
        self.sealed = False
        self.delivered = False
        self.terminal_row = None

    def raw_body(self):
        return ''.join(self.chunks).rstrip('\r\n')

    def _read_chunk(self):
        """One line of strict UTF-8. A locale must not turn a bad byte into a surrogate."""
        read_bytes = getattr(getattr(self.stdin, 'buffer', None), 'readline', None)
        if read_bytes is None:
            return self.stdin.readline()
        raw = read_bytes()
        if not raw:
            return ''
        return raw.decode('utf-8')

    def run(self):
        while True:
            try:
                chunk = self._read_chunk()
            except (OSError, UnicodeDecodeError):
                self.best_effort_interrupt()
                return None
            if chunk == '':
                try:
                    return self.finish(False)
                except OSError:
                    return None
            self.chunks.append(chunk)
            if len(self.raw_body().encode('utf-8')) > BODY_LIMIT:
                self.best_effort_interrupt()
                return None
            try:
                self.maybe_snapshot(self.clock())
            except OSError:
                self.best_effort_interrupt()
                return None

    def maybe_snapshot(self, now):
        if self.sealed or self.snapshot_bytes > SNAPSHOT_BUDGET:
            return
        body = self.raw_body()
        if not body.strip() or body == self.last_sent:
            return
        if self.last_sent and now - self.last_flush < self.flush_interval:
            return
        row = build_room_row(self.args, self.member, body, [], self.msg_id, streaming=True)
        self._block()
        try:
            if self.sealed:
                return
            size = append_room_row(self.home, row)
        finally:
            self._unblock()
        self.snapshot_bytes += size
        self.last_sent = body
        self.last_flush = now

    def finish(self, interrupted):
        """Write one terminal row. A second call is a no-op so a signal cannot add another."""
        self._block()
        try:
            if self.sealed:
                return self.terminal_row if self.delivered else None
            self.sealed = True
            raw = self.raw_body()
            overflow = len(raw.encode('utf-8')) > BODY_LIMIT
            body = clip_text(raw) if overflow else raw
            if not body.strip():
                if interrupted or overflow:
                    return None
                raise ValueError(_EMPTY_BODY)
            want_interrupted = interrupted or overflow
            row = build_room_row(self.args, self.member, body, self.files, self.msg_id,
                                 streaming=False, interrupted=want_interrupted)
            try:
                append_room_row(self.home, row)
            except OSError:
                if want_interrupted:
                    raise
                row = build_room_row(self.args, self.member, body, self.files, self.msg_id,
                                     streaming=False, interrupted=True)
                append_room_row(self.home, row)
                want_interrupted = True
            self.terminal_row = row
            self.delivered = not want_interrupted
            return None if want_interrupted else row
        finally:
            self._unblock()

    def best_effort_interrupt(self):
        try:
            self.finish(True)
        except (OSError, ValueError):
            pass

    @staticmethod
    def _block():
        signal.pthread_sigmask(signal.SIG_BLOCK, _STREAM_SIGNALS)

    @staticmethod
    def _unblock():
        signal.pthread_sigmask(signal.SIG_UNBLOCK, _STREAM_SIGNALS)


def stream_room_stdin(args, flush_interval=SNAPSHOT_INTERVAL, clock=None, stdin=None):
    if args.text != '-':
        raise ValueError('--stream-stdin 需要正文参数为 -')
    member = room_context(args)
    files = room_files(args)
    msg_id = room_message_id(args)
    session = StreamSession(args, member, files, msg_id, flush_interval,
                            clock or time.monotonic, stdin or sys.stdin)
    previous = [(sig, signal.getsignal(sig)) for sig in _STREAM_SIGNALS]

    def on_signal(signum, frame):
        try:
            session.finish(True)
        except Exception:
            pass
        os._exit(0 if session.delivered else 1)

    for sig in _STREAM_SIGNALS:
        signal.signal(sig, on_signal)
    try:
        return session.run()
    finally:
        for sig, old in previous:
            signal.signal(sig, old)


def room_main(argv):
    parser = RoomArgumentParser(add_help=False, allow_abbrev=False)
    parser.add_argument('--room', action='store_true')
    parser.add_argument('--home', required=True)
    parser.add_argument('--from', dest='sender', required=True)
    parser.add_argument('--file', action='append', default=[])
    parser.add_argument('--re')
    parser.add_argument('--id', dest='msg_id')
    parser.add_argument('--streaming', action='store_true')
    parser.add_argument('--stream-stdin', action='store_true')
    parser.add_argument('text')
    try:
        args = parser.parse_args(argv)
        if args.stream_stdin:
            row = stream_room_stdin(args)
            if row is None:
                return 1
        else:
            row = room_line(args)
            append_room_row(args.home, row)
    except (OSError, ValueError) as error:
        message = '聊天室信箱暂时写不了' if isinstance(error, OSError) else str(error)
        print('INVALID ' + ' '.join(message.splitlines()))
        return 2
    print('SAID ' + row['id'])
    return 0


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    options = argv[:argv.index('--')] if '--' in argv else argv
    return room_main(argv) if '--room' in options else legacy_main(argv)


if __name__ == '__main__':
    sys.exit(main())
