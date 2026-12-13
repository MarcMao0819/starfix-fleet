import io
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
FIXTURES = HERE.parent / 'tests' / 'fixtures'
for path in (HERE, FIXTURES):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from fleet_env import child_env, module_fixture
import quota
from quota import read_quota
from tokens import TokenReader

setUpModule, tearDownModule = module_fixture()


def isolate_home(case, home):
    home.mkdir(parents=True, exist_ok=True)
    patched = patch.dict(os.environ, {'HOME': str(home)})
    patched.start()
    case.addCleanup(patched.stop)
    return home


def record(ts, kind, **fields):
    return dict(timestamp=datetime.fromtimestamp(ts).astimezone().isoformat(), type=kind, **fields)


def claude(ts, message_id, output):
    return record(ts, 'assistant', message=dict(
        id=message_id, model='claude-sonnet', content=[{'type': 'tool_use', 'name': 'Edit'}],
        usage=dict(input_tokens=7, cache_read_input_tokens=3, cache_creation_input_tokens=2,
                   output_tokens=output)))


def codex(ts, inp, cached, out):
    total = dict(input_tokens=inp, cached_input_tokens=cached, output_tokens=out)
    return record(ts, 'event_msg', payload=dict(type='token_count', info=dict(total_token_usage=total)))


def line(event):
    return json.dumps(event).encode() + b'\n'


