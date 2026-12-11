# -*- coding: utf-8 -*-
"""CTX_STUCK 第一次报出时照 _notify_captain 口径通知直属舰长一次，resolve 后再卡才再投。"""
import sys
import unittest
import uuid
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from universal_steward_fixture import UniversalStewardCase


class CtxStuckCaptainTests(UniversalStewardCase):
    def _setup_member(self, *, with_captain=True):
        self.sid = str(uuid.uuid4())
        self.rollout = self.codex_rollout(self.sid)
        self.records['pilot'] = ('codex', self.rollout)
        self.msgs[self.rollout.name] = [{'role': 'user', 'type': 'text', 'text': 'hi'}]
        self.usages[self.rollout.name] = {
            'used': 180_000, 'window': 200_000, 'estimated': False, 'measured_tokens': 180_000,
        }
        pilot = {
            'name': '校准员', 'role': 'crew', 'backend': 'tmux', 'session': 'pilot',
            'vendor': 'codex', 'agent_session': self.sid, 'auto_handoff': True, 'handoff_percent': 80,
        }
        table = {'pilot': pilot}
        if with_captain:
            pilot['captain'] = 'lead'
            table['lead'] = {
                'name': '观测舰长', 'role': 'captain', 'backend': 'tmux', 'session': 'lead',
                'vendor': 'claude', 'auto_handoff': False,
            }
        self._table = table
        return self.build(table)

    def _captain_sends(self):
        return [item for item in self.sent if item[0] == 'lead']

    def test_stuck_ctx_notifies_direct_captain_once_and_again_after_resolve(self):
        steward = self._setup_member(with_captain=True)
        body = '[CTX#abc123] 交接程序正文不要进通知'
        queued = {'rows': [{'id': 'ctx-stuck-1', 'text': body, 'at': self.clock() - 46 * 60}]}

        with mock.patch('fleet_recall.queued_for', side_effect=lambda home, target: list(queued['rows'])):
            # 1. First tick over 45m -> alert + direct captain notified once.
            steward.tick()
            self.assertEqual(steward.status['pilot']['needs_human'], ['CTX_STUCK'])
            cap = self._captain_sends()
            self.assertEqual(len(cap), 1)
            self.assertEqual(cap[0][1], 'claude')
            self.assertEqual(cap[0][3], True)
            self.assertIn('校准员', cap[0][2])
            self.assertIn('ctx-stuck-1', cap[0][2])
            self.assertIn('46', cap[0][2])
            self.assertNotIn('正文不要进通知', cap[0][2])
            self.assertNotIn('[CTX#', cap[0][2])
            self.assertEqual(len(self.log_lines('CAPTAIN_NOTIFIED')), 1)

            # 2. Next tick (and after steward restart) -> must NOT resend.
            self.clock.advance(60)
            steward.tick()
            self.assertEqual(len(self._captain_sends()), 1)
            restarted = self.build(self._table)
            restarted.tick()
            self.assertEqual(len(self._captain_sends()), 1)

            # 3. Queue clears -> CTX_STUCK resolved.
            queued['rows'] = []
            restarted.tick()
            self.assertNotIn('CTX_STUCK', restarted.alerts().get('pilot', {}))
            self.assertTrue(self.log_lines('ALERT_RESOLVED'))

            # 4. A new CTX gets stuck for 46m -> notifies direct captain once again.
            self.clock.advance(601)
            queued['rows'] = [{'id': 'ctx-stuck-2', 'text': '[CTX#def456] 交接程序正文不要进通知',
                               'at': self.clock() - 46 * 60}]
            restarted.tick()
            cap = self._captain_sends()
            self.assertEqual(len(cap), 2)
            self.assertIn('ctx-stuck-2', cap[1][2])
            self.assertEqual(len(self.log_lines('CAPTAIN_NOTIFIED')), 2)

            # Subsequent tick still does not repeat for ctx-stuck-2.
            self.clock.advance(60)
            restarted.tick()
            self.assertEqual(len(self._captain_sends()), 2)

    def test_stuck_ctx_without_direct_captain_logs_and_does_not_crash(self):
        steward = self._setup_member(with_captain=False)
        queued = [{'id': 'ctx-nocap', 'text': '[CTX#abc123] 交接程序（自动消息）',
                   'at': self.clock() - 46 * 60}]
        with mock.patch('fleet_recall.queued_for', return_value=queued):
            steward.tick()
            steward.tick()
        self.assertEqual(self.sent, [])
        self.assertEqual(steward.status['pilot']['needs_human'], ['CTX_STUCK'])
        skipped = self.log_lines('CAPTAIN_NOTIFY_SKIPPED')
        self.assertEqual(len(skipped), 1)
        self.assertIn('no_direct_captain', skipped[0])

    def test_stuck_ctx_captain_notify_retries_after_busy_then_stops(self):
        steward = self._setup_member(with_captain=True)
        outcomes = ['BUSY', 'DELIVERED']

        def deliver(root, key, row, vendor, text, *, allow_queue=False):
            self.sent.append((key, vendor, text, allow_queue))
            return outcomes.pop(0) if outcomes else 'DELIVERED'

        steward.deliver = deliver
        queued = [{'id': 'ctx-retry', 'text': '[CTX#abc123] 交接程序（自动消息）',
                   'at': self.clock() - 46 * 60}]
        with mock.patch('fleet_recall.queued_for', return_value=queued):
            steward.tick()
            self.assertEqual(len(self._captain_sends()), 1)
            self.assertEqual(len(self.log_lines('CAPTAIN_NOTIFY_FAILED')), 1)
            self.clock.advance(30)
            steward.tick()
            self.assertEqual(len(self._captain_sends()), 2)
            self.assertEqual(len(self.log_lines('CAPTAIN_NOTIFIED')), 1)
            self.clock.advance(30)
            steward.tick()
            self.assertEqual(len(self._captain_sends()), 2)


if __name__ == '__main__':
    unittest.main()
