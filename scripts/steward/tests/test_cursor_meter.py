"""A Cursor turn total and a retracted reading are exercised with synthetic logs.

Fixture rows cover totals across multiple requests and their context readings.
"""
import json
import os
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from universal_steward_fixture import UniversalStewardCase, card_text
from sessions import transcript
from steward import universal_steward as us

MEMBER = 'CURSOR-SEAT'


def row(kind, chat, **extra):
    return dict(type=kind, chat=chat, name=MEMBER, model='Grok 4.7 256K High', **extra)


def result(chat, inputs, cached, window=None):
    usage = {'inputTokens': inputs, 'outputTokens': 4445, 'cacheReadTokens': cached,
             'cacheWriteTokens': 0, 'reasoningTokens': 2014}
    if window:
        usage['contextWindow'] = window
    return row('result', chat, ok=True, usage=usage)


def incident(chat, window=None):
    """One start, 90 tools, three starts, then one result whose usage totals the whole turn."""
    return ([row('start', chat)] + [row('tool', chat, tool='readToolCall')] * 90 + [row('start', chat)] * 3
            + [result(chat, 175653, 4712832, window)])


def reviewer_probe(chat):
    """A low reading precedes a tool-free turn with two start rows and 190000 of 200000 tokens."""
    return ([row('start', chat), result(chat, 900, 9000)] + [row('start', chat)] * 2
            + [result(chat, 1000, 189000, 200000)])


class CursorLogCase(UniversalStewardCase):
    def setUp(self):
        super().setUp()
        self.logs = self.root / 'cursor-logs'
        self.logs.mkdir()
        env = patch.dict(os.environ, {'FLEET_CURSOR_LOG_DIR': str(self.logs)})
        env.start()
        self.addCleanup(env.stop)
        self.chat = str(uuid.uuid4())

    def write_log(self, rows, mode='w'):
        with (self.logs / (MEMBER + '.jsonl')).open(mode, encoding='utf-8') as stream:
            stream.writelines(json.dumps(item) + '\n' for item in rows)

    def context(self):
        return transcript.context('cursor-agent', self.root / 'unused', session=self.chat, member=MEMBER)


class CursorMeterTests(CursorLogCase):
    def test_turn_total_behind_repeated_starts_is_unknown(self):
        self.write_log(incident(self.chat, window=200000))
        self.assertIsNone(self.context())
        self.write_log(incident(self.chat))
        self.assertIsNone(transcript.cursor_meter(MEMBER, self.chat)['used'])

    def test_single_request_above_the_window_is_unknown(self):
        for window in (200000, None):
            with self.subTest(window=window):
                self.write_log([row('start', self.chat), result(self.chat, 175653, 4712832, window)])
                self.assertIsNone(self.context())

    def test_several_starts_without_a_tool_are_unknown(self):
        self.write_log(reviewer_probe(self.chat))
        self.assertIsNone(self.context())

    def test_single_request_inside_the_window_is_measured(self):
        earlier = [row('start', self.chat), row('tool', self.chat), result(self.chat, 900, 99000)]
        self.write_log(earlier + [row('start', self.chat), result(self.chat, 1200, 150000, 200000)])
        self.assertEqual(self.context(), {'used': 151200, 'window': 200000})
        self.write_log([row('start', self.chat), result(self.chat, 1200, 150000)])
        self.assertEqual(self.context(), {'used': 151200, 'window': None})


