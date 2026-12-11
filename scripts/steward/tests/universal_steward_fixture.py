# -*- coding: utf-8>
"""通用交接管家两组测试共用的夹具：临时家、名单、旧管家状态、假投递与假时钟。

开关 / 让路 / 旧目录只读组在 test_universal_steward.py；交接流程 / 名单锁 / 看护线程组在 test_universal_steward_handoff.py。
"""
import json
import os
import re
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

SCRIPTS = Path(__file__).resolve().parents[2]
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
if str(SCRIPTS / 'fleet-board') not in sys.path:
    sys.path.insert(0, str(SCRIPTS / 'fleet-board'))

from steward import universal_steward as us


class FakeClock:
    def __init__(self, start=1_700_000_000.0):
        self.t = float(start)

    def __call__(self):
        return self.t

    def advance(self, seconds):
        self.t += seconds


def card_text(seed='手写交接内容，说明在飞任务、判据、下一步与风险。'):
    return seed * 10 + '\n' + us.SEP + '\n'


def wait_until(predicate, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


class UniversalStewardCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.table_path = self.root / 'fleet-table.json'
        self.clock = FakeClock()
        self.scope = {'value': 'all'}
        self.legacy_path = self.root / 'captain-secretary' / 'ctxsteward2' / 'data' / 'status.json'
        self.sent = []
        self.records = {}
        self.usages = {}
        self.msgs = {}
        self.live = {}
        self.activity_calls = []
        self.deliver_results = {}

    def write_table(self, data):
        self.table_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')

    def note_matter(self, key):
        """Log one open item strictly after the current clock, so a READY tick sees the journal."""
        from datetime import datetime, timezone
        folder = self.root / 'matters'
        folder.mkdir(exist_ok=True)
        path = folder / (key + '.jsonl')
        stamp = self.clock() + 1
        at = datetime.fromtimestamp(stamp, timezone.utc).isoformat()
        row = {'kind': 'item', 'id': 'm-note', 'title': '在飞', 'status': '在跟', 'at': at}
        with path.open('a', encoding='utf-8') as handle:
            handle.write(json.dumps(row, ensure_ascii=False) + '\n')
        os.utime(path, (stamp, stamp))

    def write_legacy(self, **fields):
        self.legacy_path.parent.mkdir(parents=True, exist_ok=True)
        self.legacy_path.write_text(json.dumps(fields), encoding='utf-8')

    def fake_deliver(self, root, key, row, vendor, text, *, allow_queue=False):
        self.sent.append((key, vendor, text, allow_queue))
        return self.deliver_results.pop(text, 'DELIVERED')

    def build(self, table, *, scope=None, legacy=None, transcript=None, activity=None, deliver=None,
              usage_reader=None, messages_reader=None, quota_reader=None, data_dir=None, root=None,
              screen_reader=None):
        self.write_table(table)
        if legacy == 'missing':
            self.legacy_path.unlink(missing_ok=True)
        elif legacy not in (None, 'keep'):
            if legacy == 'corrupt':
                self.legacy_path.parent.mkdir(parents=True, exist_ok=True)
                self.legacy_path.write_text('{not json', encoding='utf-8')
            else:
                self.write_legacy(**legacy)
        elif legacy is None and self.legacy_path.exists():
            self.legacy_path.unlink()
        self.scope['value'] = scope or 'all'
        activity = activity or SimpleNamespace(
            read=lambda rows, **kw: (self.activity_calls.append(rows), (self.live, False))[1])
        steward = us.UniversalSteward(
            root or self.root,
            table_path=self.table_path,
            data_dir=str(data_dir) if data_dir else None,
            transcript=transcript or SimpleNamespace(record=lambda key, row: self.records.get(key)),
            activity_reader=activity,
            deliver=deliver or self.fake_deliver,
            usage_reader=usage_reader or (lambda v, p, session=None: self.usages.get(Path(p).name)),
            messages_reader=messages_reader or (lambda v, p, session=None: list(self.msgs.get(Path(p).name, []))),
            quota_reader=quota_reader or (lambda: '额度充足'),
            now=self.clock,
            scope_reader=lambda: self.scope['value'],
            legacy_status_path=self.legacy_path,
        )
        # Tests never read a live pane or iTerm: the screen is whatever the test serves.
        steward.screen_reader = screen_reader or (lambda root, key, row: '')
        return steward

    def log_lines(self, pattern):
        path = self.root / 'steward' / 'data' / 'steward.log'
        if not path.exists():
            return []
        return [line for line in path.read_text(encoding='utf-8').splitlines() if re.search(pattern, line)]

    def status(self):
        return json.loads((self.root / 'steward' / 'data' / 'status.json').read_text(encoding='utf-8'))

    def codex_rollout(self, sid):
        return self.root / ('rollout-1999-01-01T09-00-00-' + sid + '.jsonl')
