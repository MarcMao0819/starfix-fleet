import json
import os
import random
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

import quota_alerts as qa

NOW = 1_800_000_000
ZONE = ZoneInfo('Asia/Singapore')
SINCE = datetime.fromtimestamp(NOW, ZONE).isoformat(timespec='seconds')
HEARTBEAT = Path('captain-secretary', 'tools', 'sec-quota-watch.json')


def row(short=None, week=None, reset='', short_reset='', name='Claude 2'):
    return dict(name=name, week=week, short=short, reset=reset, short_reset=short_reset, note='')


class Feed:
    """Stands in for the board's Usage: snapshot() returns the quota rows the test set last."""

    def __init__(self, rows):
        self.rows = rows
        self.environ = {}
        self.demo = False
        self.calls = 0

    def snapshot(self):
        self.calls += 1
        return {'quota': self.rows, 'tokens': None}


class Judgment(unittest.TestCase):
    def test_ladder_matches_the_secretary_tier_rules(self):
        short = (80, 90, 95)
        self.assertEqual(qa.evaluate_window(0, [], short), ([], None, False))
        self.assertEqual(qa.evaluate_window(81, [], short), ([80], 80, False))
        self.assertEqual(qa.evaluate_window(91, [80], short), ([80, 90], 90, False))
        self.assertEqual(qa.evaluate_window(96, [80, 90], short), ([80, 90, 95], 95, False))
        self.assertEqual(qa.evaluate_window(96, [80, 90, 95], short), ([80, 90, 95], None, False))
        self.assertEqual(qa.evaluate_window(14, [80, 90, 95], short), ([], None, True))
        self.assertEqual(qa.evaluate_window(14, [], short), ([], None, False))
        week = (85, 95)
        self.assertEqual(qa.evaluate_window(86, [], week), ([85], 85, False))
        self.assertEqual(qa.evaluate_window(96, [85], week), ([85, 95], 95, False))
        self.assertEqual(qa.evaluate_window(10, [85, 95], week), ([], None, True))

    def test_one_jump_reports_only_the_highest_tier_and_keeps_the_lower_ones(self):
        self.assertEqual(qa.evaluate_window(96, [], (80, 90, 95)), ([80, 90, 95], 95, False))
        self.assertEqual(qa.evaluate_window(97, [80, 90, 95], (80, 90, 95)), ([80, 90, 95], None, False))
        self.assertEqual(qa.evaluate_window(85, [80, 90, 95], (80, 90, 95)), ([80, 90, 95], None, False))
        self.assertEqual(qa.evaluate_window(92, [80, 90], (80, 90, 95)), ([80, 90], None, False))
        self.assertEqual(qa.evaluate_window(96, [80, 90], (80, 90, 95)), ([80, 90, 95], 95, False))

    def test_a_missing_reading_reports_nothing_and_keeps_the_reported_tiers(self):
        self.assertEqual(qa.evaluate_window(None, [], (80, 90, 95)), ([], None, False))
        self.assertEqual(qa.evaluate_window(None, [80, 90], (80, 90, 95)), ([80, 90], None, False))
        self.assertEqual(qa.evaluate_window(None, [95], (85, 95)), ([95], None, False))

    def test_thresholds_come_from_settings_or_the_default(self):
        self.assertEqual(qa.parse_thresholds('80,90,95', (80, 90, 95)), (80, 90, 95))
        self.assertEqual(qa.parse_thresholds('70，85，95', (80, 90, 95)), (70, 85, 95))
        self.assertEqual(qa.parse_thresholds(' 95 ， 80 ', (80, 90, 95)), (80, 95))
        self.assertEqual(qa.parse_thresholds(' 95 , 80 ', (80, 90, 95)), (80, 95))
        self.assertEqual(qa.parse_thresholds('85', (80, 90, 95)), (85,))
        for raw in (None, '', 'abc', '80,abc', '80，abc', '0,80', '80,101', '80.5', '-5', ['80'], 80):
            with self.subTest(raw=raw):
                self.assertEqual(qa.parse_thresholds(raw, (80, 90, 95)), (80, 90, 95))

    def test_percent_and_text(self):
        self.assertEqual((qa.percent(96), qa.percent(96.0), qa.percent(84.5)), (96, 96, 84.5))
        for bad in (True, None, '96', 101, -1, float('nan'), float('inf')):
            self.assertIsNone(qa.percent(bad), bad)
        self.assertEqual((qa.format_percent(96), qa.format_percent(96.0), qa.format_percent(95.54), qa.format_percent(None)),
                         ('96%', '96%', '95.5%', '?'))
        self.assertEqual(qa.canonical('opencode'), qa.canonical('OpenCode'))
        self.assertEqual(qa.canonical('claude 2'), 'Claude 2')
        now = datetime.fromtimestamp(NOW, ZONE)
        self.assertEqual(qa.cycle_text('', now), now.strftime('%Y-%m-%d'))
        self.assertEqual(qa.cycle_text('23:10', now), '23:10')


