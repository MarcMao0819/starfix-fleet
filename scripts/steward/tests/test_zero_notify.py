# -*- coding: utf-8 -*-
"""读数 0／读不到不算压缩；未结的交接话还在队里就不发新一轮、也不催。"""
import os
import stat
import sys
import unittest
import uuid
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from universal_steward_fixture import UniversalStewardCase
import fleet_recall


class ZeroNotifyTests(UniversalStewardCase):
    def start_pilot(self, tokens=180_000):
        self.sid = str(uuid.uuid4())
        self.rollout = self.codex_rollout(self.sid)
        self.records['pilot'] = ('codex', self.rollout)
        self.msgs[self.rollout.name] = [{'role': 'user', 'type': 'text', 'text': 'hi'}]
        self.set_tokens(tokens)
        row = {'name': '舰员', 'backend': 'tmux', 'session': 'pilot', 'vendor': 'codex',
               'agent_session': self.sid, 'auto_handoff': True, 'handoff_percent': 80}
        return self.build({'pilot': row})

    def set_tokens(self, tokens, measured=None):
        if measured is None:
            measured = tokens
        self.usages[self.rollout.name] = {
            'used': tokens, 'window': 200_000, 'estimated': False, 'measured_tokens': measured,
        }

    def plant(self, ident, text, status='queued', target='pilot'):
        fleet_recall.save(self.root, {
            'id': ident, 'backend': 'tmux', 'target': target, 'cli': 'codex',
            'text': text, 'source': 'steward', 'status': status, 'at': 1,
        })

    def test_zero_then_normal_reading_is_not_compaction_and_does_not_resend(self):
        steward = self.start_pilot()
        steward.tick()
        state = steward.load_state('pilot')
        marker = state['cycle']['notify_marker']
        self.assertEqual(state['phase'], 'NOTIFIED')
        self.assertEqual(len(self.sent), 1)

        self.set_tokens(0)
        self.clock.advance(10)
        steward.tick()
        self.set_tokens(180_000)
        self.clock.advance(10)
        steward.tick()

        state = steward.load_state('pilot')
        self.assertEqual(state['phase'], 'NOTIFIED')
        self.assertEqual(state['cycle']['notify_marker'], marker)
        self.assertNotIn('guard_until', state)
        self.assertEqual(len(self.sent), 1)
        self.assertFalse(self.log_lines('COMPACTED_DURING_HANDOFF'))

    def test_missing_reading_is_not_compaction(self):
        steward = self.start_pilot()
        steward.tick()
        self.assertEqual(len(self.sent), 1)

        self.usages[self.rollout.name] = None
        self.clock.advance(10)
        steward.tick()
        self.assertEqual(steward.load_state('pilot')['phase'], 'NOTIFIED')
        self.assertEqual(len(self.sent), 1)
        self.assertFalse(self.log_lines('COMPACTED_DURING_HANDOFF'))

        def boom(vendor, path, session=None):
            raise OSError('meter down')

        steward.usage_reader = boom
        with self.assertRaises(OSError):
            steward.tick()
        self.assertEqual(steward.load_state('pilot')['phase'], 'NOTIFIED')
        self.assertEqual(len(self.sent), 1)
        self.assertFalse(self.log_lines('COMPACTED_DURING_HANDOFF'))

    def test_positive_reading_below_half_still_compacts(self):
        steward = self.start_pilot()
        steward.tick()
        self.set_tokens(80_000)
        self.clock.advance(10)
        steward.tick()
        state = steward.load_state('pilot')
        self.assertEqual(state['phase'], 'IDLE')
        self.assertIsNone(state['cycle'])
        self.assertIn('guard_until', state)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(len(self.log_lines('COMPACTED_DURING_HANDOFF')), 1)
        self.set_tokens(180_000)
        self.clock.advance(10)
        steward.tick()
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(steward.load_state('pilot')['phase'], 'IDLE')

    def test_pending_ctx_holds_notify_and_remind_until_delivered(self):
        steward = self.start_pilot()
        self.plant('ctx-queued', '[CTX#abc123] 交接程序（自动消息，照做即可）：请定稿')
        self.plant('ctx-other', '[CTX#ffff00] 交接程序（自动消息）：别人的', target='other')
        steward.tick()
        self.assertEqual(self.sent, [])
        self.assertEqual(steward.load_state('pilot')['phase'], 'IDLE')
        held = self.log_lines('NOTIFY_HELD')
        self.assertEqual(len(held), 1)
        self.assertIn('"pending_ctx": 1', held[0])

        self.plant('ctx-queued', '[CTX#abc123] 交接程序（自动消息，照做即可）：请定稿', status='delivered')
        self.plant('plain-queued', '普通排队的一句话，不是交接')
        steward.tick()
        self.assertEqual(len(self.sent), 1)
        self.assertNotIn('催一次', self.sent[0][2])
        self.assertEqual(steward.load_state('pilot')['phase'], 'NOTIFIED')

        self.plant('ctx-deferred', '[CTX2#def456] 交接程序催一次（自动消息）', status='deferred')
        self.clock.advance(600)
        steward.tick()
        self.assertEqual(len(self.sent), 1)
        self.assertNotIn('reminded_at', steward.load_state('pilot')['cycle'])
        held = self.log_lines('NOTIFY_HELD')
        self.assertEqual(len(held), 2)
        self.assertIn('"pending_ctx": 1', held[1])

        self.plant('ctx-deferred', '[CTX2#def456] 交接程序催一次（自动消息）', status='delivered')
        steward.tick()
        self.assertEqual(len(self.sent), 2)
        self.assertIn('催一次', self.sent[1][2])
        self.assertIn('reminded_at', steward.load_state('pilot')['cycle'])

    def test_submitting_ctx_also_holds(self):
        steward = self.start_pilot()
        self.plant('ctx-submitting', '[CTX#abc999] 交接程序（自动消息）：还在提交', status='submitting')
        steward.tick()
        self.assertEqual(self.sent, [])
        self.assertIn('"pending_ctx": 1', self.log_lines('NOTIFY_HELD')[0])

    def test_ledger_read_failure_sends_nothing(self):
        steward = self.start_pilot()
        with mock.patch('fleet_recall.queued_for', side_effect=OSError('ledger down')):
            steward.tick()
        self.assertEqual(self.sent, [])
        self.assertEqual(steward.load_state('pilot')['phase'], 'IDLE')
        held = self.log_lines('NOTIFY_HELD')
        self.assertEqual(len(held), 1)
        self.assertIn('ledger down', held[0])

    def pilot_table(self):
        return {'pilot': {'name': '舰员', 'backend': 'tmux', 'session': 'pilot', 'vendor': 'codex',
                          'agent_session': self.sid, 'auto_handoff': True, 'handoff_percent': 80}}

    def test_stuck_ctx_alerts_once_without_resend(self):
        steward = self.start_pilot()
        body = '[CTX#abc123] 交接程序正文不要进告警'
        queued = {'rows': []}

        def read_queue(home, target):
            return list(queued['rows'])

        with mock.patch('fleet_recall.queued_for', side_effect=read_queue):
            steward.tick()
            self.assertEqual(len(self.sent), 1)
            self.clock.advance(601)
            queued['rows'] = [{'id': 'ctx-old', 'text': body, 'at': self.clock() - 46 * 60}]
            steward.tick()
            self.assertEqual(len(self.sent), 1)
            self.assertNotIn('催一次', ''.join(item[2] for item in self.sent))
            stuck = self.log_lines('CTX_STUCK')
            self.assertEqual(len(stuck), 1)
            self.assertIn('ctx-old', stuck[0])
            self.assertNotIn('正文不要进告警', stuck[0])
            self.assertEqual(steward.status['pilot']['needs_human'], ['CTX_STUCK'])
            steward.tick()
            self.assertEqual(len(self.log_lines('CTX_STUCK')), 1)
            restarted = self.build(self.pilot_table())
            restarted.tick()
            self.assertEqual(len(self.sent), 1)
            self.assertEqual(len(self.log_lines('CTX_STUCK')), 1)

    def test_ctx_younger_than_45_minutes_does_not_alert(self):
        steward = self.start_pilot()
        with mock.patch('fleet_recall.queued_for', return_value=[
                {'id': 'ctx-young', 'text': '[CTX#abc123] 交接程序（自动消息）', 'at': self.clock() - 45 * 60}]):
            steward.tick()
        self.assertEqual(self.sent, [])
        self.assertFalse(self.log_lines('CTX_STUCK'))
        self.assertEqual(steward.load_state('pilot')['phase'], 'IDLE')

    def test_settled_ctx_resolves_alert_and_sending_resumes(self):
        steward = self.start_pilot()
        queued = {'rows': [{'id': 'ctx-old', 'text': '[CTX#abc123] 交接程序正文不要进告警',
                            'at': self.clock() - 46 * 60}]}

        def read_queue(home, target):
            return list(queued['rows'])

        with mock.patch('fleet_recall.queued_for', side_effect=read_queue):
            steward.tick()
            self.assertEqual(self.sent, [])
            self.assertEqual(len(self.log_lines('CTX_STUCK')), 1)
            queued['rows'] = []
            steward.tick()
        self.assertTrue(self.log_lines('ALERT_RESOLVED'))
        self.assertNotIn('CTX_STUCK', steward.alerts().get('pilot', {}))
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(steward.load_state('pilot')['phase'], 'NOTIFIED')

    def test_ctx_without_timestamp_counts_from_first_seen(self):
        steward = self.start_pilot()
        self.plant('ctx-seen-1', '[CTX#abc123] 交接程序正文不要进告警')
        seen_at = self.clock()
        steward.tick()
        self.assertEqual(self.sent, [])
        self.assertFalse(self.log_lines('CTX_STUCK'))
        self.assertEqual(steward.load_state('pilot')['ctx_hold']['seen']['ctx-seen-1'], seen_at)
        self.clock.advance(45 * 60)
        steward.tick()
        self.assertFalse(self.log_lines('CTX_STUCK'))
        self.assertEqual(self.sent, [])
        self.clock.advance(60)
        steward.tick()
        stuck = self.log_lines('CTX_STUCK')
        self.assertEqual(len(stuck), 1)
        self.assertIn('ctx-seen-1', stuck[0])
        self.assertNotIn('正文不要进告警', stuck[0])
        self.assertEqual(self.sent, [])

    def test_ledger_unread_for_45_minutes_alerts_once(self):
        steward = self.start_pilot()
        with mock.patch('fleet_recall.queued_for', side_effect=OSError('ledger down')):
            steward.tick()
            self.assertEqual(self.sent, [])
            self.assertFalse(self.log_lines('CTX_QUEUE_UNREADABLE'))
            self.clock.advance(45 * 60)
            steward.tick()
            self.assertFalse(self.log_lines('CTX_QUEUE_UNREADABLE'))
            self.clock.advance(1)
            steward.tick()
            unread = self.log_lines('CTX_QUEUE_UNREADABLE')
            self.assertEqual(len(unread), 1)
            self.assertNotIn('ledger down', unread[0])
            steward.tick()
            self.assertEqual(len(self.log_lines('CTX_QUEUE_UNREADABLE')), 1)
            self.assertEqual(self.sent, [])
        steward.tick()
        self.assertTrue(self.log_lines('ALERT_RESOLVED'))
        self.assertNotIn('CTX_QUEUE_UNREADABLE', steward.alerts().get('pilot', {}))
        self.assertEqual(len(self.sent), 1)

    def _defer_local(self, ident, *, save=True, status='queued'):
        calls = []

        def deliver(root, key, row, vendor, text, *, allow_queue=False):
            calls.append(text)
            if save:
                fleet_recall.save(self.root, {
                    'id': ident, 'backend': 'tmux', 'target': row.get('session') or key, 'cli': 'codex',
                    'text': text, 'source': 'steward', 'status': status, 'at': int(self.clock() * 1e9),
                })
            row['_handoff_deferred'] = ident
            return 'UNCONFIRMED'

        return calls, deliver

    def test_own_queued_notify_reaches_stuck_gate(self):
        # 复现 b7：自己这轮通知卡成 QUEUED local，回执一直 queued。下一拍被 WAIT 挡在闸口外。
        calls, deliver = self._defer_local('local-ctx')
        steward = self.start_pilot()
        steward.deliver = deliver
        steward.tick()
        self.assertEqual(len(calls), 1)
        self.assertNotIn('CTX_STUCK', steward.alerts().get('pilot', {}))
        self.clock.advance(45 * 60)
        steward.tick()
        self.assertFalse(self.log_lines('CTX_STUCK'))
        self.assertEqual(len(calls), 1)
        self.clock.advance(45 * 60)
        steward.tick()
        self.assertFalse(self.log_lines('CTX_STUCK'))
        self.clock.advance(60)
        steward.tick()
        stuck = self.log_lines('CTX_STUCK')
        self.assertEqual(len(stuck), 1)
        self.assertIn('local-ctx', stuck[0])
        self.assertNotIn('请现在把交接卡', stuck[0])
        self.assertEqual(len(calls), 1)
        steward.tick()
        self.assertEqual(len(self.log_lines('CTX_STUCK')), 1)
        restarted = self.build(self.pilot_table())
        restarted.tick()
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(self.log_lines('CTX_STUCK')), 1)
        self.assertEqual(restarted.status['pilot']['needs_human'], ['CTX_STUCK'])

    def test_own_notify_missing_from_ledger_still_alerts(self):
        # 没进账本，或者账上状态不是 queued／deferred／submitting，也要进同一道闸。
        calls, deliver = self._defer_local('local-missing', save=False)
        steward = self.start_pilot()
        steward.deliver = deliver
        steward.tick()
        self.assertEqual(len(calls), 1)
        self.clock.advance(45 * 60)
        steward.tick()
        self.assertFalse(self.log_lines('CTX_STUCK'))
        self.assertEqual(len(calls), 1)
        self.clock.advance(60)
        steward.tick()
        stuck = self.log_lines('CTX_STUCK')
        self.assertEqual(len(stuck), 1)
        self.assertIn('local-missing', stuck[0])
        self.assertNotIn('请现在把交接卡', stuck[0])
        self.assertEqual(len(calls), 1)
        steward.tick()
        self.assertEqual(len(self.log_lines('CTX_STUCK')), 1)

    def test_own_notify_with_other_status_still_alerts(self):
        calls, deliver = self._defer_local('local-other', status='unconfirmed')
        steward = self.start_pilot()
        steward.deliver = deliver
        steward.tick()
        self.clock.advance(45 * 60 + 60)
        steward.tick()
        stuck = self.log_lines('CTX_STUCK')
        self.assertEqual(len(stuck), 1)
        self.assertIn('local-other', stuck[0])
        self.assertNotIn('请现在把交接卡', stuck[0])
        self.assertEqual(len(calls), 1)

    def test_unreadable_queue_directory_is_not_an_empty_queue(self):
        steward = self.start_pilot()
        qdir = self.root / '.send-queue'
        qdir.mkdir(mode=0o700)
        try:
            os.chmod(qdir, 0)
            steward.tick()
            self.assertEqual(self.sent, [])
            self.assertFalse(self.log_lines('CTX_QUEUE_UNREADABLE'))
            self.clock.advance(45 * 60)
            steward.tick()
            self.assertFalse(self.log_lines('CTX_QUEUE_UNREADABLE'))
            self.assertEqual(self.sent, [])
            self.clock.advance(60)
            steward.tick()
            unread = self.log_lines('CTX_QUEUE_UNREADABLE')
            self.assertEqual(len(unread), 1)
            self.assertNotIn('send-queue', unread[0])
            self.assertEqual(self.sent, [])
            steward.tick()
            self.assertEqual(len(self.log_lines('CTX_QUEUE_UNREADABLE')), 1)
        finally:
            os.chmod(qdir, stat.S_IRWXU)
        steward.tick()
        self.assertTrue(self.log_lines('ALERT_RESOLVED'))
        self.assertNotIn('CTX_QUEUE_UNREADABLE', steward.alerts().get('pilot', {}))
        self.assertEqual(len(self.sent), 1)

    def test_queue_path_that_is_a_file_is_not_an_empty_queue(self):
        steward = self.start_pilot()
        qdir = self.root / '.send-queue'
        qdir.write_text('not a directory', encoding='utf-8')
        steward.tick()
        self.assertEqual(self.sent, [])
        self.assertEqual(steward.load_state('pilot')['phase'], 'IDLE')

    def test_corrupt_queue_row_is_not_an_empty_queue(self):
        steward = self.start_pilot()
        self.plant('ctx-bad', '[CTX#abc123] 正文不要进告警')
        path = self.root / '.send-queue' / 'ctx-bad.json'
        path.write_text('{bad json', encoding='utf-8')
        fleet_recall._queue_dir_cache.clear()
        fleet_recall._file_row_cache.clear()
        steward.tick()
        self.assertEqual(self.sent, [])
        self.assertFalse(self.log_lines('CTX_QUEUE_UNREADABLE'))
        self.clock.advance(45 * 60)
        steward.tick()
        self.assertFalse(self.log_lines('CTX_QUEUE_UNREADABLE'))
        self.clock.advance(60)
        steward.tick()
        unread = self.log_lines('CTX_QUEUE_UNREADABLE')
        self.assertEqual(len(unread), 1)
        self.assertNotIn('正文不要进告警', unread[0])
        self.assertNotIn('bad json', unread[0])
        self.assertEqual(self.sent, [])
        path.write_text('{"id": "ctx-bad", "status": "delivered", "text": "x", "target": "pilot"}\n',
                        encoding='utf-8')
        fleet_recall._queue_dir_cache.clear()
        fleet_recall._file_row_cache.clear()
        steward.tick()
        self.assertTrue(self.log_lines('ALERT_RESOLVED'))
        self.assertNotIn('CTX_QUEUE_UNREADABLE', steward.alerts().get('pilot', {}))
        self.assertEqual(len(self.sent), 1)


if __name__ == '__main__':
    unittest.main()
