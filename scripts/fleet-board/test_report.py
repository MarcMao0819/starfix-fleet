import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from datetime import date, timedelta

import report

sys.path.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tests", "fixtures"))
import override_probes  # noqa: E402


class ReportTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = folder.name
        self.reports = os.path.join(self.root, "reports")
        os.mkdir(self.reports)
        self.today = date.today()

    def day(self, back):
        return (self.today - timedelta(days=back)).isoformat()

    def write(self, back, data, raw=None):
        path = os.path.join(self.reports, self.day(back) + ".json")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(raw if raw is not None else json.dumps(data, ensure_ascii=False))
        return path

    def test_newest_by_default_and_others_listed(self):
        self.write(2, {"summary": "older"})
        self.write(1, {"summary": "newest", "at": 1234,
                       "asks": [{"question": "要不要？", "options": ["要", " ", "不要"]}, {"question": ""}],
                       "done": [{"who": "甲", "what": "做成了"}, {"who": "乙"}],
                       "flying": [{"member": "k", "who": "丙", "what": "在做", "state": "weird"}],
                       "tomorrow": ["一", "", 3], "extra": "dropped"})
        got = report.load(self.root)
        self.assertEqual(got["date"], self.day(1))
        self.assertEqual(got["at"], 1234)
        self.assertEqual(got["summary"], "newest")
        self.assertEqual(got["asks"], [{"id": "q1", "question": "要不要？", "from": "", "options": ["要", "不要"]}])
        self.assertEqual(got["done"], [{"member": None, "who": "甲", "what": "做成了", "note": ""}])
        self.assertEqual(got["flying"][0]["state"], "idle")
        self.assertEqual(got["tomorrow"], ["一"])
        self.assertEqual(got["earlier"], [self.day(2)])
        self.assertNotIn("extra", got)

    def test_report_only_cards_use_the_same_day_and_member_as_the_board(self):
        self.write(0, {"asks": [{"id": "a", "question": "何时开始？", "member": "lead"},
                                {"id": "b", "question": "仅供查阅", "read_only": True}]})
        self.write(1, {"asks": [{"id": "old", "question": "昨天的题"}]})
        with open(os.path.join(self.root, "fleet-table.json"), "w") as handle:
            json.dump({"lead": {"name": "库存舰长"}, "desk": {"role": "secretary"}}, handle)
        self.assertNotIn("matterCards", report.load(self.root))
        cards = report.load(self.root, "matters=1")["matterCards"]
        q, = cards["questions"]
        self.assertEqual((q["id"], q["member"], q["who"]), ("report/a", "lead", "库存舰长"))
        note, = cards["reportNotes"]
        self.assertEqual(note["id"], "report/b")

    def test_a_chosen_day_missing_day_and_bad_file(self):
        self.write(1, {"summary": "one"})
        self.write(3, None, raw="{not json")
        self.assertEqual(report.load(self.root, "date=" + self.day(1))["summary"], "one")
        self.assertEqual(report.load(self.root, "date=" + self.day(5)),
                         {"available": False, "earlier": [self.day(1), self.day(3)]})
        self.assertEqual(report.load(self.root, "date=" + self.day(3)), {"available": False, "earlier": [self.day(1)]})
        with self.assertRaises(ValueError):
            report.load(self.root, "date=yesterday")
        with self.assertRaises(ValueError):
            report.load(self.root, "date=a&date=b")

    def test_no_reports_and_file_time_when_unstamped(self):
        # Other documents in the folder are not reports.
        for name in ("notes.md", "summary.json", self.day(1) + ".md", self.day(1) + "-draft.json"):
            with open(os.path.join(self.reports, name), "w", encoding="utf-8") as handle:
                handle.write("{}")
        self.assertEqual(report.load(self.root), {"available": False, "earlier": []})
        path = self.write(0, {"summary": "x"})
        stamp = int(time.time()) - 600
        os.utime(path, (stamp, stamp))
        self.assertEqual(report.load(self.root)["at"], stamp)

    def test_full_chat_only_on_report_request_and_cached_by_file_version(self):
        self.write(0, {"asks": [{"question": "观测窗口？", "options": ["上午", "下午"]}]})
        day = self.day(0)
        body = f"【负责人答 日报 {day}】观测窗口？ → 上午"
        row = {"from": "负责人", "to": "值班书记", "text": body, "ts": day + " 11:53:24"}
        path = os.path.join(self.root, "owner-chat.jsonl")
        with open(path, "w", encoding="utf-8") as handle:
            for item in [dict(row, text="（没送到，对方正忙）" + body), row,
                         dict(row, text=body.replace(day, self.day(1))), dict(row, **{"from": "其他人"}),
                         dict(row, text="引用：" + body)]:
                handle.write(json.dumps(item, ensure_ascii=False) + "\n")
            handle.write("{bad json\n")
            noise = json.dumps(dict(row, text="普通消息"), ensure_ascii=False) + "\n"
            handle.writelines(noise for _ in range(50000))

        with patch("builtins.open", wraps=open) as opened:
            start = time.perf_counter()
            first = report.load(self.root)
            cold = time.perf_counter() - start
            start = time.perf_counter()
            cached = report.load(self.root, "date=" + day)
            warm = time.perf_counter() - start
            self.assertEqual(first, cached)
            self.assertEqual(sum(os.path.realpath(call.args[0]) == os.path.realpath(path) for call in opened.call_args_list), 1)
        self.assertEqual([r["text"] for r in first["replies"]], ["（没送到，对方正忙）" + body, body])
        print(f"report history: 50006 lines, {os.path.getsize(path)} bytes, "
              f"cold {cold * 1000:.2f} ms, cached {warm * 1000:.2f} ms")
        # Equal-length replacement invalidates by mtime; an append also invalidates
        # on filesystems where successive writes have the same timestamp.
        stamp = os.stat(path).st_mtime_ns
        with open(path, "r+b") as handle:
            chunk = handle.read(1024)
            handle.seek(0)
            handle.write(chunk.replace("上午".encode(), "下午".encode()))
        os.utime(path, ns=(stamp, stamp + 1_000_000_000))
        self.assertIn("下午", report.load(self.root)["replies"][1]["text"])
        stamp = os.stat(path).st_mtime_ns
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(row) + "\n")
        os.utime(path, ns=(stamp, stamp))
        self.assertEqual(len(report.load(self.root)["replies"]), 3)

    def test_failure_to_read_history_is_distinct_from_an_empty_log(self):
        self.write(1, {})
        self.assertEqual(report.load(self.root)["replies"], [])
        os.mkdir(os.path.join(self.root, "owner-chat.jsonl"))
        self.assertIsNone(report.load(self.root)["replies"])

    def test_owner_chat_override_counts_only_under_fleet_home(self):
        sibling = self.root.rstrip("/") + "-other"
        os.mkdir(sibling)
        self.addCleanup(os.rmdir, sibling)
        inside = os.path.join(self.root, "chats", "mine.jsonl")
        own = os.path.realpath(os.path.join(self.root, "owner-chat.jsonl"))
        for override, expected in ((os.path.join(sibling, "owner-chat.jsonl"), own),
                                   (inside, os.path.realpath(inside)),
                                   ("$FLEET_HOME/chats/mine.jsonl", os.path.realpath(inside))):
            with self.subTest(override=override), \
                    patch.dict(os.environ, FLEET_HOME=self.root, FLEET_OWNER_CHAT=override):
                self.assertEqual(report.chat_state(self.root)[0], expected)

    def test_root_with_trailing_space_falls_back_where_local_say_writes(self):
        home = os.path.join(self.root, "fleet ")
        os.mkdir(home)
        say = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "relay", "local-say.py")
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "FLEET_HOME": home,
               "FLEET_OWNER_CHAT": os.path.join(self.root, "other", "owner-chat.jsonl")}
        done = subprocess.run([sys.executable, say, "同一个文件", "--from", "isolation-test"], env=env,
                              capture_output=True, text=True, timeout=10, cwd=self.root)
        self.assertEqual(done.returncode, 0, done.stderr)
        with patch.dict(os.environ, FLEET_HOME=home, FLEET_OWNER_CHAT=env["FLEET_OWNER_CHAT"]):
            path, _, _, status = report.chat_state(home)
        self.assertEqual((path, status), (os.path.realpath(os.path.join(home, "owner-chat.jsonl")), "ok"))

    def test_case_alias_of_fleet_home_is_the_same_root(self):
        home = os.path.join(self.root, "fleet")
        os.mkdir(home)
        alias = os.path.join(self.root, "FLEET")
        if not os.path.exists(alias) or not os.path.samefile(home, alias):
            self.skipTest("volume is case-sensitive: FLEET is not another spelling of fleet")
        inside = os.path.join(home, "chats", "mine.jsonl")
        with patch.dict(os.environ, FLEET_HOME=home, FLEET_OWNER_CHAT=inside):
            self.assertEqual(report.chat_state(alias)[0], os.path.realpath(inside))

    def test_owner_chat_override_through_a_symlink_loop_reads_the_default(self):
        for name, target in (("loop.jsonl", "loop.jsonl"), ("loopdir", "loopdir"), ("ping", "pong"), ("pong", "ping")):
            os.symlink(os.path.join(self.root, target), os.path.join(self.root, name))
        default = os.path.realpath(os.path.join(self.root, "owner-chat.jsonl"))
        for override in ("loop.jsonl", "loopdir/../custom.jsonl", "ping/../custom.jsonl", "missing/../custom.jsonl"):
            with self.subTest(override=override), \
                    patch.dict(os.environ, FLEET_HOME=self.root, FLEET_OWNER_CHAT=os.path.join(self.root, override)):
                path, _, _, status = report.chat_state(self.root)
                self.assertEqual((path, status), (default, "missing"))

    def test_owner_chat_override_the_kernel_rejects_reads_the_default(self):
        cases = override_probes.kernel_rejected(self.root)
        if cases is None:
            self.skipTest("this kernel follows 33 links")
        default = os.path.realpath(os.path.join(self.root, "owner-chat.jsonl"))
        for label, override in cases:
            with self.subTest(case=label), patch.dict(os.environ, FLEET_HOME=self.root, FLEET_OWNER_CHAT=override):
                path, _, _, status = report.chat_state(self.root)
                self.assertEqual((path, status), (default, "missing"))

    def test_relative_fleet_home_keeps_an_override_inside_it(self):
        home = os.path.join(self.root, "fleet-relative-probe")
        os.mkdir(home)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.root)
        inside = os.path.realpath(os.path.join(home, "custom.jsonl"))
        for override in ("custom.jsonl", os.path.join(home, "custom.jsonl")):
            with self.subTest(override=override), \
                    patch.dict(os.environ, FLEET_HOME="./fleet-relative-probe", FLEET_OWNER_CHAT=override):
                path, _, _, status = report.chat_state("./fleet-relative-probe")
                self.assertEqual((path, status), (inside, "missing"))

    def test_owner_chat_override_that_still_fails_to_open_reads_the_default(self):
        """The open-time net: the rule is made to accept a path the kernel cannot open."""
        open(os.path.join(self.root, "regular.jsonl"), "w").close()
        blocked = os.path.join(self.root, "regular.jsonl", "chat.jsonl")
        err = io.StringIO()
        with patch.dict(os.environ, FLEET_HOME=self.root, FLEET_OWNER_CHAT=blocked), \
                patch.object(report, "own_override", return_value=blocked), contextlib.redirect_stderr(err):
            path, _, _, status = report.chat_state(self.root)
        self.assertEqual((path, status), (os.path.realpath(os.path.join(self.root, "owner-chat.jsonl")), "missing"))
        self.assertIn("FLEET_OWNER_CHAT", err.getvalue())

    def test_dangling_directory_link_is_read_where_local_say_writes(self):
        """The alias points to a directory that does not exist yet. The writer cannot create the override
        through it, so the rule refuses it and report, board and local-say all use the default file."""
        import board

        os.symlink(os.path.join(self.root, "yet-to-exist"), os.path.join(self.root, "alias"))
        override = os.path.join(self.root, "alias", "reply.jsonl")
        say = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "relay", "local-say.py")
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "FLEET_HOME": self.root, "FLEET_OWNER_CHAT": override}
        done = subprocess.run([sys.executable, say, "悬空目录软链", "--from", "isolation-test"], env=env,
                              capture_output=True, text=True, timeout=10, cwd=self.root)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("FLEET_OWNER_CHAT", done.stderr)
        with patch.dict(os.environ, FLEET_HOME=self.root, FLEET_OWNER_CHAT=override):
            path, _, _, status = report.chat_state(self.root)
            data = board.build_board(self.root, os.path.join(self.root, "no.json"), None, None)
        self.assertEqual((path, status), (os.path.realpath(os.path.join(self.root, "owner-chat.jsonl")), "ok"))
        self.assertIn("悬空目录软链", [row["text"] for row in data["chat"]])
        self.assertFalse(os.path.lexists(os.path.join(self.root, "yet-to-exist")))

    def test_demo_is_always_today(self):
        with open(os.path.join(self.root, "report.json"), "w", encoding="utf-8") as handle:
            json.dump({"summary": "demo"}, handle)
        got = report.load(self.root, demo=True)
        self.assertEqual((got["date"], got["summary"]), (time.strftime("%Y-%m-%d"), "demo"))
        self.assertFalse(report.load(self.root, "date=" + self.day(1), demo=True)["available"])


if __name__ == "__main__":
    unittest.main()