class Engine:
    """One isolated fleet directory with a feed, a roster and a recording deliver callable."""

    def __init__(self, rows, table=None, prefs=None, deliver=None, demo=False, root=None):
        self.root = Path(root or tempfile.mkdtemp(prefix='quota-alert-test.'))
        (self.root / 'fleet-table.json').write_text(json.dumps(table or {}), encoding='utf-8')
        self.feed = Feed(rows)
        self.sent = []
        self.deliver = deliver or (lambda root, key, row, message: self.sent.append((key, message)) or 'DELIVERED')
        prefs = dict(prefs or {})

        def text(name):
            # The real reader hands back a string or None; a bool never comes through text().
            value = prefs.get(name)
            return value if isinstance(value, str) else None

        def choice(name):
            value = prefs.get(name)
            return None if value is None else bool(value)

        self.prefs = prefs
        self.engine = self.build(text, choice, demo)

    def build(self, text, choice, demo=False):
        return qa.QuotaAlerts({'root': str(self.root), 'demo': demo}, self.feed,
                              deliver=self.deliver, roster=lambda: qa.json.loads((self.root / 'fleet-table.json').read_text()),
                              choice=choice, text=text, now=lambda: NOW)

    def restart(self):
        """A new process over the same directory: the state comes from the file, nothing from memory."""
        self.engine = self.build(lambda name: None, lambda name: None)
        return self.engine

    def feed_rows(self, rows):
        self.feed.rows = rows
        return self.engine.pass_once()

    def heartbeat(self, age):
        path = self.root / HEARTBEAT
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{}', encoding='utf-8')
        os.utime(path, (NOW - age, NOW - age))

    def state(self):
        return json.loads((self.root / 'quota-alert-state.json').read_text(encoding='utf-8'))

    def events(self):
        seen = []
        self.engine.add_listener(seen.extend)
        return seen


TABLE = {
    '_handoff_percent': 80,
    'seat-pro': {'name': '甲', 'role': 'captain', 'vendor': 'claude', 'cmd': 'claude', 'seat': 'pro', 'backend': 'tmux'},
    'seat-plain': {'name': '乙', 'role': 'crew', 'vendor': 'claude', 'cmd': 'claude', 'backend': 'tmux'},
    'codex-1': {'name': '丙', 'role': 'crew', 'vendor': 'codex', 'cmd': 'codex', 'backend': 'tmux'},
    'sec': {'name': '书记', 'role': 'secretary', 'vendor': 'codex', 'cmd': 'codex', 'backend': 'tmux', 'session': 'sec'},
}


