# -*- coding: utf-8 -*-
"""看板成员行的 handoff_effective 与管家 resolve_threshold 同源。"""
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.dirname(HERE)
for entry in (SCRIPTS, HERE):
    if entry not in sys.path:
        sys.path.insert(0, entry)

import board
from steward import _handoff_io as handoff_io


def write_json(path, payload):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as handle:
        json.dump(payload, handle, ensure_ascii=False)


def build(root):
    return board.build_board(
        root,
        os.path.join(root, 'task-activator.json'),
        os.path.join(root, 'fleet-snapshot.txt'),
        os.path.join(root, 'steward', 'data', 'status.json'),
    )


def roster_with(members, **extra):
    table = dict(extra)
    for key, row in members.items():
        table[key] = dict(row, backend=row.get('backend', 'tmux'), name=row.get('name', key))
    return table


class HandoffEffectiveTests(unittest.TestCase):
    def lines(self, table):
        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, 'fleet-table.json')
            write_json(path, table)
            payload = build(root)
        return payload, {item['key']: item for item in payload['members']}

    def test_claude_without_a_personal_line_uses_the_team_line(self):
        payload, members = self.lines(roster_with(
            {'claude': {'vendor': 'claude'}},
            _handoff_percent=40,
        ))
        self.assertEqual(payload['handoff_percent'], 40)
        self.assertNotIn('handoff_percent', members['claude'])
        self.assertEqual(members['claude']['handoff_effective'], {
            'percent': 40, 'tokens': None, 'source': 'team',
        })

    def test_other_vendors_without_a_personal_line_use_their_default(self):
        _payload, members = self.lines(roster_with(
            {
                'glm': {'vendor': 'glm'},
                'minimax': {'vendor': 'minimax'},
                'cursor': {'vendor': 'cursor-agent'},
                'opencode': {'vendor': 'opencode'},
                'agy': {'vendor': 'agy'},
            },
            _handoff_percent=40,
        ))
        for key in ('glm', 'minimax', 'cursor', 'opencode'):
            self.assertEqual(members[key]['handoff_effective'], {
                'percent': 75, 'tokens': None, 'source': 'vendor_default',
            }, key)
            self.assertNotIn('handoff_percent', members[key])
        self.assertEqual(members['agy']['handoff_effective'], {
            'percent': None, 'tokens': 150000, 'source': 'vendor_default',
        })

    def test_a_personal_line_wins_for_every_vendor(self):
        _payload, members = self.lines(roster_with(
            {
                'glm': {'vendor': 'glm', 'handoff_percent': 80},
                'claude': {'vendor': 'claude', 'handoff_percent': 55},
                'agy': {'vendor': 'agy', 'handoff_percent': 55},
                'codex': {'vendor': 'codex', 'handoff_tokens': 180000},
            },
            _handoff_percent=40,
        ))
        self.assertEqual(members['glm']['handoff_effective'], {
            'percent': 80, 'tokens': None, 'source': 'member',
            'fallback': {'percent': 75, 'tokens': None, 'source': 'vendor_default'},
        })
        self.assertEqual(members['glm']['handoff_percent'], 80)
        self.assertEqual(members['claude']['handoff_effective'], {
            'percent': 55, 'tokens': None, 'source': 'member',
            'fallback': {'percent': 40, 'tokens': None, 'source': 'team'},
        })
        self.assertEqual(members['agy']['handoff_effective'], {
            'percent': 55, 'tokens': 150000, 'source': 'member',
            'fallback': {'percent': None, 'tokens': 150000, 'source': 'vendor_default'},
        })
        self.assertEqual(members['codex']['handoff_effective'], {
            'percent': None, 'tokens': 180000, 'source': 'member',
        })

    def test_numbers_match_resolve_threshold(self):
        table = roster_with(
            {'glm': {'vendor': 'glm'}, 'claude': {'vendor': 'claude', 'handoff_percent': 80}},
            _handoff_percent=40,
        )
        _payload, members = self.lines(table)
        for key in ('glm', 'claude'):
            line = handoff_io.resolve_threshold(table[key], table, vendor=table[key]['vendor'])
            shown = members[key]['handoff_effective']
            self.assertEqual(shown['percent'], line.get('percent'))
            self.assertEqual(shown['tokens'], line.get('tokens'))

    def test_claude_and_codex_defaults_wait_for_a_measured_window(self):
        table = roster_with({
            'claude': {'vendor': 'claude'},
            'codex': {'vendor': 'codex', 'model': 'gpt-6'},
        })
        _payload, members = self.lines(table)
        self.assertNotIn('handoff_effective', members['claude'])
        self.assertNotIn('handoff_effective', members['codex'])
        self.assertEqual(
            handoff_io.resolve_threshold(table['codex'], table, vendor='codex', model='gpt-6'),
            {'percent': 65, 'tokens': 400000},
        )
        for key, window, line in (
            ('claude', 1_000_000, {'percent': 65, 'tokens': 400000, 'source': 'vendor_default'}),
            ('codex', 200_000, {'percent': 75, 'tokens': 150000, 'source': 'vendor_default'}),
        ):
            member = dict(members[key], handoff_meter={'window': window})
            board.attach_handoff_effective([member], table)
            self.assertEqual(member['handoff_effective'], line)

    def test_missing_vendor_or_unreadable_table_omits_the_field(self):
        _payload, members = self.lines(roster_with({'blank': {}}))
        self.assertIn('blank', members)
        self.assertNotIn('handoff_effective', members['blank'])
        self.assertNotIn('vendor', members['blank'])

        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, 'fleet-table.json')
            with open(path, 'w', encoding='utf-8') as handle:
                handle.write('{')
            payload = build(root)
        self.assertEqual(payload['members'], [])

        member = {'key': 'glm', 'vendor': 'glm'}
        roster = {'glm': {'backend': 'tmux', 'vendor': 'glm'}}
        with patch('steward._handoff_io.effective_handoff', side_effect=TypeError('window')):
            board.attach_handoff_effective([member], roster)
        self.assertNotIn('handoff_effective', member)
        board.attach_handoff_effective([member], None)
        self.assertNotIn('handoff_effective', member)

    def test_profile_command_follows_the_resolved_vendor(self):
        _payload, members = self.lines(roster_with(
            {'glm': {'cmd': 'codex -p glm'}},
            _handoff_percent=40,
        ))
        self.assertEqual(members['glm'].get('vendor'), 'codex')
        self.assertEqual(members['glm']['handoff_effective'], {
            'percent': 75, 'tokens': None, 'source': 'vendor_default',
        })
        line = handoff_io.resolve_threshold({'cmd': 'codex -p glm'}, {'_handoff_percent': 40})
        self.assertEqual(members['glm']['handoff_effective']['percent'], line.get('percent'))
        self.assertEqual(members['glm']['handoff_effective']['tokens'], line.get('tokens'))

    def test_team_token_cap_is_a_team_line(self):
        _payload, members = self.lines(roster_with(
            {'glm': {'vendor': 'glm'}},
            _handoff_tokens_by_vendor={'glm': 180000},
        ))
        self.assertEqual(members['glm']['handoff_effective'], {
            'percent': None, 'tokens': 180000, 'source': 'team',
        })

    def test_member_line_reports_cleared_fallback_and_non_member_omits_it(self):
        table = roster_with(
            {
                'glm_own': {'vendor': 'glm', 'handoff_percent': 80},
                'claude_own': {'vendor': 'claude', 'handoff_percent': 55},
                'glm_default': {'vendor': 'glm'},
                'claude_team': {'vendor': 'claude'},
            },
            _handoff_percent=40,
        )
        _payload, members = self.lines(table)
        self.assertEqual(members['glm_own']['handoff_effective'], {
            'percent': 80, 'tokens': None, 'source': 'member',
            'fallback': {'percent': 75, 'tokens': None, 'source': 'vendor_default'},
        })
        self.assertEqual(members['claude_own']['handoff_effective'], {
            'percent': 55, 'tokens': None, 'source': 'member',
            'fallback': {'percent': 40, 'tokens': None, 'source': 'team'},
        })
        self.assertNotIn('fallback', members['glm_default']['handoff_effective'])
        self.assertNotIn('fallback', members['claude_team']['handoff_effective'])

        no_team_table = roster_with({'claude_own': {'vendor': 'claude', 'handoff_percent': 55}})
        _payload, no_team_members = self.lines(no_team_table)
        self.assertEqual(no_team_members['claude_own']['handoff_effective'], {
            'percent': 55, 'tokens': None, 'source': 'member',
        })
        with_window = dict(no_team_members['claude_own'], handoff_meter={'window': 1_000_000})
        with_window.pop('handoff_effective', None)
        board.attach_handoff_effective([with_window], no_team_table)
        self.assertEqual(with_window['handoff_effective'], {
            'percent': 55, 'tokens': None, 'source': 'member',
            'fallback': {'percent': 65, 'tokens': 400000, 'source': 'vendor_default'},
        })

    def test_fallback_matches_recomputing_without_handoff_percent_matrix(self):
        cases = [
            ('glm_pct', {'vendor': 'glm', 'handoff_percent': 80}, {'_handoff_percent': 40}, None),
            ('glm_pct_and_tokens', {'vendor': 'glm', 'handoff_percent': 80, 'handoff_tokens': 180000}, {'_handoff_percent': 40}, None),
            ('glm_tokens_only', {'vendor': 'glm', 'handoff_tokens': 180000}, {'_handoff_percent': 40}, None),
            ('glm_default', {'vendor': 'glm'}, {'_handoff_percent': 40}, None),
            ('claude_pct_team', {'vendor': 'claude', 'handoff_percent': 55}, {'_handoff_percent': 40}, None),
            ('claude_pct_1m', {'vendor': 'claude', 'handoff_percent': 55}, {}, 1_000_000),
            ('claude_pct_200k', {'vendor': 'claude', 'handoff_percent': 55}, {}, 200_000),
            ('claude_pct_no_win', {'vendor': 'claude', 'handoff_percent': 55}, {}, None),
            ('claude_pct_and_tokens', {'vendor': 'claude', 'handoff_percent': 55, 'handoff_tokens': 200000}, {'_handoff_percent': 40}, 1_000_000),
            ('claude_team_only', {'vendor': 'claude'}, {'_handoff_percent': 40}, None),
            ('codex_pct_200k', {'vendor': 'codex', 'handoff_percent': 60}, {}, 200_000),
            ('codex_pct_no_win', {'vendor': 'codex', 'handoff_percent': 60}, {}, None),
            ('agy_pct', {'vendor': 'agy', 'handoff_percent': 55}, {'_handoff_percent': 40}, None),
            ('agy_pct_and_tokens', {'vendor': 'agy', 'handoff_percent': 55, 'handoff_tokens': 120000}, {'_handoff_percent': 40}, None),
            ('glm_team_tokens', {'vendor': 'glm', 'handoff_percent': 80}, {'_handoff_tokens_by_vendor': {'glm': 180000}}, None),
        ]
        for name, row, table, window in cases:
            with self.subTest(name=name):
                actual = handoff_io.effective_handoff(row, table, window=window)
                self.assertIsNotNone(actual)
                if actual['source'] != 'member':
                    self.assertNotIn('fallback', actual)
                    continue
                cleared = {k: v for k, v in row.items() if k != 'handoff_percent'}
                recomputed = handoff_io.effective_handoff(cleared, table, window=window)
                if recomputed is not None and recomputed['source'] in ('team', 'vendor_default'):
                    self.assertEqual(actual.get('fallback'), recomputed)
                else:
                    self.assertNotIn('fallback', actual)
        both = handoff_io.effective_handoff(
            {'vendor': 'glm', 'handoff_percent': 80, 'handoff_tokens': 180000},
            {'_handoff_percent': 40},
        )
        self.assertEqual(both, {'percent': 80, 'tokens': 180000, 'source': 'member'})
