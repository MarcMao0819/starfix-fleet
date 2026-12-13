import json
from pathlib import Path
import os
import sqlite3
import threading
import time
import sys
import tempfile
import unittest
from datetime import timedelta
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
FIXTURES = HERE.parent / "tests" / "fixtures"
for path in (HERE, FIXTURES):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))
from fleet_env import module_fixture
from api_ledger import API, Closed, initialize, locations, today
from api_seats import ULTRA_MESSAGE, check, database, exhausted_at
import quota

setUpModule, tearDownModule = module_fixture()


class FleetApiReadout(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.fleet = self.home / "fleet"
        patched = patch.dict(os.environ, {"HOME": str(self.home)})
        patched.start()
        self.addCleanup(patched.stop)
        self.env = {
            "HOME": str(self.home),
            "FLEET_HOME": str(self.fleet),
            "CODEX_HOME": str(self.home / "codex"),
        }
        self.config, self.root = locations(self.home, self.fleet)
        self.config.parent.mkdir(parents=True)
        reset = (today() + timedelta(days=15)).isoformat()
        self.spec = dict(ledger_bindings={}, start=today().isoformat(), reset=reset, valid_until=reset,
                         opening_usd="12.30", limit_usd=200)
        self.config.write_text(json.dumps({p: self.spec for p in API}))
        for profile in API:
            initialize(profile, self.config, self.root)

    def test_five_profiles_with_no_network(self):
        with patch("urllib.request.urlopen", side_effect=AssertionError("network")):
            line = quota.fleet_line(self.env)
        self.assertIn("Google Ultra 试点额度读不到", line)
        for label in ("Gemini API", "OpenAI API", "Claude API 1", "Claude API 2"):
            self.assertIn(label + " 本期用 $12.30／$200（" + self.spec["reset"][5:] + " 重置）", line)

    def test_empty_ledger_directory_and_installed_binary_leave_the_source_line_alone(self):
        from lib.opencode_profiles import executable
        binary = executable(self.home)
        binary.parent.mkdir(parents=True)
        binary.touch()
        self.config.unlink()
        for journal in self.root.iterdir():
            journal.unlink()
        for primary in (quota.FLEET_UNREAD_LINE, "舰队额度：样例。"):
            with self.subTest(primary=primary), patch.object(quota, "_fleet_now", return_value=primary):
                self.assertEqual(quota.fleet_line(self.env), primary)

    def test_slow_or_broken_local_reader_stays_inside_the_fleet_timeout(self):
        release = threading.Event()
        with patch.object(quota, "_fleet_now", return_value=quota.FLEET_UNREAD_LINE):
            for failure in (lambda *_: release.wait(1), OSError("fixture")):
                with self.subTest(), patch("api_seats.lines", side_effect=failure):
                    start = time.monotonic()
                    try:
                        self.assertEqual(quota.fleet_line(self.env, timeout=.05), quota.FLEET_UNREAD_LINE)
                        self.assertLess(time.monotonic() - start, .5)
                    finally:
                        release.set()

    def test_only_registered_profile_calls_admission(self):
        from api_seats import admit_member
        self.fleet.mkdir(exist_ok=True)
        table = self.fleet / "fleet-table.json"
        # A refused override is never opened. A private default roster may still identify the seat.
        table.write_text(json.dumps({"legacy": {"backend": "tmux", "vendor": "opencode"},
                                     "mm": {"backend": "tmux", "vendor": "opencode", "name": "MiniMax"},
                                     "seat": {"backend": "tmux", "session": "pane", "profile": "gemini-api"}}))
        env = {"HOME": str(self.home), "FLEET_TEST_ISOLATED": "1", "FLEET_TABLE": "/outside/fixture"}
        with patch.dict(os.environ, env, clear=True), patch("usage.api_seats.check") as check:
            admit_member("orphan")
            with patch.dict(os.environ, FLEET_HOME=str(self.fleet)):
                for target in ("legacy", "mm", "unknown"):
                    admit_member(target)
                check.assert_not_called()
                admit_member("pane")
                check.assert_called_once_with("gemini-api", fleet=self.fleet)
                check.side_effect = Closed("exhausted")
                with self.assertRaises(Closed):
                    admit_member("pane")

    def test_ultra_stops_only_for_a_native_monthly_quota_error(self):
        path = database("google-ultra", self.home)
        path.parent.mkdir(parents=True)
        with sqlite3.connect(path) as db:
            db.execute("create table session_message(type text,time_created integer,data text)")
            def add(kind, code, message):
                db.execute("insert into session_message values (?,1000,?)",
                           (kind, json.dumps(dict(error=dict(type=code, message=message)))))
                db.commit()
            add("user", "provider.quota", ULTRA_MESSAGE)
            add("assistant", "provider.rate-limit", ULTRA_MESSAGE)
            add("assistant", "provider.quota", "Per-minute limit")
            self.assertIsNone(exhausted_at(self.home))
            check("google-ultra", self.home, self.fleet)
            add("assistant", "provider.quota", ULTRA_MESSAGE)
            self.assertIsNotNone(exhausted_at(self.home))
            with self.assertRaises(Closed):
                check("google-ultra", self.home, self.fleet)
        path.unlink()
        with self.assertRaises(Closed):
            check("google-ultra", self.home, self.fleet)