class ShortAndWeekLadders(unittest.TestCase):
    def setUp(self):
        self.case = Engine([row(short=0, week=0)], TABLE)
        self.engine = self.case.engine
        self.seen = []
        self.engine.add_listener(self.seen.extend)

    def test_short_ladder_reports_each_tier_once_then_one_reset(self):
        for value, kind, level in ((81, 'alert', 80), (91, 'alert', 90), (96, 'alert', 95), (96, None, None), (14, 'reset', None)):
            self.case.feed_rows([row(short=value, week=0, short_reset='23:10')])
            if kind:
                event = self.seen[-1]
                self.assertEqual((event['kind'], event['window'], event['level']), (kind, 'short', level))
                self.assertEqual(event['pct'], value)
                self.assertEqual(event['reset'], '23:10')
            else:
                self.assertEqual(len(self.seen), 3)
        self.assertEqual(len(self.seen), 4)
        self.assertEqual(self.engine.view()['active'], [])
        state = self.case.state()
        self.assertEqual(state['accounts'], {})
        self.assertEqual(sorted(state['pushed']), [
            'alert|Claude 2|short|80|23:10', 'alert|Claude 2|short|90|23:10', 'alert|Claude 2|short|95|23:10',
            'reset|Claude 2|short||23:10'])

    def test_week_ladder_reports_each_tier_once_then_one_reset(self):
        for value, kind, level in ((86, 'alert', 85), (96, 'alert', 95), (96, None, None), (10, 'reset', None)):
            self.case.feed_rows([row(short=0, week=value, reset='12-07 14:00')])
            if kind:
                event = self.seen[-1]
                self.assertEqual((event['kind'], event['window'], event['level'], event['reset']),
                                 (kind, 'week', level, '12-07 14:00'))
            else:
                self.assertEqual(len(self.seen), 2)
        self.assertEqual(len(self.seen), 3)

    def test_active_lists_both_windows_with_members_and_reset(self):
        self.case.feed_rows([row(short=96, week=96, reset='12-07 14:00', short_reset='23:10')])
        active = self.engine.view()['active']
        self.assertEqual([(item['window'], item['level'], item['pct']) for item in active],
                         [('short', 95, 96), ('week', 95, 96)])
        short = active[0]
        self.assertEqual(short['account'], 'Claude 2')
        self.assertEqual(short['reset'], '23:10')
        self.assertEqual(short['since'], SINCE)
        self.assertEqual(short['members'], ['seat-pro'])
        self.assertEqual(active[1]['reset'], '12-07 14:00')
        self.assertEqual(set(short), {'account', 'window', 'level', 'pct', 'reset', 'since', 'members'})

    def test_a_reading_that_stays_high_keeps_the_tier_and_refreshes_the_percent(self):
        self.case.feed_rows([row(short=96, short_reset='23:10')])
        self.case.feed_rows([row(short=97, short_reset='23:10')])
        self.case.feed_rows([row(short=85, short_reset='23:10')])
        self.assertEqual(len(self.seen), 1)
        active = self.engine.view()['active']
        self.assertEqual((active[0]['level'], active[0]['pct']), (95, 85))

    def test_missing_reading_keeps_the_alert_until_a_low_one_resets_it(self):
        self.case.feed_rows([row(short=96, short_reset='23:10')])
        self.case.feed_rows([row(short=None, short_reset='23:10')])
        self.case.feed_rows([])
        self.assertEqual(len(self.seen), 1)
        self.assertEqual(self.engine.view()['active'][0]['pct'], 96)
        self.case.feed_rows([row(short=14, short_reset='23:10')])
        self.assertEqual((self.seen[-1]['kind'], self.seen[-1]['pct']), ('reset', 14))
        self.assertEqual(self.engine.view()['active'], [])

    def test_same_tier_in_the_same_cycle_is_pushed_once_even_after_a_brief_reset(self):
        self.case.feed_rows([row(short=96, short_reset='23:10')])
        self.case.feed_rows([row(short=14, short_reset='23:10')])
        self.case.feed_rows([row(short=96, short_reset='23:10')])
        self.assertEqual([event['kind'] for event in self.seen], ['alert', 'reset', 'alert'])
        self.assertEqual([event['push'] for event in self.seen], ['pending', 'pending', 'duplicate'])
        self.assertEqual(len(self.case.sent), 2)
        self.assertEqual(self.engine.view()['active'][0]['level'], 95)

    def test_the_same_tier_in_a_later_cycle_is_reported_again(self):
        self.case.feed_rows([row(short=96, short_reset='23:10')])
        self.case.feed_rows([row(short=14, short_reset='23:10')])
        self.case.feed_rows([row(short=96, short_reset='05:10')])
        self.assertEqual(len(self.case.sent), 3)
        self.assertEqual(self.engine.view()['active'][0]['reset'], '05:10')

    def test_without_reset_text_the_cycle_is_the_local_date(self):
        self.case.feed_rows([row(short=96)])
        cycle = datetime.fromtimestamp(NOW, ZONE).strftime('%Y-%m-%d')
        self.assertIn('alert|Claude 2|short|95|' + cycle, self.case.state()['pushed'])
        self.assertEqual(self.engine.view()['active'][0]['reset'], '')


