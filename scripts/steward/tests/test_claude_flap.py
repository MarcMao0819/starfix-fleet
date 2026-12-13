"""Replay anonymous notice timing against the real meter and a fake delivery channel."""
import json
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from universal_steward_fixture import UniversalStewardCase
from steward import _handoff_io as io, universal_steward as us
import server


class ClaudeFlapTests(UniversalStewardCase):
    def setUp(self):
        super().setUp()
        self.path = self.root / 'turn.jsonl'
        self.records['seat'] = ('claude', self.path)
        self.row = dict(backend='tmux', session='pane', vendor='claude',
                        agent_session=self.path.stem, auto_handoff=True)
        config = patch.dict(os.environ, CLAUDE_CONFIG_DIR=str(self.root))
        config.start()
        self.addCleanup(config.stop)
        self.write_legacy(mode='dry-run', heartbeat=self.clock())

    def sample(self, tokens, model='claude-opus-5-5', **usage):
        message = dict(model=model, usage=dict(input_tokens=100,
                       cache_read_input_tokens=tokens - 100, **usage))
        self.path.write_text(json.dumps(dict(type='assistant', message=message)) + '\n')

    def start(self, *, argv=None, **options):
        if argv is not None:
            live = dict(pid=71, started='start', tty='test', argv=argv)
            view = SimpleNamespace(processes=None, resolve=lambda *a, **kw: dict(
                live=live, transport='claude', record=self.records['seat']))
            options['transcript'] = SimpleNamespace(handoff_snapshot=lambda rows: view)
        return self.build({'seat': self.row}, legacy='keep', usage_reader=us.read_usage, **options)

    def test_record_without_suffix_uses_launch_window_even_after_restart(self):
        self.sample(177_000)
        for launch in (
            dict(cmd="unset FLAG; exec claude --model 'claude-opus-5-5[1m]'"),
            dict(cmd='claude', resume_argv=['claude', '--resume', 'turn', '--model=claude-opus-5-5[1m]']),
            dict(cmd='claude --model=opus[1m]'),
            dict(cmd='claude --model claude-opus-5-5-1m'),
        ):
            with self.subTest(launch=launch):
                self.row.pop('resume_argv', None)
                self.row.update(launch)
                steward = self.start()
                steward.tick()
                info = steward.status['seat']
                self.assertEqual((info['window'], info['used_percentage'], info['estimated']),
                                 (1_000_000, 17.7, False))
                self.assertEqual(info['threshold'], {'percent': 65, 'tokens': 400_000})
                self.assertFalse(info['would_trigger'])
                self.assertEqual(self.sent, [])
                self.assertNotIn('window_unknown', info)
                self.assertEqual(self.log_lines('WINDOW_UNKNOWN'), [])
        self.sample(400_000)
        steward.tick()
        self.assertEqual(len(self.sent), 1)

    def test_unknown_window_cannot_fire_even_the_token_default(self):
        self.assertIsNone(us.agents.claude_window('claude-opus-5-5'))
        for cmd in ('claude', 'claude --model opus',
                    'claude -- --model opus[1m]', 'codex --model opus[1m]',
                    'claude --model sonnet[1m]'):
            with self.subTest(cmd=cmd):
                self.row.update(cmd=cmd)
                self.sample(177_000, context_window_size=True)
                steward = self.start()
                steward.tick()
                info = steward.status['seat']
                self.assertEqual((info['window'], info['used_percentage']), (None, None))
                self.assertTrue(info['estimated'])
                self.assertFalse(info['would_trigger'])
                self.assertEqual(self.sent, [])

    def assert_unknown_on_board(self, conflict=False):
        members = [{'key': 'seat'}]
        server.apply_handoff_status(members, {'seat': self.row},
                                    str(self.root / 'steward/data/status.json'), self.clock())
        self.assertEqual(members[0]['handoff_status'], 'window_unknown')
        self.assertTrue(members[0]['handoff_meter']['window_unknown'])
        self.assertEqual(members[0]['handoff_meter'].get('window_conflict', False), conflict)

    def test_conflicting_request_limit_blocks_even_a_manual_line(self):
        self.row.update(cmd='claude --model opus[1m]')
        self.sample(177_000, context_window_size=200_000)
        self.start().tick()
        self.row.update(handoff_tokens=150_000)
        self.start().tick()
        self.row.update(handoff_tokens=400_000)
        self.sample(450_000, context_window_size=200_000)
        for _ in range(5):
            steward = self.start()
            steward.tick()
            self.assertEqual(steward.status['seat']['threshold'], {})
        self.assertEqual(self.sent, [])
        self.assertEqual(len(self.log_lines('WINDOW_CONFLICT')), 1)
        self.assert_unknown_on_board(conflict=True)
        self.sample(450_000, context_window_size=1_000_000)
        self.start().tick()
        self.assertEqual(len(self.sent), 1)

    def test_manual_token_line_survives_unknown_default_model(self):
        self.row.update(cmd='/usr/local/bin/claude', handoff_tokens=400_000)
        self.sample(900_000)
        steward = self.start()
        steward.tick()
        info = steward.status['seat']
        self.assertEqual(info['threshold'], {'tokens': 400_000})
        self.assertTrue(info['window_unknown'])
        self.assertIsNone(info['used_percentage'])
        self.assertEqual(len(self.sent), 1)
        self.assert_unknown_on_board()

    def test_ambiguous_alias_warns_once_and_does_not_inherit_small_line(self):
        self.row.update(cmd='/usr/local/bin/claude --model opus')
        self.sample(900_000)
        for _ in range(10):
            self.start().tick()
        self.row.update(cmd='claude --model sonnet')
        steward = self.build({'seat': self.row, '_handoff_percent': 70},
                             legacy='keep', usage_reader=us.read_usage)
        steward.tick()
        self.assertEqual(steward.status['seat']['threshold'], {'percent': 70})
        self.assertTrue(steward.status['seat']['estimated'])
        self.assertEqual(len(self.log_lines('WINDOW_UNKNOWN')), 1)
        self.assertEqual(self.sent, [])
        self.assert_unknown_on_board()

    def test_configured_default_and_explicit_small_models(self):
        self.row.update(cmd='/usr/local/bin/claude')
        settings = self.root / 'settings.json'
        settings.write_text(json.dumps({'model': 'claude-opus-5-5[1m]'}))
        self.sample(177_000)
        self.start().tick()
        self.assertEqual(self.status()['targets']['seat']['window'], 1_000_000)
        self.assertEqual(self.sent, [])
        for cmd, model in (('claude --model claude-opus-5-5', 'claude-opus-5-5'),
                           ('claude --model haiku', 'claude-haiku-4-5'),
                           ('claude --model claude-haiku-4-5', 'claude-haiku-4-5')):
            with self.subTest(cmd=cmd):
                self.row.update(cmd=cmd)
                self.sample(190_000, model=model)
                steward = self.start()
                steward.tick()
                info = steward.status['seat']
                self.assertEqual((info['window'], info['used_percentage']), (200_000, 95.0))
                self.assertEqual(len(self.sent), 1)
                self.sent.clear()
                Path(steward.state_path('seat')).unlink()
        settings.write_text('{')
        self.assertEqual(us.agents.claude_window('claude-haiku-4-5'), 200_000)
        self.assertIsNone(us.agents.claude_window('claude-opus-5-5'))

    def test_invalid_default_settings_never_imply_a_window(self):
        settings = self.root / 'settings.json'
        for raw in (None, b'{', b'[]', b'\xff', b'{"model":null}', b'{"model":1}', b'{"model":" "}'):
            with self.subTest(raw=raw):
                if raw is not None:
                    settings.write_bytes(raw)
                self.assertEqual(us.agents.claude_default_model(), '')
                self.assertIsNone(us.agents.claude_window('claude-opus-5-5'))

    def test_million_launch_with_version_suffix_and_aliases(self):
        for name, model in (('claude-opus-5-5', 'claude-opus-5-5-20260501'),
                            ('default', 'claude-opus-5-5'), ('opusplan', 'claude-opus-5-5')):
            with self.subTest(name=name):
                self.row.update(cmd='claude --model ' + name + '[1m]')
                self.sample(177_000, model=model)
                steward = self.start()
                steward.tick()
                self.assertEqual(steward.status['seat']['used_percentage'], 17.7)
                self.assertEqual(self.sent, [])
                self.sample(450_000, model=model)
                steward = self.start()
                steward.tick()
                info = steward.status['seat']
                self.assertEqual((info['window'], info['used_percentage']), (1_000_000, 45.0))
                self.assertEqual(len(self.sent), 1)
                self.sent.clear()
                Path(steward.state_path('seat')).unlink()

    def test_live_argv_and_configured_default_reach_the_million_line(self):
        self.sample(450_000)
        for launch in ('argv', 'settings'):
            with self.subTest(launch=launch):
                argv = ['claude']
                if launch == 'argv':
                    argv.extend(['--model', 'claude-opus-5-5[1m]'])
                else:
                    (self.root / 'settings.json').write_text(json.dumps({'model': 'opus[1m]'}))
                steward = self.start(argv=argv)
                steward.tick()
                self.assertEqual(steward.status['seat']['window'], 1_000_000)
                self.assertEqual(len(self.sent), 1)
                self.sent.clear()
                Path(steward.state_path('seat')).unlink()

    def test_haiku_keeps_small_window_under_million_aliases(self):
        self.sample(190_000, model='claude-haiku-4-5')
        (self.root / 'settings.json').write_text(json.dumps({'model': 'default[1m]'}))
        for cmd in ('/usr/local/bin/claude', 'claude --model opusplan[1m]'):
            with self.subTest(cmd=cmd):
                self.row.update(cmd=cmd)
                steward = self.start()
                steward.tick()
                info = steward.status['seat']
                self.assertEqual((info['window'], info['used_percentage']), (200_000, 95.0))
                self.assertEqual(info['threshold'], {'percent': 75, 'tokens': 150_000})
                self.assertEqual(len(self.sent), 1)
                self.sent.clear()
                Path(steward.state_path('seat')).unlink()

    def test_first_matching_explicit_launch_decides_the_window(self):
        model = 'claude-sonnet-4-6'
        self.sample(160_000, model=model)
        self.row.update(cmd='/usr/local/bin/claude --model claude-sonnet-4-6[1m]')
        small = ['/usr/local/bin/claude', '--model', model]
        large = ['claude', '--model', model + '[1m]']
        other = ['claude', '--model', 'claude-opus-5-5']
        invalid = ['claude', '--model', 'claude-sonnet-4-6[1m]-1m']
        for argv, resume, expected in (
            (small, None, 200_000), (small, large, 200_000), (other, small, 200_000),
            (large, small, 1_000_000), (None, small, 200_000), (other, other, 1_000_000),
            (invalid, small, 200_000),
        ):
            with self.subTest(argv=argv, resume=resume):
                self.row.update(resume_argv=resume)
                steward = self.start(argv=argv)
                steward.tick()
                info = steward.status['seat']
                self.assertEqual(info['window'], expected)
                self.assertEqual(info['used_percentage'], 80.0 if expected == 200_000 else 16.0)
                self.assertEqual(len(self.sent), int(expected == 200_000))
                self.sent.clear()
                Path(steward.state_path('seat')).unlink()

    def test_matching_bare_alias_keeps_old_command_out_of_the_meter(self):
        opus = 'claude-opus-5-5'
        for alias, model in (('opus', opus), ('sonnet', 'claude-sonnet-4-6'),
                             ('default', opus), ('opusplan', opus)):
            self.sample(160_000, model=model)
            for suffix in ('', '[1m]'):
                with self.subTest(alias=alias, suffix=suffix):
                    self.row.update(cmd='/usr/local/bin/claude --model ' + model + suffix)
                    steward = self.start(argv=['/usr/local/bin/claude', '--model', alias])
                    self.sent.clear()
                    Path(steward.state_path('seat')).unlink(missing_ok=True)
                    steward.tick()
                    info = steward.status['seat']
                    self.assertEqual((info['window'], info['used_percentage'], len(self.sent)),
                                     (None, None, 0))
                    self.assertFalse(info['would_trigger'])
                    self.assert_unknown_on_board()

    def test_matching_bare_alias_stops_before_older_roster_fields(self):
        model = 'claude-opus-5-5'
        alias = ['claude', '--model', 'opus']
        self.row.update(cmd='claude --model ' + model, resume_argv=['claude', '--model', 'opus[1m]'])
        self.assertIsNone(us.agents.claude_window(model, argv=alias, row=self.row))
        self.row.update(resume_argv=alias)
        self.assertIsNone(us.agents.claude_window(model, argv=['claude'], row=self.row))

    def test_other_vendors_still_notify_at_their_own_limits(self):
        cases = (
            ('codex', 'gpt-5.4', 160_000, 200_000),
            ('codex', 'gpt-6.2-example', 410_000, 1_000_000),
            ('glm', 'glm-5.4', 200_000, 258_400),
            ('glm', 'glm-5', 200_000, 258_400),
            ('opencode', 'fixture', 160_000, 200_000),
            ('opencode', 'fixture', 190_000, None),
        )
        for vendor, model, tokens, window in cases:
            with self.subTest(vendor=vendor, model=model):
                transport = us.agents.transport_vendor(vendor)
                self.row.update(vendor=vendor, cmd='codex -p glm' if vendor == 'glm' else vendor)
                self.records['seat'] = (transport, self.path, self.path.stem)
                rows = [dict(type='turn_context', payload=dict(model=model)),
                        dict(type='event_msg', payload=dict(type='token_count', info=dict(
                            last_token_usage=dict(input_tokens=tokens))))]
                self.path.write_text(''.join(json.dumps(row) + '\n' for row in rows))
                steward = self.start()
                if vendor == 'opencode':
                    with patch.object(io, 'read_exact_context', return_value=dict(used=tokens, model=model)), \
                            patch.object(io, 'session_settings', return_value={}), \
                            patch.object(io.opencode_catalog, 'context_limit', return_value=window):
                        steward.tick()
                else:
                    steward.tick()
                info = steward.status['seat']
                self.assertEqual((info['vendor'], info['tokens'], info['window']), (vendor, tokens, window or 200_000))
                self.assertEqual(info['estimated'], window is None)
                self.assertEqual([item[1] for item in self.sent], [vendor] if window else [])
                self.sent.clear()
                Path(steward.state_path('seat')).unlink()

    def test_resume_has_its_own_hold_even_across_board_restarts(self):
        self.sample(450_000, model='claude-opus-5-5[1m]')
        self.write_legacy(mode='live', heartbeat=self.clock())
        self.start().tick()
        self.clock.advance(1000)
        steward = self.start()
        steward.tick()
        self.assertEqual(len(self.log_lines(r'\[seat\] RESUME')), 1)
        self.assertEqual(self.sent, [])
        # The short gap was 2 seconds to notify, 12 to abort, 3 to cancel.
        self.clock.advance(2)
        self.start().tick()
        self.assertEqual(self.sent, [])
        self.clock.advance(12)
        self.write_legacy(mode='live', heartbeat=self.clock())
        self.start().tick()
        self.clock.advance(3)
        self.start().tick()
        self.assertEqual(self.sent, [])
        self.assertEqual(self.log_lines('YIELD_ABORT|YIELD_CANCEL'), [])

    def test_same_session_stays_yielded_through_repeated_slow_ticks(self):
        self.sample(450_000, model='claude-opus-5-5[1m]')
        steward = self.start()
        steward.tick()
        self.assertEqual(len(self.sent), 1)
        # Three same-session notices were 1,219 and 1,202 seconds apart.
        # Each tuple gives the offset, seconds to abort and seconds to cancel.
        start = self.clock()
        for offset, abort, cancel in ((0, 48, 6), (1219, 37, 5), (2421, 54, 3)):
            if offset:
                self.clock.advance(start + offset - 4 - self.clock())
                self.start().tick()
                self.clock.advance(4)
                self.start().tick()
            self.clock.advance(abort)
            self.write_legacy(mode='live', heartbeat=self.clock())
            self.start().tick()
            self.clock.advance(cancel)
            self.start().tick()
        self.assertEqual(len(self.sent), 2)
        self.assertIn('交接取消', self.sent[-1][2])
        self.assertEqual(len(self.log_lines('YIELD_ABORT.*ctxsteward2-live')), 1)
        self.assertEqual(len(self.log_lines('YIELD_CANCEL ')), 1)
        self.assertEqual(self.log_lines('RESUME'), [])
        self.clock.advance(3600)
        self.start().tick()
        self.assertEqual(self.status()['yielded']['seat'], 'ctxsteward2-release-unconfirmed')
        self.write_legacy(mode='paused', heartbeat=self.clock())
        self.start().tick()
        self.assertEqual(len(self.sent), 2)
        self.clock.advance(600)
        self.start().tick()
        self.assertEqual(len(self.sent), 3)
        self.assertIn('HANDOFF-READY', self.sent[-1][2])

    def with_owner(self, pid, start, cmd='python3 -B /fixture/ctxsteward2/steward2.py --loop'):
        by_pid = {}
        if pid:
            by_pid[pid] = SimpleNamespace(pid=pid, cmd=cmd,
                                          started=time.strftime('%a %b %d %H:%M:%S %Y', time.localtime(start)))
        def resolve(key, row, cycle, *, recheck=False):
            return dict(live=dict(pid=71, started='start', tty='test'), transport='claude',
                        record=self.records[key])
        view = SimpleNamespace(processes=None, by_pid=by_pid, resolve=resolve)
        return self.start(transcript=SimpleNamespace(handoff_snapshot=lambda rows: view))

    def test_only_exact_legacy_entry_names_retain_ownership(self):
        self.sample(10_000)
        heartbeat = self.clock() - 601
        self.write_legacy(mode='live', heartbeat=heartbeat, pid=321)
        accepted = ('steward2.py', 'ctxsteward2.py', 'ctxsteward2')
        rejected = ('steward2', 'othersteward2.py', 'ctxsteward2.py.bak', 'steward2Xpy', 'ctxsteward2.PY')
        for name in accepted + rejected:
            with self.subTest(name=name):
                self.with_owner(321, heartbeat - 5, f'/fixture/{name} --loop').tick()
                self.assertEqual('seat' in self.status()['yielded'], name in accepted)

    def test_live_pid_retains_ownership_until_exit_then_a_full_hold(self):
        self.sample(450_000, model='claude-opus-5-5[1m]')
        heartbeat = self.clock()
        self.write_legacy(mode='live', heartbeat=heartbeat, pid=321)
        self.clock.advance(600)
        self.with_owner(321, heartbeat - 5).tick()
        self.assertEqual(self.status()['yielded']['seat'], 'ctxsteward2-live')
        self.clock.advance(1)
        for _ in range(4):
            steward = self.with_owner(321, heartbeat - 5)
            steward.tick()
            self.assertEqual(self.status()['yielded']['seat'], 'ctxsteward2-pid-stale')
        self.assertEqual(len(self.log_lines('NEEDS_HUMAN.*LEGACY_PID_STALE')), 1)
        self.assertEqual(self.sent, [])
        self.with_owner(None, None).tick()
        self.assertEqual(steward.alerts(), {})
        self.clock.advance(599)
        self.with_owner(None, None).tick()
        self.assertEqual(self.sent, [])
        self.clock.advance(1)
        self.with_owner(None, None).tick()
        self.assertEqual(len(self.sent), 1)

    def test_reused_pid_cannot_hold_the_seat(self):
        self.sample(450_000, model='claude-opus-5-5[1m]')
        heartbeat = self.clock() - 86_400
        self.write_legacy(mode='live', heartbeat=heartbeat, pid=os.getpid())
        for command, start in (('python3 -m unittest', heartbeat - 10),
                               ('python3 other.py steward2.py --loop', heartbeat - 10),
                               ('python3 steward2.py --loop', heartbeat + 1)):
            with self.subTest(command=command):
                steward = self.with_owner(os.getpid(), start, command)
                steward.tick()
                self.assertEqual(self.status()['yielded'], {})
                self.assertEqual(len(self.sent), 1)
                self.assertEqual(steward.alerts(), {})
                self.sent.clear()
                Path(steward.state_path('seat')).unlink()

    def test_adopted_session_waits_even_when_already_over_threshold(self):
        self.sample(120_000, model='claude-opus-5-5[1m]')
        self.start().tick()
        self.path = self.root / 'next.jsonl'
        self.row['agent_session'] = self.path.stem
        self.records['seat'] = ('claude', self.path)
        self.sample(450_000, model='claude-opus-5-5[1m]')
        self.start().tick()
        self.assertEqual(len(self.log_lines('SESSION_ADOPTED')), 1)
        self.assertEqual(self.sent, [])
        self.clock.advance(600)
        self.start().tick()
        self.assertEqual(len(self.sent), 1)

    def test_resuming_pass_cannot_notify_even_when_the_meter_outlasts_the_hold(self):
        self.sample(450_000, model='claude-opus-5-5[1m]')
        self.write_legacy(mode='live', heartbeat=self.clock())
        steward = self.start()
        steward.tick()
        self.write_legacy(mode='paused', heartbeat=self.clock())
        read = steward._usage

        def slow_read(*args):
            self.clock.advance(601)
            return read(*args)

        with patch.object(steward, '_usage', side_effect=slow_read):
            steward.tick()
        self.assertEqual(self.sent, [])
        steward.tick()
        self.assertEqual(len(self.sent), 1)

    def test_recent_heartbeat_arriving_during_preparation_stops_delivery(self):
        self.sample(450_000, model='claude-opus-5-5[1m]')

        def messages(*args, **kwargs):
            self.write_legacy(mode='live', heartbeat=self.clock() - 200)
            return []

        steward = self.start(messages_reader=messages)
        steward.tick()
        self.assertEqual(self.sent, [])
        self.assertIsNone(steward.load_state('seat')['cycle'])

    def test_cancelled_session_does_not_lock_a_different_session(self):
        self.sample(450_000, model='claude-opus-5-5[1m]')
        self.start().tick()
        self.write_legacy(mode='live', heartbeat=self.clock())
        self.start().tick()
        self.clock.advance(1800)
        self.path = self.root / 'replacement.jsonl'
        self.row['agent_session'] = self.path.stem
        self.records['seat'] = ('claude', self.path)
        self.sample(450_000, model='claude-opus-5-5[1m]')
        self.start().tick()
        self.assertEqual(len(self.sent), 2)
        self.clock.advance(600)
        self.start().tick()
        self.assertEqual(len(self.sent), 3)
        self.assertIn('HANDOFF-replacement.md', self.sent[-1][2])
