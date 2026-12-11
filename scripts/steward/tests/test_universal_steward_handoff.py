# -*- coding: utf-8>
"""通用交接管家：写卡 / 验卡 / 清会话 / 续接读卡 / TAKEOVER-DONE 全流程、名单锁续接、投递重试、看护线程生命周期。"""
import fcntl
import json
import re
import shlex
import sys
import threading
import time
import unittest
import unittest.mock
import uuid
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))
from universal_steward_fixture import UniversalStewardCase, card_text, wait_until
import server
from sessions import agents
from sessions.transcript import estimate_context_from_messages
from steward import universal_steward as us


def sent_text(sent, index):
    return sent[index][2]


class UniversalStewardHandoffTests(UniversalStewardCase):
    def test_fable_percent_uses_the_recorded_model_and_measured_input(self):
        path = self.root / (str(uuid.uuid4()) + '.jsonl')
        self.records['fable'] = ('claude', path)
        row = dict(backend='tmux', session='fable', vendor='claude',
                   agent_session=path.stem, auto_handoff=True)
        steward = self.build({'_handoff_percent': 40, 'fable': row}, usage_reader=us.read_usage,
                             legacy=dict(heartbeat=self.clock() - 1000, mode='live'))

        def tick(model, tokens, shown_percent):
            message = {'model': model, 'usage': {'input_tokens': 10,
                       'cache_read_input_tokens': tokens - 10},
                       'context_window': {'used_percentage': shown_percent, 'context_window_size': 400_000}}
            with path.open('a', encoding='utf-8') as stream:
                stream.write(json.dumps({'type': 'assistant', 'message': message}) + '\n')
            steward.tick()
            return steward.status['fable']

        unknown = tick('claude-fable-5-2', 200_000, 50)
        self.assertTrue(unknown['estimated'])
        self.assertFalse(unknown['would_trigger'])
        low = tick('claude-fable-5-2[1m]', 200_000, 50)
        self.assertEqual((low['tokens'], low['window'], low['used_percentage'], low['estimated']),
                         (200_000, 1_000_000, 20.0, False))
        self.assertFalse(low['would_trigger'])
        self.assertEqual(self.sent, [])
        high = tick('claude-fable-5-2[1m]', 410_000, 100)
        self.assertEqual(high['used_percentage'], 41.0)
        self.assertTrue(high['would_trigger'])
        self.assertEqual(steward.load_state('fable')['phase'], 'NOTIFIED')
        self.assertEqual(len(self.sent), 1)

    def glm_rollout_handoff(self):
        sid = str(uuid.uuid4())
        path = self.codex_rollout(sid)
        self.records['glm'] = ('codex', path)
        row = dict(backend='tmux', session='glm', cmd='codex -p glm', agent_session=sid,
                   auto_handoff=True, handoff_tokens=1000)
        steward = self.build({'glm': row}, usage_reader=us.read_usage)
        steward.messages_reader = steward._default_messages

        def append(kind, **payload):
            with path.open('a', encoding='utf-8') as stream:
                stream.write(json.dumps({'type': kind, 'payload': payload}) + '\n')

        def measure(tokens):
            append('token_usage_record', usage={'input_tokens': tokens})

        def message(role, text):
            append('response_item', type='message', role=role, content=[{'type': 'text', 'text': text}])

        def tick(expected, estimated, phase):
            steward.tick()
            target = steward.status['glm']
            self.assertEqual((target['tokens'], target['estimated']), (expected, estimated))
            self.assertEqual(steward.load_state('glm')['phase'], phase)

        append('session_meta', id=sid, model_provider='ZAI')
        append('event_msg', type='task_started', model_context_window=258_400)
        message('user', 's' * 228)
        return steward, append, measure, message, tick

    def test_glm_new_turn_estimate_keeps_notification_until_measured_usage_and_ready(self):
        steward, append, measure, message, tick = self.glm_rollout_handoff()
        measure(10_790)
        tick(10_790, False, 'NOTIFIED')
        append('event_msg', type='task_started', model_context_window=258_400)
        tick(4057, True, 'NOTIFIED')
        cycle = steward.load_state('glm')['cycle']
        message('user', (cycle['notify_marker'] + ' ').ljust(628, 'n'))
        tick(4214, True, 'NOTIFIED')
        measure(11_061)
        tick(11_061, False, 'NOTIFIED')
        card = Path(cycle['card'])
        card.parent.mkdir(exist_ok=True)
        card.write_text(card_text(), encoding='utf-8')
        message('assistant', us.READY_TOKEN)
        self.note_matter('glm')
        tick(11_061, False, 'READY')
        self.assertEqual(len(self.sent), 1)
        self.assertFalse(self.log_lines('COMPACTED_DURING_HANDOFF'))

    def test_glm_estimated_trigger_establishes_measured_baseline_before_real_compaction(self):
        steward, append, measure, _, tick = self.glm_rollout_handoff()
        tick(4057, True, 'NOTIFIED')
        measure(1800)
        tick(1800, False, 'NOTIFIED')
        append('compacted', message='summary')
        append('event_msg', type='task_started', model_context_window=258_400)
        measure(600)
        tick(600, False, 'IDLE')
        self.assertEqual(len(self.log_lines('COMPACTED_DURING_HANDOFF')), 1)
        self.assertEqual(len(self.sent), 1)

    # ------------------------------------------------------------------ item 4: roster sync under lock


    def crew_and_neighbour(self):
        # Codex names its record rollout-<time>-<session id>.jsonl; the steward reads the id from it.
        self.old_sid, self.new_sid = str(uuid.uuid4()), str(uuid.uuid4())
        self.old_card = 'HANDOFF-' + self.old_sid + '.md'
        crew_ws, neighbour_ws = self.root / 'ws-crew', self.root / 'ws-neighbour'
        crew_ws.mkdir(), neighbour_ws.mkdir()
        self.neighbour_card = self.root / 'handoff' / 'HANDOFF-agy-n-1.md'
        self.neighbour_card.parent.mkdir(parents=True, exist_ok=True)
        self.neighbour_card.write_text(card_text('邻居自己的旧卡内容，谁都不该动。'), encoding='utf-8')
        self.argv = ['/opt/codex', 'resume', self.old_sid, '--profile', 'night', '--no-daemon']
        self.neighbour_row = {'name': '邻居', 'backend': 'tmux', 'session': 'neighbour', 'vendor': 'agy',
                              'agent_session': 'agy-n-1', 'cwd': str(neighbour_ws), 'auto_handoff': True,
                              'handoff_percent': 70}
        table = {
            '_handoff_percent': 80,
            'crew': {'name': '舰员', 'backend': 'tmux', 'session': 'crew', 'vendor': 'codex',
                     'agent_session': self.old_sid, 'resume_argv': list(self.argv), 'cmd': shlex.join(self.argv),
                     'cwd': str(crew_ws), 'auto_handoff': True},
            'neighbour': dict(self.neighbour_row),
        }
        old_record = self.codex_rollout(self.old_sid)
        self.records['crew'] = ('codex', old_record)
        self.records['neighbour'] = ('agy', self.root / 'agy-n-1.db')
        self.usages[old_record.name] = {'used': 170_000, 'window': 200_000, 'percent': 85.0, 'estimated': False}
        self.usages['agy-n-1.db'] = {'used': 100_000, 'window': 1_000_000, 'percent': 10.0, 'estimated': False}
        self.msgs[old_record.name] = [{'role': 'user', 'type': 'text', 'text': 'hi'}]
        self.msgs['agy-n-1.db'] = [{'role': 'user', 'type': 'text', 'text': 'hi'}]
        self.live.update(crew={'status': 'idle'}, neighbour={'status': 'idle'})
        return table

    def rotate_crew(self):
        record = self.codex_rollout(self.new_sid)
        self.records['crew'] = ('codex', record)
        self.usages[record.name] = {'used': 3000, 'window': 200_000, 'percent': 1.5, 'estimated': False}
        self.msgs[record.name] = []
        return record

    def assert_handoff_row(self, before, after, new_sid, expected_argv, started):
        previous = before.get('session_history', [])
        history = after['session_history']
        self.assertEqual(history[:-1], previous)
        self.assertEqual(len(history), len(previous) + 1)
        segment = history[-1]
        self.assertEqual((segment['agent_session'], segment['vendor']), (before['agent_session'], before['vendor']))
        ended = datetime.fromisoformat(segment['ended_at'])
        self.assertIsNotNone(ended.utcoffset())
        self.assertLessEqual(started, ended)
        self.assertLessEqual(ended, datetime.now(timezone.utc))
        self.assertEqual(after, dict(before, agent_session=new_sid, resume_argv=expected_argv,
                                     cmd=shlex.join(expected_argv), session_history=history))

    def test_full_handoff_rebinds_only_the_cleared_member_under_the_roster_lock(self):
        table = self.crew_and_neighbour()
        table['crew']['session_history'] = [{
            'agent_session': str(uuid.uuid4()), 'vendor': 'agy',
            'ended_at': datetime.fromtimestamp(1, timezone.utc).isoformat(timespec='microseconds'),
        }]
        before_table = json.loads(json.dumps(table))
        before_card = self.neighbour_card.read_bytes()
        before_neighbour_record = self.records['neighbour']
        before_neighbour_msgs = list(self.msgs['agy-n-1.db'])
        deliver = self.fake_deliver

        def delivering(root, key, row, vendor, text, *, allow_queue=False):
            result = deliver(root, key, row, vendor, text, allow_queue=allow_queue)
            if text == '/new':
                # Another writer edits the roster while the clear is in flight.
                current = json.loads(self.table_path.read_text(encoding='utf-8'))
                current['neighbour']['note'] = 'captain edit during clear'
                self.table_path.write_text(json.dumps(current, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
                self.rotate_crew()
            return result

        steward = self.build(table, deliver=delivering)
        self.assertTrue(steward.tick())
        self.assertEqual([s[0] for s in self.sent], ['crew'])
        self.assertIn(self.old_card, self.sent[0][2])
        card = Path(steward.card_path(self.old_sid))
        card.parent.mkdir(parents=True, exist_ok=True)
        card.write_text(card_text(), encoding='utf-8')
        self.msgs[self.codex_rollout(self.old_sid).name].append({'role': 'assistant', 'type': 'text', 'text': 'HANDOFF-READY'})
        self.note_matter('crew')
        self.clock.advance(10)
        steward.tick()
        self.assertEqual(steward.load_state('crew')['phase'], 'READY')
        self.assertEqual(steward.load_state('neighbour')['phase'], 'IDLE')

        self.sent.clear()
        self.clock.advance(10)
        steward.tick()
        self.assertEqual([s[2] for s in self.sent], ['/new', '/status'])
        # The next pass observes the new session: the roster follows under its lock, then the card is kicked over.
        self.clock.advance(10)
        started = datetime.now(timezone.utc)
        steward.tick()
        self.assertEqual(len(self.sent), 3)
        self.assertEqual(self.sent[0][:3], ('crew', 'codex', '/new'))
        self.assertEqual(self.sent[1][:3], ('crew', 'codex', '/status'))
        self.assertEqual(self.sent[2][:2], ('crew', 'codex'))
        self.assertIn(self.old_card, self.sent[2][2])
        self.assertEqual(steward.load_state('crew')['phase'], 'KICKED')
        self.assertEqual(steward.status['crew']['roster_sync'], 'moved')

        after = json.loads(self.table_path.read_text(encoding='utf-8'))
        crew = after['crew']
        expected_argv = ['/opt/codex', 'resume', self.new_sid, '--profile', 'night', '--no-daemon']
        self.assert_handoff_row(before_table['crew'], crew, self.new_sid, expected_argv, started)
        neighbour = dict(after['neighbour'])
        self.assertEqual(neighbour.pop('note'), 'captain edit during clear')
        self.assertEqual(neighbour, self.neighbour_row)
        self.assertEqual(after['_handoff_percent'], 80)
        self.assertEqual(self.neighbour_card.read_bytes(), before_card)
        self.assertEqual(self.records['neighbour'], before_neighbour_record)
        self.assertEqual(self.msgs['agy-n-1.db'], before_neighbour_msgs)
        self.assertEqual({p.name for p in (self.root / 'handoff').iterdir()}, {'HANDOFF-agy-n-1.md', self.old_card})
        self.assertTrue(Path(str(self.table_path) + '.bak').exists())

        self.msgs[self.records['crew'][1].name].append({'role': 'assistant', 'type': 'text', 'text': 'TAKEOVER-DONE'})
        self.clock.advance(10)
        self.assertFalse(steward.tick())
        self.assertEqual(steward.load_state('crew')['phase'], 'IDLE')
        self.assertEqual(steward.load_state('neighbour')['phase'], 'IDLE')
        self.assertEqual(json.loads(self.table_path.read_text(encoding='utf-8'))['neighbour']['note'],
                         'captain edit during clear')

    def test_no_new_session_after_clear_alerts_and_leaves_the_roster_alone(self):
        table = self.crew_and_neighbour()
        steward = self.build(table)
        before = self.table_path.read_bytes()
        steward.tick()
        card = Path(steward.card_path(self.old_sid))
        card.parent.mkdir(parents=True, exist_ok=True)
        card.write_text(card_text(), encoding='utf-8')
        self.msgs[self.codex_rollout(self.old_sid).name].append({'role': 'assistant', 'type': 'text', 'text': 'HANDOFF-READY'})
        self.note_matter('crew')
        self.clock.advance(10)
        steward.tick()
        self.sent.clear()
        self.clock.advance(10)
        steward.tick()
        self.assertEqual([s[2] for s in self.sent], ['/new', '/status'])
        self.clock.advance(61)
        self.sent.clear()
        steward.tick()
        self.assertEqual(self.sent, [])
        self.assertEqual(steward.load_state('crew')['phase'], 'READY')
        self.assertIn('CLEAR_UNCONFIRMED', steward.alerts()['crew'])
        self.assertEqual(self.table_path.read_bytes(), before)
        self.assertNotIn('roster_sync', steward.status['crew'])

    def test_unconfirmed_delivery_alerts_without_repeating_after_cooldown(self):
        table = self.crew_and_neighbour()
        steward = self.build(table)
        deliver, attempts = self.fake_deliver, []

        def flaky(root, key, row, vendor, text, *, allow_queue=False):
            attempts.append(text)
            if len(attempts) == 1:
                return 'UNCONFIRMED'
            return deliver(root, key, row, vendor, text, allow_queue=allow_queue)

        steward.deliver = flaky
        self.assertFalse(steward.tick())
        self.assertEqual(steward.load_state('crew')['phase'], 'IDLE')
        self.assertEqual(steward.load_state('crew')['fail_count'], 1)
        self.clock.advance(10)
        steward.tick()
        self.assertEqual(len(attempts), 1)
        self.clock.advance(61)
        steward.tick()
        self.assertEqual(len(attempts), 1)
        self.assertEqual(self.sent, [])
        self.assertEqual(steward.load_state('crew')['phase'], 'IDLE')
        self.assertIn('NOTIFY_UNCONFIRMED', steward.alerts()['crew'])

    def codex_queue(self, body):
        return '\n'.join([
            '• Queued follow-up inputs',
            '  ↳ ' + body,
            '    ⇧← edit last queued message',
            '› Ask Codex to do anything',
        ])

    def test_unconfirmed_notice_waiting_in_the_codex_queue_is_notified(self):
        table = self.crew_and_neighbour()
        held = {}

        def flaky(root, key, row, vendor, text, *, allow_queue=False):
            held['screen'] = self.codex_queue(text)
            return 'UNCONFIRMED'

        steward = self.build(table, deliver=flaky, screen_reader=lambda root, key, row: held.get('screen', ''))
        self.assertTrue(steward.tick())
        self.assertEqual(steward.load_state('crew')['phase'], 'NOTIFIED')
        self.assertNotIn('NOTIFY_UNCONFIRMED', steward.alerts().get('crew', {}))
        self.assertIn(steward.load_state('crew')['cycle']['notify_marker'], held['screen'])

    def test_unconfirmed_notice_absent_from_the_queue_still_needs_a_person(self):
        table = self.crew_and_neighbour()
        screen = self.codex_queue('另一件排队的话')
        steward = self.build(table, deliver=lambda *args, **kwargs: 'UNCONFIRMED',
                             screen_reader=lambda root, key, row: screen)
        self.assertFalse(steward.tick())
        self.assertEqual(steward.load_state('crew')['phase'], 'IDLE')
        self.assertIn('NOTIFY_UNCONFIRMED', steward.alerts()['crew'])

    def test_unconfirmed_notice_already_in_the_session_record_is_notified(self):
        table = self.crew_and_neighbour()
        name = self.codex_rollout(self.old_sid).name

        def flaky(root, key, row, vendor, text, *, allow_queue=False):
            self.msgs[name].append({'role': 'user', 'type': 'text', 'text': text})
            return 'UNCONFIRMED'

        steward = self.build(table, deliver=flaky)
        self.assertTrue(steward.tick())
        self.assertEqual(steward.load_state('crew')['phase'], 'NOTIFIED')
        self.assertNotIn('NOTIFY_UNCONFIRMED', steward.alerts().get('crew', {}))

    def test_roster_changed_elsewhere_before_the_clear_abandons_the_cycle(self):
        table = self.crew_and_neighbour()
        steward = self.build(table)
        steward.tick()
        card = Path(steward.card_path(self.old_sid))
        card.parent.mkdir(parents=True, exist_ok=True)
        card.write_text(card_text(), encoding='utf-8')
        self.msgs[self.codex_rollout(self.old_sid).name].append({'role': 'assistant', 'type': 'text', 'text': 'HANDOFF-READY'})
        self.note_matter('crew')
        self.clock.advance(10)
        steward.tick()
        self.assertEqual(steward.load_state('crew')['phase'], 'READY')
        current = json.loads(self.table_path.read_text(encoding='utf-8'))
        current['crew']['agent_session'] = 'codex-rebound-by-captain'
        self.table_path.write_text(json.dumps(current, ensure_ascii=False), encoding='utf-8')
        self.sent.clear()
        self.clock.advance(10)
        steward.tick()
        self.assertEqual(self.sent, [])
        self.assertEqual(steward.load_state('crew')['phase'], 'IDLE')
        self.assertTrue(steward.status['crew']['roster_changed'])
        self.assertEqual(len(self.log_lines(r'\[crew\] ROSTER_CHANGED')), 1)
        self.assertEqual(json.loads(self.table_path.read_text(encoding='utf-8'))['crew']['agent_session'],
                         'codex-rebound-by-captain')

    def test_stale_roster_after_clear_is_reported_and_never_overwritten(self):
        table = self.crew_and_neighbour()
        deliver = self.fake_deliver

        def delivering(root, key, row, vendor, text, *, allow_queue=False):
            result = deliver(root, key, row, vendor, text, allow_queue=allow_queue)
            if text == '/new':
                self.rotate_crew()
                current = json.loads(self.table_path.read_text(encoding='utf-8'))
                current['crew']['agent_session'] = 'codex-rebound-by-captain'
                self.table_path.write_text(json.dumps(current, ensure_ascii=False), encoding='utf-8')
            return result

        steward = self.build(table, deliver=delivering)
        steward.tick()
        card = Path(steward.card_path(self.old_sid))
        card.parent.mkdir(parents=True, exist_ok=True)
        card.write_text(card_text(), encoding='utf-8')
        self.msgs[self.codex_rollout(self.old_sid).name].append({'role': 'assistant', 'type': 'text', 'text': 'HANDOFF-READY'})
        self.assertEqual(steward.load_state('crew')['phase'], 'NOTIFIED')
        self.note_matter('crew')
        self.clock.advance(10)
        steward.tick()
        self.assertEqual(steward.load_state('crew')['phase'], 'READY')
        self.sent.clear()
        self.clock.advance(10)
        steward.tick()
        self.assertEqual([s[2] for s in self.sent], ['/new', '/status'])
        self.clock.advance(10)
        steward.tick()
        self.assertEqual(steward.status['crew']['roster_sync'], 'stale')
        self.assertIn('ROSTER_SYNC', steward.alerts()['crew'])
        self.assertEqual(steward.load_state('crew')['phase'], 'READY')
        self.assertFalse(any(us.DONE_TOKEN in s[2] for s in self.sent))
        self.assertEqual(json.loads(self.table_path.read_text(encoding='utf-8'))['crew']['agent_session'],
                         'codex-rebound-by-captain')
        self.assertEqual(steward.status['neighbour']['phase'], 'IDLE')

    # ------------------------------------------------------------------ original coverage kept

    def test_reset_commands_and_context_windows_cover_all_vendors(self):
        self.assertEqual(agents.reset_command('claude'), '/clear')
        self.assertEqual(agents.reset_command('agy'), '/clear')
        self.assertEqual(agents.reset_command('codex'), '/new')
        self.assertEqual(agents.reset_command('cursor-agent'), '/clear')
        self.assertEqual(agents.reset_command('opencode'), '/new')
        self.assertEqual(agents.reset_command('gemini'), '/clear')
        self.assertEqual(agents.reset_command('kimi'), '/new')
        self.assertEqual(agents.reset_command('zcode'), '/new')
        self.assertEqual(agents.reset_command('dsh'), '/clear')
        self.assertEqual(agents.model_context_window('agy', 'gemini-3.1-pro'), 1_000_000)
        self.assertEqual(agents.model_context_window('claude', 'claude-opus-4-6[1m]'), 1_000_000)
        self.assertEqual(agents.model_context_window('claude', 'claude-sonnet-4-6'), 200_000)
        self.assertEqual(agents.model_context_window('kimi', None), 256_000)
        self.assertEqual(agents.model_context_window('codex', 'gpt-6.2-example'), 1_000_000)

    def test_conversation_estimation_fallback(self):
        messages = [
            {'role': 'user', 'type': 'text', 'text': '你好世界' * 1000},
            {'role': 'assistant', 'type': 'text', 'text': 'hello world ' * 1000},
        ]
        est = estimate_context_from_messages(messages, vendor='cursor-agent', model=None)
        self.assertTrue(est['estimated'])
        self.assertEqual(est['window'], 200_000)
        self.assertGreater(est['used'], 8000)

    def test_full_handoff_lifecycle_for_agy_on_tmux_and_codex_on_tmux(self):
        codex_old, codex_new = str(uuid.uuid4()), str(uuid.uuid4())
        old_rollout, new_rollout = self.codex_rollout(codex_old), self.codex_rollout(codex_new)
        table = {
            '_handoff_percent': 80,
            'secretary': {'name': '书记', 'backend': 'tmux', 'session': 'secretary', 'vendor': 'agy',
                          'agent_session': 'agy-old-1', 'auto_handoff': True},
            'crew_codex': {'name': '舰员甲', 'backend': 'tmux', 'session': 'crew_codex', 'vendor': 'codex',
                           'agent_session': codex_old, 'auto_handoff': True, 'handoff_percent': 60},
            'paused': {'name': '未开启', 'backend': 'tmux', 'session': 'paused', 'vendor': 'agy', 'auto_handoff': False},
        }
        self.records.update({
            'secretary': ('agy', self.root / 'agy-old-1.db'),
            'crew_codex': ('codex', old_rollout),
            'paused': ('agy', self.root / 'paused.db'),
        })
        self.usages.update({
            'agy-old-1.db': {'used': 820_000, 'window': 1_000_000, 'percent': 82.0, 'estimated': False},
            old_rollout.name: {'used': 130_000, 'window': 200_000, 'percent': 65.0, 'estimated': False},
        })
        self.msgs.update({
            'agy-old-1.db': [{'role': 'user', 'type': 'text', 'text': 'hi'}],
            old_rollout.name: [{'role': 'user', 'type': 'text', 'text': 'hi'}],
        })
        self.live.update(secretary={'status': 'busy'}, crew_codex={'status': 'idle'})
        steward = self.build(table, quota_reader=lambda: '额度充足')

        # Tick 1: both enabled members cross their respective thresholds -> NOTIFIED
        self.assertTrue(steward.tick())
        self.assertEqual([s[0] for s in self.sent], ['secretary', 'crew_codex'])
        self.assertIn('HANDOFF-agy-old-1.md', sent_text(self.sent, 0))
        self.assertEqual(steward.load_state('secretary')['phase'], 'NOTIFIED')
        self.assertEqual(steward.load_state('crew_codex')['phase'], 'NOTIFIED')
        self.assertFalse(steward.status['paused']['auto_handoff'])

        for sid in ('agy-old-1', codex_old):
            card = Path(steward.card_path(sid))
            card.parent.mkdir(parents=True, exist_ok=True)
            card.write_text(card_text(), encoding='utf-8')
        self.msgs['agy-old-1.db'].append({'role': 'assistant', 'type': 'text', 'text': '已定稿。\nHANDOFF-READY'})
        self.msgs[old_rollout.name].append({'role': 'assistant', 'type': 'text', 'text': 'HANDOFF-READY'})
        self.note_matter('secretary')
        self.note_matter('crew_codex')

        # Tick 2: NOTIFIED -> READY
        self.clock.advance(10)
        steward.tick()
        self.assertEqual(steward.load_state('secretary')['phase'], 'READY')
        self.assertEqual(steward.load_state('crew_codex')['phase'], 'READY')

        # Tick 3: secretary is still busy (holds /clear), crew_codex is idle (sends /new)
        self.sent.clear()
        self.clock.advance(10)
        steward.tick()
        self.assertEqual([s[2] for s in self.sent], ['/new', '/status'])
        self.assertEqual(self.sent[0][:3], ('crew_codex', 'codex', '/new'))
        self.assertFalse(self.sent[0][3])

        # Secretary becomes idle -> sends /clear
        self.sent.clear()
        self.live['secretary'] = {'status': 'idle'}
        self.clock.advance(10)
        steward.tick()
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.sent[0][:3], ('secretary', 'agy', '/clear'))
        self.assertFalse(self.sent[0][3])

        # Both rotate to new sessions -> CLEARED & roster agent_session updated
        self.records['secretary'] = ('agy', self.root / 'agy-new-2.db')
        self.records['crew_codex'] = ('codex', new_rollout)
        self.usages['agy-new-2.db'] = {'used': 5000, 'window': 1_000_000, 'percent': 0.5, 'estimated': False}
        self.usages[new_rollout.name] = {'used': 3000, 'window': 200_000, 'percent': 1.5, 'estimated': False}
        self.msgs['agy-new-2.db'] = []
        self.msgs[new_rollout.name] = []

        self.sent.clear()
        self.clock.advance(10)
        steward.tick()
        self.assertEqual(steward.load_state('secretary')['phase'], 'KICKED')
        self.assertEqual(steward.load_state('crew_codex')['phase'], 'KICKED')
        self.assertEqual(len(self.sent), 2)
        self.assertIn('HANDOFF-agy-old-1.md', self.sent[0][2])
        self.assertIn('额度充足', self.sent[0][2])
        updated_table = json.loads(self.table_path.read_text(encoding='utf-8'))
        self.assertEqual(updated_table['secretary']['agent_session'], 'agy-new-2')
        self.assertEqual(updated_table['crew_codex']['agent_session'], codex_new)
        self.assertEqual(steward.status['secretary']['roster_sync'], 'moved')
        self.assertEqual(steward.status['crew_codex']['roster_sync'], 'moved')

        self.msgs['agy-new-2.db'].append({'role': 'assistant', 'type': 'text', 'text': 'TAKEOVER-DONE'})
        self.msgs[new_rollout.name].append({'role': 'assistant', 'type': 'text', 'text': 'TAKEOVER-DONE'})
        self.clock.advance(10)
        self.assertFalse(steward.tick())
        self.assertEqual(steward.load_state('secretary')['phase'], 'IDLE')
        self.assertEqual(steward.load_state('crew_codex')['phase'], 'IDLE')

    def test_board_apply_handoff_status_matches_tmux_and_wezterm_by_key(self):
        status_path = self.root / 'steward' / 'data' / 'status.json'
        status_path.parent.mkdir(parents=True)
        now = time.time()
        status_path.write_text(json.dumps({
            'heartbeat': now,
            'mode': 'universal',
            'targets': {
                'sec': {'key': 'sec', 'backend': 'tmux', 'vendor': 'agy', 'auto_handoff': True,
                        'threshold': {'percent': 85, 'tokens': 400_000}, 'window': 1_000_000, 'tokens': 425_000},
                'wez': {'key': 'wez', 'backend': 'wezterm', 'vendor': 'cursor-agent', 'auto_handoff': False,
                        'threshold': {'percent': 85, 'tokens': 400_000}},
            },
        }), encoding='utf-8')
        table = {'sec': {'name': '书记', 'backend': 'tmux', 'vendor': 'agy', 'auto_handoff': True},
                 'wez': {'name': '主机', 'backend': 'wezterm', 'vendor': 'cursor-agent', 'auto_handoff': False}}
        members = [{'key': 'sec', 'name': '书记'}, {'key': 'wez', 'name': '主机'}]
        server.apply_handoff_status(members, table, str(status_path), now)
        self.assertEqual(members[0]['handoff_status'], 'watching')
        self.assertEqual(members[0]['handoff_meter']['used_percentage'], 42.5)
        self.assertEqual(members[1]['handoff_status'], 'unwatched')

    def test_supports_handoff_matrix_and_board_steward_lifecycle(self):
        from sessions.member_transcript import supports_handoff
        uid = str(uuid.uuid4())
        self.assertTrue(supports_handoff({'backend': 'tmux'}, 'agy'))
        self.assertTrue(supports_handoff({'backend': 'tmux'}, 'codex'))
        self.assertTrue(supports_handoff({'backend': 'wezterm'}, 'cursor-agent'))
        self.assertTrue(supports_handoff({'backend': 'iterm', 'iterm': uid}, 'claude'))
        self.assertTrue(supports_handoff({'backend': 'iterm', 'iterm': uid[:8]}, 'agy'))
        self.assertFalse(supports_handoff({'backend': 'iterm', 'iterm': 'x' * len(uid)}, 'claude'))
        self.assertFalse(supports_handoff({'backend': 'codex-desktop'}, 'codex'))
        self.assertFalse(supports_handoff({'backend': 'tmux'}, None))
        self.assertFalse(supports_handoff({'backend': 'tmux'}, 'unsupported'))

        self.write_table({})
        paths = {'root': str(self.root), 'fleet_table': str(self.table_path),
                 'steward': str(self.root / 'steward' / 'data' / 'status.json')}
        with unittest.mock.patch.object(us.fleet_features, 'steward_scope', return_value='all'):
            bs = us.BoardSteward(paths, None, None)
            bs.start()
            self.assertTrue(bs._thread is not None and bs._thread.is_alive())
            bs.close()
            self.assertFalse(bs._thread.is_alive())

    def test_board_steward_follows_the_switch_on_one_board_without_a_restart(self):
        self.write_table({})
        paths = {'root': str(self.root), 'fleet_table': str(self.table_path),
                 'steward': str(self.root / 'steward' / 'data' / 'status.json')}
        timing = {'start_delay': 0.01, 'tick_off': 0.02, 'tick_idle': 0.02, 'tick_active': 0.02}
        self.scope['value'] = 'off'
        announced = []
        steward = us.BoardSteward(paths, None, None, scope_reader=lambda: self.scope['value'], timing=timing,
                                  announce=lambda: announced.append(self.scope['value']))
        status = self.root / 'steward' / 'data' / 'status.json'
        steward.start()
        thread = steward._thread
        self.addCleanup(steward.close)
        steward.start()
        self.assertIs(steward._thread, thread)
        # Default off: the watcher runs, but builds no steward and writes nothing.
        time.sleep(0.15)
        self.assertTrue(thread.is_alive())
        self.assertIsNone(steward.steward)
        self.assertFalse((self.root / 'steward').exists())
        self.assertFalse((self.root / 'handoff').exists())
        self.assertEqual(announced, [])

        # Switched on in Settings: the same board builds one steward and the heartbeat appears.
        self.scope['value'] = 'non-claude-only'
        self.assertTrue(wait_until(status.exists, 3.0), 'no heartbeat after switching on')
        built = steward.steward
        self.assertIsNotNone(built)
        self.assertEqual(announced, ['non-claude-only'])
        self.assertEqual(self.status()['scope'], 'non-claude-only')

        # Off again: the heartbeat stops, nothing more is written, the steward is kept.
        self.scope['value'] = 'off'
        time.sleep(0.15)
        frozen = status.read_bytes()
        time.sleep(0.15)
        self.assertEqual(status.read_bytes(), frozen)
        self.assertIs(steward.steward, built)

        # On again: the same steward on the same thread, the heartbeat moves on.
        self.scope['value'] = 'all'
        self.assertTrue(wait_until(lambda: status.read_bytes() != frozen, 3.0), 'no heartbeat after switching on again')
        self.assertIs(steward._thread, thread)
        self.assertTrue(thread.is_alive())
        self.assertIs(steward.steward, built)
        self.assertEqual(self.status()['scope'], 'all')
        self.assertEqual(announced, ['non-claude-only'])
        steward.close()
        self.assertFalse(thread.is_alive())

    def test_agy_clear_follows_the_real_conversation_argument_to_the_new_session(self):
        old_sid, new_sid = str(uuid.uuid4()), str(uuid.uuid4())
        argv = ['agy', '--conversation', old_sid, '--model', 'gemini-3.1-pro']
        neighbour = {'name': '邻居', 'backend': 'tmux', 'session': 'neighbour', 'vendor': 'codex',
                     'agent_session': 'nb-1', 'resume_argv': ['codex', 'resume', 'nb-1'], 'auto_handoff': True}
        table = {'_handoff_percent': 80,
                 'sec': {'name': '书记', 'backend': 'tmux', 'session': 'sec', 'vendor': 'agy',
                         'agent_session': old_sid, 'resume_argv': list(argv), 'cmd': shlex.join(argv), 'auto_handoff': True},
                 'neighbour': dict(neighbour)}
        self.records.update(sec=('agy', self.root / (old_sid + '.db')), neighbour=('codex', self.root / 'nb-1.db'))
        self.usages.update({old_sid + '.db': {'used': 880_000, 'window': 1_000_000, 'percent': 88.0, 'estimated': False},
                            'nb-1.db': {'used': 10_000, 'window': 200_000, 'percent': 5.0, 'estimated': False}})
        self.msgs.update({old_sid + '.db': [{'role': 'user', 'type': 'text', 'text': 'hi'}],
                          'nb-1.db': [{'role': 'user', 'type': 'text', 'text': 'hi'}]})
        self.live.update(sec={'status': 'idle'}, neighbour={'status': 'idle'})
        steward = self.build(table)
        self.assertTrue(steward.tick())
        self.assertEqual(steward.load_state('sec')['phase'], 'NOTIFIED')
        card = Path(steward.card_path(old_sid))
        card.parent.mkdir(parents=True, exist_ok=True)
        card.write_text(card_text(), encoding='utf-8')
        self.msgs[old_sid + '.db'].append({'role': 'assistant', 'type': 'text', 'text': 'HANDOFF-READY'})
        self.note_matter('sec')
        self.clock.advance(10)
        steward.tick()
        self.assertEqual(steward.load_state('sec')['phase'], 'READY')
        self.clock.advance(10)
        steward.tick()
        self.assertEqual(self.sent[-1][:3], ('sec', 'agy', '/clear'))
        # /clear rotated the session: the roster follows through --conversation under its lock.
        self.records['sec'] = ('agy', self.root / (new_sid + '.db'))
        self.usages[new_sid + '.db'] = {'used': 5000, 'window': 1_000_000, 'percent': 0.5, 'estimated': False}
        self.msgs[new_sid + '.db'] = []
        self.clock.advance(10)
        started = datetime.now(timezone.utc)
        steward.tick()
        self.assertEqual(steward.load_state('sec')['phase'], 'KICKED')
        self.assertEqual(steward.status['sec']['roster_sync'], 'moved')
        after = json.loads(self.table_path.read_text(encoding='utf-8'))
        expected_argv = ['agy', '--conversation', new_sid, '--model', 'gemini-3.1-pro']
        self.assert_handoff_row(table['sec'], after['sec'], new_sid, expected_argv, started)
        self.assertEqual(after['neighbour'], neighbour)
        self.assertNotIn('ROSTER_SYNC', steward.alerts().get('sec', {}))
        self.msgs[new_sid + '.db'].append({'role': 'assistant', 'type': 'text', 'text': 'TAKEOVER-DONE'})
        self.clock.advance(10)
        self.assertFalse(steward.tick())
        self.assertEqual(steward.load_state('sec')['phase'], 'IDLE')
        self.assertEqual([s for s in self.sent if s[0] == 'neighbour'], [])
        self.assertEqual(len(self.log_lines('ROSTER_SYNCED')), 1)
        self.assertEqual(len(self.log_lines('HANDOFF_COMPLETE')), 1)
        self.assertEqual(self.log_lines('HANDOFF_INCOMPLETE'), [])

    def test_roster_that_did_not_follow_keeps_its_alert_after_takeover_done(self):
        old_sid, new_sid, other = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
        argv = ['agy', '--resume', other]  # names another id: rebind answers "argv" and writes nothing
        table = {'_handoff_percent': 80,
                 'sec': {'name': '书记', 'backend': 'tmux', 'session': 'sec', 'vendor': 'agy',
                         'agent_session': old_sid, 'resume_argv': list(argv), 'cmd': shlex.join(argv), 'auto_handoff': True}}
        self.records['sec'] = ('agy', self.root / (old_sid + '.db'))
        self.usages[old_sid + '.db'] = {'used': 880_000, 'window': 1_000_000, 'percent': 88.0, 'estimated': False}
        self.msgs[old_sid + '.db'] = [{'role': 'user', 'type': 'text', 'text': 'hi'}]
        self.live['sec'] = {'status': 'idle'}
        steward = self.build(table)
        steward.tick()
        card = Path(steward.card_path(old_sid))
        card.parent.mkdir(parents=True, exist_ok=True)
        card.write_text(card_text(), encoding='utf-8')
        self.msgs[old_sid + '.db'].append({'role': 'assistant', 'type': 'text', 'text': 'HANDOFF-READY'})
        self.note_matter('sec')
        self.clock.advance(10)
        steward.tick()
        self.clock.advance(10)
        steward.tick()
        self.assertEqual(self.sent[-1][:3], ('sec', 'agy', '/clear'))
        self.records['sec'] = ('agy', self.root / (new_sid + '.db'))
        self.usages[new_sid + '.db'] = {'used': 5000, 'window': 1_000_000, 'percent': 0.5, 'estimated': False}
        self.msgs[new_sid + '.db'] = []
        self.clock.advance(10)
        steward.tick()
        self.assertEqual(steward.status['sec']['roster_sync'], 'argv')
        self.assertIn('ROSTER_SYNC', steward.alerts()['sec'])
        before = self.table_path.read_bytes()
        self.msgs[new_sid + '.db'].append({'role': 'assistant', 'type': 'text', 'text': 'TAKEOVER-DONE'})
        self.clock.advance(10)
        self.assertTrue(steward.tick())
        # A failed binding blocks the read-card prompt even if a stray DONE appears in the transcript.
        self.assertEqual(steward.load_state('sec')['phase'], 'READY')
        self.assertFalse(any(us.DONE_TOKEN in s[2] for s in self.sent))
        self.assertEqual(steward.status['sec']['needs_human'], ['ROSTER_SYNC'])
        self.assertIn('ROSTER_SYNC', steward.alerts()['sec'])
        self.assertEqual(self.log_lines('KICKED'), [])
        self.assertEqual(self.log_lines('HANDOFF_COMPLETE'), [])
        self.assertEqual([line for line in self.log_lines('ALERT_RESOLVED') if 'ROSTER_SYNC' in line], [])
        self.assertEqual(self.table_path.read_bytes(), before)
        self.clock.advance(10)
        steward.tick()
        self.assertEqual(steward.status['sec']['needs_human'], ['ROSTER_SYNC'])

    def test_all_scope_with_the_configured_dir_on_the_legacy_dir_never_touches_it(self):
        self.write_legacy(heartbeat=self.clock() - 30, mode='live', pid=4242)
        legacy_state = self.legacy_path.parent / 'state-claude_a.json'
        legacy_state.write_text(json.dumps({'phase': 'NOTIFIED', 'session_id': 'claude-old'}), encoding='utf-8')
        (self.legacy_path.parent / 'notes.txt').write_text('旧管家的其他文件\n', encoding='utf-8')
        before = {p.name: p.read_bytes() for p in self.legacy_path.parent.iterdir()}
        rollout = self.codex_rollout(str(uuid.uuid4()))
        self.records.update(claude_a=('claude', self.root / 'claude-old.jsonl'), codex_b=('codex', rollout))
        self.usages.update({'claude-old.jsonl': {'used': 180_000, 'window': 200_000, 'percent': 90.0, 'estimated': False},
                            rollout.name: {'used': 180_000, 'window': 200_000, 'percent': 90.0, 'estimated': False}})
        self.msgs[rollout.name] = [{'role': 'user', 'type': 'text', 'text': 'hi'}]
        steward = self.build({'claude_a': {'name': '临时A', 'backend': 'tmux', 'session': 'tmp-a', 'vendor': 'claude',
                                           'auto_handoff': True},
                              'codex_b': {'name': '临时B', 'backend': 'tmux', 'session': 'tmp-b', 'vendor': 'codex',
                                          'agent_session': rollout.stem[-36:], 'auto_handoff': True}},
                             scope='all', legacy='keep', data_dir=str(self.legacy_path.parent))
        self.assertEqual(steward.data, str(self.root / 'steward' / 'data'))
        self.assertEqual(steward.legacy_status_path, str(self.legacy_path))
        for _ in range(2):
            self.assertTrue(steward.tick())
            status = self.status()
            self.assertEqual(status['yielded'], {'claude_a': 'ctxsteward2-live'})
            self.assertEqual(status['legacy'], {'fresh': True, 'reason': 'ctxsteward2-live'})
            self.assertEqual(sorted(status['targets']), ['codex_b'])
        self.assertEqual({p.name: p.read_bytes() for p in self.legacy_path.parent.iterdir()}, before)
        self.assertEqual([s[0] for s in self.sent], ['codex_b'])
        self.assertFalse((self.root / 'steward' / 'data' / 'state-claude_a.json').exists())
        self.assertEqual(len(self.log_lines('YIELD')), 1)

    def test_live_external_agy_change_follows_only_a_verified_owner(self):
        old, new, concurrent = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
        work = self.root / 'shared-ws'
        work.mkdir()
        argv = ['agy', '--conversation', old, '--model', 'sample']
        neighbour = {'name': '邻居', 'backend': 'tmux', 'session': 'neighbour', 'vendor': 'agy',
                     'agent_session': 'neighbour-session', 'cwd': str(work), 'auto_handoff': True}
        member = {'name': '成员', 'backend': 'tmux', 'session': 'member', 'vendor': 'agy',
                  'agent_session': old, 'resume_argv': list(argv), 'cmd': shlex.join(argv),
                  'cwd': str(work), 'auto_handoff': True}

        def scene(live, neighbour_session=neighbour['agent_session']):
            data = self.root / 'steward' / 'data'
            if data.exists():
                for child in data.iterdir():
                    child.unlink()
            self.sent.clear()
            old_db, new_db = self.root / (old + '.db'), self.root / (new + '.db')
            old_db.write_bytes(b'')
            new_db.write_bytes(b'')
            shown = {'record': ('agy', old_db), 'live': dict(live)}
            view = SimpleNamespace(resolve=lambda key, row, cycle=None, recheck=False: shown if key == 'member' else {
                'record': ('agy', self.root / 'neighbour.db'),
                'live': {'pid': 8, 'tty': 'ttys009', 'started': 'n0'}})
            (self.root / 'neighbour.db').write_bytes(b'')
            table = {'_handoff_percent': 80, 'member': dict(member),
                     'neighbour': dict(neighbour, agent_session=neighbour_session)}
            self.records.clear()
            self.usages[old + '.db'] = {'used': 1000, 'window': 1_000_000, 'percent': 1.0, 'estimated': False}
            self.usages[new + '.db'] = {'used': 1000, 'window': 1_000_000, 'percent': 1.0, 'estimated': False}
            self.msgs[old + '.db'] = [{'role': 'user', 'type': 'text', 'text': 'hi'}]
            self.msgs[new + '.db'] = [{'role': 'user', 'type': 'text', 'text': 'hi'}]
            self.live.clear()
            self.live.update(member={'status': 'idle'}, neighbour={'status': 'idle'})
            steward = self.build(table, transcript=SimpleNamespace(handoff_snapshot=lambda rows: view))
            steward.tick()
            shown['record'] = ('agy', new_db)
            return steward, shown

        owned_live = {'pid': 11, 'tty': 'ttys001', 'started': 'm0'}
        steward, _shown = scene(owned_live)
        steward.tick()
        saved = json.loads(self.table_path.read_text(encoding='utf-8'))
        self.assertEqual(saved['member']['agent_session'], new)
        self.assertEqual(saved['member']['resume_argv'], ['agy', '--conversation', new, '--model', 'sample'])
        self.assertEqual(saved['neighbour']['agent_session'], 'neighbour-session')
        self.assertNotIn('EXTERNAL_SESSION', steward.alerts().get('member', {}))
        self.assertEqual([item[2] for item in self.sent], [])

        steward, _shown = scene(owned_live, neighbour_session=new)
        for _ in range(5):
            steward.tick()
        saved = json.loads(self.table_path.read_text(encoding='utf-8'))
        self.assertEqual(saved['member']['agent_session'], old)
        self.assertEqual(saved['neighbour']['agent_session'], new)
        self.assertEqual(len(self.log_lines(r'\[member\] NEEDS_HUMAN')), 1)
        self.assertEqual([item[2] for item in self.sent], [])

        steward, _shown = scene({'pid': 11, 'tty': 'ttys001'})
        for _ in range(5):
            steward.tick()
        saved = json.loads(self.table_path.read_text(encoding='utf-8'))
        self.assertEqual(saved['member']['agent_session'], old)
        self.assertEqual(saved['member']['resume_argv'], argv)
        self.assertEqual(len(self.log_lines(r'\[member\] NEEDS_HUMAN')), 1)
        self.assertEqual([item[2] for item in self.sent], [])

        steward, _shown = scene(owned_live)
        lock = self.table_path.with_suffix('.json.lock').open('a')
        self.addCleanup(lock.close)
        fcntl.flock(lock, fcntl.LOCK_EX)
        box = {}

        def pending():
            box['tick'] = steward.tick()

        thread = threading.Thread(target=pending)
        thread.start()
        time.sleep(0.3)
        current = json.loads(self.table_path.read_text(encoding='utf-8'))
        current['member']['agent_session'] = concurrent
        current['member']['resume_argv'] = ['agy', '--conversation', concurrent, '--model', 'sample']
        self.table_path.write_text(json.dumps(current), encoding='utf-8')
        fcntl.flock(lock, fcntl.LOCK_UN)
        thread.join(5)
        self.assertFalse(thread.is_alive())
        saved = json.loads(self.table_path.read_text(encoding='utf-8'))
        self.assertEqual(saved['member']['agent_session'], concurrent)
        self.assertIn(concurrent, saved['member']['resume_argv'])
        self.assertEqual(len(self.log_lines(r'\] EXTERNAL_CONCURRENT ')), 1)
        self.assertNotIn('EXTERNAL_SESSION', steward.alerts().get('member', {}))
        self.assertEqual(steward.alerts().get('member', {}).get('EXTERNAL_CONCURRENT', {}).get('detail'),
                         '名册在锁内已换成另一个号，没有覆盖')

    def test_five_ready_mismatches_do_not_clear_or_repeat_the_alert(self):
        table = self.crew_and_neighbour()
        steward = self.build(table)
        steward.t['retrigger_guard'] = 0
        steward.tick()
        card = Path(steward.card_path(self.old_sid))
        card.parent.mkdir(parents=True, exist_ok=True)
        card.write_text(card_text(), encoding='utf-8')
        self.msgs[self.codex_rollout(self.old_sid).name].append(
            {'role': 'assistant', 'type': 'text', 'text': 'HANDOFF-READY'})
        self.note_matter('crew')
        self.clock.advance(10)
        steward.tick()
        self.assertEqual(steward.load_state('crew')['phase'], 'READY')
        current = json.loads(self.table_path.read_text(encoding='utf-8'))
        current['crew']['agent_session'] = 'codex-rebound-by-captain'
        self.table_path.write_text(json.dumps(current, ensure_ascii=False), encoding='utf-8')
        self.sent.clear()
        for _ in range(5):
            self.clock.advance(10)
            steward.tick()
        self.assertEqual(self.sent, [])
        self.assertEqual(len(self.log_lines(r'\[crew\] ROSTER_CHANGED')), 1)
        self.assertEqual(len(self.log_lines(r'\[crew\] NEEDS_HUMAN')), 1)
        self.assertEqual(json.loads(self.table_path.read_text(encoding='utf-8'))['crew']['agent_session'],
                         'codex-rebound-by-captain')

    def test_roster_already_on_the_new_id_is_not_held(self):
        old, new = str(uuid.uuid4()), str(uuid.uuid4())
        work = self.root / 'held-ws'
        work.mkdir()
        new_db = self.root / (new + '.db')
        new_db.write_bytes(b'')
        argv = ['agy', '--conversation', new, '--model', 'sample']
        table = {'_handoff_percent': 80, 'member': {
            'name': '成员', 'backend': 'tmux', 'session': 'member', 'vendor': 'agy',
            'agent_session': new, 'resume_argv': argv, 'cmd': shlex.join(argv),
            'cwd': str(work), 'auto_handoff': True}}
        shown = {'record': ('agy', new_db)}
        view = SimpleNamespace(resolve=lambda key, row, cycle=None, recheck=False: shown)
        self.usages[new + '.db'] = {'used': 900_000, 'window': 1_000_000, 'percent': 90.0, 'estimated': False}
        self.msgs[new + '.db'] = [{'role': 'user', 'type': 'text', 'text': 'hi'}]
        self.live['member'] = {'status': 'idle'}
        steward = self.build(table, transcript=SimpleNamespace(handoff_snapshot=lambda rows: view))
        state_path = Path(steward.state_path('member'))
        state_path.parent.mkdir(parents=True, exist_ok=True)
        state_path.write_text(json.dumps({
            'key': 'member', 'vendor': 'agy', 'phase': 'IDLE', 'session_id': old, 'updated_at': steward.now(),
        }), encoding='utf-8')
        steward.tick()
        self.assertNotIn('EXTERNAL_SESSION', steward.alerts().get('member', {}))
        self.assertEqual(json.loads(self.table_path.read_text(encoding='utf-8'))['member']['agent_session'], new)
        self.assertEqual(steward.load_state('member')['session_id'], new)

    def test_ready_realigns_when_the_pane_still_proves_the_new_session(self):
        from sessions.handoff_target import binding
        old, new = str(uuid.uuid4()), str(uuid.uuid4())
        work = self.root / 'ready-ws'
        work.mkdir()
        new_db = self.root / (new + '.db')
        new_db.write_bytes(b'')
        argv = ['agy', '--conversation', old, '--model', 'sample']
        row = {'name': '成员', 'backend': 'tmux', 'session': 'member', 'vendor': 'agy',
               'agent_session': old, 'resume_argv': list(argv), 'cmd': shlex.join(argv),
               'cwd': str(work), 'auto_handoff': True}
        live = {'pid': 4242, 'tty': 'ttys004', 'started': 'm4'}
        shown = {'record': ('agy', new_db), 'live': dict(live)}
        view = SimpleNamespace(resolve=lambda key, row, cycle=None, recheck=False: shown)
        card = self.root / 'ready-card.md'
        card.write_text('手写交接说明。' * 20, encoding='utf-8')
        self.usages[new + '.db'] = {'used': 1000, 'window': 1_000_000, 'percent': 1.0, 'estimated': False}
        self.msgs[new + '.db'] = [
            {'role': 'user', 'type': 'text', 'text': 'MARK'},
            {'role': 'assistant', 'type': 'text', 'text': 'HANDOFF-READY'},
        ]
        self.live['member'] = {'status': 'idle'}
        steward = self.build({'member': row}, transcript=SimpleNamespace(handoff_snapshot=lambda rows: view))
        state = {
            'key': 'member', 'vendor': 'agy', 'phase': 'READY', 'session_id': new, 'updated_at': steward.now(),
            'cycle': {
                'old_session': new, 'vendor': 'agy', 'roster_vendor': 'agy', 'swap_mode': False,
                'terminal': binding(row, 'member'), 'owner': live, 'card': str(card), 'baseline': '',
                'notify_marker': 'MARK', 'msg_count_at_notify': 0, 'notify_attempt': steward.now(),
                'ready_at': steward.now(),
            },
        }
        state_path = Path(steward.state_path('member'))
        state_path.parent.mkdir(parents=True, exist_ok=True)
        state_path.write_text(json.dumps(state), encoding='utf-8')
        steward.tick()
        saved = json.loads(self.table_path.read_text(encoding='utf-8'))['member']
        self.assertEqual(saved['agent_session'], new)
        self.assertIn(new, saved['resume_argv'])
        self.assertTrue(any('/clear' in item[2] for item in self.sent))


if __name__ == '__main__':
    unittest.main()
