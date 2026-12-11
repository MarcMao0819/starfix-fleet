# -*- coding: utf-8 -*-
"""交接通知里的事项登记：只催一次，宽限过后照旧清会话。"""
import json
import os
import uuid
from pathlib import Path

from universal_steward_fixture import UniversalStewardCase
from steward import universal_steward as us


def long_card(body):
    text = '现在的状态：本线还在推进。\n' + body
    if len(text) < 120:
        text += '\n3. 试过不行的路：' + ('没有。' * 30)
    return text + '\n' + us.SEP + '\n'


class InflightSection(UniversalStewardCase):
    def test_only_a_real_inflight_section_counts(self):
        self.assertFalse(us.inflight_substantial('在飞的事写在常备里，这里不单列。'))
        self.assertFalse(us.inflight_substantial('2. **在飞的每件事**：看 Fleet 事项'))
        self.assertFalse(us.inflight_substantial('在飞的：\n无\n'))
        self.assertFalse(us.inflight_substantial('现在的状态：一切正常'))
        self.assertTrue(us.inflight_substantial('在飞的：\n换版等回执，判据是冒烟通过\n3. 试过不行的路：没有'))
        self.assertTrue(us.inflight_substantial('在飞与各自终态判据：窗口 12 还在等回执'))
        self.assertEqual(us.inflight_body('在飞的：换版\n3. 别的：不管'), '换版')


