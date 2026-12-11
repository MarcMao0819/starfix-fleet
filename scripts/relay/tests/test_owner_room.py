"""Run the same roster and allowlist cases against the CLI and board."""
import contextlib
import importlib.util
import io
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

RELAY = Path(__file__).resolve().parents[1]
if str(RELAY) not in sys.path:
    sys.path.append(str(RELAY))
import owner_room  # noqa: E402

ROSTER = {
    'sec': {'name': '仿真书记', 'role': 'secretary', 'backend': 'tmux'},
    'alpha': {'name': '仿真舰长甲', 'role': 'captain', 'backend': 'tmux'},
    'beta': {'name': '仿真舰长乙', 'role': 'captain', 'backend': 'tmux'},
    'deputy': {'name': '仿真副舰长', 'role': 'deputy', 'backend': 'tmux'},
    'crew': {'name': '仿真舰员', 'role': 'crew', 'backend': 'tmux'},
    'opt-out': {'name': '仿真关房舰长', 'role': 'captain', 'backend': 'tmux', 'room': False},
}
POLICY_CASES = (
    ('absent', None, {}, {'sec'}),
    ('invalid JSON', '{', {}, {'sec'}),
    ('invalid encoding', b'\xff', {}, {'sec'}),
    ('invalid exclude', '{"exclude":[1]}', {}, {'sec'}),
    ('invalid only', '{"only":"alpha"}', {}, {'sec'}),
    ('invalid root', '[]', {}, {'sec'}),
    ('no secretary', None, {'sec': {'name': '仿真舰员', 'role': 'crew', 'backend': 'tmux'}}, set()),
    ('two secretaries', None, {'sec2': ROSTER['sec']}, set()),
    ('secretary opt-out', None, {'sec': dict(ROSTER['sec'], room=False)}, set()),
    ('all eligible roles', '{}', {'sec2': ROSTER['sec']}, {'sec', 'sec2', 'alpha', 'beta'}),
    ('exclude', '{"exclude":["beta"]}', {}, {'sec', 'alpha'}),
    ('only', '{"only":["alpha","opt-out","deputy","crew"]}', {}, {'alpha'}),
    ('exclude overrides only', '{"exclude":["alpha"],"only":["alpha","sec"]}', {}, {'sec'}),
    ('empty only', '{"only":[]}', {}, set()),
)


def configure(home, config, extra):
    table = dict(ROSTER, **extra)
    (home / 'fleet-table.json').write_text(json.dumps(table, ensure_ascii=False), encoding='utf-8')
    path = home / 'owner-room.json'
    path.unlink(missing_ok=True)
    if config is not None:
        path.write_bytes(config if isinstance(config, bytes) else config.encode())
    return table