class MembersAndMessages(unittest.TestCase):
    def test_members_follow_the_roster_seat_and_the_message_counts_them(self):
        case = Engine([row(short=96, week=51, reset='12-07 14:00', short_reset='23:10')], TABLE)
        case.feed_rows([row(short=96, week=51, reset='12-07 14:00', short_reset='23:10')])
        self.assertEqual([key for key, _ in case.sent], ['sec'])
        self.assertEqual(case.sent[0][1], '【额度告警】Claude 2 五小时 96%，到 95% 档，23:10 重置，座位上 1 位成员')
        self.assertNotIn('\n', case.sent[0][1])

    def test_reset_message_names_the_window_and_the_percent(self):
        case = Engine([row(week=96)], TABLE)
        case.feed_rows([row(week=96, reset='12-07 14:00')])
        case.feed_rows([row(week=9.5, reset='12-07 14:00')])
        self.assertEqual(case.sent[-1][1], '【额度重置】Claude 2 周额度已回落至 9.5%')

    def test_one_line_per_kind_even_when_several_accounts_trigger(self):
        table = dict(TABLE, other={'name': '丁', 'role': 'crew', 'vendor': 'codex', 'cmd': 'codex', 'backend': 'tmux'})
        case = Engine([], table)
        case.feed_rows([row(short=96, short_reset='23:10'), row(short=91, week=96, reset='Mon 04:00', name='Codex'),
                        row(week=90, reset='Mon 04:00', name='GLM')])
        self.assertEqual(len(case.sent), 1)
        self.assertEqual(case.sent[0][1],
                         '【额度告警】Claude 2 五小时 96%，到 95% 档，23:10 重置，座位上 1 位成员；'
                         'Codex 五小时 91%，到 90% 档，座位上 3 位成员；Codex 周 96%，到 95% 档，Mon 04:00 重置，座位上 3 位成员；'
                         'GLM 周 90%，到 85% 档，Mon 04:00 重置，座位上 0 位成员')
        self.assertEqual(case.sent[0][1].count('【'), 1)

    def test_codex_seat_uses_the_quota_row_name_and_the_first_secretary_is_the_recipient(self):
        table = dict(TABLE, sec2={'name': '书记二', 'role': 'secretary', 'vendor': 'codex', 'cmd': 'codex', 'backend': 'tmux'})
        case = Engine([row(short=96, name='Codex')], table)
        case.feed_rows([row(short=96, name='Codex')])
        self.assertEqual([key for key, _ in case.sent], ['sec'])
        self.assertEqual(sorted(case.engine.view()['active'][0]['members']), ['codex-1', 'sec', 'sec2'])