class MatterReadyGate(UniversalStewardCase):
    def seat(self, key='crew'):
        sid = str(uuid.uuid4())
        rollout = self.codex_rollout(sid)
        self.records[key] = ('codex', rollout)
        self.usages[rollout.name] = {'used': 180_000, 'window': 200_000, 'percent': 90.0, 'estimated': False}
        self.msgs[rollout.name] = [{'role': 'user', 'type': 'text', 'text': 'hi'}]
        row = {'name': '舰员', 'backend': 'tmux', 'session': key, 'vendor': 'codex',
               'agent_session': sid, 'auto_handoff': True}
        steward = self.build({key: row})
        steward.tick()
        self.assertEqual(steward.load_state(key)['phase'], 'NOTIFIED')
        return steward, sid, rollout

    def write_card(self, steward, sid, body):
        card = Path(steward.card_path(sid))
        card.parent.mkdir(parents=True, exist_ok=True)
        card.write_text(long_card(body), encoding='utf-8')

    def test_one_nag_names_the_mismatch_then_the_grace_lets_the_clear_proceed(self):
        steward, sid, rollout = self.seat()
        self.write_card(steward, sid, '在飞的：\n换版等回执，判据是冒烟通过')
        self.msgs[rollout.name].append({'role': 'assistant', 'type': 'text', 'text': 'HANDOFF-READY'})
        steward.tick()
        self.assertEqual(steward.load_state('crew')['phase'], 'NOTIFIED')
        nags = [item[2] for item in self.sent if '事项还没登' in item[2]]
        self.assertEqual(len(nags), 1)
        self.assertIn('交接卡在飞的事项清单里一件都没有', nags[0])
        self.clock.advance(179)
        steward.tick()
        self.assertEqual(steward.load_state('crew')['phase'], 'NOTIFIED')
        self.assertEqual(len([item[2] for item in self.sent if '事项还没登' in item[2]]), 1)
        self.clock.advance(1)
        steward.tick()
        self.assertEqual(steward.load_state('crew')['phase'], 'READY')

    def test_a_journal_write_after_the_notice_skips_the_nag(self):
        steward, sid, rollout = self.seat()
        self.write_card(steward, sid, '在飞的：\n换版等回执')
        self.msgs[rollout.name].append({'role': 'assistant', 'type': 'text', 'text': 'HANDOFF-READY'})
        self.note_matter('crew')
        steward.tick()
        self.assertEqual(steward.load_state('crew')['phase'], 'READY')
        self.assertFalse(any('事项还没登' in item[2] for item in self.sent))

    def test_a_pointer_section_nags_without_the_mismatch_sentence(self):
        steward, sid, rollout = self.seat()
        self.write_card(steward, sid, '在飞的：\n看 Fleet 事项')
        self.msgs[rollout.name].append({'role': 'assistant', 'type': 'text', 'text': 'HANDOFF-READY'})
        steward.tick()
        nags = [item[2] for item in self.sent if '事项还没登' in item[2]]
        self.assertEqual(len(nags), 1)
        self.assertNotIn('一件都没有', nags[0])
        self.assertEqual(steward.load_state('crew')['phase'], 'NOTIFIED')

    def test_an_older_open_matter_still_needs_a_refresh(self):
        folder = self.root / 'matters'
        folder.mkdir()
        path = folder / 'crew.jsonl'
        past = self.clock() - 50
        path.write_text(json.dumps(
            {'kind': 'item', 'id': 'old', 'title': '早就登记的', 'status': '在跟', 'at': '1999-01-01T00:00:00+00:00'},
            ensure_ascii=False) + '\n', encoding='utf-8')
        os.utime(path, (past, past))
        steward, sid, rollout = self.seat()
        self.write_card(steward, sid, '在飞的：\n换版等回执，判据是冒烟通过')
        self.msgs[rollout.name].append({'role': 'assistant', 'type': 'text', 'text': 'HANDOFF-READY'})
        steward.tick()
        nags = [item[2] for item in self.sent if '事项还没登' in item[2]]
        self.assertEqual(len(nags), 1)
        self.assertNotIn('一件都没有', nags[0])

    def nags(self):
        return [item[2] for item in self.sent if '事项还没登' in item[2]]

    def test_unconfirmed_nag_still_clears_within_three_minutes(self):
        key = 'crew'
        sid = str(uuid.uuid4())
        path = self.root / (sid + '.jsonl')
        self.records[key] = ('claude', path, sid)
        self.usages[path.name] = {'used': 190_000, 'window': 200_000, 'percent': 95.0, 'estimated': False}
        self.msgs[path.name] = [{'role': 'user', 'type': 'text', 'text': 'hi'}]
        self.live[key] = {'status': 'idle'}
        row = {'name': '舰员', 'backend': 'tmux', 'session': key, 'vendor': 'claude',
               'agent_session': sid, 'auto_handoff': True, 'handoff_percent': 80}

        def deliver(root, member, entry, vendor, text, *, allow_queue=False):
            self.sent.append((member, vendor, text, allow_queue))
            if '事项还没登' in text:
                return 'UNCONFIRMED'
            return 'DELIVERED'

        self.write_legacy(heartbeat=self.clock() - 1000, mode='live')
        steward = self.build({key: row}, legacy='keep', deliver=deliver)
        steward.tick()
        self.assertEqual(steward.load_state(key)['phase'], 'NOTIFIED')
        self.write_card(steward, sid, '在飞的：\n换版等回执，判据是冒烟通过')
        self.msgs[path.name].append({'role': 'assistant', 'type': 'text', 'text': 'HANDOFF-READY'})
        steward.tick()
        self.assertEqual(steward.load_state(key)['phase'], 'NOTIFIED')
        self.assertEqual(len(self.nags()), 1)
        self.assertIn('MATTER_UNCONFIRMED', steward.alerts().get(key, {}))
        self.clock.advance(179)
        steward.tick()
        self.assertEqual(steward.load_state(key)['phase'], 'NOTIFIED')
        self.assertEqual(len(self.nags()), 1)
        self.clock.advance(1)
        steward.tick()
        self.assertEqual(steward.load_state(key)['phase'], 'READY')
        steward.tick()
        self.assertTrue(any(item[2] == '/clear' for item in self.sent))
        self.assertEqual(len(self.nags()), 1)

    def test_unconfirmed_nag_waiting_in_the_codex_queue_counts_as_delivered(self):
        key = 'crew'
        sid = str(uuid.uuid4())
        rollout = self.codex_rollout(sid)
        self.records[key] = ('codex', rollout)
        self.usages[rollout.name] = {'used': 180_000, 'window': 200_000, 'percent': 90.0, 'estimated': False}
        self.msgs[rollout.name] = [{'role': 'user', 'type': 'text', 'text': 'hi'}]
        row = {'name': '舰员', 'backend': 'tmux', 'session': key, 'vendor': 'codex',
               'agent_session': sid, 'auto_handoff': True}
        held = {}

        def deliver(root, member, entry, vendor, text, *, allow_queue=False):
            self.sent.append((member, vendor, text, allow_queue))
            if '事项还没登' in text:
                held['screen'] = '\n'.join([
                    '• Queued follow-up inputs',
                    '  ↳ ' + text,
                    '    ⇧← edit last queued message',
                    '› Ask Codex to do anything',
                ])
                return 'UNCONFIRMED'
            return 'DELIVERED'

        steward = self.build({key: row}, deliver=deliver, screen_reader=lambda root, member, entry: held.get('screen', ''))
        steward.tick()
        self.assertEqual(steward.load_state(key)['phase'], 'NOTIFIED')
        self.write_card(steward, sid, '在飞的：\n换版等回执')
        self.msgs[rollout.name].append({'role': 'assistant', 'type': 'text', 'text': 'HANDOFF-READY'})
        steward.tick()
        self.assertEqual(len(self.nags()), 1)
        self.assertNotIn('MATTER_UNCONFIRMED', steward.alerts().get(key, {}))
        attempt = steward.load_state(key)['cycle']['send_attempts']['matter'][-1]
        self.assertEqual(attempt['result'], 'DELIVERED')
        self.assertIn(attempt['marker'], held['screen'])
        reminded = steward.load_state(key)['cycle'].get('matter_reminded_at')
        self.assertIsInstance(reminded, float)
        steward.tick()
        self.assertEqual(len(self.nags()), 1)
        self.assertEqual(steward.load_state(key)['phase'], 'NOTIFIED')

    def test_kick_lists_open_matters_and_a_read_failure_still_sends(self):
        steward, sid, rollout = self.seat()
        self.write_card(steward, sid, '在飞的：看 Fleet 事项')
        self.msgs[rollout.name].append({'role': 'assistant', 'type': 'text', 'text': 'HANDOFF-READY'})
        title = '很长的标题' * 20
        folder = self.root / 'matters'
        folder.mkdir()
        rows = [{'kind': 'item', 'id': 'm%d' % i, 'title': title, 'status': '在跟', 'at': '1999-01-02T07:30:00+00:00'}
                for i in range(9)]
        (folder / 'crew.jsonl').write_text(''.join(json.dumps(row, ensure_ascii=False) + '\n' for row in rows),
                                           encoding='utf-8')
        os.utime(folder / 'crew.jsonl', (self.clock() + 1, self.clock() + 1))
        steward.tick()
        self.assertEqual(steward.load_state('crew')['phase'], 'READY')
        state = steward.load_state('crew')
        state['phase'] = 'CLEARED'
        cycle = state['cycle']
        cycle['new_session'] = 'new-session'
        cycle['cleared_at'] = steward.now()
        row = json.loads(self.table_path.read_text(encoding='utf-8'))['crew']
        row['_handoff_vendor'] = 'codex'
        self.sent.clear()
        steward._do_kick('crew', row, 'codex', rollout, cycle['new_session'], state, cycle, False)
        kick = [item[2] for item in self.sent if 'TAKEOVER-DONE' in item[2]]
        self.assertEqual(len(kick), 1)
        self.assertIn('先看名下事项（列在这条通知里了）', kick[0])
        self.assertIn('名下没结的事项 9 件：', kick[0])
        self.assertTrue(any(line.startswith('还有 1 件，跑 ') and line.endswith(' 看全') for line in kick[0].splitlines()))
        self.assertTrue(all(len(line) <= 80 for line in kick[0].splitlines() if line.startswith('m')))

    def test_kick_still_sends_when_the_journal_cannot_be_read(self):
        steward, sid, rollout = self.seat()
        self.write_card(steward, sid, '在飞的：看 Fleet 事项')
        self.msgs[rollout.name].append({'role': 'assistant', 'type': 'text', 'text': 'HANDOFF-READY'})
        self.note_matter('crew')
        steward.tick()
        state = steward.load_state('crew')
        state['phase'] = 'CLEARED'
        cycle = state['cycle']
        cycle['new_session'] = 'new-session'
        cycle['cleared_at'] = steward.now()
        row = json.loads(self.table_path.read_text(encoding='utf-8'))['crew']
        row['_handoff_vendor'] = 'codex'

        class Broken:
            def open_member_matters(self, *_args, **_kwargs):
                raise OSError('unreadable')

            matter_notice = open_member_matters

        real = us.matters_api
        us.matters_api = lambda: Broken()
        try:
            self.sent.clear()
            steward._do_kick('crew', row, 'codex', rollout, cycle['new_session'], state, cycle, False)
        finally:
            us.matters_api = real
        failed = [item[2] for item in self.sent if 'TAKEOVER-DONE' in item[2]]
        self.assertEqual(len(failed), 1)
        self.assertIn('事项读不到，跑 ', failed[0])

    def test_notice_tells_the_member_to_register_before_ready(self):
        steward, _sid, _rollout = self.seat()
        self.assertIn('登完再回 HANDOFF-READY', self.sent[0][2])
        self.assertIn('fleet-matter.py item', self.sent[0][2])
        self.assertLess(self.sent[0][2].index('登完再回 HANDOFF-READY'), self.sent[0][2].index('写完单独回一行'))
        self.assertIn(str(steward.root), self.sent[0][2])
