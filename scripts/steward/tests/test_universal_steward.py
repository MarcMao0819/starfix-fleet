# -*- coding: utf-8>
"""通用交接管家：开关、逐成员让路、旧管家目录只读、看板回退视图。交接流程见 test_universal_steward_handoff.py。"""
import json
import re
import shutil
import sys
import unittest
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from universal_steward_fixture import UniversalStewardCase, card_text
import server
from steward import universal_steward as us


class UniversalStewardTests(UniversalStewardCase):
    # ------------------------------------------------------------------ item 1: scope switch

    def test_scope_off_takes_no_management_action_and_never_starts(self):
        # A live board always runs the watcher whatever the scope: off is re-read on every pass.
        for paths, expected in (({'demo': False}, True), ({'demo': True}, False), (None, False), ({}, False)):
            with self.subTest(paths=paths):
                self.assertIs(server.should_start_universal_steward(paths), expected)

        rollout = self.codex_rollout(str(uuid.uuid4()))
        self.records['crew'] = ('codex', rollout)
        self.usages[rollout.name] = {'used': 180_000, 'window': 200_000, 'percent': 90.0, 'estimated': False}
        steward = self.build({'crew': {'name': '舰员', 'backend': 'tmux', 'session': 'crew', 'vendor': 'codex',
                                       'agent_session': rollout.stem[-36:], 'auto_handoff': True}}, scope='off')
        for _ in range(3):
            self.assertFalse(steward.tick())
        self.assertEqual(self.sent, [])
        self.assertEqual(self.activity_calls, [])
        self.assertFalse((self.root / 'steward').exists())
        self.assertFalse((self.root / 'handoff').exists())
        self.assertEqual(self.scope['value'], 'off')

    def test_withdrawn_switch_stops_a_cycle_before_clearing_and_resumes_when_restored(self):
        sid = str(uuid.uuid4())
        rollout = self.codex_rollout(sid)
        self.records['crew'] = ('codex', rollout)
        self.usages[rollout.name] = {'used': 180_000, 'window': 200_000, 'percent': 90.0, 'estimated': False}
        self.msgs[rollout.name] = [{'role': 'user', 'type': 'text', 'text': 'hi'}]
        steward = self.build({'crew': {'name': '舰员', 'backend': 'tmux', 'session': 'crew', 'vendor': 'codex',
                                       'agent_session': sid, 'auto_handoff': True}})
        self.assertTrue(steward.tick())
        self.assertEqual(steward.load_state('crew')['phase'], 'NOTIFIED')
        card = Path(steward.card_path(sid))
        card.parent.mkdir(parents=True, exist_ok=True)
        card.write_text(card_text(), encoding='utf-8')
        self.msgs[rollout.name].append({'role': 'assistant', 'type': 'text', 'text': 'HANDOFF-READY'})
        self.note_matter('crew')
        self.clock.advance(10)
        steward.tick()
        self.assertEqual(steward.load_state('crew')['phase'], 'READY')

        # The switch is withdrawn mid-cycle: no clear, no state change, no new status heartbeat.
        self.scope['value'] = 'off'
        self.sent.clear()
        before = self.status()
        state_before = steward.load_state('crew')
        self.clock.advance(10)
        self.assertFalse(steward.tick())
        self.assertEqual(self.sent, [])
        self.assertEqual(self.status(), before)
        self.assertEqual(steward.load_state('crew'), state_before)

        # Restored: the same READY cycle may clear once.
        self.scope['value'] = 'all'
        self.clock.advance(10)
        steward.tick()
        self.assertEqual([s[2] for s in self.sent], ['/new'])
        self.assertEqual(steward.load_state('crew')['phase'], 'READY')
        self.assertIsNotNone(steward.load_state('crew')['cycle'].get('clear_sent_at'))

    # ------------------------------------------------------------------ item 2: legacy interlock

    def test_legacy_heartbeat_boundary_and_modes(self):
        steward = self.build({})
        now = self.clock()
        self.write_legacy(heartbeat=now - 179, mode='live', targets={})
        self.assertEqual(steward.legacy_state(), (True, 'ctxsteward2-live'))
        self.write_legacy(heartbeat=now - 180, mode='live', targets={})
        self.assertEqual(steward.legacy_state(), (False, 'ctxsteward2-heartbeat-stale'))
        self.write_legacy(heartbeat=now + 5, mode='live', targets={})
        self.assertEqual(steward.legacy_state(), (True, 'ctxsteward2-live'))
        for mode in ('dry-run', 'paused', 'LIVE'):
            self.write_legacy(heartbeat=now - 5, mode=mode, targets={})
            self.assertEqual(steward.legacy_state(), (False, 'ctxsteward2-mode-' + mode))
        for fields, reason in (({'mode': 'live'}, 'ctxsteward2-heartbeat-missing'),
                               ({'heartbeat': now - 5}, 'ctxsteward2-mode-missing'),
                               ({'heartbeat': now - 5, 'mode': 1}, 'ctxsteward2-mode-missing'),
                               ({'heartbeat': True, 'mode': 'live'}, 'ctxsteward2-heartbeat-missing'),
                               ({'heartbeat': float('nan'), 'mode': 'live'}, 'ctxsteward2-heartbeat-missing'),
                               ({'heartbeat': 'now', 'mode': 'live'}, 'ctxsteward2-heartbeat-missing'),
                               ({'heartbeat': float('inf'), 'mode': 'live'}, 'ctxsteward2-heartbeat-missing')):
            with self.subTest(fields=fields):
                self.write_legacy(**fields)
                self.assertEqual(steward.legacy_state(), (True, reason))
        self.legacy_path.write_text('{not json', encoding='utf-8')
        self.assertEqual(steward.legacy_state(), (True, 'ctxsteward2-status-unreadable'))
        self.legacy_path.write_text('[1, 2]', encoding='utf-8')
        self.assertEqual(steward.legacy_state(), (True, 'ctxsteward2-status-unreadable'))
        self.legacy_path.unlink()
        self.assertEqual(steward.legacy_state(), (True, 'ctxsteward2-status-missing'))

    def claude_codex_agy_table(self):
        window, codex_sid = str(uuid.uuid4()), str(uuid.uuid4())
        return {
            'claude': {'name': '书记', 'backend': 'iterm', 'iterm': window, 'vendor': 'claude', 'auto_handoff': True},
            'codex': {'name': '舰员甲', 'backend': 'tmux', 'session': 'codex', 'vendor': 'codex',
                      'agent_session': codex_sid, 'auto_handoff': True},
            'agy': {'name': '舰员乙', 'backend': 'tmux', 'session': 'agy', 'vendor': 'agy',
                    'agent_session': 'agy-1', 'auto_handoff': True},
        }, {
            'claude': ('claude', self.root / (window + '.jsonl')),
            'codex': ('codex', self.codex_rollout(codex_sid)),
            'agy': ('agy', self.root / 'agy-1.db'),
        }

    def test_fresh_legacy_yields_claude_while_non_claude_members_keep_working(self):
        table, records = self.claude_codex_agy_table()
        self.records.update(records)
        for name in (Path(records['codex'][1]).name, 'agy-1.db', Path(records['claude'][1]).name):
            self.usages[name] = {'used': 900_000, 'window': 1_000_000, 'percent': 90.0, 'estimated': False}
            self.msgs[name] = [{'role': 'user', 'type': 'text', 'text': 'hi'}]
        self.write_legacy(heartbeat=self.clock() - 60, mode='live', targets={})
        steward = self.build(table, scope='all', legacy='keep')
        self.assertTrue(steward.tick())
        self.assertEqual(sorted(s[0] for s in self.sent), ['agy', 'codex'])
        status = self.status()
        self.assertEqual(status['scope'], 'all')
        self.assertEqual(status['legacy'], {'fresh': True, 'reason': 'ctxsteward2-live'})
        self.assertEqual(status['yielded'], {'claude': 'ctxsteward2-live'})
        self.assertEqual(sorted(status['targets']), ['agy', 'codex'])
        self.assertNotIn('yielding', status)
        self.assertEqual(sorted(steward.status), ['agy', 'codex'])

        # Fresh heartbeats on later ticks add no log lines and the yielded member stays untouched.
        self.sent.clear()
        for _ in range(3):
            self.write_legacy(heartbeat=self.clock() - 1, mode='live', targets={})
            self.clock.advance(10)
            steward.tick()
        self.assertEqual([s[2] for s in self.sent], [])
        self.assertEqual(len(self.log_lines(r'\[claude\] YIELD( |$)')), 1)
        self.assertEqual(sorted(self.status()['yielded']), ['claude'])

        # Expiry resumes monitoring. The full hold starts at RESUME, even after a long gap.
        self.write_legacy(heartbeat=self.clock() - 1000, mode='live', targets={})
        self.clock.advance(10)
        steward.tick()
        self.assertEqual(self.sent, [])
        self.assertEqual(steward.load_state('claude')['phase'], 'IDLE')
        self.assertEqual(self.status()['yielded'], {})
        self.clock.advance(599)
        steward.tick()
        # Other vendors reach their normal reminder while Claude is still on hold.
        self.assertEqual(sorted(s[0] for s in self.sent), ['agy', 'codex'])
        self.sent.clear()
        self.clock.advance(1)
        steward.tick()
        self.assertEqual(sorted(s[0] for s in self.sent), ['claude'])
        self.assertEqual(steward.load_state('claude')['phase'], 'NOTIFIED')
        self.assertEqual(self.status()['yielded'], {})
        self.assertEqual(len(self.log_lines(r'\[claude\] RESUME')), 1)

    def test_non_claude_only_skips_claude_whatever_the_legacy_heartbeat(self):
        table, records = self.claude_codex_agy_table()
        self.records.update(records)
        for name in (Path(records['codex'][1]).name, 'agy-1.db', Path(records['claude'][1]).name):
            self.usages[name] = {'used': 900_000, 'window': 1_000_000, 'percent': 90.0, 'estimated': False}
            self.msgs[name] = [{'role': 'user', 'type': 'text', 'text': 'hi'}]
        for legacy in ('missing', {'heartbeat': self.clock() - 300, 'mode': 'live', 'targets': {}},
                       {'heartbeat': self.clock() - 5, 'mode': 'live', 'targets': {}}):
            with self.subTest(legacy=legacy):
                self.sent.clear()
                shutil.rmtree(self.root / 'steward', ignore_errors=True)
                steward = self.build(table, scope='non-claude-only', legacy=legacy)
                self.assertTrue(steward.tick())
                self.assertEqual(sorted(s[0] for s in self.sent), ['agy', 'codex'])
                self.assertNotIn('claude', steward.status)
                expected = ('ctxsteward2-live' if legacy['heartbeat'] > self.clock() - 180 else 'scope-non-claude-only') \
                    if isinstance(legacy, dict) else 'ctxsteward2-status-missing'
                self.assertEqual(self.status()['yielded'], {'claude': expected})

    def test_missing_or_damaged_legacy_status_counts_as_fresh_and_names_the_reason(self):
        table, records = self.claude_codex_agy_table()
        table = {'claude': table['claude']}
        self.records.update(records)
        name = Path(records['claude'][1]).name
        self.usages[name] = {'used': 900_000, 'window': 1_000_000, 'percent': 90.0, 'estimated': False}
        for legacy, reason in (('missing', 'ctxsteward2-status-missing'), ('corrupt', 'ctxsteward2-status-unreadable'),
                               ({'mode': 'live'}, 'ctxsteward2-heartbeat-missing'),
                               ({'heartbeat': 1}, 'ctxsteward2-mode-missing')):
            with self.subTest(legacy=legacy):
                self.sent.clear()
                (self.root / 'steward').mkdir(exist_ok=True)
                steward = self.build(table, scope='all', legacy=legacy)
                self.assertFalse(steward.tick())
                self.assertEqual(self.sent, [])
                status = self.status()
                self.assertEqual(status['legacy'], {'fresh': True, 'reason': reason})
                self.assertEqual(status['yielded'], {'claude': reason})
                self.assertEqual(status['yielding'], us.FULL_YIELD_LEGACY)
                self.assertEqual(status['targets'], {})
                self.assertEqual(self.activity_calls, [])

    def test_full_yield_leaves_no_activity_reads_and_one_log_line(self):
        table, records = self.claude_codex_agy_table()
        self.records.update(records)
        self.write_legacy(heartbeat=self.clock() - 1, mode='live', targets={})
        steward = self.build({'claude': table['claude']}, scope='all', legacy='keep')
        for _ in range(4):
            self.assertFalse(steward.tick())
            self.clock.advance(30)
        self.assertEqual(self.sent, [])
        self.assertEqual(self.activity_calls, [])
        self.assertEqual(len(self.log_lines(r'\[claude\] YIELD( |$)')), 1)
        self.assertEqual(self.status()['yielding'], us.FULL_YIELD_LEGACY)

    def test_board_shows_the_other_stewards_view_for_yielded_members(self):
        table, records = self.claude_codex_agy_table()
        self.records.update(records)
        for name in (Path(records['codex'][1]).name, 'agy-1.db', Path(records['claude'][1]).name):
            self.usages[name] = {'used': 900_000, 'window': 1_000_000, 'percent': 90.0, 'estimated': False}
        self.write_legacy(heartbeat=self.clock() - 1, mode='live', targets={
            'claude': {'key': 'claude', 'iterm': table['claude']['iterm'], 'auto_handoff': True,
                       'threshold': {'percent': 85, 'tokens': 400_000}, 'used_percentage': 42.5, 'tokens': 425_000}})
        steward = self.build(table, scope='all', legacy='keep')
        steward.tick()
        universal = self.root / 'steward' / 'data' / 'status.json'
        loaded = json.loads(self.table_path.read_text(encoding='utf-8'))
        members = [{'key': 'claude', 'name': '书记'}, {'key': 'codex', 'name': '舰员甲'},
                   {'key': 'agy', 'name': '舰员乙'}, {'key': 'stranger', 'name': '路人'}]
        loaded['stranger'] = {'backend': 'tmux', 'vendor': 'claude'}
        server.apply_handoff_status(members, loaded, str(universal), self.clock(), fallback=str(self.legacy_path))
        self.assertEqual(members[0]['handoff_status'], 'watching')
        self.assertEqual(members[0]['handoff_meter']['tokens'], 425_000)
        self.assertIsNone(members[0]['handoff_meter']['used_percentage'])
        self.assertTrue(members[0]['handoff_meter']['estimated'])
        self.assertEqual(members[1]['handoff_status'], 'watching')
        self.assertEqual(members[1]['handoff_meter']['used_percentage'], 90.0)
        self.assertEqual(members[2]['handoff_status'], 'watching')
        self.assertEqual(members[3]['handoff_status'], 'unwatched')

        # Without the other steward's file a yielded member reads as stopped, never as watched here.
        self.legacy_path.unlink()
        members = [{'key': 'claude', 'name': '书记'}]
        server.apply_handoff_status(members, loaded, str(universal), self.clock(), fallback=str(self.legacy_path))
        self.assertEqual(members[0]['handoff_status'], 'stopped')

    def test_yield_aborts_an_in_flight_cycle_and_never_clears_afterwards(self):
        table, records = self.claude_codex_agy_table()
        self.records['claude'] = records['claude']
        name = Path(records['claude'][1]).name
        self.usages[name] = {'used': 900_000, 'window': 1_000_000, 'percent': 90.0, 'estimated': False}
        self.msgs[name] = [{'role': 'user', 'type': 'text', 'text': 'hi'}]
        self.write_legacy(heartbeat=self.clock() - 1000, mode='live', targets={})
        steward = self.build({'claude': table['claude']}, scope='all', legacy='keep')
        self.assertTrue(steward.tick())
        self.assertEqual(steward.load_state('claude')['phase'], 'NOTIFIED')
        card = Path(steward.card_path(Path(records['claude'][1]).stem))
        card.parent.mkdir(parents=True, exist_ok=True)
        card.write_text(card_text(), encoding='utf-8')
        self.msgs[name].append({'role': 'assistant', 'type': 'text', 'text': 'HANDOFF-READY'})
        self.note_matter('claude')
        self.clock.advance(10)
        steward.tick()
        self.assertEqual(steward.load_state('claude')['phase'], 'READY')

        # The other steward comes back before the clear: tell the member, then drop the cycle.
        self.write_legacy(heartbeat=self.clock() - 1, mode='live', targets={})
        self.sent.clear()
        self.clock.advance(10)
        steward.tick()
        self.assertEqual(len(self.sent), 1)
        self.assertIn('交接取消：这次不清会话，接着干手上的活', self.sent[0][2])
        self.assertNotIn('/clear', [s[2] for s in self.sent])
        self.assertEqual(steward.load_state('claude')['phase'], 'IDLE')
        self.assertEqual(len(self.log_lines(r'\[claude\] YIELD_ABORT')), 1)
        self.sent.clear()

        # Still fresh on later ticks: nothing is sent and nothing more is logged.
        for _ in range(3):
            self.write_legacy(heartbeat=self.clock() - 1, mode='live', targets={})
            self.clock.advance(10)
            steward.tick()
        self.assertEqual(self.sent, [])
        self.assertEqual(len(self.log_lines(r'\[claude\] YIELD( |$)')), 1)

        # A stale timestamp without an owner pid cannot release a cancelled cycle.
        self.write_legacy(heartbeat=self.clock() - 1000, mode='live', targets={})
        self.clock.advance(10)
        steward.tick()
        self.assertEqual(self.sent, [])
        self.assertIn('claude', self.status()['yielded'])
        # After explicit release and a full hold, notify afresh, never clear from the old READY.
        self.write_legacy(heartbeat=self.clock(), mode='paused', targets={})
        steward.tick()
        self.assertEqual(self.sent, [])
        self.clock.advance(600)
        steward.tick()
        self.assertEqual([s[:2] for s in self.sent], [('claude', 'claude')])
        self.assertIn('HANDOFF-', self.sent[0][2])
        self.assertNotIn('/clear', [s[2] for s in self.sent])
        self.assertEqual(steward.load_state('claude')['phase'], 'NOTIFIED')

    def test_a_recent_legacy_heartbeat_does_not_notify_during_a_slow_tick_gap(self):
        table, records = self.claude_codex_agy_table()
        self.records['claude'] = records['claude']
        name = Path(records['claude'][1]).name
        self.usages[name] = {'used': 900_000, 'window': 1_000_000, 'percent': 90.0, 'estimated': False}
        self.msgs[name] = [{'role': 'user', 'type': 'text', 'text': 'hi'}]
        self.write_legacy(heartbeat=self.clock() - 200, mode='live', targets={})
        steward = self.build({'claude': table['claude']}, scope='all', legacy='keep')
        self.assertFalse(steward.tick())
        self.assertEqual(self.sent, [])
        self.assertEqual(steward.load_state('claude')['phase'], 'IDLE')
        self.assertNotIn('claude', self.status()['yielded'])
        self.clock.advance(500)
        self.assertTrue(steward.tick())
        self.assertEqual(steward.load_state('claude')['phase'], 'NOTIFIED')
        self.assertEqual(len(self.sent), 1)

    # ------------------------------------------------- legacy data directory stays read-only
    def seed_legacy_dir(self, heartbeat):
        self.legacy_path.parent.mkdir(parents=True, exist_ok=True)
        self.write_legacy(heartbeat=heartbeat, mode='live', pid=4242,
                          targets={'old': {'role': '旧管家成员', 'used_percentage': 12.5}})
        (self.legacy_path.parent / 'steward.log').write_text('1999-01-01 12:00:00 [old] LEGACY-LINE\n', encoding='utf-8')
        (self.legacy_path.parent / 'state-old.json').write_text('{"phase": "IDLE"}\n', encoding='utf-8')
        (self.legacy_path.parent / 'notes.txt').write_text('旧管家的其他文件\n', encoding='utf-8')

    @staticmethod
    def snapshot(path):
        return {str(item.relative_to(path)): item.read_bytes() for item in sorted(path.rglob('*')) if item.is_file()}

    def two_ticks_non_claude_only(self, data_dir, **build_kwargs):
        table = {'claude': {'name': 'Claude 成员', 'backend': 'tmux', 'vendor': 'claude', 'auto_handoff': True},
                 'codex': {'name': 'Codex 成员', 'backend': 'tmux', 'vendor': 'codex', 'auto_handoff': True}}
        steward = self.build(table, scope='non-claude-only', legacy='keep', data_dir=data_dir, **build_kwargs)
        self.assertFalse(steward.tick())
        self.assertFalse(steward.tick())
        return steward

    def test_data_dir_at_legacy_dir_writes_to_default_and_leaves_legacy_dir_untouched(self):
        for age, legacy_reason, claude_reason in ((0, 'ctxsteward2-live', 'ctxsteward2-live'),
                                                  (600, 'ctxsteward2-heartbeat-stale', 'scope-non-claude-only')):
            with self.subTest(heartbeat_age=age):
                self.seed_legacy_dir(self.clock() - age)
                before = self.snapshot(self.legacy_path.parent)
                steward = self.two_ticks_non_claude_only(self.legacy_path.parent)
                self.assertEqual(steward.data, str(self.root / 'steward' / 'data'))
                self.assertEqual(steward.legacy_state(), (age == 0, legacy_reason))
                self.assertEqual(self.snapshot(self.legacy_path.parent), before)
                status = self.status()
                self.assertEqual((status['mode'], status['legacy']['reason'], status['yielded']),
                                 ('universal', legacy_reason, {'claude': claude_reason}))
                self.assertEqual(status['targets']['codex']['phase'], 'IDLE')
                self.assertTrue((self.root / 'steward' / 'data' / 'steward.log').exists())

    def test_data_dir_inside_legacy_dir_or_symlinked_to_it_is_read_only(self):
        self.seed_legacy_dir(self.clock())
        before = self.snapshot(self.legacy_path.parent)
        link = self.root / 'legacy-link'
        link.symlink_to(self.legacy_path.parent, target_is_directory=True)
        for data_dir in (self.legacy_path.parent / 'universal', link):
            with self.subTest(data_dir=str(data_dir)):
                steward = self.two_ticks_non_claude_only(data_dir)
                self.assertEqual(steward.data, str(self.root / 'steward' / 'data'))
                self.assertEqual(self.snapshot(self.legacy_path.parent), before)

    def test_ctxsteward2_data_dir_outside_root_is_read_only(self):
        legacy_dir = self.root / 'case' / 'captain-secretary' / 'ctxsteward2' / 'data'
        legacy_dir.mkdir(parents=True)
        (legacy_dir / 'status.json').write_text(json.dumps({'heartbeat': self.clock(), 'mode': 'live'}), encoding='utf-8')
        (legacy_dir / 'notes.txt').write_text('旧管家的其他文件\n', encoding='utf-8')
        before = self.snapshot(legacy_dir)
        root = self.root / 'case' / 'fleet'
        root.mkdir()
        steward = self.two_ticks_non_claude_only(legacy_dir, root=root)
        self.assertEqual(steward.data, str(root / 'steward' / 'data'))
        self.assertEqual(steward.legacy_state(), (True, 'ctxsteward2-status-missing'))
        self.assertEqual(self.snapshot(legacy_dir), before)
        self.assertTrue((root / 'steward' / 'data' / 'status.json').exists())

    def test_a_separate_data_dir_is_still_honoured(self):
        self.seed_legacy_dir(self.clock())
        before = self.snapshot(self.legacy_path.parent)
        custom = self.root / 'custom-data'
        steward = self.two_ticks_non_claude_only(custom)
        self.assertEqual(steward.data, str(custom))
        self.assertEqual(json.loads((custom / 'status.json').read_text(encoding='utf-8'))['mode'], 'universal')
        self.assertFalse((self.root / 'steward' / 'data').exists())
        self.assertEqual(self.snapshot(self.legacy_path.parent), before)


if __name__ == '__main__':
    unittest.main()