class PushFallback(unittest.TestCase):
    def test_a_fresh_secretary_heartbeat_means_yield_and_no_message(self):
        case = Engine([row(short=96, short_reset='23:10')], TABLE)
        case.heartbeat(12)
        case.feed_rows([row(short=96, short_reset='23:10')])
        view = case.engine.view()
        self.assertEqual(view['push'], dict(mode='yield', heartbeat_age=12, last_push=None, last_delivery=None, note=''))
        self.assertEqual(case.sent, [])
        self.assertEqual(case.state()['pushed']['alert|Claude 2|short|95|23:10']['result'], 'yield')

    def test_a_stale_or_missing_heartbeat_means_self_and_one_message(self):
        case = Engine([row(short=96, short_reset='23:10')], TABLE)
        self.assertEqual(case.engine.view()['push']['mode'], 'self')
        self.assertIsNone(case.engine.view()['push']['heartbeat_age'])
        case.heartbeat(181)
        self.assertEqual(case.engine.view()['push']['mode'], 'self')
        case.feed_rows([row(short=96, short_reset='23:10')])
        case.feed_rows([row(short=97, short_reset='23:10')])
        self.assertEqual(len(case.sent), 1)
        view = case.engine.view()['push']
        self.assertEqual((view['mode'], view['last_push'], view['last_delivery'], view['note']),
                         ('self', SINCE, 'DELIVERED', ''))
        self.assertEqual(case.state()['pushed']['alert|Claude 2|short|95|23:10'], dict(at=NOW, result='DELIVERED'))

    def test_the_delivery_word_is_stored_as_returned(self):
        words = iter(['QUEUED', 'UNCONFIRMED', 'FAILED'])

        def deliver(root, key, row, message):
            case.sent.append((key, message))
            return next(words)

        case = Engine([row(short=96, week=96, reset='12-07 14:00')], TABLE, deliver=deliver)
        case.feed_rows([row(short=96, week=96, reset='12-07 14:00', short_reset='23:10')])
        self.assertEqual((case.engine.view()['push']['last_delivery'], len(case.sent)), ('QUEUED', 1))
        case.feed_rows([row(short=14, week=14, reset='12-07 14:00', short_reset='23:10')])
        self.assertEqual((case.engine.view()['push']['last_delivery'], len(case.sent)), ('UNCONFIRMED', 2))
        self.assertEqual(sorted(entry['result'] for entry in case.state()['pushed'].values()),
                         ['QUEUED', 'QUEUED', 'UNCONFIRMED', 'UNCONFIRMED'])
        self.assertEqual(sorted(key for key in case.state()['pushed']),
                         ['alert|Claude 2|short|95|23:10', 'alert|Claude 2|week|95|12-07 14:00',
                          'reset|Claude 2|short||23:10', 'reset|Claude 2|week||12-07 14:00'])

    def test_an_exception_in_delivery_is_a_failed_word_not_a_crash(self):
        def deliver(root, key, row, message):
            raise OSError('terminal gone')

        case = Engine([row(short=96, short_reset='23:10')], TABLE, deliver=deliver)
        case.feed_rows([row(short=96, short_reset='23:10')])
        self.assertEqual(case.engine.view()['push']['last_delivery'], 'FAILED')
        self.assertEqual(case.engine.view()['active'][0]['level'], 95)

    def test_no_secretary_in_the_roster_means_no_message_and_a_note(self):
        table = {key: value for key, value in TABLE.items() if key != 'sec'}
        case = Engine([row(short=96, short_reset='23:10')], table)
        case.feed_rows([row(short=96, short_reset='23:10')])
        self.assertEqual(case.sent, [])
        view = case.engine.view()
        self.assertEqual((view['push']['mode'], view['push']['note'], view['push']['last_push']), ('self', 'no-secretary', None))
        self.assertEqual(view['active'][0]['level'], 95)
        self.assertEqual(case.state()['pushed']['alert|Claude 2|short|95|23:10']['result'], 'no-secretary')

    def test_a_yield_after_a_missing_secretary_clears_the_note(self):
        table = {key: value for key, value in TABLE.items() if key != 'sec'}
        case = Engine([row(short=96, week=0)], table)
        case.feed_rows([row(short=96, week=0)])
        self.assertEqual(case.engine.view()['push']['note'], 'no-secretary')
        case.heartbeat(5)
        case.feed_rows([row(short=96, week=86)])
        view = case.engine.view()['push']
        self.assertEqual((view['mode'], view['note']), ('yield', ''))
        self.assertEqual(case.sent, [])

    def test_push_off_never_sends_and_says_so(self):
        case = Engine([row(short=96, short_reset='23:10')], TABLE, prefs={'quotaAlert.push': 'off'})
        case.heartbeat(500)
        case.feed_rows([row(short=96, short_reset='23:10')])
        self.assertEqual(case.sent, [])
        self.assertEqual(case.engine.view()['push']['mode'], 'off')
        self.assertEqual(case.state()['pushed']['alert|Claude 2|short|95|23:10']['result'], 'off')

    def test_an_unknown_push_value_is_auto(self):
        case = Engine([row(short=96, short_reset='23:10')], TABLE, prefs={'quotaAlert.push': 'sometimes'})
        case.feed_rows([row(short=96, short_reset='23:10')])
        self.assertEqual((case.engine.view()['push']['mode'], len(case.sent)), ('self', 1))


