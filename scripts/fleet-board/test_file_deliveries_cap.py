#!/usr/bin/env python3
"""Regression test for FileDeliveries caps events, ticks, and versions."""
import sys
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

BOARD_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BOARD_DIR))
import server  # noqa: E402


class FileDeliveriesCapTests(unittest.TestCase):
    def test_file_deliveries_trims_oldest_entries_above_cap(self):
        started = time.time() - 10
        deliveries = server.FileDeliveries(opened_at=started, max_events=5)
        iso = datetime.now(timezone.utc).isoformat()
        messages = [
            {
                "id": f"s1:{i}:0",
                "time": iso,
                "files": [{"path": f"/tmp/out-{i}.md", "mtime": i}],
            }
            for i in range(12)
        ]
        deliveries.observe({
            "crew-a": {
                "vendor": "codex",
                "after": "s1:12:0",
                "record_created": started + 1,
                "messages": messages,
            }
        })
        self.assertEqual(len(deliveries.events), 5)
        self.assertEqual(len(deliveries.ticks), 5)
        self.assertEqual(len(deliveries.versions), 5)
        self.assertEqual([e["path"] for e in deliveries.events], [f"/tmp/out-{i}.md" for i in range(7, 12)])
        self.assertEqual(len(deliveries.since(0)), 5)


if __name__ == "__main__":
    unittest.main()