class CursorClearTests(CursorLogCase):
    def test_bare_sonnet_without_cursor_window_fires_percent_line(self):
        self.write_log([row('start', self.chat),
                        dict(result(self.chat, 1000, 159_000), model='claude-sonnet-4-6')])
        steward = self.build_seat()
        steward.tick()
        info = steward.status['seat']
        self.assertEqual((info['window'], info['used_percentage'], info['estimated']), (200_000, 80.0, False))
        self.assertEqual(info['threshold'], {'percent': 75})
        self.assertEqual([item[0] for item in self.sent], ['seat'])

    def build_seat(self):
        path = self.root / 'chat.jsonl'
        path.write_text(json.dumps({'role': 'user', 'message': {'content': [{'type': 'text', 'text': 'go'}]}}) + '\n',
                        encoding='utf-8')
        self.records['seat'] = ('cursor-agent', path, self.chat)
        self.msgs[path.name] = []
        live = dict(pid=7001, started='test-start', tty='testtty', cwd=str(self.root / MEMBER))
        view = SimpleNamespace(processes=None, resolve=lambda key, row, cycle, *, recheck=False: dict(
            live=dict(live), transport='cursor-agent', record=self.records.get(key)))
        seat = dict(backend='tmux', session='seat', vendor='cursor-agent', agent_session=self.chat,
                    auto_handoff=True, role='crew')
        return self.build({'seat': seat}, usage_reader=us.read_usage,
                          transcript=SimpleNamespace(handoff_snapshot=lambda rows: view))

    def ready(self, steward):
        """The steward sends its notice on a reading above the threshold and the member answers READY."""
        self.write_log([row('start', self.chat), result(self.chat, 1000, 189000, window=200000)])
        steward.tick()
        self.assertEqual(steward.load_state('seat')['phase'], 'NOTIFIED')
        card = Path(steward.card_path(self.chat))
        card.parent.mkdir(exist_ok=True)
        card.write_text(card_text(), encoding='utf-8')
        self.msgs['chat.jsonl'].append(dict(role='assistant', type='text', text=us.READY_TOKEN))
        self.note_matter('seat')
        steward.tick()
        self.assertEqual(steward.load_state('seat')['phase'], 'READY')
        self.assertEqual(len(self.sent), 1)

    def test_incident_reading_sends_no_notice(self):
        steward = self.build_seat()
        self.write_log(incident(self.chat))
        steward.tick()
        target = steward.status['seat']
        self.assertTrue(target['estimated'])
        self.assertLess(target['tokens'], 10_000)
        self.assertEqual(steward.load_state('seat')['phase'], 'IDLE')
        self.assertEqual(self.sent, [])

    def test_measured_input_with_an_estimated_window_sends_no_notice(self):
        steward = self.build_seat()
        self.write_log([row('start', self.chat), result(self.chat, 1000, 189000)])
        steward.tick()
        self.assertTrue(steward.status['seat']['estimated'])
        self.assertEqual(steward.status['seat']['used_percentage'], 95)
        self.assertEqual(steward.load_state('seat')['phase'], 'IDLE')
        self.assertEqual(self.sent, [])

    def test_several_starts_without_a_tool_send_no_notice(self):
        steward = self.build_seat()
        self.write_log(reviewer_probe(self.chat))
        steward.tick()
        self.assertEqual(steward.load_state('seat')['phase'], 'IDLE')
        self.assertEqual(self.sent, [])
        self.assertTrue(steward.status['seat']['estimated'])

    def retract(self, rows):
        """After READY the reading turns unknown or falls below the threshold: no clear, no retry, no failure."""
        steward = self.build_seat()
        self.ready(steward)
        self.write_log(rows, mode='a')
        with patch.object(steward, 'reset', return_value='CURSOR_NOT_FOREGROUND') as reset:
            steward.tick()
            self.clock.advance(steward.t['retry_cooldown'] + 1)
            steward.tick()
            reset.assert_not_called()
        state = steward.load_state('seat')
        self.assertEqual((state['phase'], state.get('cycle'), state.get('fail_count')), ('IDLE', None, 0))
        self.assertNotIn('cooldown_until', state)
        self.assertNotIn('seat', steward.alerts())
        self.assertEqual(len(self.log_lines(r'\[seat\] CLEAR_DROPPED')), 1)
        self.assertEqual(len(self.sent), 1)
        # Back to normal watching: a later reading above the threshold sends a new notice.
        self.write_log([row('start', self.chat), result(self.chat, 1000, 189000, window=200000)], mode='a')
        steward.tick()
        self.assertEqual(steward.load_state('seat')['phase'], 'NOTIFIED')
        self.assertEqual(len(self.sent), 2)

    def test_reading_unknown_after_ready_drops_the_cycle(self):
        self.retract([row('start', self.chat), row('tool', self.chat), result(self.chat, 900, 99000)])

    def test_reading_below_the_threshold_after_ready_drops_the_cycle(self):
        self.retract([row('start', self.chat), result(self.chat, 800, 20_000)])

    def test_retry_after_a_busy_clear_needs_a_fresh_reading(self):
        steward = self.build_seat()
        self.ready(steward)
        with patch.object(steward, 'reset', return_value='BUSY') as reset:
            steward.tick()
            self.assertEqual((reset.call_count, steward.load_state('seat')['phase']), (1, 'READY'))
            self.write_log([row('start', self.chat), row('tool', self.chat), result(self.chat, 900, 99000)], mode='a')
            steward.tick()
            self.assertEqual(reset.call_count, 1)
        state = steward.load_state('seat')
        self.assertEqual((state['phase'], state.get('cycle'), state.get('fail_count')), ('IDLE', None, 0))
        self.assertNotIn('cooldown_until', state)

    def test_reading_still_above_the_threshold_clears(self):
        steward = self.build_seat()
        self.ready(steward)
        with patch.object(steward, 'reset', return_value='CURSOR_NOT_FOREGROUND') as reset:
            steward.tick()
            self.assertEqual(reset.call_count, 1)
        self.assertFalse(self.log_lines('CLEAR_DROPPED'))

    def test_other_vendors_still_clear_on_an_unknown_reading(self):
        sid = str(uuid.uuid4())
        record = ('codex', self.codex_rollout(sid), sid)
        self.records['seat'] = record
        self.usages[record[1].name] = dict(used=190000, percent=95, window=200000, vendor='codex', model='gpt-6')
        self.msgs[record[1].name] = []
        steward = self.build({'seat': dict(backend='tmux', session='seat', vendor='codex', agent_session=sid,
                                           auto_handoff=True, role='crew')})
        steward.tick()
        card = Path(steward.card_path(sid))
        card.parent.mkdir(exist_ok=True)
        card.write_text(card_text(), encoding='utf-8')
        self.msgs[record[1].name].append(dict(role='assistant', type='text', text=us.READY_TOKEN))
        self.note_matter('seat')
        steward.tick()
        self.assertEqual(steward.load_state('seat')['phase'], 'READY')
        self.usages[record[1].name] = None
        with patch.object(steward, 'reset', return_value='DELIVERED') as reset:
            steward.tick()
            self.assertEqual(reset.call_count, 1)
        self.assertFalse(self.log_lines('CLEAR_DROPPED'))