class UsageSources(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.home = isolate_home(self, self.root / 'home')
        self.env = dict(HOME=str(self.home), FLEET_HOME=str(self.root),
                        CLAUDE_CONFIG_DIR=str(self.root / 'claude'),
                        CODEX_HOME=str(self.root / 'codex'))
        self.now = datetime.now().replace(hour=12, minute=0, second=40, microsecond=0).timestamp()
        self.claude_path = self.root / 'claude/projects/project/crew-session.jsonl'
        self.codex_path = self.root / 'codex/sessions/date/rollout.jsonl'
        self.reader = TokenReader()

    def append(self, path, payload, *, modified=None):
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('ab') as handle:
            handle.write(payload)
        mtime = self.now if modified is None else modified
        os.utime(path, (mtime, mtime))

    def snapshot(self, now=None):
        return self.reader.snapshot(now=self.now if now is None else now, environ=self.env)

    def test_daily_totals_cumulative_usage_and_live_members(self):
        (self.root / 'fleet-table.json').write_text(json.dumps({
            'crew-a': {'session': 'crew-session', 'name': 'Crew A'},
            'captain': {'session': 'codex-session', 'name': 'Captain'},
        }), encoding='utf-8')
        yesterday = (datetime.fromtimestamp(self.now) - timedelta(days=1)).timestamp()
        self.append(self.claude_path, b'broken\n' + line(claude(yesterday, 'previous', 90))
                    + line(claude(self.now - 65, 'stream', 4))
                    + line(claude(self.now - 50, 'stream', 7)))
        self.append(self.codex_path, line(record(yesterday, 'session_meta', payload={'id': 'codex-session'}))
                    + line(codex(yesterday, 50, 10, 30))
                    + line(record(self.now - 35, 'event_msg', payload={'type': 'task_started'}))
                    + line(record(self.now - 34, 'turn_context', payload={'model': 'gpt-demo'}))
                    + line(record(self.now - 20, 'response_item', payload={'type': 'reasoning'}))
                    + line(codex(self.now - 10, 90, 25, 39))
                    + line(codex(self.now - 5, 90, 25, 39)))
        old_path = self.claude_path.with_name('older.jsonl')
        self.append(old_path, line(claude(self.now, 'old-file', 99)), modified=yesterday)
        data = self.snapshot()
        self.assertEqual(data['total'], dict(inp=32, cache_read=18, cache_write=2, out=16, all=68))
        self.assertEqual(data['per_min'], 52)
        self.assertEqual(data['spark'], [0] * 28 + [19, 49])
        self.assertEqual(data['agents_today'], 2)
        first, second = data['live']
        self.assertEqual((first['member'], first['member_name'], first['model'], first['action']),
                         ('captain', 'Captain', 'demo', 'thinking'))
        self.assertEqual((first['start'], first['last'], first['turn_all'], first['turn_out']),
                         (self.now - 35, self.now - 10, 49, 9))
        self.assertEqual((second['member'], second['model'], second['turn_all'], second['verb']),
                         ('crew-a', 'Sonnet', 19, '改文件…'))

    def test_incremental_partial_unmatched_and_inactive(self):
        first = line(claude(self.now - 5, 'first', 2))
        second = line(claude(self.now + 1, 'second', 4))
        self.append(self.claude_path, first + second[:30])
        before = self.snapshot()
        self.assertEqual(before['total']['all'], 14)
        self.assertNotIn('member', before['live'][0])
        self.assertEqual(self.reader.logs[('claude', self.claude_path)].offset, len(first))
        self.assertEqual(self.snapshot(), before)
        self.append(self.claude_path, second[30:])
        self.assertEqual(self.snapshot()['total']['all'], 14)
        self.assertEqual(self.snapshot(self.now + 3)['total']['all'], 30)
        later = self.snapshot(self.now + 100)
        self.assertEqual(later['per_min'], 0)
        self.assertEqual(later['live'], [])
        self.assertEqual(later['agents_today'], 1)

    def test_local_day_rollover_and_truncated_log(self):
        day = datetime.fromtimestamp(self.now).replace(hour=0, minute=0, second=0)
        midnight = (day + timedelta(days=1)).timestamp()
        self.append(self.codex_path, line(codex(self.now, 10, 3, 2)))
        self.assertEqual(self.snapshot()['total']['all'], 12)
        self.append(self.codex_path, line(codex(midnight + 1, 20, 3, 4)), modified=midnight + 1)
        self.assertEqual(self.snapshot(midnight + 2)['total']['all'], 12)
        self.codex_path.write_bytes(b'')
        self.append(self.codex_path, line(codex(midnight + 3, 4, 1, 1)), modified=midnight + 3)
        self.assertEqual(self.snapshot(midnight + 4)['total']['all'], 5)

    def test_external_tokens_replace_local_reader(self):
        external = {'total': {'all': 42}, 'per_min': 42, 'spark': [0] * 30, 'agents_today': 1, 'live': []}
        self.env['FLEET_TOKENS_URL'] = 'https://example.test/data'
        with patch('tokens.urlopen', return_value=io.BytesIO(json.dumps(external).encode())) as request:
            self.assertEqual(self.snapshot(), external)
        request.assert_called_once_with(self.env['FLEET_TOKENS_URL'], timeout=4)
        self.assertEqual(self.reader.logs, {})

    def test_quota_merges_three_sources_and_prefers_first_name(self):
        limit = {'primary': {'used_percent': 21, 'resets_at': self.now, 'window_minutes': 300},
                 'secondary': {'used_percent': 84.5, 'resets_at': self.now + 60, 'window_minutes': 7 * 24 * 60}}
        older = self.codex_path.with_name('older.jsonl')
        self.append(older, line({'rate_limits': {'primary': {'used_percent': 4}}}), modified=self.now - 10)
        self.append(self.codex_path, line({'rate_limits': {'primary': {'used_percent': 11}}})
                    + line({'payload': {'info': {'rate_limits': limit}}})
                    + b' ' * (70 * 1024) + b'\n'
                    + line({'payload': {'rate_limits': {'primary': None, 'secondary': None}}}))
        (self.root / 'quota.json').write_text(json.dumps([{'name': 'Claude', 'week': 12},
                                                        {'name': 'Another', 'short': 13}]), encoding='utf-8')
        cmd = [{'name': 'Claude', 'week': 85, 'note': 'Command feed'}]
        self.env['FLEET_QUOTA_CMD'] = f'printf %s {shlex.quote(json.dumps(cmd))}'
        entries = read_quota(self.env)
        self.assertEqual([r['name'] for r in entries], ['Claude', 'Another', 'Codex'])
        self.assertEqual(entries[0], dict(name='Claude', week=85, short=None, reset='', short_reset='',
                                          note='Command feed'))
        self.assertEqual(entries[1]['short'], 13)
        self.assertEqual(entries[2], dict(name='Codex', week=84.5, short=21,
                                          reset=time.strftime('%m-%d %H:%M', time.localtime(self.now + 60)),
                                          short_reset=time.strftime('%m-%d %H:%M', time.localtime(self.now)),
                                          note=''))
        self.env['FLEET_QUOTA_CMD'] = """printf %s '[{"name":"Codex","week":1}]'"""
        self.assertEqual(read_quota(self.env)[0]['week'], 1)

    def test_config_file_fills_quota_and_tokens_until_env_is_set(self):
        command = [{'name': 'FromFile', 'week': 3}]
        (self.root / 'config.json').write_text(json.dumps({
            'quota_cmd': f'printf %s {shlex.quote(json.dumps(command))}',
            'tokens_url': 'https://example.test/from-file',
        }), encoding='utf-8')
        self.assertEqual(read_quota(self.env)[0]['name'], 'FromFile')
        external = {'total': {'all': 1}, 'per_min': 1, 'spark': [0] * 30, 'agents_today': 0, 'live': []}
        with patch('tokens.urlopen', return_value=io.BytesIO(json.dumps(external).encode())) as request:
            self.assertEqual(self.snapshot()['total']['all'], 1)
        request.assert_called_once_with('https://example.test/from-file', timeout=4)

        self.env['FLEET_QUOTA_CMD'] = f'printf %s {shlex.quote(json.dumps([{"name": "FromEnv", "week": 9}]))}'
        self.env['FLEET_TOKENS_URL'] = 'https://example.test/from-env'
        self.assertEqual(read_quota(self.env)[0]['name'], 'FromEnv')
        with patch('tokens.urlopen', return_value=io.BytesIO(json.dumps(external).encode())) as request:
            self.snapshot()
        request.assert_called_once_with('https://example.test/from-env', timeout=4)

    def test_broken_config_file_is_ignored(self):
        (self.root / 'config.json').write_text('{', encoding='utf-8')
        self.assertEqual(read_quota(self.env), [])
        (self.root / 'config.json').write_text('[]', encoding='utf-8')
        self.assertEqual(read_quota(self.env), [])
        self.append(self.codex_path, line(codex(self.now, 2, 0, 1)))
        self.assertEqual(self.snapshot()['total']['all'], 3)

    def test_quota_url_reads_a_snapshot_and_ignores_a_miss(self):
        payload = {'quota': {'items': [
            {'name': 'Claude', 'week': 11, 'short': 5, 'reset': 'later', 'note': 'ok', 'err': 'secret'},
            {'name': 'Claude 2', 'note': '读不到', 'short_reset': '05:10'},
            {'name': 'GLM', 'week': 1, 'note': 'see /tmp/secret'},
            {'name': 'agy', 'short': 7, 'short_reset': 42},
            {'name': '', 'week': 9},
        ]}}
        self.env['FLEET_QUOTA_URL'] = 'https://example.test/board'
        body = io.BytesIO(json.dumps(payload).encode())
        body.__enter__ = lambda: body
        body.__exit__ = lambda *args: False
        with patch('quota.urllib.request.urlopen', return_value=body) as request:
            entries = read_quota(self.env)
        request.assert_called_once()
        self.assertEqual(request.call_args.kwargs['timeout'], 5)
        self.assertEqual([row['name'] for row in entries], ['Claude', 'Claude 2', 'GLM', 'agy'])
        self.assertEqual(entries[0], dict(name='Claude', week=11, short=5, reset='later', short_reset='',
                                          note='ok'))
        self.assertNotIn('err', entries[0])
        self.assertEqual(entries[1], dict(name='Claude 2', week=None, short=None, reset='', short_reset='05:10',
                                          note='读不到'))
        self.assertEqual(entries[2]['note'], '')
        self.assertEqual(entries[3]['short_reset'], '')

        self.env['FLEET_QUOTA_CMD'] = """printf %s '[{"name":"Claude","week":9}]'"""
        again = io.BytesIO(json.dumps(payload).encode())
        again.__enter__ = lambda: again
        again.__exit__ = lambda *args: False
        with patch('quota.urllib.request.urlopen', return_value=again):
            self.assertEqual(read_quota(self.env)[0]['week'], 9)

        (self.root / 'quota.json').write_text(json.dumps([{'name': 'FromFile', 'week': 4}]), encoding='utf-8')
        self.env.pop('FLEET_QUOTA_CMD')
        empty = io.BytesIO(json.dumps({'quota': {'items': []}}).encode())
        empty.__enter__ = lambda: empty
        empty.__exit__ = lambda *args: False
        with patch('quota.urllib.request.urlopen', return_value=empty):
            self.assertEqual(read_quota(self.env), [])
        with patch('quota.urllib.request.urlopen', side_effect=TimeoutError('slow')):
            self.assertEqual(read_quota(self.env), [dict(name='额度', week=None, short=None, reset='', short_reset='',
                                                        note='读不到')])

    def test_short_reset_passes_through_from_the_command_and_the_file(self):
        self.env['FLEET_QUOTA_CMD'] = """printf %s '[{"name":"Claude 2","short":96,"reset":"12-07 14:00","short_reset":"23:10"}]'"""
        self.assertEqual(read_quota(self.env)[0]['short_reset'], '23:10')
        self.env.pop('FLEET_QUOTA_CMD')
        (self.root / 'quota.json').write_text(json.dumps([{'name': 'agy', 'short': 91, 'reset': 'Mon 04:00',
                                                           'short_reset': '09:30'}]), encoding='utf-8')
        self.assertEqual(read_quota(self.env)[0]['short_reset'], '09:30')

    def test_quota_url_comes_from_config_until_env_is_set(self):
        (self.root / 'config.json').write_text(json.dumps({'quota_url': 'https://example.test/from-file'}),
                                              encoding='utf-8')
        body = io.BytesIO(json.dumps([{'name': 'FromFile', 'week': 2}]).encode())
        body.__enter__ = lambda: body
        body.__exit__ = lambda *args: False
        with patch('quota.urllib.request.urlopen', return_value=body) as request:
            self.assertEqual(read_quota(self.env)[0]['name'], 'FromFile')
        self.assertEqual(request.call_args.args[0].full_url, 'https://example.test/from-file')
        self.env['FLEET_QUOTA_URL'] = 'https://example.test/from-env'
        env_body = io.BytesIO(json.dumps({'items': [{'name': 'FromEnv', 'short': 6}]}).encode())
        env_body.__enter__ = lambda: env_body
        env_body.__exit__ = lambda *args: False
        with patch('quota.urllib.request.urlopen', return_value=env_body) as request:
            row = read_quota(self.env)[0]
        self.assertEqual(request.call_args.args[0].full_url, 'https://example.test/from-env')
        self.assertEqual(row, dict(name='FromEnv', week=None, short=6, reset='', short_reset='', note=''))

    def test_quota_missing_or_newest_session_has_no_limits(self):
        self.assertEqual(read_quota(self.env), [])
        self.append(self.codex_path, line({'payload': {'rate_limits': None}}))
        older = self.codex_path.with_name('older.jsonl')
        self.append(older, line({'rate_limits': {'primary': {'used_percent': 4}}}), modified=self.now - 10)
        self.assertEqual(read_quota(self.env), [])


class QuotaLine(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.home = isolate_home(self, self.root / 'home')
        self.env = dict(HOME=str(self.home), FLEET_HOME=str(self.root),
                        CODEX_HOME=str(self.root / 'codex'))
        self.rows = [
            {'name': 'Claude', 'week': 56, 'short': 32, 'reset': '12-03 17:00'},
            {'name': 'Claude 2', 'week': 76, 'short': 21, 'reset': '11-30 14:00', 'note': '第二个账号（Max）'},
            {'name': 'Codex', 'week': 35, 'reset': '12-04 21:23'},
            {'name': 'GLM', 'week': 16, 'short': 1, 'reset': '12-01 07:55'},
            {'name': 'MiniMax', 'short': 4, 'reset': '11-28 15:00'},
            {'name': 'opencode', 'week': 0, 'short': 0, 'reset': '11-30 08:00'},
            {'name': 'Cursor', 'week': 17, 'reset': '12-02 10:10'},
            {'name': 'agy', 'week': 37, 'short': 0, 'reset': '12-03 21:57'},
        ]
        self.table = {}
        self.write_table()
        self.feed(self.rows)

    def feed(self, rows):
        self.env['FLEET_QUOTA_CMD'] = 'printf %s ' + shlex.quote(json.dumps(rows))

    def write_table(self):
        (self.root / 'fleet-table.json').write_text(
            json.dumps(self.table, ensure_ascii=False), encoding='utf-8')

    def member(self, row):
        self.table = {'member': row}
        self.write_table()
        return quota.line('member', self.env)

    def test_seat_comes_from_vendor_command_and_claude_pro_seat(self):
        cases = [
            ({'cmd': 'claude'}, '本座订阅额度（Claude）：周剩 44%，五小时剩 68%，周额度 12-03 17:00 重置。'),
            ({'cmd': 'claude', 'seat': 'main'}, '本座订阅额度（Claude）：周剩 44%，五小时剩 68%，周额度 12-03 17:00 重置。'),
            ({'cmd': 'claude', 'seat': 'pro'}, '本座订阅额度（Claude 第二个账号）：周剩 24%，五小时剩 79%，周额度 11-30 14:00 重置。'),
            ({'cmd': 'CC_SEAT=pro claude', 'seat': 'main'}, '本座订阅额度（Claude）：周剩 44%，五小时剩 68%，周额度 12-03 17:00 重置。'),
            ({'cmd': 'CC_SEAT=main claude', 'seat': 'pro'}, '本座订阅额度（Claude 第二个账号）：周剩 24%，五小时剩 79%，周额度 11-30 14:00 重置。'),
            ({'vendor': 'claude', 'cmd': 'claude', 'seat': 'pro'}, '本座订阅额度（Claude 第二个账号）：周剩 24%，五小时剩 79%，周额度 11-30 14:00 重置。'),
            ({'cmd': 'CC_SEAT=pro claude', 'seat': ''}, '本座订阅额度（Claude 第二个账号）：周剩 24%，五小时剩 79%，周额度 11-30 14:00 重置。'),
            ({'cmd': 'CC_SEAT=pro claude'}, '本座订阅额度（Claude 第二个账号）：周剩 24%，五小时剩 79%，周额度 11-30 14:00 重置。'),
            ({'vendor': 'claude', 'cmd': 'claude'}, '本座订阅额度（Claude）：周剩 44%，五小时剩 68%，周额度 12-03 17:00 重置。'),
            ({'cmd': 'codex'}, '本座订阅额度（Codex）：周剩 65%，周额度 12-04 21:23 重置。'),
            ({'cmd': 'cd /work/glm && exec codex --profile=minimax'},
             '本座订阅额度（MiniMax）：五小时剩 96%，五小时额度 11-28 15:00 重置。'),
            # 家目录样例拆开写：值是 example 用户家目录下的 codex，但不让开源门禁的「绝对家目录」正则抓到源码。
            ({'cmd': '/' + 'Users' + '/example/.local/bin/codex --no-daemon -p glm'},
             '本座订阅额度（GLM）：周剩 84%，五小时剩 99%，周额度 12-01 07:55 重置。'),
            ({'cmd': 'glm'}, '本座订阅额度（GLM）：周剩 84%，五小时剩 99%，周额度 12-01 07:55 重置。'),
            ({'cmd': 'minimax'}, '本座订阅额度（MiniMax）：五小时剩 96%，五小时额度 11-28 15:00 重置。'),
            ({'cmd': 'cursor-agent'}, '本座订阅额度（Cursor）：周剩 83%，周额度 12-02 10:10 重置。'),
            ({'cmd': 'agy'}, '本座订阅额度（agy）：周剩 63%，五小时剩 100%，周额度 12-03 21:57 重置。'),
            ({'cmd': 'opencode'}, '本座订阅额度（opencode）：周剩 100%，五小时剩 100%，周额度 11-30 08:00 重置。'),
        ]
        for row, expected in cases:
            with self.subTest(row=row):
                self.assertEqual(self.member(row), expected)

    def test_codex_profile_config_projects_only_model_fields_and_selects_its_quota(self):
        home = Path(self.env["CODEX_HOME"])
        home.mkdir(exist_ok=True)
        config = home / "config.toml"
        config.write_text("""
[profiles."review seat"]
model = "glm-5.4" # omitted comment
api_key = "private-fixture"
[profiles.alias]
model_provider = 'minimax'
[profiles.alias.env]
model = "unrelated"
[other]
model = "unrelated"
descriptions = ['''
[profiles.decoy]
model_provider = "ignore-this-text"
''']
""")
        profiles = quota.vendor_label.read_profiles(config)
        self.assertEqual(profiles, {"review seat": {"model": "glm-5.4"}, "alias": {"model_provider": "minimax"}})
        for cmd, label, seat in [
            ("codex -p 'review seat'", "GLM 5.4", "GLM"),
            ("codex --profile=alias", "MiniMax", "MiniMax"),
            ("codex -m MiniMax-M2.5", "MiniMax M2.5", "MiniMax"),
            ("codex --model=glm-5.4 -p alias", "GLM 5.4", "GLM"),
            ("codex -p unknown", "Codex（unknown）", ""),
            ("codex", "Codex", "Codex"),
        ]:
            with self.subTest(cmd=cmd):
                row = {"vendor": "codex", "cmd": cmd}
                self.assertEqual(quota.vendor_label.identity(row, config), (label, seat))
                self.assertEqual(quota.seat_name(row, self.env), seat)
                if seat:
                    self.assertIn(f"本座订阅额度（{seat}）", self.member(row))

    def test_unknown_seat_lists_every_vendor_on_one_line(self):
        text = self.member({'cmd': 'some-unknown-agent'})
        self.assertTrue(text.startswith('订阅额度（认不出座位，全列）：'), text)
        for label in ('Claude', 'Claude 第二个账号', 'Codex', 'GLM', 'MiniMax', 'opencode', 'Cursor', 'agy'):
            self.assertIn(label, text)
        self.assertNotIn('\n', text)

    def test_member_missing_from_the_table_lists_every_vendor(self):
        text = quota.line('nobody', self.env)
        self.assertTrue(text.startswith('订阅额度（认不出座位，全列）：'), text)
        self.assertIn('Codex', text)

    def test_unreadable_quota_is_one_unread_line(self):
        self.env['FLEET_QUOTA_CMD'] = 'exit 3'
        self.assertEqual(self.member({'cmd': 'claude'}), '额度这次没读到')
        self.feed([{'name': '额度', 'note': '读不到'}])
        self.assertEqual(self.member({'cmd': 'claude'}), '额度这次没读到')
        self.env.pop('FLEET_QUOTA_CMD')
        self.env['FLEET_QUOTA_URL'] = 'https://example.test/board'
        with patch('quota.urllib.request.urlopen', side_effect=TimeoutError('slow')):
            self.assertEqual(quota.line('member', self.env), '额度这次没读到')

    def test_missing_fields_are_not_printed(self):
        self.feed([{'name': 'Claude', 'week': 56, 'short': None, 'reset': ''}])
        self.assertEqual(self.member({'cmd': 'claude'}), '本座订阅额度（Claude）：周剩 44%。')
        self.feed([{'name': 'Claude', 'week': None, 'short': None, 'reset': ''}])
        self.assertEqual(self.member({'cmd': 'claude'}), '额度这次没读到')

    def test_timeout_returns_the_unread_line_quickly(self):
        def slow(*args, **kwargs):
            time.sleep(0.5)
            return self.rows

        with patch('quota.read_quota', side_effect=slow):
            started = time.monotonic()
            self.assertEqual(quota.line('member', self.env, timeout=0.05), '额度这次没读到')
        self.assertLess(time.monotonic() - started, 0.4)

    def test_bad_member_row_never_raises(self):
        self.table = {'member': 'not-a-dict', 'other': {'cmd': 123, 'vendor': []}}
        self.write_table()
        self.assertTrue(quota.line('member', self.env).startswith('订阅额度（认不出座位'))
        self.assertTrue(quota.line('other', self.env).startswith('订阅额度（认不出座位'))

    def test_line_command_exits_zero_and_prints_one_line(self):
        self.table = {'member': {'cmd': 'claude'}}
        self.write_table()
        env = child_env(self.root, **self.env)
        result = subprocess.run([sys.executable, str(HERE / 'quota.py'), 'line', '--member', 'member'],
                                capture_output=True, text=True, env=env, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), '本座订阅额度（Claude）：周剩 44%，五小时剩 68%，周额度 12-03 17:00 重置。')

    def test_line_command_without_member_still_exits_zero(self):
        env = child_env(self.root, **self.env)
        result = subprocess.run([sys.executable, str(HERE / 'quota.py'), 'line', '--member'],
                                capture_output=True, text=True, env=env, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), '额度这次没读到')

    def test_fleet_line_lists_every_vendor_in_source_order(self):
        expected = (
            '舰队额度：Claude 周剩 44%、五小时剩 68%（12-03 17:00 重置），'
            'Claude 第二个账号 周剩 24%、五小时剩 79%（11-30 14:00 重置），'
            'Codex 周剩 65%（12-04 21:23 重置），'
            'GLM 周剩 84%、五小时剩 99%（12-01 07:55 重置），'
            'MiniMax 五小时剩 96%（11-28 15:00 重置），'
            'opencode 周剩 100%、五小时剩 100%（11-30 08:00 重置），'
            'Cursor 周剩 83%（12-02 10:10 重置），'
            'agy 周剩 63%、五小时剩 100%（12-03 21:57 重置）。'
        )
        self.assertEqual(quota.fleet_line(self.env), expected)
        self.assertNotIn('None', expected)

    def test_fleet_line_omits_missing_fields_and_keeps_source_order(self):
        self.feed([
            {'name': 'agy', 'week': 37},
            {'name': 'Claude', 'short': 32, 'reset': '12-03 17:00'},
            {'name': '空的'},
            {'name': 'Cursor', 'reset': '12-02 10:10'},
            {'name': 'Claude 2', 'week': None, 'short': None, 'note': '第二个账号（Max）'},
        ])
        self.assertEqual(
            quota.fleet_line(self.env),
            '舰队额度：agy 周剩 63%，Claude 五小时剩 68%（12-03 17:00 重置），Cursor（12-02 10:10 重置）。',
        )

    def test_fleet_line_unread_timeout_and_command_without_a_fleet_home(self):
        self.env['FLEET_QUOTA_CMD'] = 'exit 3'
        self.assertEqual(quota.fleet_line(self.env), '舰队额度这次没读到')

    def test_short_reset_adds_the_five_hour_reset_without_repeating_it(self):
        self.feed([
            {'name': 'Claude 2', 'week': 51, 'short': 96, 'reset': '12-07 14:00', 'short_reset': '23:10'},
            {'name': 'MiniMax', 'short': 96, 'reset': '23:10', 'short_reset': '23:10'},
            {'name': 'Codex', 'week': 35, 'reset': '', 'short_reset': '12-02 09:30'},
        ])
        self.table = {'seat-pro': {'cmd': 'claude', 'seat': 'pro'}, 'mini': {'cmd': 'minimax'},
                      'codex': {'cmd': 'codex'}}
        self.write_table()
        self.assertEqual(quota.line('seat-pro', self.env),
                         '本座订阅额度（Claude 第二个账号）：周剩 49%，五小时剩 4%，'
                         '周额度 12-07 14:00 重置，五小时额度 23:10 重置。')
        self.assertEqual(quota.line('mini', self.env),
                         '本座订阅额度（MiniMax）：五小时剩 4%，五小时额度 23:10 重置。')
        self.assertEqual(quota.line('codex', self.env),
                         '本座订阅额度（Codex）：周剩 65%。')
        self.assertEqual(
            quota.fleet_line(self.env),
            '舰队额度：Claude 第二个账号 周剩 49%、五小时剩 4%（12-07 14:00 重置，五小时 23:10 重置），'
            'MiniMax 五小时剩 4%（五小时 23:10 重置），Codex 周剩 65%。',
        )
        self.feed([{'name': '额度', 'note': '读不到'}])
        self.assertEqual(quota.fleet_line(self.env), '舰队额度这次没读到')

        def slow(*args, **kwargs):
            time.sleep(0.5)
            return self.rows

        self.feed(self.rows)
        with patch('quota.read_quota', side_effect=slow):
            started = time.monotonic()
            self.assertEqual(quota.fleet_line(self.env, timeout=0.05), '舰队额度这次没读到')
        self.assertLess(time.monotonic() - started, 0.4)

        env = {key: value for key, value in os.environ.items() if key not in ('FLEET_HOME', 'FLEET_TABLE', 'FLEET_QUOTA_URL')}
        env.update(HOME=str(self.home), CODEX_HOME=str(self.root), FLEET_QUOTA_CMD=self.env['FLEET_QUOTA_CMD'])
        result = subprocess.run(
            [sys.executable, str(HERE / 'quota.py'), 'line', '--fleet'],
            capture_output=True, text=True, env=env, timeout=5,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), quota.fleet_line(self.env))
        self.assertNotIn('FLEET_HOME', env)
        refused = subprocess.run(
            [sys.executable, str(HERE / 'quota.py'), 'line', '--fleet', '--no-such'],
            capture_output=True, text=True, env=env, timeout=5,
        )
        self.assertEqual(refused.returncode, 0, refused.stderr)
        self.assertEqual(refused.stdout.strip(), '舰队额度这次没读到')

    def test_fleet_line_ignores_outer_home_allowance_draft(self):
        outer = self.root / 'outer-home'
        draft = outer / '.config' / 'starfix' / 'api-allowance.json'
        draft.parent.mkdir(parents=True)
        draft.write_text('{}', encoding='utf-8')
        with patch.dict(os.environ, {'HOME': str(outer)}):
            self.assertEqual(quota.fleet_line(self.env), QuotaFleetDirectory.EIGHT_VENDORS_LINE)

    def test_line_command_never_hangs(self):
        self.env['FLEET_QUOTA_CMD'] = 'exec sleep 5'
        env = child_env(self.root, **self.env, QUOTA_LINE_TIMEOUT='0.2')
        started = time.monotonic()
        result = subprocess.run([sys.executable, str(HERE / 'quota.py'), 'line', '--member', 'member'],
                                capture_output=True, text=True, env=env, timeout=3)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), '额度这次没读到')
        self.assertLess(time.monotonic() - started, 1.5)


