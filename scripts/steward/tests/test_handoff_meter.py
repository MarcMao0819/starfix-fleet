import json
import os
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from sessions import agents
from sessions.transcript import LiveLog
from steward import _handoff_io as io
from steward.universal_steward import UniversalSteward


class ThresholdTests(unittest.TestCase):
    def test_coding_profiles_keep_codex_transport(self):
        for expected, kwargs in (
            ('glm', {'model': 'zai/GLM-5.4'}),
            ('minimax', {'argv': ['/bin/codex', '--profile=minimax']}),
            ('glm', {'row': {'cmd': 'codex -p glm'}}),
            ('minimax', {'row': {'vendor_label': 'MiniMax M3'}}),
            ('glm', {'row': {'cmd': 'glm-crew'}}),
            ('minimax', {'model': 'MiniMax-M3', 'row': {'cmd': 'codex -p glm'}}),
            ('codex', {'model': 'gpt-6', 'row': {'cmd': 'codex -p glm'}}),
        ):
            with self.subTest(kwargs=kwargs):
                self.assertEqual(agents.effective_vendor('codex', **kwargs), expected)
                self.assertEqual(agents.transport_vendor(expected), 'codex')
        self.assertEqual(agents.effective_vendor('agy', row={'cmd': 'codex -p glm'}), 'agy')

    def test_vendor_defaults_and_reported_window(self):
        for vendor, model, window, want in (
            ('claude', 'claude-opus[1m]', None, {'percent': 65, 'tokens': 400000}),
            ('claude', 'claude-sonnet', None, {'percent': 75, 'tokens': 150000}),
            ('codex', 'gpt-6', 200000, {'percent': 75, 'tokens': 150000}),
            ('codex', 'gpt-6', None, {'percent': 65, 'tokens': 400000}),
            ('codex', 'glm-5.4', 258400, {'percent': 75}),
            ('minimax', None, None, {'percent': 75}),
            ('opencode', 'deepseek-v4', None, {'percent': 75}),
            ('cursor-agent', 'unlisted', None, {'percent': 75}),
            ('agy', None, None, {'tokens': 150000}),
        ):
            with self.subTest(vendor=vendor, model=model):
                self.assertEqual(io.resolve_threshold({}, {}, vendor=vendor, model=model, window=window), want)
        self.assertEqual(agents.model_context_window('codex', 'zai/glm-5.4'), 258400)
        self.assertEqual(agents.model_context_window('minimax'), 258400)
        self.assertEqual(io.resolve_threshold({'cmd': 'codex -m gpt-6'}, {}),
                         {'percent': 65, 'tokens': 400000})
        self.assertEqual(io.resolve_threshold({'cmd': 'codex', 'model': 'gpt-6'}, {}, vendor='claude'),
                         {'percent': 75, 'tokens': 150000})
        for profile in ('glm', 'minimax'):
            self.assertEqual(agents.reset_command(profile), '/new')
            self.assertEqual(agents.resume_flags(profile), agents.resume_flags('codex'))

    def test_member_and_team_limits_and_exact_boundary(self):
        team = {'_handoff_percent': 80, '_handoff_tokens_by_vendor': {'agy': 250000, 'codex': 170000}}
        row = {'handoff_percent': 60, 'handoff_tokens': 120000}
        self.assertTrue(io.own_line(row))
        self.assertEqual(io.resolve_threshold(row, team, vendor='agy'), {'percent': 60, 'tokens': 120000})
        self.assertEqual(io.resolve_threshold({'handoff_tokens': 300000}, team, vendor='agy'),
                         {'tokens': 150000})
        self.assertEqual(io.resolve_threshold({'handoff_percent': 65}, team, vendor='codex'),
                         {'percent': 65, 'tokens': 170000})
        self.assertFalse(io.own_line({'handoff_percent': 96, 'handoff_tokens': True}))
        self.assertEqual(io.resolve_threshold({'handoff_percent': False, 'handoff_tokens': -1}, team, vendor='agy'),
                         {'tokens': 150000})
        lower_team = {'_handoff_tokens_by_vendor': {'agy': 95000}}
        invalid_member = {'cmd': 'agy', 'handoff_tokens': 200000}
        self.assertEqual(io.resolve_threshold(invalid_member, lower_team), {'tokens': 95000})
        self.assertFalse(io.own_line(invalid_member))
        trigger = UniversalSteward._trigger
        line = io.resolve_threshold({'handoff_percent': 80}, team, vendor='agy')
        self.assertIsNone(trigger(None, line, 79.99, 149999))
        self.assertEqual(trigger(None, line, 80, 1), 'threshold')
        self.assertEqual(trigger(None, line, 0, 150000), 'threshold')

    def test_team_percent_applies_only_to_claude(self):
        team = {'_handoff_percent': 40}
        # Team 40 applies to Claude without member override
        self.assertEqual(io.resolve_threshold({}, team, vendor='claude'), {'percent': 40})
        self.assertEqual(io.resolve_threshold({'cmd': 'claude'}, team), {'percent': 40})
        # Team 40 does NOT apply to non-Claude vendors; they keep their vendor defaults
        self.assertEqual(io.resolve_threshold({}, team, vendor='glm'), {'percent': 75})
        self.assertEqual(io.resolve_threshold({'cmd': 'codex -p glm'}, team), {'percent': 75})
        self.assertEqual(io.resolve_threshold({}, team, vendor='codex', model='glm-5.4', window=258400), {'percent': 75})
        self.assertEqual(io.resolve_threshold({}, team, vendor='minimax'), {'percent': 75})
        self.assertEqual(io.resolve_threshold({}, team, vendor='cursor-agent'), {'percent': 75})
        self.assertEqual(io.resolve_threshold({}, team, vendor='opencode'), {'percent': 75})
        self.assertEqual(io.resolve_threshold({}, team, vendor='codex', model='gpt-6', window=200000),
                         {'percent': 75, 'tokens': 150000})
        self.assertEqual(io.resolve_threshold({}, team, vendor='codex', model='gpt-6'),
                         {'percent': 65, 'tokens': 400000})
        self.assertEqual(io.resolve_threshold({}, team, vendor='agy'), {'tokens': 150000})
        # Member-level handoff_percent still takes precedence for any vendor
        self.assertEqual(io.resolve_threshold({'handoff_percent': 80}, team, vendor='glm'), {'percent': 80})
        self.assertEqual(io.resolve_threshold({'handoff_percent': 55}, team, vendor='agy'),
                         {'percent': 55, 'tokens': 150000})
    # Without a team threshold, each vendor uses its own default.
        for vendor, model, window, want in (
            ('claude', 'claude-opus[1m]', None, {'percent': 65, 'tokens': 400000}),
            ('claude', 'claude-sonnet', None, {'percent': 75, 'tokens': 150000}),
            ('codex', 'gpt-6', 200000, {'percent': 75, 'tokens': 150000}),
            ('codex', 'gpt-6', None, {'percent': 65, 'tokens': 400000}),
            ('glm', None, None, {'percent': 75}),
            ('minimax', None, None, {'percent': 75}),
            ('opencode', 'deepseek-v4', None, {'percent': 75}),
            ('cursor-agent', 'unlisted', None, {'percent': 75}),
            ('agy', None, None, {'tokens': 150000}),
        ):
            with self.subTest(vendor=vendor, model=model, window=window):
                self.assertEqual(io.resolve_threshold({}, {}, vendor=vendor, model=model, window=window), want)


class MeterFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.path = self.root / 'member.jsonl'

    def write(self, path, rows):
        path.write_text(''.join(json.dumps(row) + '\n' for row in rows), encoding='utf-8')


class RecordTests(MeterFixture):
    def test_rollout_current_input_and_window_precedence(self):
        for model, vendor, n in (('glm-5.4', 'glm', 193799), ('MiniMax-M3.1-Flash', 'minimax', 8718)):
            with self.subTest(model=model):
                self.write(self.path, [
                    {'type': 'event_msg', 'payload': {'type': 'task_started', 'model_context_window': 258400}},
                    {'type': 'turn_context', 'payload': {'model': model}},
                    {'type': 'event_msg', 'payload': {'type': 'token_count', 'info': {
                        'model_context_window': 1000000, 'total_token_usage': {'input_tokens': 900000},
                        'last_token_usage': {'input_tokens': n, 'cached_input_tokens': 100, 'output_tokens': 3}}}},
                ])
                meter = io.read_usage('codex', self.path)
                self.assertEqual((meter['used'], meter['window'], meter['vendor'], meter['model']),
                                 (n, 258400, vendor, model))
                self.assertFalse(meter['estimated'])
                self.assertLess(meter['percent'], 75)
                _, live, _ = LiveLog().read('codex', self.path, None, None, 10, None)
                self.assertEqual(live, {'used': n, 'window': 258400})

    def test_empty_failed_zero_and_estimated_turns(self):
        start = {'type': 'event_msg', 'payload': {'type': 'task_started', 'model_context_window': 234567}}
        turn = {'type': 'turn_context', 'payload': {'model': 'glm-5.4'}}
        error = {'type': 'event_msg', 'payload': {'type': 'task_complete', 'error': {'http_status_code': 429}}}
        self.write(self.path, [start, turn, error])
        meter = io.read_usage('glm', self.path)
        self.assertEqual((meter['used'], meter['window'], meter['percent']), (None, 234567, None))
        self.write(self.path, [start, turn, {'type': 'response_item', 'payload': {
            'type': 'message', 'role': 'user', 'content': [{'type': 'input_text', 'text': 'test prompt'}]}}, error])
        meter = io.read_usage('glm', self.path)
        self.assertTrue(meter['estimated'])
        self.assertEqual(meter['window'], 234567)
        zero = {'type': 'event_msg', 'payload': {'type': 'token_count', 'info': {
            'last_token_usage': {'input_tokens': 0, 'cached_input_tokens': 0}}}}
        self.write(self.path, [start, turn, zero])
        meter = io.read_usage('glm', self.path)
        self.assertEqual((meter['used'], meter['window'], meter['percent'], meter['estimated']),
                         (0, 234567, 0, False))
        self.write(self.path, [])
        self.assertIsNone(io.read_usage('glm', self.path))

    def test_rollout_without_turn_context_can_identify_its_provider(self):
        self.write(self.path, [{'type': 'session_meta', 'payload': {'model_provider': 'ZAI'}},
                               {'type': 'event_msg', 'payload': {'type': 'task_started', 'model_context_window': 258400}}])
        meter = io.read_usage('codex', self.path)
        self.assertEqual((meter['vendor'], meter['model'], meter['used']), ('glm', None, None))

    def test_claude_model_from_the_record_and_explicit_zero(self):
        self.write(self.path, [{'type': 'assistant', 'message': {'model': 'claude-test[1m]',
                   'stop_reason': 'end_turn', 'usage': {'input_tokens': 0, 'output_tokens': 2}}}])
        meter = io.read_usage('claude', self.path)
        self.assertEqual((meter['used'], meter['model'], meter['window']), (0, 'claude-test[1m]', 1000000))

    def test_cursor_uses_only_the_bound_member_and_chat(self):
        self.write(self.path, [{'role': 'user', 'message': {'content': [{'type': 'text', 'text': 'test'}]}}])
        logs = self.root / 'logs'
        logs.mkdir()
        def result(name, session, inputs, ok=True):
            return {'type': 'result', 'name': name, 'chat': session, 'model': 'fixture',
                    'ok': ok, 'usage': {'inputTokens': inputs, 'cacheReadTokens': 7,
                                         'outputTokens': 99, 'contextWindow': 80000}}
        self.write(logs / 'seat.jsonl', [result('seat', 'assigned', 10), result('seat', 'other', 60),
                                          result('seat', 'assigned', 0, False)])
        self.write(logs / 'other.jsonl', [result('other', 'assigned', 10**6)])
        with patch.dict(os.environ, {'FLEET_CURSOR_LOG_DIR': str(logs)}):
            meter = io.read_usage('cursor-agent', self.path, session='assigned', member='seat')
            self.assertEqual((meter['used'], meter['window'], meter['model'], meter['estimated']),
                             (17, 80000, 'fixture', False))
            unknown = io.read_usage('cursor-agent', self.path, session='new', member='seat')
            self.assertTrue(unknown['estimated'])
            self.assertIsNone(unknown['measured_tokens'])
            no_window = result('seat', 'assigned', 10)
            del no_window['usage']['contextWindow']
            self.write(logs / 'seat.jsonl', [no_window])
            fallback = io.read_usage('cursor-agent', self.path, session='assigned', member='seat')
            self.assertTrue(fallback['estimated'])
            self.assertEqual(fallback['measured_tokens'], 17)
            escaped = io.read_usage('cursor-agent', self.path, session='assigned', member='../other')
            self.assertTrue(escaped['estimated'])
            self.write(logs / 'seat.jsonl', [{'chat': 'assigned', 'name': 'seat', 'type': 'start'},
                                             {'chat': 'assigned', 'name': 'seat', 'type': 'tool'},
                                             result('seat', 'assigned', 100000)])
            multi = io.read_usage('cursor-agent', self.path, session='assigned', member='seat')
            self.assertTrue(multi['estimated'])
            self.assertLess(multi['used'], 100000)