class RoomPolicyTests(unittest.TestCase):
    def test_cli_room_policy_matrix(self):
        say = Path(__file__).resolve().parents[1] / 'local-say.py'
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            chat = home / 'owner-chat.jsonl'
            for label, config, extra, enabled in POLICY_CASES:
                table = configure(home, config, extra)
                for key in (*table, 'unknown'):
                    with self.subTest(case=label, member=key):
                        before = chat.stat().st_size if chat.exists() else 0
                        result = subprocess.run([sys.executable, str(say), '--room', '--home', directory,
                                                 '--from', key, '隔离检查'], env={}, text=True,
                                                capture_output=True, timeout=10)
                        after = chat.stat().st_size if chat.exists() else 0
                        if key in enabled:
                            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                            self.assertGreater(after, before)
                        else:
                            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                            self.assertEqual(result.stdout, 'INVALID 这个成员没开聊天室\n')
                            self.assertEqual(after, before)

    def test_cli_room_streaming_and_stream_stdin(self):
        say = Path(__file__).resolve().parents[1] / 'local-say.py'
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            configure(home, '{}', {})
            chat = home / 'owner-chat.jsonl'
            sample = home / 'note.txt'
            sample.write_text('hello', encoding='utf-8')

            # 1) Multi-call explicit streaming with --streaming and --id
            msg_id = 'room-' + 'b' * 32
            first = subprocess.run([sys.executable, str(say), '--room', '--home', directory,
                                    '--from', 'alpha', '--id', msg_id, '--streaming', '第一段'],
                                   env={}, text=True, capture_output=True, timeout=10)
            self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
            self.assertEqual(first.stdout.strip(), 'SAID ' + msg_id)

            second = subprocess.run([sys.executable, str(say), '--room', '--home', directory,
                                     '--from', 'alpha', '--id', msg_id, '--streaming', '第一段\n第二段'],
                                    env={}, text=True, capture_output=True, timeout=10)
            self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
            self.assertEqual(second.stdout.strip(), 'SAID ' + msg_id)

            final = subprocess.run([sys.executable, str(say), '--room', '--home', directory,
                                    '--from', 'alpha', '--id', msg_id, '--file', str(sample), '第一段\n第二段\n完成。'],
                                   env={}, text=True, capture_output=True, timeout=10)
            self.assertEqual(final.returncode, 0, final.stdout + final.stderr)

            bad = subprocess.run([sys.executable, str(say), '--room', '--home', directory,
                                  '--from', 'alpha', '--id', 'not-a-room-id', '坏号'],
                                 env={}, text=True, capture_output=True, timeout=10)
            self.assertEqual(bad.returncode, 2)
            self.assertIn('INVALID', bad.stdout)

            rows = [json.loads(line) for line in chat.read_text(encoding='utf-8').splitlines()]
            self.assertEqual(len(rows), 3)
            self.assertEqual([r['id'] for r in rows], [msg_id, msg_id, msg_id])
            self.assertEqual([r.get('streaming') for r in rows], [True, True, False])
            self.assertEqual(rows[2]['files'][0]['name'], 'note.txt')

            # 2) Piped streaming via --stream-stdin
            piped = subprocess.run([sys.executable, str(say), '--room', '--home', directory,
                                    '--from', 'alpha', '--stream-stdin', '--file', str(sample), '-'],
                                   input='行一\n行二\n', env={}, text=True, capture_output=True, timeout=10)
            self.assertEqual(piped.returncode, 0, piped.stdout + piped.stderr)
            pipe_id = piped.stdout.strip().split(' ', 1)[1]
            all_rows = [json.loads(line) for line in chat.read_text(encoding='utf-8').splitlines()]
            pipe_rows = [r for r in all_rows if r['id'] == pipe_id]
            self.assertGreaterEqual(len(pipe_rows), 2)
            self.assertTrue(pipe_rows[0]['streaming'])
            self.assertFalse(pipe_rows[-1]['streaming'])
            self.assertEqual(pipe_rows[-1]['text'], '行一\n行二')
            self.assertEqual(pipe_rows[-1]['files'][0]['name'], 'note.txt')

            # 3) Overflow clips to the limit and marks the same id interrupted.
            overflow = subprocess.run([sys.executable, str(say), '--room', '--home', directory,
                                       '--from', 'alpha', '--stream-stdin', '-'],
                                      input='第一行\n' + ('x' * 17_000) + '\n', env={}, text=True,  # 非端口：超长测试字节数
                                      capture_output=True, timeout=10)
            self.assertEqual(overflow.returncode, 1, overflow.stdout + overflow.stderr)
            self.assertEqual(overflow.stdout, '')
            tail_rows = [json.loads(line) for line in chat.read_text(encoding='utf-8').splitlines()]
            last_id = tail_rows[-1]['id']
            overflow_rows = [r for r in tail_rows if r['id'] == last_id]
            self.assertGreaterEqual(len(overflow_rows), 2)
            self.assertTrue(overflow_rows[0]['streaming'])
            self.assertFalse(overflow_rows[-1]['streaming'])
            self.assertTrue(overflow_rows[-1]['interrupted'])
            self.assertLessEqual(len(overflow_rows[-1]['text'].encode('utf-8')), 16_000)  # 非端口：正文字节上限

_EMPTY = 'INVALID 正文不能为空，且不能超过 16000 字节\n'  # 非端口：正文字节上限
_BAD_RE = 'INVALID --re 不是有效的投递号\n'
_NO_ROOM = 'INVALID 这个成员没开聊天室\n'
_TOO_MANY = 'INVALID 附件不能超过 10 个\n'
_BAD_HOME = 'INVALID 请用 --home 指定已存在的绝对目录\n'


def _say_path():
    return Path(__file__).resolve().parents[1] / 'local-say.py'


