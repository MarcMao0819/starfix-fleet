#!/usr/bin/env python3
"""Regression tests for malformed JSONL tolerance and leap-year 02-29 due date."""
import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

BOARD_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BOARD_DIR))
import matters  # noqa: E402


class MattersJsonlResilienceTests(unittest.TestCase):
    def test_malformed_jsonl_line_does_not_crash_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "owner.jsonl"
            p.write_text(
                json.dumps({"kind": "ack", "id": "a1"}) + "\n"
                + "{corrupted json line\n"
                + "42\n"
                + json.dumps({"kind": "ack", "id": "a2"}) + "\n",
                encoding="utf-8",
            )
            matters.read_version.cache_clear()
            rows = matters.read(p, lines=True)
            self.assertEqual([r["id"] for r in rows], ["a1", "a2"])

    def test_leap_day_mm_dd_due_date_parses_in_leap_year(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "matters"
            folder.mkdir(parents=True)
            (folder / "crew.jsonl").write_text(
                json.dumps({
                    "kind": "item", "id": "i1", "title": "闰年截止事项",
                    "status": "在跟", "due": "02-29",
                    "at": datetime(2028, 2, 20, 10, 0, tzinfo=timezone.utc).isoformat(),
                }) + "\n",
                encoding="utf-8",
            )
            matters.read_version.cache_clear()
            march_1_2028 = datetime(2028, 3, 1, 12, 0, tzinfo=timezone.utc).timestamp()
            snap = matters.snapshot(root, {"crew": {"name": "舰员"}}, march_1_2028)
            items = [it for line in snap["lines"] for it in line["items"]]
            self.assertEqual(len(items), 1)
            self.assertTrue(items[0]["overdue"])


if __name__ == "__main__":
    unittest.main()
