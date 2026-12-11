# -*- coding: utf-8 -*-
"""The universal steward never writes into the legacy ctxsteward2 data directory, however
STEWARD_DATA_DIR / targets.json data_dir is configured; the board keeps reading that path."""
import json
import os
import sys
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path
from types import SimpleNamespace

SCRIPTS = Path(__file__).resolve().parents[1]
for entry in (str(SCRIPTS), str(SCRIPTS / 'fleet-board')):
    if entry not in sys.path:
        sys.path.insert(0, entry)

import board
import server
from steward import universal_steward as us

DEFAULT_STATUS = os.path.join('steward', 'data', 'status.json')


class UniversalStewardPathTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        environment = unittest.mock.patch.dict(os.environ, {'FLEET_HOME': str(self.home)})
        environment.start()
        self.addCleanup(environment.stop)
        for name in ('STEWARD_DATA_DIR', 'FLEET_TABLE', 'FLEET_BOARD_DEMO'):
            os.environ.pop(name, None)
        self.legacy_dir = self.home / 'captain-secretary' / 'ctxsteward2' / 'data'
        self.legacy_dir.mkdir(parents=True)
        (self.home / 'steward').mkdir()
        (self.home / 'steward' / 'targets.json').write_text('{}\n', encoding='utf-8')

    @staticmethod
    def snapshot(path):
        return {str(item.relative_to(path)): item.read_bytes() for item in sorted(path.rglob('*')) if item.is_file()}

    def test_default_paths_share_one_directory(self):
        paths = server.runtime_paths(False)
        expected = str(self.home / DEFAULT_STATUS)
        self.assertEqual(paths['steward'], expected)
        self.assertEqual(paths['universal_steward'], expected)

    def test_env_or_targets_pointing_at_the_legacy_dir_keep_the_read_and_move_the_write(self):
        (self.legacy_dir / 'status.json').write_text('{"heartbeat": 1, "mode": "live"}', encoding='utf-8')
        for variant in ('env', 'targets'):
            with self.subTest(variant=variant):
                os.environ.pop('STEWARD_DATA_DIR', None)
                (self.home / 'steward' / 'targets.json').write_text('{}\n', encoding='utf-8')
                if variant == 'env':
                    os.environ['STEWARD_DATA_DIR'] = str(self.legacy_dir)
                else:
                    (self.home / 'steward' / 'targets.json').write_text(
                        json.dumps({'data_dir': str(self.legacy_dir)}), encoding='utf-8')
                paths = server.runtime_paths(False)
                self.assertEqual(paths['steward'], str(self.legacy_dir / 'status.json'))
                self.assertEqual(paths['universal_steward'], str(self.home / DEFAULT_STATUS))

    def test_subdir_symlink_and_ctxsteward2_dir_outside_root_also_separate_the_write(self):
        (self.home / 'link').symlink_to(self.legacy_dir, target_is_directory=True)
        outside = self.home / 'case' / 'captain-secretary' / 'ctxsteward2' / 'data'
        outside.mkdir(parents=True)
        for data_dir in (self.legacy_dir / 'universal', self.home / 'link', outside):
            with self.subTest(data_dir=str(data_dir)):
                os.environ['STEWARD_DATA_DIR'] = str(data_dir)
                paths = server.runtime_paths(False)
                self.assertEqual(paths['steward'], str(data_dir / 'status.json'))
                self.assertEqual(paths['universal_steward'], str(self.home / DEFAULT_STATUS))

    def test_a_separate_configured_dir_is_shared(self):
        custom = self.home / 'custom-data'
        os.environ['STEWARD_DATA_DIR'] = str(custom)
        paths = server.runtime_paths(False)
        self.assertEqual(paths['steward'], str(custom / 'status.json'))
        self.assertEqual(paths['universal_steward'], str(custom / 'status.json'))

    def test_board_entry_two_ticks_leave_the_legacy_dir_untouched(self):
        table = {
            '_handoff_percent': 80,
            'claude_a': {'name': '临时A', 'backend': 'tmux', 'session': 'tmp-a', 'vendor': 'claude', 'auto_handoff': True},
            'codex_b': {'name': '临时B', 'backend': 'tmux', 'session': 'tmp-b', 'vendor': 'codex', 'auto_handoff': True},
        }
        for scope in ('non-claude-only', 'all'):
            for variant, age in (('env', 30), ('env', 600), ('targets', 30), ('targets', 600)):
                with self.subTest(scope=scope, variant=variant, heartbeat_age=age):
                    case = self.home / ('%s-%s-age-%s' % (scope, variant, age))
                    root, legacy_dir = case / 'fleet', case / 'captain-secretary' / 'ctxsteward2' / 'data'
                    (root / 'steward').mkdir(parents=True)
                    legacy_dir.mkdir(parents=True)
                    legacy_status = {'heartbeat': time.time() - age, 'mode': 'live', 'pid': 4242,
                                     'targets': {'legacy-target': {'used_percentage': 12.5}}}
                    (legacy_dir / 'status.json').write_text(json.dumps(legacy_status), encoding='utf-8')
                    (legacy_dir / 'notes.txt').write_text('旧管家的其他文件\n', encoding='utf-8')
                    configured = {'data_dir': str(legacy_dir)} if variant == 'targets' else {}
                    (root / 'steward' / 'targets.json').write_text(json.dumps(configured), encoding='utf-8')
                    (root / 'fleet-table.json').write_text(json.dumps(table, ensure_ascii=False), encoding='utf-8')
                    os.environ['FLEET_HOME'] = str(root)
                    os.environ.pop('STEWARD_DATA_DIR', None)
                    if variant == 'env':
                        os.environ['STEWARD_DATA_DIR'] = str(legacy_dir)
                    paths = server.runtime_paths(False)
                    self.assertTrue(server.should_start_universal_steward(paths))
                    self.assertEqual(paths['steward'], str(legacy_dir / 'status.json'))
                    before = self.snapshot(legacy_dir)
                    with unittest.mock.patch.object(us.fleet_features, 'steward_scope', return_value=scope):
                        steward = us.BoardSteward(paths, SimpleNamespace(record=lambda key, row: None),
                                                  SimpleNamespace(read=lambda rows, **kw: ({}, False)))
                        steward.pass_once()
                        built = steward.steward
                        self.assertEqual(built.data, str(root / 'steward' / 'data'))
                        self.assertEqual(built.legacy_status_path, str(legacy_dir / 'status.json'))
                        steward.pass_once()
                    self.assertEqual(self.snapshot(legacy_dir), before)
                    written = json.loads(Path(paths['universal_steward']).read_text(encoding='utf-8'))
                    fresh, claude_managed = age == 30, scope == 'all' and age != 30
                    self.assertEqual((written['mode'], written['scope'], sorted(written['targets'])),
                                     ('universal', scope, ['claude_a', 'codex_b'] if claude_managed else ['codex_b']))
                    # A fresh legacy steward yields Claude first; only without it does the scope yield.
                    yielded = ({'claude_a': 'ctxsteward2-live'} if fresh
                               else {'claude_a': 'scope-non-claude-only'} if scope == 'non-claude-only' else {})
                    self.assertEqual(written['yielded'], yielded)
                    self.assertEqual(written['legacy']['reason'],
                                     'ctxsteward2-live' if fresh else 'ctxsteward2-heartbeat-stale')
                    self.assertEqual((Path(built.data) / 'state-claude_a.json').exists(), claude_managed)
                    self.assertEqual(json.loads((legacy_dir / 'status.json').read_text(encoding='utf-8')), legacy_status)

    def test_board_watermarks_overlay_a_fresh_universal_status_on_the_configured_one(self):
        activator = self.home / 'task-activator.json'
        activator.write_text(json.dumps({'tasks': [], 'decisions': []}), encoding='utf-8')
        seen = {}

        def people(views, questions, marks):
            seen['marks'] = marks
            return None, []

        watermarks = {'legacy': {'甲': 50}, 'universal': {'乙': 70, '甲': 60}}
        with unittest.mock.patch.object(board, 'build_people', side_effect=people), \
                unittest.mock.patch.object(board, 'load_watermarks', side_effect=watermarks.get):
            board.build_board(str(self.home), str(activator), 'snapshot', 'legacy')
            self.assertEqual(seen['marks'], {'甲': 50})
            board.build_board(str(self.home), str(activator), 'snapshot', 'legacy', universal_steward='universal')
            self.assertEqual(seen['marks'], {'甲': 60, '乙': 70})


if __name__ == '__main__':
    unittest.main()
