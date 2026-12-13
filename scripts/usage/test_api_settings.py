"""只使用临时目录、随机假值和系统分配的本机端口。"""
from contextlib import contextmanager, redirect_stdout
from datetime import timedelta
import fcntl
import io
import json
import os
from pathlib import Path
import runpy
import secrets
import select
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import api_ledger as ledger
import api_settings as settings
from api_proxy import LOOPBACK, Gateway
from api_runtime import marker
from api_seats import check
from api_meter import ceiling
from lib.opencode_profiles import admit_member, database, directory, executable


class AllowanceSettings(unittest.TestCase):
    profile = "gemini-api"

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.fleet = self.home / "fleet"
        self.config, self.root = ledger.locations(self.home, self.fleet)
        self.config.parent.mkdir(parents=True)
        self.key = self.config.with_name(self.profile + ".key")
        self.raw = secrets.token_hex().encode()
        self.env = dict(HOME=str(self.home), FLEET_HOME=str(self.fleet), FLEET_TEST_ISOLATED="1",
                        PATH="/usr/bin:/bin", TMPDIR=str(self.home))
        helper = self.home / "fleet-kick.py"
        helper.touch()
        self.draft = dict(secretary="role", fleet_kick=str(helper), other={"keep": [1, True]},
                          **{p: dict(start="", reset="", valid_until="", opening_usd="0", limit_usd="200",
                                    notes=["keep"]) for p in ledger.API})
        self.config.write_text(json.dumps(self.draft))
        self.period = dict(start=ledger.today().isoformat(), reset=(ledger.today()+timedelta(days=15)).isoformat(),
                           limit_usd="200", opening_usd="13.50")

    def modify(self, action, payload=None):
        if payload is None:
            payload = self.raw if action == "put" else self.period
        if not isinstance(payload, bytes):
            payload = json.dumps(payload).encode()
        settings.change(action, self.profile, payload, self.config, self.root)

    def row(self):
        return settings.status(self.home, self.config, self.root)["profiles"][self.profile]

    def request(self, action, payload=b"", profile=None):
        args = [action] if action == "status" else [action, profile or self.profile]
        result = subprocess.run([sys.executable, "-I", "-B", str(HERE / "api_settings.py"), *args],
                                input=payload, env=self.env, capture_output=True, check=True)
        self.assertFalse(self.raw in result.stdout + result.stderr + self.config.read_bytes())
        self.assertEqual(result.stderr, b"")
        return json.loads(result.stdout)

    def test_private_pipe_and_status_never_return_input(self):
        for action, payload, state in (("put", self.raw, "ready"), ("status", b"", "ready"), ("clear", b"", "missing")):
            self.assertEqual(self.request(action, payload)["profiles"][self.profile]["key"], state)
        self.assertFalse(self.key.exists())

    def test_atomic_replacement_never_exposes_partial_or_public_file(self):
        self.modify("put")
        initial = self.key.stat()
        self.assertEqual((stat.S_IMODE(initial.st_mode), initial.st_uid), (0o600, os.getuid()))
        replacement = secrets.token_hex().encode()

        def interrupted(temp, target):
            self.assertEqual(target, self.key)
            self.assertEqual(stat.S_IMODE(temp.stat().st_mode), 0o600)
            self.assertTrue(temp.read_bytes() == replacement and self.key.read_bytes() == self.raw)
            raise OSError

        with patch("fleet_roster.os.replace", side_effect=interrupted), self.assertRaises(OSError):
            self.modify("put", replacement)
        self.assertEqual(set(self.config.parent.iterdir()), {self.key, self.config})
        self.assertTrue(self.key.read_bytes() == self.raw)
        self.modify("put", replacement)
        self.assertNotEqual(initial.st_ino, self.key.stat().st_ino)
        self.assertTrue(self.key.read_bytes() == replacement)

    def interrupt_put(self, *, before_unlink=False):
        child = """
import os,runpy,sys
def interrupt(*args, **kwargs):
    os._exit(71)
setattr(os, sys.argv.pop(1), interrupt)
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""
        other = secrets.token_hex().encode()
        operation = "unlink" if before_unlink else "replace"
        proc = subprocess.run([sys.executable, "-I", "-B", "-c", child, operation, str(HERE / "api_settings.py"),
                               "put", self.profile], env=self.env, input=other, capture_output=True)
        self.assertEqual(proc.returncode, 71)
        self.assertFalse(other in proc.stdout + proc.stderr)
        stages = [p for p in self.key.parent.iterdir() if p not in (self.config, self.key)]
        self.assertTrue(self.key.read_bytes() == self.raw)
        if before_unlink:
            empty, marked = sorted(stages, key=lambda p: p.suffix == ".pending")
            self.assertTrue(empty.name.startswith(".starfix-empty-") and empty.samefile(marked))
            self.assertEqual((marked.stat().st_size, marked.stat().st_nlink), (0, 2))
            return empty, marked
        self.assertEqual(len(stages), 1)
        self.assertTrue(stages[0].read_bytes() == other)
        return stages[0]

    def test_disable_after_interrupted_link_stops_all_three_paths(self):
        self.modify("put")
        self.modify("enable")
        with self.running_gateway():
            self.assertEqual(self.admission(), (True,) * 3)
            pair = self.interrupt_put(before_unlink=True)
            result = self.request("disable")
            reopened = self.request("status")["profiles"][self.profile]
            self.assertEqual(self.admission(), (False,) * 3)
            self.assertTrue(result["applied"] and not result["profiles"][self.profile]["enabled"])
            self.assertEqual((reopened["enabled"], reopened["stopped"], reopened["stage_error"]), (False, True, None))
            self.assertTrue(self.key.read_bytes() == self.raw)
            self.assertFalse(any(p.exists() for p in pair))

    def test_status_put_and_clear_recover_interrupted_empty_pair(self):
        self.modify("put")
        for action in ("status", "put", "clear"):
            pair = self.interrupt_put(before_unlink=True)
            row = self.request(action, self.raw if action == "put" else b"")["profiles"][self.profile]
            self.assertIsNone(row["stage_error"])
            self.assertEqual(row["key"], "missing" if action == "clear" else "ready")
            self.assertFalse(any(p.exists() for p in pair))

    def test_disable_preserves_changed_pair_and_reports_cleanup_separately(self):
        self.modify("put")
        self.modify("enable")
        empty, marked = self.interrupt_put(before_unlink=True)
        empty.write_bytes(b"personal")
        result = self.request("disable")
        self.assertTrue(result.get("applied"))
        row = result["profiles"][self.profile]
        self.assertEqual((row["enabled"], row["stopped"], row["stage_error"]), (False, True, "unsafe"))
        self.assertTrue(empty.samefile(marked))
        self.assertEqual(marked.read_bytes(), b"personal")
        self.assertTrue(self.key.read_bytes() == self.raw)

    def test_empty_pair_requires_matching_original_and_private_mode(self):
        self.modify("put")
        empty, marked = self.interrupt_put(before_unlink=True)
        empty.chmod(0o400)
        self.assertEqual(self.row()["stage_error"], "unsafe")
        empty.chmod(0o600)
        with patch.object(Path, "unlink", side_effect=PermissionError):
            self.assertEqual(self.row()["stage_error"], "cleanup")
        personal = empty.rename(empty.with_name("personal"))
        empty.touch(mode=0o600)
        self.assertEqual(self.row()["stage_error"], "unsafe")
        self.assertTrue(personal.samefile(marked) and empty.exists())

    def test_empty_pair_unlink_failure_reports_cleanup_before_editing(self):
        self.modify("put")
        empty, marked = self.interrupt_put(before_unlink=True)
        before = self.config.read_bytes()
        with patch.object(Path, "unlink", side_effect=PermissionError):
            for action in ("clear", "put", "save", "enable"):
                with self.subTest(action=action), self.assertRaisesRegex(settings.Refused, "^cleanup$"):
                    self.modify(action)
        self.assertTrue(empty.samefile(marked))
        self.assertTrue(self.key.read_bytes() == self.raw)
        self.assertEqual(self.config.read_bytes(), before)

    def test_interrupted_key_replacement_then_clear_scrubs_all_copies(self):
        self.modify("put")
        pending = self.interrupt_put()
        self.modify("clear")
        self.assertFalse(pending.exists())
        self.assertEqual(set(self.key.parent.iterdir()), {self.config})
        self.assertEqual(self.row()["key"], "missing")

    def test_open_and_replace_clean_interrupted_key_stages(self):
        self.modify("put")
        pending = self.interrupt_put()
        self.assertEqual(self.row()["key"], "ready")
        self.assertFalse(pending.exists())
        pending = self.interrupt_put()
        self.modify("put")
        self.assertFalse(pending.exists())
        self.assertTrue(self.key.read_bytes() == self.raw)

    def test_untrusted_or_undeletable_stage_never_reports_missing(self):
        self.modify("put")
        stage = self.interrupt_put()
        stage.unlink()
        stage.symlink_to(self.config)
        for action in ("put", "clear"):
            with self.assertRaises(settings.Refused):
                self.modify(action)
        self.assertTrue(stage.is_symlink())
        stage.unlink()
        os.link(self.key, stage)
        self.assertEqual(self.row()["stage_error"], "unsafe")
        self.assertTrue(stage.exists())
        stage.unlink()
        stage = self.interrupt_put()
        with patch.object(Path, "unlink", side_effect=PermissionError), self.assertRaisesRegex(settings.Refused, "cleanup"):
            self.modify("clear")
        self.assertTrue(stage.exists())

    def test_old_stage_recovery_is_scoped_and_checks_the_owner(self):
        self.modify("put")
        old = self.interrupt_put()
        sibling = self.key.with_name(".openai-api.key.pending")
        unrelated = self.key.with_name("." + self.key.name + ".notes")
        for path in (old, sibling, unrelated):
            path.touch(mode=0o600)
        with patch("api_settings.os.getuid", return_value=os.getuid()+1), self.assertRaises(settings.Refused):
            settings.clean_stages(self.key)
        self.assertTrue(old.exists())
        self.modify("clear")
        self.assertFalse(old.exists())
        self.assertTrue(sibling.exists() and unrelated.exists())

    def test_matching_stage_name_on_a_different_file_is_preserved(self):
        self.modify("put")
        old = self.interrupt_put()
        other = self.home / "personal"
        other.write_bytes(b"personal")
        other.replace(old)
        self.row()
        self.modify("clear")
        self.assertEqual(old.read_bytes(), b"personal")

    def test_personal_files_survive_status_put_and_clear(self):
        self.profile = "openai-api"
        files = [self.config.with_name(".openai-api.key." + name)
                 for name in ("original", "backup", "pending", "abcd_123")]
        for item in files:
            item.write_bytes(b"personal")
            item.chmod(0o600)
        self.row()
        self.modify("put")
        self.modify("clear")
        for item in files:
            self.assertTrue(item.exists())
            self.assertEqual(item.read_bytes(), b"personal")

    def test_other_profile_issue_is_separate_from_successful_put_and_clear(self):
        self.modify("put")
        stage = self.interrupt_put()
        stage.unlink()
        stage.symlink_to(self.config)
        sibling = "openai-api"
        for action, expected in (("put", "ready"), ("clear", "missing")):
            result = self.request(action, self.raw if action == "put" else b"", sibling)
            self.assertNotIn("error", result)
            self.assertTrue(result["applied"])
            self.assertEqual(result["profiles"][sibling]["key"], expected)
            self.assertEqual(result["profiles"][self.profile]["stage_error"], "unsafe")
            self.assertTrue(stage.is_symlink())

    def test_refresh_lock_contention_after_change_reports_the_completed_action(self):
        for action in ("put", "clear"):
            output = io.StringIO()
            with patch.dict(os.environ, self.env, clear=True), patch.object(sys, "argv", ["settings", action, self.profile]), \
                    patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(self.raw))), \
                    patch.object(settings, "status", side_effect=BlockingIOError), patch("os.umask"), redirect_stdout(output):
                settings.main()
            self.assertEqual(json.loads(output.getvalue()), {"applied": True, "refresh_error": "busy"})
            self.assertEqual(self.key.exists(), action == "put")

    def test_busy_during_edit_refuses_before_writing(self):
        self.modify("put")
        with ledger.config_lock(self.config.parent):
            for action in ("clear", "put"):
                with self.assertRaises(BlockingIOError):
                    self.modify(action, secrets.token_hex().encode())
                self.assertTrue(self.key.read_bytes() == self.raw)

    def test_unsafe_paths_and_invalid_keys_fail_closed(self):
        for invalid in (b"", b"\n", self.raw + b"\n" + self.raw, self.raw * 80):
            with self.assertRaisesRegex(settings.Refused, "key"):
                self.modify("put", invalid)
        self.key.symlink_to(self.config)
        for action in ("put", "clear", "enable"):
            with self.assertRaises(settings.Refused):
                self.modify(action)
        self.assertEqual(self.row()["key"], "unsafe")
        self.assertEqual(json.loads(self.config.read_bytes()), self.draft)
        self.key.unlink()
        self.modify("put")
        self.key.chmod(0o644)
        self.assertEqual(self.row()["key"], "unsafe")
        with self.assertRaisesRegex(settings.Refused, "key"):
            self.modify("enable")
        self.modify("put")
        with patch("os.getuid", return_value=os.getuid()+1):
            self.assertEqual(settings.key_status(self.key), "unsafe")
        self.assertFalse(self.root.exists())

    def test_existing_draft_keeps_unknown_fields_and_independent_expiry(self):
        self.assertEqual(self.row()["limit_usd"], "200")
        self.assertEqual(self.row()["start"], "")
        values = dict(self.period, valid_until=(ledger.today() + timedelta(days=3)).isoformat())
        self.modify("save", values)
        expected = self.draft
        expected[self.profile].update(**values, ledger_bindings={})
        self.assertEqual(json.loads(self.config.read_bytes()), expected)
        self.assertTrue(self.row()["manual"])
        self.assertFalse(self.row()["enabled"])
        self.assertTrue(self.row()["stopped"])
        self.assertFalse(self.root.exists())
        self.config.write_bytes(b"{")
        with self.assertRaises(ValueError):
            self.modify("save")
        self.assertEqual(self.config.read_bytes(), b"{")

    def manual_profiles(self):
        with socket.socket() as listener:
            listener.bind((LOOPBACK, 0))
            self.draft["port"] = listener.getsockname()[1]
        for profile in ledger.API:
            self.draft[profile].update(**self.period, valid_until=self.period["reset"], ledger_bindings={})
            settings.change("put", profile, secrets.token_hex().encode(), self.config, self.root)
        self.config.write_text(json.dumps(self.draft))
        for profile in ledger.API:
            ledger.initialize(profile, self.config, self.root)
        # 这四档没有 enabled，保留手动开账写入的各自关联。
        self.draft = json.loads(self.config.read_bytes())

    def test_saving_one_manual_profile_preserves_all_four_seats(self):
        self.manual_profiles()
        with self.running_gateway(managed=False):
            for profile in ledger.API:
                self.assertEqual(check(profile, self.home, self.fleet), self.draft["port"])
            self.profile = "openai-api"
            self.modify("save", {"limit_usd": "210"})
            self.draft[self.profile]["limit_usd"] = "210"
            self.assertEqual(json.loads(self.config.read_bytes()), self.draft)
            rows = settings.status(self.home, self.config, self.root)["profiles"]
            self.assertTrue(all(row["manual"] and not row["enabled"] and not row["stopped"]
                                for row in rows.values()))
        with self.running_gateway(managed=False):
            for profile in ledger.API:
                self.assertEqual(check(profile, self.home, self.fleet), self.draft["port"])
            ledger.reserve("gemini-api", self.config, self.root, lambda _: "1")

    def test_takeover_is_per_profile_and_does_not_activate_a_draft(self):
        self.manual_profiles()
        self.profile = "openai-api"
        draft = ledger.API[-1]
        self.draft[draft]["start"] = ""
        self.config.write_text(json.dumps(self.draft))
        with patch("api_settings.subprocess.run", side_effect=AssertionError("不能重开账")):
            self.modify("enable")
        result = json.loads(self.config.read_bytes())
        self.assertTrue(result[self.profile]["enabled"])
        for profile in ledger.API:
            if profile != self.profile:
                self.assertEqual(result[profile], self.draft[profile])
        ledger.reserve("gemini-api", self.config, self.root, lambda _: "1")
        with self.assertRaises(ledger.Closed):
            ledger.snapshot(draft, self.config, self.root)
        rows = settings.status(self.home, self.config, self.root)["profiles"]
        self.assertFalse(rows[self.profile]["manual"])
        self.assertTrue(rows["gemini-api"]["manual"])
        self.assertTrue(rows[draft]["stopped"])
        with self.running_gateway(managed=False):
            self.assertEqual(self.admission(), (False,) * 3)
            self.assertEqual(check("gemini-api", self.home, self.fleet), self.draft["port"])
        with self.running_gateway():
            self.assertEqual(self.admission(), (True,) * 3)
            self.assertEqual(check("gemini-api", self.home, self.fleet), self.draft["port"])

    def test_invalid_activation_does_not_change_existing_state(self):
        with self.assertRaisesRegex(settings.Refused, "key"):
            self.modify("enable")
        self.modify("put")
        before = self.config.read_bytes()
        for changes in (dict(start=""), dict(reset=self.period["start"]), dict(valid_until=self.period["start"]),
                        dict(reset=(ledger.today()+timedelta(days=32)).isoformat()), dict(limit_usd="0"),
                        dict(opening_usd="-1"), dict(limit_usd="NaN"), dict(extra="unexpected")):
            with self.assertRaises(settings.Refused):
                self.modify("enable", dict(self.period, **changes))
            self.assertEqual(self.config.read_bytes(), before)
        with patch("api_settings.subprocess.run", side_effect=OSError), self.assertRaisesRegex(settings.Refused, "ledger"):
            self.modify("enable")
        self.assertEqual(self.config.read_bytes(), before)
        self.assertFalse(self.root.exists())

    def test_one_init_per_period_shared_ledger_and_stop_decision(self):
        self.modify("put")
        self.modify("enable")
        with patch("api_settings.subprocess.run", side_effect=AssertionError("重复初始化")):
            self.modify("enable")
            self.modify("disable")
            with self.assertRaises(ledger.Closed):
                check(self.profile, self.home, self.fleet)
            with self.assertRaisesRegex(settings.Refused, "opened"):
                self.modify("save", dict(self.period, opening_usd="0"))
            self.modify("enable")
        journal = self.root / (self.profile + ".jsonl")
        self.assertEqual(len(journal.read_text().splitlines()), 1)
        with self.running_gateway():
            self.assertFalse(self.row()["stopped"])
        self.assertEqual(self.row()["reset"], self.period["reset"])
        with self.assertRaisesRegex(settings.Refused, "opened"):
            self.modify("enable", dict(self.period, opening_usd="0"))
        cycle, rid, _ = ledger.reserve(self.profile, self.config, self.root, lambda _: "185")
        row = self.row()
        self.assertEqual((row["used"], row["held"], row["remaining"]), ("13.50", "185.00", "1.50"))
        self.assertTrue(row["stopped"])
        with self.assertRaises(ledger.Closed):
            check(self.profile, self.home, self.fleet)
        ledger.settle(self.profile, self.root, cycle, rid, "2.10")
        self.modify("clear")
        self.assertFalse(self.key.exists())
        self.assertEqual(self.row()["used"], "15.60")
        self.assertFalse(self.row()["enabled"])
        with self.assertRaises(ledger.Closed):
            ledger.reserve(self.profile, self.config, self.root, lambda _: "1")

    def spend_from_current_period(self):
        self.profile = "openai-api"
        self.modify("put")
        self.period["opening_usd"] = "7.25"
        self.modify("enable")
        cycle, rid, _ = ledger.reserve(self.profile, self.config, self.root, lambda _: "190")
        ledger.settle(self.profile, self.root, cycle, rid, "190")
        self.assertEqual(self.row()["remaining"], "2.75")
        self.assertTrue(self.row()["stopped"])

    def old_period(self, managed=False):
        self.profile = "openai-api"
        with socket.socket() as listener:
            listener.bind((LOOPBACK, 0))
            self.draft["port"] = listener.getsockname()[1]
        self.period["opening_usd"] = "7.25"
        self.modify("put")
        spec = self.draft[self.profile]
        spec.update(self.period, valid_until=self.period["reset"])
        if managed:
            spec["enabled"] = True
        self.config.write_text(json.dumps(self.draft))
        cycle = self.period["start"]
        with ledger.journal(self.root, self.profile, write=True, initialize=True) as f:
            ledger.append(f, dict(event="open", cycle=cycle, reset=self.period["reset"], opening_usd="7.25"))
            ledger.append(f, dict(event="reserve", cycle=cycle, id="prior", usd="190", alert=True))
            ledger.append(f, dict(event="settle", cycle=cycle, id="prior", usd="190"))

    def assert_legacy_closed(self):
        with self.assertRaisesRegex(settings.Refused, "legacy"):
            self.modify("enable")
        with self.assertRaises(ledger.Closed):
            ledger.initialize(self.profile, self.config, self.root)
        self.assertTrue(self.row()["legacy"])
        self.assertTrue(self.row()["stopped"])

    def test_legacy_manual_cannot_reopen_after_moving_or_clearing(self):
        self.old_period()
        self.root = self.home / "other" / "api-ledger"
        self.assert_legacy_closed()
        self.modify("clear")
        self.modify("put")
        self.assert_legacy_closed()
        self.assertFalse(self.root.exists())

    def test_legacy_disable_never_registers_a_nonexistent_path(self):
        self.old_period(managed=True)
        original = self.root
        self.root = self.home / "other" / "api-ledger"
        self.modify("disable")
        self.assertNotIn("ledger_bindings", json.loads(self.config.read_bytes())[self.profile])
        self.assert_legacy_closed()
        self.root = original
        self.assert_legacy_closed()

    def test_legacy_profiles_with_empty_identifiers_never_match(self):
        self.old_period()
        spec = self.draft[self.profile]
        cycle = spec["start"]
        path = self.root / (self.profile + ".jsonl")
        spec.update(enabled=True, ledger_bindings={cycle: dict(journal=str(path), reset=spec["reset"], opening_id=None)})
        self.config.write_text(json.dumps(self.draft))
        for opening in ("0", "7.25"):
            path.write_text(json.dumps(dict(event="open", cycle=cycle, reset=spec["reset"], opening_usd=opening)) + "\n")
            with self.assertRaises(ledger.Closed):
                ledger.reserve(self.profile, self.config, self.root, lambda _: "1")
            self.assert_legacy_closed()
            with self.running_gateway():
                self.assertEqual(self.admission(), (False,) * 3)

    def test_blank_draft_can_open_but_unbound_journal_cannot_be_adopted(self):
        self.modify("put")
        self.modify("save")
        self.modify("enable")
        data = json.loads(self.config.read_bytes())
        record = data[self.profile]["ledger_bindings"][self.period["start"]]
        journal = Path(record["journal"])
        event = json.loads(journal.read_text())
        self.assertTrue(event["opening_id"])
        self.assertEqual(event["opening_id"], record["opening_id"])
        self.assertEqual(event["profile"], self.profile)
        event["profile"] = "openai-api"
        journal.write_text(json.dumps(event) + "\n")
        with self.assertRaises(ledger.Closed):
            ledger.snapshot(self.profile, self.config, self.root)
        data[self.profile].pop("ledger_bindings")
        self.config.write_text(json.dumps(data))
        self.assert_legacy_closed()

    def test_previous_held_or_missing_blocks_a_new_fleet_until_settled(self):
        self.profile = "openai-api"
        self.modify("put")
        today = ledger.today()
        previous = today - timedelta(days=14)
        self.draft[self.profile].update(start=previous.isoformat(), reset=today.isoformat(),
                                        valid_until=today.isoformat(), ledger_bindings={})
        self.config.write_text(json.dumps(self.draft))
        with patch.object(ledger, "today", return_value=today-timedelta(days=1)):
            ledger.initialize(self.profile, self.config, self.root)
            cycle, rid, _ = ledger.reserve(self.profile, self.config, self.root, lambda _: ceiling("openai"))
        self.modify("disable")
        original = self.root
        self.root = self.home / "other" / "api-ledger"
        self.period["valid_until"] = self.period["reset"]
        with self.assertRaisesRegex(settings.Refused, "previous"):
            self.modify("enable")
        options = json.loads(self.config.read_bytes())
        options[self.profile].update(self.period)
        self.config.write_text(json.dumps(options))
        with self.assertRaises(ledger.PreviousPeriod):
            ledger.initialize(self.profile, self.config, self.root)
        journal = original / (self.profile + ".jsonl")
        backup = journal.rename(journal.with_suffix(".saved"))
        with self.assertRaisesRegex(settings.Refused, "previous"):
            self.modify("enable")
        self.assertFalse(self.root.exists())
        backup.rename(journal)
        ledger.settle(self.profile, original, cycle, rid, "1")
        current = journal.read_bytes()
        entries = current.splitlines()
        opening = json.loads(entries[0])
        opening["opening_id"] = secrets.token_hex(12)
        journal.write_bytes(b"\n".join([json.dumps(opening).encode(), *entries[1:]]) + b"\n")
        with self.assertRaisesRegex(settings.Refused, "previous"):
            self.modify("enable")
        journal.write_bytes(current)
        self.modify("enable")
        self.assertEqual(self.row()["remaining"], "186.50")

    def assert_requires_recovery(self):
        self.modify("disable")
        with patch("api_settings.subprocess.run", side_effect=AssertionError("不能重开账")):
            with self.assertRaisesRegex(settings.Refused, "recover"):
                self.modify("enable")
        with self.assertRaises(ledger.Closed):
            ledger.initialize(self.profile, self.config, self.root)
        self.assertTrue(self.row()["stopped"])
        self.assertTrue(self.row()["recovery"])

    def test_ledger_bound_to_account_across_fleet_change(self):
        self.spend_from_current_period()
        original = self.root
        self.root = self.home / "other" / "api-ledger"
        self.assert_requires_recovery()
        self.assertFalse(self.root.exists())
        self.root = original
        self.modify("enable")
        self.assertEqual(self.row()["used"], "197.25")

    def test_missing_or_empty_journal_cannot_reset_spending(self):
        self.spend_from_current_period()
        journal = self.root / (self.profile + ".jsonl")
        backup = journal.read_bytes()
        self.modify("disable")
        journal.unlink()
        self.assert_requires_recovery()
        self.assertFalse(journal.exists())
        journal.touch(mode=0o600)
        self.assert_requires_recovery()
        self.assertEqual(journal.stat().st_size, 0)
        journal.write_bytes(backup)
        self.modify("enable")
        self.assertEqual(self.row()["remaining"], "2.75")

    def test_foreign_journal_and_shifted_dates_cannot_restore_credit(self):
        self.spend_from_current_period()
        journal = self.root / (self.profile + ".jsonl")
        opening = json.loads(journal.read_text().splitlines()[0])
        opening["opening_id"] = secrets.token_hex(12)
        journal.write_text(json.dumps(opening) + "\n")
        with self.assertRaises(ledger.Closed):
            ledger.reserve(self.profile, self.config, self.root, lambda _: "1")
        self.assert_requires_recovery()
        yesterday = (ledger.today() - timedelta(days=1)).isoformat()
        with self.assertRaisesRegex(settings.Refused, "recover"):
            self.modify("enable", dict(self.period, start=yesterday))

    def test_interrupted_init_keeps_binding_before_the_first_event(self):
        self.modify("put")
        self.modify("save")
        with patch("api_ledger.append", side_effect=OSError), self.assertRaises(OSError):
            ledger.initialize(self.profile, self.config, self.root)
        self.assert_requires_recovery()

    def test_over_limit_in_flight_settled_and_exactly_spent(self):
        self.profile = "openai-api"
        self.modify("put")
        self.period["opening_usd"] = "80"
        self.modify("enable")
        cycle, rid, _ = ledger.reserve(self.profile, self.config, self.root, lambda _: ceiling("openai"))
        self.modify("save", {"limit_usd": "75"})
        self.assertEqual(self.row()["remaining"], "-17.42")
        self.assertTrue(self.row()["stopped"])
        ledger.settle(self.profile, self.root, cycle, rid, "1")
        self.assertEqual(self.row()["remaining"], "-6.00")
        self.assertTrue(self.row()["stopped"])
        self.modify("save", {"limit_usd": "81"})
        self.assertEqual(self.row()["remaining"], "0.00")
        self.assertTrue(self.row()["stopped"])

    @contextmanager
    def running_gateway(self, *, managed=True):
        args = [sys.executable, "-I", "-B", str(HERE / "api_proxy.py")]
        if managed:
            args.append("--managed")
        with subprocess.Popen(args, env=self.env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE) as proc:
            try:
                self.assertTrue(select.select([proc.stdout], [], [], 8)[0])
                self.assertEqual(proc.stdout.readline(), b"READY\n")
                yield proc
            finally:
                proc.stdin.close()
                if proc.poll() is None and not managed:
                    proc.terminate()
                proc.wait(timeout=8)
                self.assertFalse(self.raw in proc.stderr.read())

    def admission(self):
        # 只读临时名册。启动入口拦在 execve 前，不创建真实成员。
        with patch.object(sys, "path", [str(HERE.parent / "fleet-board"), *sys.path]):
            import member_create
        table = self.fleet / "fleet-table.json"
        table.write_text(json.dumps({"sample": dict(backend="tmux", session="pane", profile=self.profile),
                                     "other": dict(backend="tmux", session="other", vendor="opencode")}))
        with patch.dict(os.environ, self.env, clear=True):
            member_create.check_allowance(None, self.fleet)
            admit_member("other")
            check("google-ultra", self.home, self.fleet)
            try:
                member_create.check_allowance(self.profile, self.fleet)
                create = True
            except member_create.Problem as error:
                self.assertEqual(error.reason, "allowance_unavailable")
                create = False
            try:
                admit_member("pane")
                dispatch = True
            except ledger.Closed:
                dispatch = False
            wrapper = HERE.parent / "opencode/opencode"
            args = [str(wrapper), "mini", "--standalone", "--profile", self.profile]
            with patch.object(sys, "argv", args), patch("os.execve") as execute:
                try:
                    runpy.run_path(str(wrapper), run_name="__main__")
                except SystemExit as error:
                    self.assertIn("profile unavailable", str(error))
            if execute.called:
                env = execute.call_args.args[2]
                self.assertFalse(self.raw.decode() in str(env))
                self.assertIn(":" + str(json.loads(self.config.read_bytes())["port"]) + "/",
                              env["OPENCODE_CONFIG_CONTENT"])
            return create, dispatch, execute.called

    def test_another_listener_never_authorizes_creation_dispatch_or_launch(self):
        with socket.socket() as listener:
            listener.bind((LOOPBACK, 0))
            listener.listen()
            self.draft["port"] = listener.getsockname()[1]
            self.config.write_text(json.dumps(self.draft))
            self.modify("put")
            self.modify("enable")
            proc = subprocess.run([sys.executable, "-I", "-B", str(HERE / "api_proxy.py"), "--managed"],
                                  input=b"", env=self.env, capture_output=True, timeout=8)
            self.assertNotIn(b"READY", proc.stdout)
            self.assertEqual(self.admission(), (False,) * 3)
            self.assertTrue(self.row()["stopped"])
            self.assertFalse(select.select([listener], [], [], 0)[0])
            self.assertEqual(proc.returncode, 2)

    def test_key_or_process_loss_immediately_closes_all_three_paths(self):
        self.modify("put")
        self.modify("enable")
        with self.running_gateway() as proc:
            self.assertEqual(self.admission(), (True,) * 3)
            self.key.chmod(0o400)
            self.assertEqual(self.admission(), (False,) * 3)
            self.assertTrue(self.row()["stopped"])
            self.key.chmod(0o600)
            self.key.write_bytes(b"\n")
            self.assertEqual(self.admission(), (False,) * 3)
            self.modify("put")
            self.assertEqual(self.admission(), (True,) * 3)
            proc.terminate()
            proc.wait(timeout=5)
            self.assertEqual(self.admission(), (False,) * 3)
            self.assertTrue(self.row()["stopped"])
        self.key.chmod(0o400)
        invalid = subprocess.run([sys.executable, "-I", "-B", str(HERE / "api_proxy.py"), "--managed"],
                                 input=b"", env=self.env, capture_output=True, timeout=8)
        self.assertEqual(invalid.returncode, 3)
        self.assertFalse(self.raw in invalid.stdout + invalid.stderr)

    def test_exit_leaves_no_admission_even_when_a_stale_marker_survives(self):
        self.modify("put")
        self.modify("enable")
        with self.running_gateway() as proc:
            proc.terminate()
            proc.wait(timeout=5)
            self.assertEqual(self.admission(), (False,) * 3)
        with self.running_gateway():
            self.assertEqual(self.admission(), (True,) * 3)
            self.modify("disable")
            self.assertEqual(self.admission(), (False,) * 3)

    def test_a_different_fleet_cannot_reuse_the_live_gateway_or_its_marker(self):
        self.manual_profiles()
        other = self.home / "other"
        new_root = other / self.root.name
        new_root.mkdir(parents=True)
        file = self.profile + ".jsonl"
        (new_root / file).write_bytes((self.root / file).read_bytes())
        port = self.draft["port"]
        with self.running_gateway(managed=False):
            self.assertEqual(check(self.profile, self.home, self.fleet), port)
            with self.assertRaises(ledger.Closed):
                check(self.profile, self.home, other)
            copied = marker(new_root, port)
            copied.write_bytes(marker(self.root, port).read_bytes())
            copied.chmod(0o600)
            with copied.open() as handle:
                fcntl.flock(handle, fcntl.LOCK_EX)
                with self.assertRaises(ledger.Closed):
                    check(self.profile, self.home, other)
            self.assertEqual(check(self.profile, self.home, self.fleet), port)

    def test_managed_gateway_single_seat_disable_and_app_exit(self):
        command = [sys.executable, "-I", "-B", str(HERE / "api_proxy.py"), "--managed"]
        self.modify("put")
        with self.assertRaises(ledger.Closed):
            Gateway(0, self.config, self.root, managed=True)
        self.modify("enable")
        port = json.loads(self.config.read_bytes())["port"]
        for stop in ("exit", "disable"):
            with subprocess.Popen(command, env=self.env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE) as proc:
                try:
                    self.assertTrue(select.select([proc.stdout], [], [], 8)[0])
                    self.assertEqual(proc.stdout.readline(), b"READY\n")
                    with socket.create_connection((LOOPBACK, port), timeout=2):
                        pass
                    if stop == "disable":
                        self.modify("disable")
                    else:
                        proc.stdin.close()
                    self.assertEqual(proc.wait(timeout=6), 0)
                    self.assertEqual(proc.stderr.read(), b"")
                    with self.assertRaises(OSError):
                        socket.create_connection((LOOPBACK, port), timeout=1)
                finally:
                    proc.stdin.close()
        self.assertTrue(self.key.exists())

    def test_ultra_uses_only_native_active_integration_and_private_login(self):
        profile = "google-ultra"
        path = database(profile, self.home)
        path.parent.mkdir(parents=True)
        with sqlite3.connect(path) as db:
            db.execute("CREATE TABLE credential (integration_id TEXT, active INTEGER)")
            db.execute("INSERT INTO credential VALUES ('other',1), ('google-ai-plan',0)")
            db.commit()
            self.assertFalse(settings.ultra_authorized(self.home))
            db.execute("UPDATE credential SET active=1")
            db.commit()
            self.assertTrue(settings.ultra_authorized(self.home))
        wrapper = HERE.parent / "opencode/opencode"
        args = [str(wrapper), "login", "--profile", profile, "--standalone"]
        with patch.dict(os.environ, self.env, clear=True), patch.object(sys, "argv", args), \
                patch("os.execve") as execute, patch("os.chdir") as chdir:
            runpy.run_path(str(wrapper), run_name="__main__")
        _, argv, env = execute.call_args.args
        self.assertEqual(argv[3:7], [str(executable(self.home)), "auth", "login", "google-ai-plan"])
        self.assertIn("--standalone", argv)
        self.assertEqual(Path(env["XDG_DATA_HOME"]), directory(profile, self.home) / "data")
        chdir.assert_called_once_with(env["HOME"])
        self.assertNotIn("FLEET_HOME", env)
        with self.assertRaises(settings.Refused):
            settings.change("put", profile, self.raw, self.config, self.root)