class SqliteMeterTests(MeterFixture):
    def setUp(self):
        super().setUp()
        env = patch.dict(os.environ, HOME=str(self.root), XDG_DATA_HOME=str(self.root / 'data'),
                         XDG_CACHE_HOME=str(self.root / 'cache'), XDG_CONFIG_HOME=str(self.root / 'config'))
        env.start()
        self.addCleanup(env.stop)

    def test_opencode_uses_the_record_then_the_local_model_window(self):
        data_dir = self.root / 'data' / 'opencode'
        config_dir = self.root / 'config' / 'opencode'
        data_dir.mkdir(parents=True)
        config_dir.mkdir(parents=True)
        db = data_dir / 'opencode.db'
        with closing(sqlite3.connect(db)) as conn, conn:
            conn.execute('CREATE TABLE kv(key text, value text)')
            conn.execute('INSERT INTO kv VALUES(?,?)', ('models-dev:v2:catalog', json.dumps({'body': {
                'opencode-go': {'models': {'deepseek-v4.1-flash': {'limit': {'context': 1_000_000}}}},
                'other': {'models': {'deepseek-v4.1-flash': {'limit': {'context': 128_000}}}},
                'minimax-cn-coding-plan': {'models': {'MiniMax-M4': {'limit': {'context': 1_000_000}}}},
            }})))
            conn.execute('CREATE TABLE message(id text,session_id text,time_created integer,data text)')
            cases = (
                ('deepseek', 'opencode-go', 'deepseek-v4.1-flash', None, 1_000_000),
                ('minimax', 'minimax-cn-coding-plan', 'MiniMax-M4', None, 524_288),
                ('ergo', 'explabs', 'ergo-1.0', None, 917_496),
                ('record', 'explabs', 'ergo-1.0', 800_000, 800_000),
                ('fallback', 'missing', 'deepseek-v4.1-flash', None, 200_000),
                ('ambiguous', None, 'deepseek-v4.1-flash', None, 200_000),
            )
            for sid, provider, model, reported, _ in cases:
                data = {'role': 'assistant', 'tokens': {'input': 107_097},
                        'model': {'id': model, 'limit': {'context': reported}}}
                if provider:
                    data['providerID'] = provider
                conn.execute('INSERT INTO message VALUES(?,?,?,?)', (sid, sid, 1, json.dumps(data)))
        (config_dir / 'opencode.jsonc').write_text('''{
            // Config overrides the catalog and can add a model.
            "provider": {
                "minimax-cn-coding-plan": {"models": {"MiniMax-M4": {"limit": {"context": 524288}}}},
                "explabs": {"models": {"ergo-1.0": {"limit": {"context": 917496}}}},
            },
        }''', encoding='utf-8')

        self.assertEqual(io.resolve_threshold({}, {'_handoff_percent': 40}, vendor='opencode'), {'percent': 75})
        line = io.resolve_threshold({'handoff_percent': 40}, {}, vendor='opencode')
        for sid, _, _, _, expected in cases:
            with self.subTest(session=sid):
                meter = io.read_usage('opencode', db, session=sid)
                self.assertEqual((meter['used'], meter['measured_tokens']), (107_097, 107_097))
                self.assertEqual(meter['window'], expected)
                self.assertEqual(meter['estimated'], expected == 200_000)
                self.assertIsNone(UniversalSteward._trigger(None, line, meter['percent'], meter['used'],
                                                            estimated=meter['estimated']))
        self.assertEqual(UniversalSteward._trigger(None, line, 40, 107_097), 'threshold')
        self.assertEqual(UniversalSteward._trigger(None, {'tokens': 100_000}, 53.5, 107_097,
                                                   estimated=True), 'threshold')

    def test_legacy_step_sample_beats_summary_and_estimate_uses_only_target_parts(self):
        db = self.root / 'legacy.db'
        with sqlite3.connect(db) as c:
            c.execute('CREATE TABLE message(id text,session_id text,time_created integer,data text)')
            c.execute('CREATE TABLE part(id text,session_id text,message_id text,time_created integer,data text)')
            for sid in ('old', 'estimate'):
                c.execute('INSERT INTO message VALUES(?,?,?,?)', ('a-' + sid, sid, 1,
                          json.dumps({'role': 'assistant', 'modelID': 'deepseek-test',
                                      'tokens': {'input': 12_000}} if sid == 'old' else {'role': 'assistant'})))
            for i, n in ((1, 100), (2, 17)):
                c.execute('INSERT INTO part VALUES(?,?,?,?,?)', (str(i), 'old', 'a-old', i,
                          json.dumps({'type': 'step-finish', 'tokens': {'input': n}})))
            c.execute('INSERT INTO part VALUES(?,?,?,?,?)', ('text', 'estimate', 'a-estimate', 5,
                      json.dumps({'type': 'text', 'text': 'test text'})))
        exact = io.read_usage('opencode', db, session='old')
        self.assertEqual((exact['used'], exact['model']), (17, 'deepseek-test'))
        estimated = io.read_usage('opencode', db, session='estimate')
        self.assertEqual((estimated['used'], estimated['estimated']), (4002, True))

    def test_opencode_v2_and_legacy_use_last_valid_target_request(self):
        for version in (1, 2):
            with self.subTest(version=version):
                db = self.root / f'v{version}.db'
                with sqlite3.connect(db) as conn:
                    mt = 'message' if version == 1 else 'session_message'
                    st = 'session' if version == 1 else 'session_v2'
                    conn.execute(f'CREATE TABLE {st}(id text, tokens_input integer, model text)')
                    conn.execute(f'INSERT INTO {st} VALUES(?,?,?)', ('target', 999999, '{"id":"deepseek-v4"}'))
                    conn.execute(f'CREATE TABLE {mt}(id text,session_id text,time_created integer,type text,data text)')
                    def put(i, sid, typ, **data):
                        conn.execute(f'INSERT INTO {mt} VALUES (?,?,?,?,?)',
                                     (str(i), sid, i, typ, json.dumps(dict(data, role=typ))))
                    put(1, 'target', 'assistant', tokens={'input': 1})
                    put(2, 'target', 'assistant', tokens={'input': 13, 'cache': {'read': 30, 'write': 7},
                                                         'output': 15, 'reasoning': 5}, modelID='deepseek-v4')
                    put(3, 'target', 'assistant', tokens={'input': 99000}, error={'status': 429})
                    put(4, 'target', 'user', tokens={'input': 1000})
                    put(5, 'other', 'assistant', tokens={'input': 50000})
                    put(6, 'zero', 'assistant', tokens={'input': 0}, finish='stop')
                meter = io.read_usage('opencode', db, session='target')
                self.assertEqual((meter['used'], meter['window'], meter['estimated']), (50, 200000, True))
                self.assertEqual(io.read_usage('opencode', db, session='zero')['used'], 0)
                self.assertIsNone(io.read_usage('opencode', db))
                self.assertIsNone(io.read_usage('opencode', db, session='absent'))

    def test_agy_metadata_zero_empty_and_wal(self):
        from sessions.test_agy import conversation, generation, proto_varint, usage_blob
        db = self.root / 'conversation.db'
        conversation(db, [])
        self.assertIsNone(io.read_usage('agy', db))
        writer = sqlite3.connect(db)
        self.addCleanup(writer.close)
        writer.execute('PRAGMA journal_mode=WAL')
        writer.execute('PRAGMA wal_autocheckpoint=0')
        def insert(i, blob):
            writer.execute('INSERT INTO gen_metadata VALUES(?,?,0)', (i, generation('gemini-4-neon', '', blob)))
            writer.commit()
        insert(1, usage_blob('r1', 2064, 8937, total_out=300))
        self.assertEqual(io.read_usage('agy', db)['used'], 11_001)
        writer.execute('BEGIN IMMEDIATE')
        writer.execute('UPDATE gen_metadata SET data=? WHERE idx=1', (generation('gemini-4-neon', '', proto_varint(2, 0)),))
        from sessions import agy_reader
        with patch.dict(agy_reader._conversation_cache, clear=True):
            self.assertEqual(io.read_usage('agy', db)['used'], 11_001)
        writer.commit()
        insert(2, proto_varint(2, 0))
        meter = io.read_usage('agy', db)
        self.assertEqual((meter['used'], meter['percent'], meter['estimated']), (0, 0, False))

    def test_agy_copy_with_a_commit_between_database_and_wal(self):
        self.check_agy_copy_during_commit(checkpoint=False)

    def test_agy_checkpoint_between_copies_retries_the_database(self):
        self.check_agy_copy_during_commit(checkpoint=True)

    def check_agy_copy_during_commit(self, *, checkpoint):
        from sessions import agy_reader
        from sessions.test_agy import conversation, generation, usage_blob
        db = self.root / 'writer.db'
        wal = db.with_name(db.name + '-wal')
        conversation(db, [], [generation('neon', '', usage_blob('before', 100, 200))])
        with closing(sqlite3.connect(db)) as keeper:
            keeper.execute('PRAGMA journal_mode=WAL')
        copied_db, committed, finished_read = threading.Event(), threading.Event(), threading.Event()
        errors = []

        def append_metadata():
            try:
                with closing(sqlite3.connect(db)) as writer:
                    writer.execute('PRAGMA wal_autocheckpoint=0')
                    if not copied_db.wait(5):
                        raise TimeoutError('database copy did not start')
                    writer.execute('INSERT INTO gen_metadata VALUES(1,?,0)',
                                   (generation('neon', '', usage_blob('after', 2282, 8936)),))
                    writer.commit()
                    self.assertGreater(wal.stat().st_size, 0)
                    if checkpoint:
                        self.assertEqual(writer.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone(), (0, 0, 0))
                        self.assertEqual(wal.stat().st_size, 0)
                    committed.set()
                    if not finished_read.wait(5):
                        raise TimeoutError('reader did not finish')
            except Exception as error:
                errors.append(error)
            finally:
                committed.set()

        writer = threading.Thread(target=append_metadata)
        writer.start()
        real_copy = agy_reader.copy_file
        copied = []

        def copy(src, dst):
            result = real_copy(src, dst)
            self.assertNotEqual(Path(dst).parent, db.parent)
            copied.append(Path(src).name)
            if Path(src) == db:
                copied_db.set()
                self.assertTrue(committed.wait(5))
            return result

        try:
            with patch.object(agy_reader, 'copy_file', side_effect=copy):
                self.assertEqual(agy_reader.context_of(db)['used'], 11_218)
        finally:
            copied_db.set()
            finished_read.set()
            writer.join(5)
        self.assertFalse(errors)
        self.assertFalse(writer.is_alive())
        if checkpoint:
            self.assertGreaterEqual(copied.count(db.name), 2)
        else:
            self.assertEqual(copied, [db.name, db.name + '-wal', db.name + '-shm'])

    def test_agy_continuous_checkpoints_return_unknown(self):
        from sessions import agy_reader
        from sessions.test_agy import conversation, generation, usage_blob
        db = self.root / 'rotating.db'
        conversation(db, [], [generation('neon', '', usage_blob('before', 100, 200))])
        real_copy = agy_reader.copy_file
        with closing(sqlite3.connect(db)) as writer:
            writer.execute('PRAGMA journal_mode=WAL')
            def copy(src, dst):
                result = real_copy(src, dst)
                if Path(src) == db:
                    writer.execute('INSERT INTO gen_metadata(data) VALUES(?)',
                                   (generation('neon', '', usage_blob('moving', 2282, 8936)),))
                    writer.commit()
                    self.assertEqual(writer.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone(), (0, 0, 0))
                return result
            with patch.object(agy_reader, 'copy_file', side_effect=copy):
                self.assertIsNone(agy_reader.context_of(db))
            self.assertEqual(agy_reader.context_of(db)['used'], 11_218)
