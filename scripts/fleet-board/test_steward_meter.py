import unittest

import server


class HandoffMeterTests(unittest.TestCase):
    def test_bare_claude_ids_keep_the_board_window(self):
        for model in ('claude-opus-5-5', 'claude-sonnet-4-6', 'claude-haiku-4-5'):
            with self.subTest(model=model):
                target = dict(model=model, tokens=180_000, window=200_000)
                self.assertEqual(server.board.handoff_context(target), (200_000, 90.0))

    def test_effective_line_and_zero_cross_the_public_boundary(self):
        fields = dict(threshold={'tokens': 150000}, used_percentage=0, tokens=0, window=1000000,
                      estimated=False, vendor='agy', roster_vendor='claude', swap_mode=True, own_line=False)
        self.assertEqual(server.handoff_meter(dict(fields, command='private', path='private')), fields)
        unknown = dict(window=None, tokens=None, used_percentage=None, roster_vendor=None)
        self.assertEqual(server.handoff_meter(unknown), dict(unknown, estimated=True))

    def test_vendor_default_is_not_a_personal_override(self):
        rows = [{'key': 'a', 'name': 'A'}, {'key': 'b', 'name': 'B'}]
        targets = {k: {'key': k, 'threshold': {'tokens': 150000}, 'own_line': k == 'b'} for k in ('a', 'b')}
        self.assertEqual(server.own_line_names(rows, {}, targets, None), ['B'])