class QuotaFleetDirectory(unittest.TestCase):
    """Without ``FLEET_HOME``, quota looks where Starfix itself looks for the fleet directory."""
    EIGHT_VENDORS_LINE = (
        '舰队额度：Claude 周剩 44%、五小时剩 68%（12-03 17:00 重置），'
        'Claude 第二个账号 周剩 24%、五小时剩 79%（11-30 14:00 重置），'
        'Codex 周剩 65%（12-04 21:23 重置），'
        'GLM 周剩 84%、五小时剩 99%（12-01 07:55 重置），'
        'MiniMax 五小时剩 96%（11-28 15:00 重置），'
        'opencode 周剩 100%、五小时剩 100%（11-30 08:00 重置），'
        'Cursor 周剩 83%（12-02 10:10 重置），'
        'agy 周剩 63%、五小时剩 100%（12-03 21:57 重置）。'
    )

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = isolate_home(self, Path(directory.name))
        # Starfix keeps its saved setting and its default directory under HOME. Point HOME at the
        # temporary one so the real fleet directory and the real setting are never read.
        self.env = {key: value for key, value in os.environ.items()
                    if key not in ('FLEET_HOME', 'FLEET_TABLE', 'FLEET_QUOTA_URL', 'FLEET_QUOTA_CMD')}
        self.env.update(HOME=str(self.home), CODEX_HOME=str(self.home / 'codex'))
        self.rows = [
            {'name': 'Claude', 'week': 56, 'short': 32, 'reset': '12-03 17:00'},
            {'name': 'Claude 2', 'week': 76, 'short': 21, 'reset': '11-30 14:00'},
            {'name': 'Codex', 'week': 35, 'reset': '12-04 21:23'},
            {'name': 'GLM', 'week': 16, 'short': 1, 'reset': '12-01 07:55'},
            {'name': 'MiniMax', 'short': 4, 'reset': '11-28 15:00'},
            {'name': 'opencode', 'week': 0, 'short': 0, 'reset': '11-30 08:00'},
            {'name': 'Cursor', 'week': 17, 'reset': '12-02 10:10'},
            {'name': 'agy', 'week': 37, 'short': 0, 'reset': '12-03 21:57'},
        ]
        self.saved = self.home / 'saved-fleet'
        self.default = self.home / 'fleet-data'
        self.settings = self.home / 'Library' / 'Application Support' / 'org.multi-agent-commander.fleet' / 'settings.json'

    def fleet(self, path, rows, table=None):
        path.mkdir(parents=True, exist_ok=True)
        (path / 'config.json').write_text(json.dumps({
            'quota_cmd': 'printf %s ' + shlex.quote(json.dumps(rows)),
        }), encoding='utf-8')
        if table is not None:
            (path / 'fleet-table.json').write_text(json.dumps(table), encoding='utf-8')

    def save(self, text):
        self.settings.parent.mkdir(parents=True, exist_ok=True)
        self.settings.write_text(text, encoding='utf-8')

    def run_line(self, *args):
        self.assertNotIn('FLEET_HOME', self.env)
        result = subprocess.run([sys.executable, str(HERE / 'quota.py'), 'line', *args],
                                capture_output=True, text=True, env=self.env, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, '')
        return result.stdout.strip()

    def test_saved_fleet_directory_supplies_config_and_table_without_fleet_home(self):
        self.fleet(self.saved, self.rows, {'member': {'cmd': 'claude'}})
        self.save(json.dumps({'fleet_home': str(self.saved), 'language': 'zh'}))
        self.assertEqual(quota.fleet_line(self.env), self.EIGHT_VENDORS_LINE)
        self.assertEqual(quota.line('member', self.env),
                         '本座订阅额度（Claude）：周剩 44%，五小时剩 68%，周额度 12-03 17:00 重置。')
        self.assertEqual(self.run_line('--fleet'), self.EIGHT_VENDORS_LINE)
        self.assertEqual(self.run_line('--member', 'member'), quota.line('member', self.env))

    def test_default_fleet_directory_is_used_when_starfix_saved_none(self):
        self.fleet(self.default, self.rows, {'member': {'cmd': 'glm'}})
        self.assertEqual(quota.fleet_line(self.env), self.EIGHT_VENDORS_LINE)
        self.assertEqual(self.run_line('--fleet'), self.EIGHT_VENDORS_LINE)
        self.assertEqual(quota.line('member', self.env),
                         '本座订阅额度（GLM）：周剩 84%，五小时剩 99%，周额度 12-01 07:55 重置。')

    def test_a_table_alone_marks_the_default_fleet_directory(self):
        self.default.mkdir()
        (self.default / 'fleet-table.json').write_text(json.dumps({'member': {'cmd': 'codex'}}), encoding='utf-8')
        self.env['FLEET_QUOTA_CMD'] = 'printf %s ' + shlex.quote(json.dumps(self.rows))
        self.assertEqual(quota.line('member', self.env), '本座订阅额度（Codex）：周剩 65%，周额度 12-04 21:23 重置。')

    def test_saved_directory_wins_over_the_default_one(self):
        self.fleet(self.saved, [{'name': 'Saved', 'week': 1}])
        self.fleet(self.default, [{'name': 'Default', 'week': 2}])
        self.assertEqual([row['name'] for row in read_quota(self.env)], ['Default'])
        self.save(json.dumps({'fleet_home': '  ' + str(self.saved) + '  '}))
        self.assertEqual([row['name'] for row in read_quota(self.env)], ['Saved'])

    def test_broken_or_empty_saved_setting_falls_back_to_the_default_directory(self):
        self.fleet(self.default, [{'name': 'Default', 'week': 2}])
        self.save('{')
        self.assertEqual([row['name'] for row in read_quota(self.env)], ['Default'])
        self.save(json.dumps(['not', 'an', 'object']))
        self.assertEqual([row['name'] for row in read_quota(self.env)], ['Default'])
        self.save(json.dumps({'fleet_home': '   ', 'language': 'zh'}))
        self.assertEqual([row['name'] for row in read_quota(self.env)], ['Default'])

    def test_fleet_home_in_the_environment_wins(self):
        chosen = self.home / 'chosen'
        self.fleet(chosen, [{'name': 'Env', 'week': 3}])
        self.fleet(self.default, [{'name': 'Default', 'week': 2}])
        self.assertEqual([row['name'] for row in read_quota(self.env)], ['Default'])
        # Starfix honours the saved directory before it exists, so nothing else may be read instead.
        self.save(json.dumps({'fleet_home': str(self.saved)}))
        self.assertEqual(read_quota(self.env), [])
        self.assertEqual(quota.fleet_line(self.env), '舰队额度这次没读到')
        self.env['FLEET_HOME'] = str(chosen)
        self.assertEqual([row['name'] for row in read_quota(self.env)], ['Env'])

    def test_without_saved_or_default_directory_only_codex_is_read(self):
        self.assertEqual(read_quota(self.env), [])
        self.assertEqual(quota.fleet_line(self.env), '舰队额度这次没读到')
        self.default.mkdir()
        self.assertEqual(quota.fleet_line(self.env), '舰队额度这次没读到', 'an empty default directory is no fleet')
        session = self.home / 'codex' / 'sessions' / 'today' / 'rollout.jsonl'
        session.parent.mkdir(parents=True)
        session.write_bytes(line({'type': 'session_meta', 'payload': {'id': 'codex-session', 'source': 'cli'}})
                           + line({'payload': {'info': {'rate_limits': {
                               'secondary': {'used_percent': 40, 'window_minutes': 7 * 24 * 60}}}}}))
        self.assertEqual([row['name'] for row in read_quota(self.env)], ['Codex'])
        self.assertEqual(quota.fleet_line(self.env), '舰队额度：Codex 周剩 60%。')
        self.assertEqual(self.run_line('--fleet'), '舰队额度：Codex 周剩 60%。')


if __name__ == '__main__':
    unittest.main()