class SwitchesAndPersistence(unittest.TestCase):
    def test_disabled_means_empty_active_and_no_state_file(self):
        case = Engine([row(short=96, short_reset='23:10')], TABLE, prefs={'quotaAlert.enabled': False})
        seen = case.events()
        case.feed_rows([row(short=96, short_reset='23:10')])
        self.assertEqual((seen, case.sent), ([], []))
        self.assertFalse((case.root / 'quota-alert-state.json').exists())
        view = case.engine.view()
        self.assertEqual((view['enabled'], view['active']), (False, []))
        self.prefs_on = dict(case.prefs, **{'quotaAlert.enabled': True})
        engine = case.build(lambda name: case.prefs_on.get(name), lambda name: case.prefs_on.get(name))
        case.feed_rows([row(short=96, short_reset='23:10')])
        engine.pass_once()
        self.assertEqual(engine.view()['active'][0]['level'], 95)

    def test_custom_thresholds_and_their_default(self):
        case = Engine([row(short=86, week=90)], TABLE, prefs={'quotaAlert.short': '85', 'quotaAlert.week': '99, 95'})
        self.assertEqual(case.engine.view()['thresholds'], {'short': [85], 'week': [95, 99]})
        seen = case.events()
        case.feed_rows([row(short=86, week=90, reset='12-07 14:00')])
        self.assertEqual([(event['window'], event['level']) for event in seen], [('short', 85)])
        case.feed_rows([row(short=86, week=96, reset='12-07 14:00')])
        self.assertEqual([(event['window'], event['level']) for event in seen[1:]], [('week', 95)])
        broken = Engine([], TABLE, prefs={'quotaAlert.short': '80,abc', 'quotaAlert.week': ''})
        self.assertEqual(broken.engine.view()['thresholds'], {'short': [80, 90, 95], 'week': [85, 95]})

    def test_a_restart_does_not_report_or_push_the_same_tier_again(self):
        case = Engine([row(short=96, week=96, reset='12-07 14:00')], TABLE)
        case.feed_rows([row(short=96, week=96, reset='12-07 14:00')])
        self.assertEqual(len(case.sent), 1)
        again = case.restart()
        case.feed_rows([row(short=96, week=96, reset='12-07 14:00')])
        self.assertEqual((len(case.sent), case.feed.calls), (1, 2))
        view = again.view()
        self.assertEqual([(item['window'], item['level'], item['since']) for item in view['active']],
                         [('short', 95, SINCE), ('week', 95, SINCE)])
        self.assertEqual((view['push']['last_push'], view['push']['last_delivery']), (SINCE, 'DELIVERED'))
        case.feed_rows([row(short=14, week=14, reset='12-07 14:00')])
        self.assertEqual(len(case.sent), 2)
        self.assertTrue(case.sent[1][1].startswith('【额度重置】'))

    def test_a_damaged_state_file_starts_clean_and_old_push_records_are_pruned(self):
        (case := Engine([row(short=96, short_reset='23:10')], TABLE))
        (case.root / 'quota-alert-state.json').write_text('{not json', encoding='utf-8')
        case.feed_rows([row(short=96, short_reset='23:10')])
        self.assertEqual(len(case.sent), 1)
        state = case.state()
        state['pushed']['alert|Old|short|95|old'] = dict(at=NOW - qa.PUSHED_KEEP_SECONDS - 1, result='DELIVERED')
        (case.root / 'quota-alert-state.json').write_text(json.dumps(state), encoding='utf-8')
        restarted = case.restart()
        self.assertEqual(len(restarted.state['pushed']), 2)
        case.feed_rows([row(short=14, short_reset='23:10')])
        self.assertEqual(len(case.state()['pushed']), 2)
        self.assertEqual((restarted.state['accounts'], list(case.state()['pushed'])),
                         ({}, ['alert|Claude 2|short|95|23:10', 'reset|Claude 2|short||23:10']))

    def test_the_sample_board_keeps_its_state_in_memory_and_never_pushes(self):
        case = Engine([row(short=96, short_reset='23:10')], TABLE, demo=True)
        seen = case.events()
        case.feed_rows([row(short=96, short_reset='23:10')])
        self.assertEqual(seen[0]['push'], 'pending')
        self.assertEqual(case.sent, [])
        self.assertFalse((case.root / 'quota-alert-state.json').exists())
        self.assertEqual((case.engine.view()['push']['mode'], case.engine.view()['push']['note']), ('demo', 'demo'))
        self.assertEqual(case.engine.view()['active'][0]['level'], 95)

    def test_the_state_file_write_is_atomic_and_readable_right_after_the_pass(self):
        case = Engine([row(short=96, short_reset='23:10')], TABLE)
        case.feed_rows([row(short=96, short_reset='23:10')])
        leftovers = [path.name for path in case.root.iterdir() if path.name.startswith('.quota-alert-state.json.')]
        self.assertEqual(leftovers, [])
        self.assertEqual(case.state()['version'], 1)


