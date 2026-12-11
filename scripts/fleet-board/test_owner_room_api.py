"""Owner-room acceptance over the real board GET handler and private fixture files."""
import base64
import contextlib
import http.client
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

import server
import board
import owner_room_api
SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS / 'tests' / 'fixtures'))
from fleet_env import child_env, module_fixture

sys.path.insert(0, str(SCRIPTS / 'relay' / 'tests'))
from test_owner_room import POLICY_CASES, configure

setUpModule, tearDownModule = module_fixture()

LOG = '/api/owner-room/log'
FILE = '/api/owner-room/file'
TOKEN = 'owner-room-fixture-token'
PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAACklEQVR42mMAAQAABQABDQottAAAAABJRU5ErkJggg==')
ROOM_ID = 'room-' + 'a' * 32
# Journal stamps are local wall time; the room reports them in ISO with this machine's offset.
from datetime import date, datetime, timedelta  # noqa: E402
DAY = date.today().isoformat()
AT = f'{DAY} 14:05:09'
OFFSET = datetime.fromisoformat(AT).astimezone().isoformat()[19:]


class OwnerRoomApiTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name) / "fleet's private room"
        self.home.mkdir()
        self.chat = self.home / 'owner-chat.jsonl'
        configure(self.home, '{}', {})
        env = patch.dict(os.environ, child_env(self.home))
        env.start()
        self.addCleanup(env.stop)

        class Handler(server.Handler):
            paths = {'root': str(self.home), 'fleet_table': str(self.home / 'fleet-table.json'),
                     'demo': False, 'activator': str(self.home / 'absent-tasks'), 'snapshot': None,
                     'steward': str(self.home / 'absent-status')}

            def transcript_tabs(self, *args, **kwargs):
                raise AssertionError('owner-room must not query transcript tabs')

        self.http = server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.http.owner_token = TOKEN
        self.http.RequestHandlerClass.member_activity = type('Activity', (), {'read': lambda *a, **kw: ({}, False)})()
        worker = threading.Thread(target=self.http.serve_forever, kwargs={'poll_interval': 0.005})
        worker.start()
        self.addCleanup(self.http.server_close)
        self.addCleanup(worker.join, 5)
        self.addCleanup(self.http.shutdown)

    def get(self, route, token=TOKEN, method='GET', **query):
        headers = {'X-Starfix-Owner': token} if token is not None else {}
        client = http.client.HTTPConnection(*self.http.server_address, timeout=5)
        try:
            client.request(method, route + ('?' + urlencode(query) if query else ''), headers=headers)
            response = client.getresponse()
            body = response.read()
            if (response.getheader('Content-Type') or '').startswith('application/json'):
                body = json.loads(body)
            return response.status, body, dict(response.getheaders())
        finally:
            client.close()

    def page(self, member='alpha', **query):
        code, response, _ = self.get(LOG, member=member, **query)
        self.assertEqual(code, 200)
        return response

    def append(self, *rows):
        with self.chat.open('ab') as handle:
            for row in rows:
                handle.write(row if isinstance(row, bytes) else (json.dumps(row, ensure_ascii=False) + '\n').encode())

    def owner(self, ident='say-1-1', member='alpha', state='delivered', stamp=AT, **fields):
        return {'ts': stamp, 'room': True, 'recipientKey': member, 'from': '负责人', 'deliveryId': ident,
                'to': '旧名字', 'text': '负责人正文 <b>原文</b>', 'deliveryState': state, **fields}

    def member(self, key='alpha', ident=ROOM_ID, **fields):
        return {'ts': AT, 'from': '旧成员名', 'from_key': key, 'to': '负责人', 'room': True,
                'text': '成员回话', 'id': ident, 're': 'say-1-1', **fields}

    def test_room_policy_matrix_matches_cli_and_board_capability(self):
        for label, config, extra, enabled in POLICY_CASES:
            with self.subTest(case=label):
                table = configure(self.home, config, extra)
                board = self.get('/api/board', token=None)[1]
                keys = {row['key'] for row in board['members'] if row.get('capabilities') == ['owner_room']}
                self.assertEqual(keys, enabled)
                for key in (*table, 'unknown'):
                    page = self.page(key)
                    self.assertEqual(page['enabled'], key in enabled)
                    self.assertEqual(page['member_key'], key)
                    if key not in enabled:
                        self.assertEqual(page, {'enabled': False, 'member_key': key, 'member_name': None,
                                                'rev': 0, 'reset': False, 'waiting_since': None,
                                                'reply_template': None, 'rows': []})

    def test_get_routes_require_owner_token_and_are_read_only(self):
        for route, query in ((LOG, {'member': 'alpha'}), (FILE, {'member': 'alpha', 'id': ROOM_ID, 'i': 0})):
            with self.subTest(route=route):
                self.assertEqual(self.get(route, token=None, **query)[0], 403)
                self.assertEqual(self.get(route, token='wrong', **query)[0], 403)
                self.assertEqual(self.get(route, method='POST', **query)[0], 405)
        for query in ({}, {'member': '../alpha'}, {'member': 'alpha', 'since': '-1'},
                      {'member': 'alpha', 'since': ''}, {'member': 'alpha', 'since': '²'}):
            self.assertEqual(self.get(LOG, **query)[0], 400)
        self.assertEqual(self.get(FILE, member='alpha', id=ROOM_ID, i='-1')[0], 400)
        self.assertFalse(self.chat.exists(), 'the read routes must not create a journal')
        with patch.dict(os.environ, FLEET_HOST_SEND='1'):
            self.assertEqual(self.get(LOG, member='alpha')[0], 403)
            with patch.object(server.Handler, 'local_owner', return_value=True):
                self.assertFalse(self.page()['enabled'])
            self.assertFalse(any(row.get('capabilities') for row in self.get('/api/board')[1]['members']))

    def test_room_routes_keep_owner_token_rules_beside_the_roster_guard(self):
        # CAR28 merge pin (server.py do_GET): the room routes answer by the owner token while the roster
        # guard still refuses member operations on a board without a usable roster. Either branch alone is red.
        with patch.object(self.http.RequestHandlerClass, 'member_ops', None):
            code, body, _ = self.get('/api/member-options', token=None)
            self.assertEqual((code, body), (500, {'error': 'roster_unavailable'}))
            for token in (None, 'wrong'):
                self.assertEqual(self.get(LOG, token=token, member='alpha')[0], 403)
                self.assertEqual(self.get(FILE, token=token, member='alpha', id=ROOM_ID, i=0)[0], 403)
            page = self.page('alpha')
        self.assertEqual((page['enabled'], page['member_key']), (True, 'alpha'))

    def test_room_reads_an_outside_roster_zero_times_in_a_test_instance(self):
        outside_dir = tempfile.TemporaryDirectory()
        self.addCleanup(outside_dir.cleanup)
        outside = Path(outside_dir.name).resolve() / 'fleet-table.json'
        table = self.home / 'fleet-table.json'
        outside.write_bytes(table.read_bytes())
        table.unlink()
        table.symlink_to(outside)
        room = sys.modules[owner_room_api.enabled_members.__module__]
        read_object, load_json = room.read_object, board.load_json
        reads = []

        def observe(read):
            def wrapped(path):
                if path and os.path.realpath(path) == str(outside):
                    reads.append(path)
                return read(path)
            return wrapped

        with patch.object(room, 'read_object', observe(read_object)), \
                patch.object(board, 'load_json', observe(load_json)), \
                contextlib.redirect_stderr(io.StringIO()) as stderr:
            members = self.get('/api/board', token=None)[1]['members']
            page = self.page('alpha')
        self.assertEqual(reads, [])
        self.assertEqual(members, [])
        self.assertEqual((page['enabled'], page['rows']), (False, []))
        self.assertIn('TEST_ISOLATION_BLOCKED exit=owner_room.enabled_members', stderr.getvalue())

    def test_mixed_rows_are_split_by_key_and_legacy_chat_still_includes_all(self):
        owner = self.owner()
        member = self.member()
        self.append(owner, member, dict(owner, room=False, text='老对话'),
                    self.member('beta', 'room-' + 'b' * 32),
                    self.owner('say-2-2', 'beta'), dict(owner, room=1, text='非布尔标记'))
        self.assertEqual(len(self.get('/api/board', token=None)[1]['chat']), 6)
        renamed = configure(self.home, '{}', {'alpha': {'name': '新舰长名', 'role': 'captain', 'backend': 'tmux'}})
        self.assertEqual(self.page()['member_name'], renamed['alpha']['name'])
        page = self.page()
        rows = page['rows']
        self.assertEqual([(row['from'], row['id'], row['from_key'], row['text'], row['re']) for row in rows],
                         [('owner', 'say-1-1', None, owner['text'], None),
                          ('member', ROOM_ID, 'alpha', member['text'], 'say-1-1')])
        self.assertEqual(rows[0]['at'], f'{DAY}T14:05:09{OFFSET}')
        self.assertEqual(rows[1]['delivery'], None)
        self.assertEqual(rows[1]['files'], [])
        self.assertEqual([row['from'] for row in self.page('beta')['rows']], ['member', 'owner'])

    def test_since_is_a_byte_cursor_and_resets_after_truncation_and_rotation(self):
        self.append(self.owner(), b'root{bad}\n', b'[]\n')
        before = self.page()
        self.assertEqual(before['rev'], self.chat.stat().st_size)
        first_end = before['rows'][0]['rev']
        self.assertEqual(self.chat.read_bytes()[first_end - 1:first_end], b'\n')
        self.assertLess(first_end, before['rev'])
        raw = (json.dumps(self.member(), ensure_ascii=False) + '\n').encode()
        cut = raw.index('成'.encode()) + 1
        self.append(raw[:cut])
        partial = self.page(since=before['rev'])
        self.assertEqual(partial['rows'], [])
        self.assertEqual(partial['rev'], self.chat.stat().st_size)
        self.append(raw[cut:])
        next_page = self.page(since=partial['rev'])
        self.assertEqual([row['id'] for row in next_page['rows']], [ROOM_ID])
        self.assertEqual(next_page['rows'][0]['rev'], next_page['rev'])
        self.chat.write_bytes(b'')
        self.assertTrue(self.page(since=next_page['rev'])['reset'])
        self.append(self.owner())
        original = self.page()
        self.append(self.owner('say-2-2'))
        other_client = self.page()
        replacement = self.home / 'next.jsonl'
        replacement.write_bytes((json.dumps(self.owner('say-3-3', stamp=f'{DAY} 14:07:00'),
                                            ensure_ascii=False) + '\n\n').encode())
        replacement.replace(self.chat)
        rotated = self.page(since=original['rev'])
        self.assertTrue(rotated['reset'])
        self.assertGreater(rotated['rev'], original['rev'])
        self.assertEqual([row['id'] for row in rotated['rows']], ['say-3-3'])
        self.assertTrue(self.page(since=other_client['rev'])['reset'])
        self.assertEqual(self.page(since=rotated['rev'])['rows'], [])

    def test_rotation_resets_older_distinct_cursors_after_a_client_refreshes(self):
        self.append(self.owner())
        older = self.page()['rev']
        self.append(self.owner('say-2-2'))
        latest = self.page()['rev']
        replacement = self.home / 'replacement.jsonl'
        replacement.write_bytes(self.chat.read_bytes() + b'\n')
        replacement.replace(self.chat)
        reloaded = self.page(since=latest)
        self.assertTrue(reloaded['reset'])
        self.assertTrue(self.page(since=older)['reset'])
        self.assertFalse(self.page(since=reloaded['rev'])['reset'])

    def test_initial_page_has_last_200_rows_and_increment_can_include_more(self):
        self.append(*(self.owner(f'say-8-{n}') for n in range(205)))
        self.assertEqual(len(self.page()['rows']), 200)
        self.assertEqual(len(self.page(since=0)['rows']), 205)

    def test_delivery_queue_takes_precedence_and_keeps_reason(self):
        self.append(self.owner(state='queued'), self.owner('say-2-2', state='unconfirmed'))
        receipt = self.home / '.send-queue' / 'say-1-1.json'
        receipt.parent.mkdir()
        queued = {'id': 'say-1-1', 'recipientKey': 'alpha', 'local': True, 'status': 'queued'}
        receipt.write_text(json.dumps(queued), encoding='utf-8')
        self.assertEqual(self.page()['rows'][0]['delivery'], {'id': 'say-1-1', 'state': 'queued', 'reason': None})
        receipt.write_text(json.dumps(dict(queued, status='delivered', reason='confirmed')), encoding='utf-8')
        self.assertEqual([row['delivery'] for row in self.page()['rows']], [
            {'id': 'say-1-1', 'state': 'delivered', 'reason': 'confirmed'},
            {'id': 'say-2-2', 'state': 'unconfirmed', 'reason': None}])
        receipt.write_text(json.dumps(dict(queued, status='failed', recipientKey='beta')), encoding='utf-8')
        self.assertEqual(self.page()['rows'][0]['delivery']['state'], 'queued')
        for raw, mapped in [('submitting', 'pending-local'), ('deferred', 'pending-local'),
                            ('failed', 'queue-failed'), ('recalled', 'recalled')]:
            receipt.write_text(json.dumps(dict(queued, status=raw)), encoding='utf-8')
            self.assertEqual(self.page()['rows'][0]['delivery']['state'], mapped)

    def test_delivery_stage_is_reread_from_the_same_room_row(self):
        self.append(self.owner(state='queued'))
        receipt = self.home / '.send-queue' / 'say-1-1.json'
        receipt.parent.mkdir()
        row = {'id': 'say-1-1', 'recipientKey': 'alpha', 'status': 'deferred',
               'stage': 'queued', 'queue': 'deferred'}
        receipt.write_text(json.dumps(row), encoding='utf-8')
        before = self.page()
        self.assertEqual(before['rows'][0]['delivery']['queue'], 'deferred')
        row.pop('queue')
        receipt.write_text(json.dumps(dict(row, status='delivered', stage='written', evidence='transcript')),
                           encoding='utf-8')
        after = self.page()
        self.assertEqual(before['rev'], after['rev'])
        self.assertEqual(after['rows'][0]['delivery'], {'id': 'say-1-1', 'state': 'delivered',
                                                        'reason': None, 'stage': 'written', 'evidence': 'transcript'})

    def test_waiting_since_earliest_eligible_owner_after_last_reply(self):
        self.append(self.owner(state='failed'), self.owner('say-2-2', stamp=f'{DAY} 14:06:00'),
                    self.owner('say-3-3', stamp=f'{DAY} 14:07:00'))
        first = self.page()
        self.assertEqual(first['waiting_since'], f'{DAY}T14:06:00{OFFSET}')
        receipt = self.home / '.send-queue' / 'say-2-2.json'
        receipt.parent.mkdir()
        receipt.write_text(json.dumps({'id': 'say-2-2', 'recipientKey': 'alpha', 'local': True,
                                       'status': 'recalled'}), encoding='utf-8')
        self.assertEqual(self.page(since=first['rev'])['waiting_since'], f'{DAY}T14:07:00{OFFSET}')
        self.append(self.member(), self.owner('say-4-4', state='failed'))
        self.assertIsNone(self.page()['waiting_since'])
        self.append(self.owner('say-5-5', stamp=f'{DAY} 14:09:00'))
        self.assertEqual(self.page()['waiting_since'], f'{DAY}T14:09:00{OFFSET}')

    def test_legacy_receipt_must_address_the_members_current_terminal(self):
        self.append(self.owner(state='queued'))
        receipt = self.home / '.send-queue' / 'say-1-1.json'
        receipt.parent.mkdir()
        record = {'id': 'say-1-1', 'local': True, 'backend': 'tmux', 'status': 'delivered'}
        receipt.write_text(json.dumps(dict(record, target='alpha')), encoding='utf-8')
        self.assertEqual(self.page()['rows'][0]['delivery']['state'], 'delivered')
        receipt.write_text(json.dumps(dict(record, target='beta')), encoding='utf-8')
        self.assertEqual(self.page()['rows'][0]['delivery']['state'], 'queued')

    def test_files_are_images_from_this_members_row_only(self):
        paths = [self.home / name for name in ('ok.png', 'fake.png', 'huge.png', 'local.html', 'target.png', 'other.txt')]
        paths[0].write_bytes(PNG)
        paths[1].write_bytes(b'text')
        with paths[2].open('wb') as handle:
            handle.write(PNG)
            handle.truncate(10 * 1024 * 1024 + 1)
        paths[3].write_text('<h1>local</h1>', encoding='utf-8')
        paths[4].write_bytes(PNG)
        paths[5].write_bytes(b'other')
        self.append(self.member(files=[{'name': path.name, 'path': str(path.resolve())} for path in paths]))
        args = {'member': 'alpha', 'id': ROOM_ID}
        status, data, headers = self.get(FILE, i=0, **args)
        self.assertEqual((status, data, headers.get('Content-Type'), headers.get('Cache-Control')),
                         (200, PNG, 'image/png', 'no-store'))
        for i, expected in ((1, 415), (2, 413), (3, 404), (5, 404), (6, 404)):
            self.assertEqual(self.get(FILE, i=i, **args)[0], expected)
        self.assertEqual(self.get(FILE, member='beta', id=ROOM_ID, i=0)[0], 404)
        paths[4].unlink()
        paths[4].symlink_to(paths[0])
        self.assertEqual(self.get(FILE, i=4, **args)[0], 404)
        paths[0].unlink()
        self.assertEqual(self.get(FILE, i=0, **args)[0], 404)
        files = self.page()['rows'][0]['files']
        self.assertEqual([file['kind'] for file in files], ['image', 'image', 'image', 'html', 'image', 'other'])
        self.assertFalse(files[0]['ok'])
        self.assertTrue(files[3]['ok'])

    def test_reply_template_runs_without_environment_in_space_and_quote_path(self):
        template = self.page()['reply_template']
        self.assertTrue(template.endswith(' - --re {re}'))
        result = subprocess.run(template.replace('{re}', 'say-1-2'), shell=True, env={},
                                input='回话\n', capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertRegex(result.stdout, r'^SAID room-[a-f0-9]{32}\n$')
        self.assertEqual(json.loads(self.chat.read_bytes())['re'], 'say-1-2')
        self.assertEqual(self.page()['rows'][0]['from_key'], 'alpha')

    def test_streaming_member_updates_dedupe_preserve_order_and_clear_waiting(self):
        self.append(self.owner('say-1-1', stamp=f'{DAY} 14:05:00'))
        before = self.page()
        self.assertEqual(before['waiting_since'], f'{DAY}T14:05:00{OFFSET}')

        # First streaming chunk clears waiting_since and marks streaming=True.
        fresh = datetime.now().astimezone().strftime('%Y-%m-%d %H:%M:%S')
        self.append(self.member('alpha', ROOM_ID, text='正在整理', streaming=True, ts=fresh))
        chunk1 = self.page(since=before['rev'])
        self.assertIsNone(chunk1['waiting_since'])
        self.assertEqual(len(chunk1['rows']), 1)
        self.assertTrue(chunk1['rows'][0].get('streaming'))
        first_rev = chunk1['rows'][0]['rev']

        # Owner sends a follow-up while member is still streaming.
        self.append(self.owner('say-2-2', stamp=f'{DAY} 14:06:00', text='补充一句'))
        # Member streams another chunk and then finalizes with attachment.
        sample = self.home / 'report.png'
        sample.write_bytes(PNG)
        self.append(self.member('alpha', ROOM_ID, text='正在整理进度…', streaming=True, ts=fresh))
        chunk2 = self.page(since=chunk1['rev'])
        updated = next(r for r in chunk2['rows'] if r['id'] == ROOM_ID)
        self.assertTrue(updated.get('streaming'))
        self.assertEqual(updated['started_rev'], first_rev)
        self.assertGreater(updated['rev'], first_rev)

        self.append(self.member('alpha', ROOM_ID, text='正在整理进度…全部完成。', streaming=False,
                                ts=f'{DAY} 14:06:10',
                                files=[{'name': 'report.png', 'path': str(sample.resolve())}]))
        final_inc = self.page(since=chunk2['rev'])
        self.assertEqual([r['id'] for r in final_inc['rows']], [ROOM_ID])
        self.assertFalse(final_inc['rows'][0].get('streaming', False))
        self.assertEqual(final_inc['rows'][0]['started_rev'], first_rev)
        self.assertEqual(final_inc['rows'][0]['files'][0]['name'], 'report.png')

        # Initial full page deduplicates superseded streaming snapshots into a single row,
        # and keeps say-2-2 waiting until a reply started after say-2-2 arrives.
        full = self.page()
        self.assertEqual([r['id'] for r in full['rows']], ['say-1-1', 'say-2-2', ROOM_ID])
        self.assertEqual(full['rows'][-1]['started_rev'], first_rev)
        self.assertFalse(full['rows'][-1].get('streaming', False))
        self.assertEqual(full['waiting_since'], f'{DAY}T14:06:00{OFFSET}')
        self.append(self.member('alpha', 'room-' + 'b' * 32, text='收到补充',
                                ts=f'{DAY} 14:06:20'))
        self.assertIsNone(self.page()['waiting_since'])

        # Legacy /api/board chat skips intermediate streaming:true snapshots so Overview stays clean.
        board_chat = self.get('/api/board', token=None)[1]['chat']
        self.assertEqual([row['text'] for row in board_chat],
                         ['负责人正文 <b>原文</b>', '补充一句', '正在整理进度…全部完成。', '收到补充'])

    def test_stale_streaming_row_is_interrupted_after_90_seconds_without_rewriting(self):
        moment = datetime.now().astimezone().replace(microsecond=0)
        owner_stamp = (moment - timedelta(seconds=120)).strftime('%Y-%m-%d %H:%M:%S')
        stream_stamp = (moment - timedelta(seconds=89)).strftime('%Y-%m-%d %H:%M:%S')
        self.append(self.owner(stamp=owner_stamp))
        self.assertIsNotNone(self.page()['waiting_since'])
        self.append(self.member(text='半截', streaming=True, ts=stream_stamp))

        def row_at(when):
            with patch('owner_room_api.clock', return_value=when):
                page = self.page()
            return page, next(row for row in page['rows'] if row['id'] == ROOM_ID)

        fresh, row = row_at(moment)
        self.assertIsNone(fresh['waiting_since'])
        self.assertTrue(row['streaming'])
        self.assertNotEqual(row.get('interrupted'), True)

        boundary, row = row_at(moment + timedelta(seconds=1))
        self.assertTrue(row['streaming'])
        self.assertIsNone(boundary['waiting_since'])

        raw = self.chat.read_bytes()
        stale, row = row_at(moment + timedelta(seconds=2))
        self.assertEqual(self.chat.read_bytes(), raw)
        self.assertFalse(row['streaming'])
        self.assertTrue(row['interrupted'])
        self.assertEqual(row['text'], '半截')
        self.assertIsNone(stale['waiting_since'])

        again, row = row_at(moment)
        self.assertTrue(row['streaming'])
        self.assertNotEqual(row.get('interrupted'), True)

        continued = (moment + timedelta(seconds=2)).strftime('%Y-%m-%d %H:%M:%S')
        self.append(self.member(text='半截续上', streaming=True, ts=continued))
        restored, row = row_at(moment + timedelta(seconds=2))
        self.assertEqual(row['text'], '半截续上')
        self.assertTrue(row['streaming'])
        self.assertNotEqual(row.get('interrupted'), True)
        self.assertEqual(row.get('started_rev'), next(item['rev'] for item in again['rows'] if item['id'] == ROOM_ID))
        self.assertIsNone(restored['waiting_since'])

    def test_other_member_same_id_is_dropped_and_finalized_id_cannot_change(self):
        self.append(self.member('alpha', ROOM_ID, text='甲的话', streaming=True,
                                ts=datetime.now().astimezone().strftime('%Y-%m-%d %H:%M:%S')))
        self.append(self.member('beta', ROOM_ID, text='乙顶掉', streaming=True))
        self.assertEqual([row['text'] for row in self.page('alpha')['rows']], ['甲的话'])
        self.assertEqual(self.page('beta')['rows'], [])

        done = 'room-' + 'c' * 32
        self.append(self.member('alpha', done, text='定稿原文'))
        self.append(self.member('alpha', done, text='想改掉', streaming=True))
        self.append(self.member('alpha', done, text='中断也别改', streaming=False, interrupted=True))
        visible = [row for row in self.page('alpha')['rows'] if row['id'] == done]
        self.assertEqual([row['text'] for row in visible], ['定稿原文'])

        cut = 'room-' + 'd' * 32
        fresh = datetime.now().astimezone().strftime('%Y-%m-%d %H:%M:%S')
        self.append(self.member('alpha', cut, text='半句', streaming=False, interrupted=True))
        started = next(row['rev'] for row in self.page('alpha')['rows'] if row['id'] == cut)
        self.append(self.member('alpha', cut, text='半句接上', streaming=True, ts=fresh))
        continued = next(row for row in self.page('alpha')['rows'] if row['id'] == cut)
        self.assertEqual(continued['text'], '半句接上')
        self.assertTrue(continued['streaming'])
        self.assertEqual(continued['started_rev'], started)

    def test_explicit_interrupt_does_not_restore_waiting_since(self):
        self.append(self.owner())
        self.assertIsNotNone(self.page()['waiting_since'])
        self.append(self.member(text='断在这里', streaming=False, interrupted=True))
        page = self.page()
        self.assertIsNone(page['waiting_since'])
        self.assertTrue(page['rows'][-1]['interrupted'])
        self.assertFalse(page['rows'][-1]['streaming'])
        self.append(self.owner('say-9-9', stamp=f'{DAY} 14:11:00'))
        self.assertEqual(self.page()['waiting_since'], f'{DAY}T14:11:00{OFFSET}')

    def test_legacy_chat_keeps_final_and_interrupted_rows_only(self):
        fresh = datetime.now().astimezone().strftime('%Y-%m-%d %H:%M:%S')
        live, done, cut = ('room-' + letter * 32 for letter in 'cde')
        self.append(
            self.member(ident=live, text='还在打', streaming=True, ts=fresh),
            self.member(ident=done, text='说完了', streaming=False),
            self.member(ident=cut, text='没说完', streaming=False, interrupted=True),
        )
        self.assertIn('还在打', [row['text'] for row in self.page()['rows']])
        texts = [row['text'] for row in self.get('/api/board', token=None)[1]['chat']]
        self.assertNotIn('还在打', texts)
        self.assertIn('说完了', texts)
        self.assertIn('没说完', texts)