def _load_say():
    relay = str(_say_path().parent)
    if relay not in sys.path:
        sys.path.insert(0, relay)
    spec = importlib.util.spec_from_file_location('owner_room_local_say', _say_path())
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _room_cmd(home, args):
    cmd = [sys.executable, str(_say_path()), '--room']
    if '--home' not in args:
        cmd.extend(['--home', str(home)])
    return cmd + list(args)


class LegacyRoomOrderTests(unittest.TestCase):
    """Verify the body, reply option and attachments in the shared validation path."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        configure(self.home, '{}', {})
        self.chat = self.home / 'owner-chat.jsonl'

    def run_room(self, args, data=None):
        return subprocess.run(_room_cmd(self.home, args), input=data, text=True,
                              capture_output=True, env={}, timeout=10)

    def assert_unchanged(self, args, data, stdout):
        before = self.chat.stat().st_size if self.chat.exists() else 0
        result = self.run_room(args, data)
        after = self.chat.stat().st_size if self.chat.exists() else 0
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertEqual(result.stdout, stdout)
        self.assertEqual(result.stderr, '')
        self.assertEqual(after, before)

    def test_cli_room_legacy_single_errors_match_previous_order(self):
        big = 'x' * 16001  # 非端口：正文字节上限
        file_args = []
        for index in range(11):
            file_args.extend(['--file', '/tmp/missing-%d.txt' % index])
        cases = (
            ('empty-arg', ['--from', 'alpha', ''], None, _EMPTY),
            ('empty-stdin', ['--from', 'alpha', '-'], '', _EMPTY),
            ('blank-stdin', ['--from', 'alpha', '-'], '  \n', _EMPTY),
            ('over-arg', ['--from', 'alpha', big], None, _EMPTY),
            ('over-stdin', ['--from', 'alpha', '-'], big, _EMPTY),
            ('bad-re', ['--from', 'alpha', '--re', '坏号', '正文'], None, _BAD_RE),
            ('bad-re-stdin', ['--from', 'alpha', '--re', '!!', '-'], '正文\n', _BAD_RE),
            ('opt-out', ['--from', 'opt-out', '正文'], None, _NO_ROOM),
            ('unknown', ['--from', 'nobody', '正文'], None, _NO_ROOM),
            ('files-11', ['--from', 'alpha'] + file_args + ['正文'], None, _TOO_MANY),
            ('bad-home-rel', ['--home', 'rel', '--from', 'alpha', '正文'], None, _BAD_HOME),
            ('bad-home-miss', ['--home', '/tmp/no-such-owner-room-home', '--from', 'alpha', '正文'], None, _BAD_HOME),
            ('bad-re-and-files', ['--from', 'alpha', '--re', '坏'] + file_args + ['正文'], None, _BAD_RE),
            ('opt-out-bad-re-empty', ['--from', 'opt-out', '--re', '坏', '-'], '', _NO_ROOM),
            ('bad-home-bad-re-empty', ['--home', 'rel', '--from', 'alpha', '--re', '坏', '-'], '', _BAD_HOME),
            ('stream-empty', ['--from', 'alpha', '--stream-stdin', '-'], '', _EMPTY),
            ('streaming-empty', ['--from', 'alpha', '--streaming', ''], None, _EMPTY),
        )
        for name, args, data, stdout in cases:
            with self.subTest(case=name):
                self.assert_unchanged(args, data, stdout)
        for name, args, data, text in (
            ('plain', ['--from', 'alpha', '--re', 'say-1-1', '-'], '一句\n', '一句'),
            ('exact-16000', ['--from', 'alpha', 'x' * 16000], None, 'x' * 16000),  # 非端口：正文字节上限
        ):
            with self.subTest(case=name):
                result = self.run_room(args, data)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertRegex(result.stdout, r'^SAID room-[a-f0-9]{32}\n$')
                self.assertEqual(result.stderr, '')
                row = json.loads(self.chat.read_text(encoding='utf-8').splitlines()[-1])
                self.assertEqual(row['text'], text)
                self.assertNotIn('streaming', row)

    def test_cli_room_legacy_combined_errors_keep_body_before_re(self):
        big = 'x' * 16001  # 非端口：正文字节上限
        file_args = []
        for index in range(11):
            file_args.extend(['--file', '/tmp/missing-%d.txt' % index])
        cases = (
            ('empty-and-bad-re', ['--from', 'alpha', '--re', '坏', '-'], '', _EMPTY),
            ('over-and-bad-re', ['--from', 'alpha', '--re', '坏', big], None, _EMPTY),
            ('empty-and-files', ['--from', 'alpha'] + file_args + [''], None, _EMPTY),
        )
        for name, args, data, stdout in cases:
            with self.subTest(case=name):
                self.assert_unchanged(args, data, stdout)


class StreamStdinTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        configure(self.home, '{}', {})
        self.chat = self.home / 'owner-chat.jsonl'
        self.say = _load_say()

    def stream_args(self):
        return SimpleNamespace(room=True, home=str(self.home), sender='alpha', file=[], re=None,
                              msg_id=None, streaming=False, stream_stdin=True, text='-')

    def rows(self):
        if not self.chat.exists():
            return []
        return [json.loads(line) for line in self.chat.read_text(encoding='utf-8').splitlines() if line]

    def test_streaming_without_id_is_rejected(self):
        result = subprocess.run(_room_cmd(self.home, ['--from', 'alpha', '--streaming', '有字']),
                                text=True, capture_output=True, env={}, timeout=10)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertEqual(result.stdout, 'INVALID --streaming 必须同时给出 --id\n')
        self.assertEqual(result.stderr, '')
        self.assertFalse(self.chat.exists())

    def test_snapshot_interval_skips_lines_inside_half_a_second(self):
        script = [0.0, 0.49, 0.50]

        def clock():
            clock.calls += 1
            return script[min(clock.calls - 1, len(script) - 1)]

        clock.calls = 0
        row = self.say.stream_room_stdin(self.stream_args(), flush_interval=0.5, clock=clock,
                                        stdin=io.StringIO('一\n二\n三\n'))
        self.assertEqual(row['text'], '一\n二\n三')
        self.assertFalse(row['streaming'])
        texts = [(item.get('streaming'), item['text']) for item in self.rows()]
        self.assertEqual(texts, [
            (True, '一'),
            (True, '一\n二\n三'),
            (False, '一\n二\n三'),
        ])

    def test_snapshot_budget_stops_intermediate_rows_after_one_megabyte(self):
        chunks = ['a' * 15000 + '\n'] + ['b\n'] * 500  # 非端口：快照体积用的块长
        row = self.say.stream_room_stdin(self.stream_args(), flush_interval=0, clock=lambda: 0,
                                        stdin=io.StringIO(''.join(chunks)))
        self.assertIsNotNone(row)
        self.assertFalse(row['streaming'])
        self.assertNotEqual(row.get('interrupted'), True)
        self.assertEqual(len(row['text'].encode('utf-8')), 16000)  # 非端口：正文字节上限
        raw_lines = self.chat.read_bytes().splitlines(keepends=True)
        parsed = [(json.loads(line), len(line)) for line in raw_lines]
        streaming_total = 0
        streaming_count = 0
        for item, size in parsed:
            if item.get('streaming') is True:
                self.assertLessEqual(streaming_total, self.say.SNAPSHOT_BUDGET)
                streaming_total += size
                streaming_count += 1
        self.assertGreater(streaming_total, self.say.SNAPSHOT_BUDGET)
        self.assertLess(streaming_count, len(chunks))
        self.assertTrue(parsed[-1][0].get('streaming') is False)
        self.assertNotEqual(parsed[-1][0].get('interrupted'), True)

    def test_interrupt_terminal_is_written_once(self):
        args = self.stream_args()
        member = self.say.room_context(args)
        session = self.say.StreamSession(args, member, [], 'room-' + 'a' * 32, 0.5, lambda: 0, io.StringIO(''))
        session.chunks = ['你好\n']
        self.assertIsNone(session.finish(True))
        self.assertIsNone(session.finish(True))
        rows = self.rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['text'], '你好')
        self.assertTrue(rows[0]['interrupted'])
        self.assertFalse(rows[0]['streaming'])

    def test_write_failure_on_final_still_marks_interrupted_without_said(self):
        real = self.say.append_room_row

        def wrapped(home, row):
            if row.get('streaming') is False and row.get('interrupted') is not True:
                raise OSError('full')
            return real(home, row)

        stdout = io.StringIO()
        with patch.object(self.say, 'append_room_row', wrapped), redirect_stdout(stdout), \
                patch('sys.stdin', io.StringIO('第一行\n第二行\n')):
            code = self.say.room_main(
                ['--room', '--home', str(self.home), '--from', 'alpha', '--stream-stdin', '-'])
        self.assertEqual(code, 1)
        self.assertNotIn('SAID', stdout.getvalue())
        self.assertEqual(stdout.getvalue(), '')
        rows = self.rows()
        self.assertTrue(rows[0]['streaming'])
        self.assertTrue(rows[-1]['interrupted'])
        self.assertFalse(rows[-1]['streaming'])
        self.assertEqual(rows[-1]['text'], '第一行\n第二行')
        self.assertFalse(any(item.get('streaming') is False and item.get('interrupted') is not True
                             for item in rows))

    def test_stream_stdin_truncates_over_limit_without_said(self):
        cases = (
            ('ascii', 'x' * 16001, 'x' * 16000),  # 非端口：正文字节上限
            ('multibyte', '字' * 5334, '字' * 5333),
        )
        for name, payload, expected in cases:
            with self.subTest(case=name):
                self.chat.unlink(missing_ok=True)
                result = subprocess.run(
                    _room_cmd(self.home, ['--from', 'alpha', '--stream-stdin', '-']),
                    input=payload, text=True, capture_output=True, env={}, timeout=10)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertEqual(result.stdout, '')
                self.assertNotIn('SAID', result.stderr)
                rows = self.rows()
                self.assertEqual(len(rows), 1)
                self.assertTrue(rows[0]['interrupted'])
                self.assertFalse(rows[0]['streaming'])
                self.assertEqual(rows[0]['text'], expected)
                self.assertLessEqual(len(rows[0]['text'].encode('utf-8')), 16000)  # 非端口：正文字节上限

    def test_stream_stdin_signal_writes_one_interrupted_row_without_said(self):
        for name, sig in (('term', signal.SIGTERM), ('int', signal.SIGINT), ('hup', signal.SIGHUP)):
            with self.subTest(signal=name):
                home = self.home / name
                home.mkdir()
                configure(home, '{}', {})
                chat = home / 'owner-chat.jsonl'
                proc = subprocess.Popen(
                    _room_cmd(home, ['--from', 'alpha', '--stream-stdin', '-']),
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    env={}, text=True, start_new_session=True)
                proc.stdin.write('你好\n')
                proc.stdin.flush()
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline and not (chat.exists() and chat.stat().st_size):
                    time.sleep(0.02)
                self.assertTrue(chat.exists() and chat.stat().st_size, 'snapshot was not written')
                proc.send_signal(sig)
                try:
                    stdout, stderr = proc.communicate(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.communicate()
                    self.fail('stream process did not exit after %s' % name)
                self.assertNotEqual(proc.returncode, 0)
                self.assertNotIn('SAID', stdout)
                self.assertEqual(stdout, '')
                rows = [json.loads(line) for line in chat.read_text(encoding='utf-8').splitlines() if line]
                interrupted = [row for row in rows if row.get('interrupted') is True]
                self.assertEqual(len(interrupted), 1, stderr)
                self.assertEqual(interrupted[0]['text'], '你好')
                self.assertFalse(interrupted[0]['streaming'])
                self.assertTrue(rows[-1]['interrupted'])

    def _stream_env(self, locale):
        home = self.home.resolve()
        chat = home / 'owner-chat.jsonl'
        env = {
            'PATH': '/usr/bin:/bin',
            'FLEET_HOME': str(home),
            'FLEET_OWNER_CHAT': str(chat),
            'FLEET_TEST_ISOLATED': '1',
        }
        if locale:
            env.update(LANG='en_US.UTF-8', LC_ALL='en_US.UTF-8')
        return env, chat

    def _assert_bad_byte_interrupts(self, locale):
        env, chat = self._stream_env(locale)
        proc = subprocess.Popen(
            _room_cmd(self.home.resolve(), ['--from', 'alpha', '--stream-stdin', '-']),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
        proc.stdin.write('你好\n'.encode())
        proc.stdin.flush()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not (chat.exists() and chat.stat().st_size):
            time.sleep(0.02)
        self.assertTrue(chat.exists() and chat.stat().st_size, 'snapshot was not written')
        stdout, stderr = proc.communicate(b'\xff', timeout=5)
        self.assertNotEqual(proc.returncode, 0)
        self.assertNotIn(b'SAID', stdout)
        self.assertEqual(stdout, b'', stdout)
        rows = [json.loads(line) for line in chat.read_text(encoding='utf-8').splitlines() if line]
        self.assertEqual(rows[-1]['id'], rows[0]['id'])
        self.assertTrue(rows[-1]['interrupted'])
        self.assertFalse(rows[-1]['streaming'])
        closings = [row for row in rows if row.get('streaming') is not True]
        self.assertEqual(len(closings), 1, stderr)
        self.assertEqual(closings[0]['text'], '你好')

    def test_bad_utf8_after_snapshot_writes_one_interrupted_line(self):
        self._assert_bad_byte_interrupts(True)

    def test_bad_utf8_without_locale_writes_one_interrupted_line(self):
        self._assert_bad_byte_interrupts(False)

    def test_chinese_stream_finalizes_without_locale(self):
        env, chat = self._stream_env(False)
        proc = subprocess.Popen(
            _room_cmd(self.home.resolve(), ['--from', 'alpha', '--stream-stdin', '-']),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
        stdout, stderr = proc.communicate('你好\n'.encode(), timeout=5)
        self.assertEqual(proc.returncode, 0, stdout + stderr)
        self.assertTrue(stdout.startswith(b'SAID room-'), stdout)
        rows = [json.loads(line) for line in chat.read_text(encoding='utf-8').splitlines() if line]
        self.assertEqual(rows[-1]['text'], '你好')
        self.assertFalse(rows[-1].get('streaming'))
        self.assertIsNot(rows[-1].get('interrupted'), True)


class RoomRosterGuardTests(unittest.TestCase):
    """CAR28: in a test instance the room reads only its own roster; a formal instance reads as before."""

    def setUp(self):
        own, outside = tempfile.TemporaryDirectory(), tempfile.TemporaryDirectory()
        self.addCleanup(own.cleanup)
        self.addCleanup(outside.cleanup)
        self.home = Path(own.name).resolve()
        self.outside = Path(outside.name).resolve() / 'fleet-table.json'
        self.outside.write_text(json.dumps(ROSTER, ensure_ascii=False), encoding='utf-8')
        (self.home / 'fleet-table.json').symlink_to(self.outside)
        self.isolated = {'FLEET_TEST_ISOLATED': '1', 'TMPDIR': tempfile.gettempdir()}

    def test_local_say_refuses_a_roster_linked_outside_the_test_instance(self):
        say = RELAY / 'local-say.py'
        result = subprocess.run([sys.executable, str(say), '--room', '--home', str(self.home), '--from', 'sec',
                                 '隔离检查'], env=self.isolated, text=True, capture_output=True, timeout=10)
        self.assertEqual((result.returncode, result.stdout), (2, 'INVALID 这个成员没开聊天室\n'))
        self.assertIn('TEST_ISOLATION_BLOCKED exit=owner_room.enabled_members', result.stderr)
        self.assertFalse((self.home / 'owner-chat.jsonl').exists())

    def test_outside_roster_is_read_zero_times_and_a_formal_instance_still_reads_it(self):
        reads = []
        read_object = owner_room.read_object

        def observe(path):
            if os.path.realpath(path) == str(self.outside):
                reads.append(path)
            return read_object(path)

        stderr = io.StringIO()
        with patch.dict(os.environ, self.isolated), patch.object(owner_room, 'read_object', observe), \
                contextlib.redirect_stderr(stderr):
            self.assertEqual(owner_room.enabled_members(self.home), {})
        self.assertEqual(reads, [])
        self.assertIn('TEST_ISOLATION_BLOCKED exit=owner_room.enabled_members', stderr.getvalue())
        with patch.object(owner_room.isolation_guard, 'is_test_instance', return_value=False), \
                patch.object(owner_room, 'read_object', observe):
            self.assertEqual(set(owner_room.enabled_members(self.home)), {'sec'})
        self.assertEqual(len(reads), 1)