class ListenersAndThread(unittest.TestCase):
    def test_listeners_get_every_event_and_a_broken_one_does_not_stop_the_rest(self):
        case = Engine([row(short=96, short_reset='23:10')], TABLE)
        first, second = [], []

        def broken(events):
            raise RuntimeError('listener bug')

        case.engine.add_listener(broken)
        case.engine.add_listener(first.extend)
        case.engine.add_listener(lambda events: second.append(len(events)))
        case.feed_rows([row(short=96, short_reset='23:10')])
        self.assertEqual([(event['kind'], event['level'], event['push']) for event in first], [('alert', 95, 'pending')])
        self.assertEqual(second, [1])
        self.assertEqual(set(first[0]), {'kind', 'account', 'window', 'level', 'pct', 'reset', 'cycle', 'members', 'at', 'push'})
        self.assertEqual((first[0]['cycle'], first[0]['at']), ('23:10', SINCE))

    def test_the_thread_runs_passes_every_tick_and_stops_on_close(self):
        case = Engine([row(short=96, short_reset='23:10')], TABLE)
        engine = qa.QuotaAlerts({'root': str(case.root), 'demo': False}, case.feed, deliver=case.deliver,
                                roster=lambda: json.loads((case.root / 'fleet-table.json').read_text()),
                                choice=lambda name: None, text=lambda name: None,
                                timing={'start_delay': 0.01, 'tick': 0.02}, now=time.time)
        engine.start()
        deadline = time.monotonic() + 2
        while not case.sent and time.monotonic() < deadline:
            time.sleep(0.01)
        engine.close()
        self.assertEqual(len(case.sent), 1)
        self.assertFalse(engine._thread.is_alive())
        self.assertEqual(qa.TIMING['tick'], 60)

    def test_a_pass_that_cannot_read_the_feed_keeps_the_state(self):
        case = Engine([row(short=96, short_reset='23:10')], TABLE)
        case.feed_rows([row(short=96, short_reset='23:10')])
        case.feed.snapshot = lambda: (_ for _ in ()).throw(OSError('feed down'))
        seen = case.events()
        self.assertEqual(case.feed_rows([]), 60)
        self.assertEqual((seen, len(case.sent)), ([], 1))
        self.assertEqual(case.engine.view()['active'][0]['level'], 95)


@unittest.skipUnless(sys.platform == 'darwin', 'reads the macOS preference domain')
class PreferenceKeys(unittest.TestCase):
    """The four settings through the real ``fleet_features`` readers, in a throwaway suite."""

    def setUp(self):
        self.suite = 'quota-alert-test-' + ''.join(random.choice('0123456789abcdef') for _ in range(10))
        patcher = patch.dict(os.environ, {'FLEET_PREFERENCES_SUITE': self.suite})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.wipe)
        self.wipe()

    def defaults(self, *args):
        """``defaults <verb> <domain> ...`` with the suite domain the helper itself computes."""
        verb, rest = args[0], args[1:]
        return subprocess.run(['/usr/bin/defaults', verb, qa.fleet_features._domain(), *rest],
                              capture_output=True, text=True)

    def wipe(self):
        """The throwaway suite leaves nothing behind: no keys and no plist."""
        self.defaults('delete')
        plist = Path.home() / 'Library' / 'Preferences' / (qa.fleet_features._domain() + '.plist')
        try:
            plist.unlink()
        except FileNotFoundError:
            pass

    def write(self, key, kind, value):
        result = self.defaults('write', 'fleet.feature.' + key, kind, value)
        self.assertEqual(result.returncode, 0, result.stderr)

    def engine(self):
        case = Engine([row(short=96, week=90)], TABLE)
        return qa.QuotaAlerts({'root': str(case.root), 'demo': False}, case.feed, deliver=case.deliver,
                              roster=lambda: json.loads((case.root / 'fleet-table.json').read_text()),
                              now=lambda: NOW)

    def test_missing_keys_are_the_defaults_and_reading_writes_nothing_back(self):
        engine = self.engine()
        self.assertEqual((engine.enabled(), engine.thresholds(), engine.push_mode(None)),
                         (True, {'short': (80, 90, 95), 'week': (85, 95)}, 'self'))
        self.assertEqual(engine.view()['thresholds'], {'short': [80, 90, 95], 'week': [85, 95]})
        self.assertNotEqual(self.defaults('read').returncode, 0, 'the suite must stay unwritten')

    def test_invalid_values_fall_back_to_that_keys_default(self):
        self.write('quotaAlert.enabled', '-string', 'no')
        self.write('quotaAlert.short', '-string', 'abc')
        self.write('quotaAlert.week', '-string', '0,80')
        self.write('quotaAlert.push', '-string', 'sometimes')
        engine = self.engine()
        self.assertEqual((engine.enabled(), engine.thresholds(), engine.push_mode(None)),
                         (True, {'short': (80, 90, 95), 'week': (85, 95)}, 'self'))
        self.write('quotaAlert.short', '-int', '80')
        self.assertEqual(self.engine().thresholds()['short'], (80, 90, 95))

    def test_explicit_values_apply(self):
        self.write('quotaAlert.enabled', '-bool', 'false')
        self.write('quotaAlert.short', '-string', '95, 85')
        self.write('quotaAlert.week', '-string', '99')
        self.write('quotaAlert.push', '-string', 'off')
        engine = self.engine()
        self.assertEqual((engine.enabled(), engine.thresholds(), engine.push_mode(10), engine.push_mode(None)),
                         (False, {'short': (85, 95), 'week': (99,)}, 'off', 'off'))


if __name__ == '__main__':
    unittest.main()
