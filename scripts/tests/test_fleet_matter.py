from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import runpy
import os
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from uuid import UUID
from unittest.mock import patch

CLI = runpy.run_path(str(Path(__file__).resolve().parents[1] / "fleet-matter.py"))


class MemberCommands(unittest.TestCase):
    def test_crew_cannot_ask_or_alert_but_can_track_work(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            socket = str(root / "socket")
            tmux = root / "tmux"
            tmux.write_text('#!/bin/sh\necho "$TMUX_PANE"\n')
            tmux.chmod(0o700)
            roster = {role: dict(backend="tmux", role=role) for role in ("crew", "captain", "deputy", "secretary")}
            roster["legacy"] = dict(backend="tmux")
            (root / "fleet-table.json").write_text(json.dumps(roster))

            def run(member, *args):
                env = dict(os.environ, FLEET_HOME=tmp, FLEET_TABLE=str(root / "fleet-table.json"),
                           TMUX=socket + ",1,0", TMUX_PANE=member, FLEET_TMUX_SOCKET=socket,
                           FLEET_TMUX=str(tmux), FLEET_MEMBER_KEY="captain")
                return subprocess.run([sys.executable, CLI["__file__"], *args], env=env, capture_output=True, text=True)

            for command in (["ask", "核哪批"], ["提题", "核哪批", "--private", "--option", "甲"],
                            ["alert", "到期"], ["提醒", "到期"]):
                result = run("crew", *command)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stderr.strip(), "舰员不提题，写请示交舰长")
            self.assertFalse((root / "matters").exists())
            self.assertFalse((root / "away-card").exists())
            self.assertEqual(run("crew", "item", "核量", "--id", "stock").returncode, 0)
            self.assertEqual(run("crew", "update", "stock", "--next", "复点").returncode, 0)
            rows = (root / "matters/crew.jsonl").read_text().splitlines()
            self.assertEqual(json.loads(rows[-1])["next"], "复点")
            for role in ("captain", "deputy", "secretary", "legacy"):
                for kind in ("ask", "alert"):
                    result = run(role, kind, "核量", "--id", kind)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(json.loads(result.stdout)["member"], role)

    def test_member_can_update_then_close_only_own_item(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)

            def run(key, argv):
                args = CLI["parser"]().parse_args(argv)
                return CLI["append"](folder, key, args, args.command)

            run("lead", ["item", "核量", "--id", "stock", "--role", "库管"])
            run("lead", ["item", "核量", "--id", "stock", "--role", "库管"])
            self.assertEqual(len((folder / "lead.jsonl").read_text().splitlines()), 1)
            with self.assertRaises(ValueError):
                run("crew", ["update", "stock", "--status", "卡住"])
            run("lead", ["update", "stock", "--status", "卡住"])
            state = json.loads((folder / "lead.jsonl").read_text().splitlines()[-1])
            self.assertEqual((state["role"], state["status"], state["title"]), ("库管", "卡住", "核量"))
            run("lead", ["close", "stock"])
            run("lead", ["close", "stock"])
            with self.assertRaises(ValueError):
                run("lead", ["update", "stock", "--next", "再看"])
            self.assertEqual(len((folder / "lead.jsonl").read_text().splitlines()), 3)

    def test_member_privacy_registry_review_and_retraction(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "matters"
            roster = {"crew": {"captain": "lead"}}

            def run(argv):
                args = CLI["parser"]().parse_args(argv)
                return CLI["append"](folder, "crew", args, args.command, roster)

            def listing(json_mode=True):
                args = [sys.executable, CLI["__file__"], "挡掉"] + (["--json"] if json_mode else [])
                text = subprocess.check_output(args, env=dict(os.environ, FLEET_HOME=tmp), text=True)
                return json.loads(text) if json_mode else text

            run(["item", "排期", "--id", "t"])
            run(["update", "t", "--next", "报送不应公开"])
            run(["item", "召回不应公开", "--id", "u"])
            run(["item", "召回不应公开", "--id", "u"])
            items = listing()
            self.assertEqual([r["id"] for r in items], ["crew/t", "crew/u"])
            self.assertTrue(all(set(r) == {"id", "line", "at"} and r["line"] == "lead" and r["at"] for r in items))
            self.assertNotIn("不应公开", listing(False))
            journal = folder / "crew.jsonl"
            self.assertNotIn("不应公开", journal.read_text())
            self.assertEqual(len(journal.read_text().splitlines()), 3)
            payload = CLI["matters"].snapshot(root, roster, 0)
            self.assertEqual(payload["withheldCount"], 2)
            self.assertEqual(payload["lines"], [])
            held = json.loads(journal.read_text().splitlines()[-1])
            (folder / "事项导入核对.json").write_text(json.dumps({"rows": {"crew/u": {
                "fingerprint": held["fingerprint"], "public": {"title": "公开摘录"}}}}))
            self.assertEqual(len(listing()), 1)
            self.assertEqual(CLI["matters"].snapshot(root, roster, 0)["lines"][0]["items"][0]["title"], "公开摘录")
            run(["update", "u", "--status", "等人"])
            self.assertEqual(len(listing()), 2)  # A changed source cannot reuse the earlier excerpt.
            run(["update", "u", "--title", "重新核量", "--status", "在跟"])
            self.assertEqual(len(listing()), 1)
            run(["update", "u", "--title", "重新注册"])
            self.assertEqual(len(listing()), 2)
            run(["close", "t"])
            self.assertEqual([r["id"] for r in listing()], ["crew/u"])
            run(["item", "注册待核", "--next", "明天复核", "--id", "v"])
            with self.assertRaisesRegex(ValueError, "--next"):
                run(["update", "v", "--title", "重新核量"])
            run(["update", "v", "--title", "重新核量", "--next", "明天复核"])
            self.assertEqual([r["id"] for r in listing()], ["crew/u"])
            journal.unlink()
            self.assertEqual(listing(), [])

    def test_terminal_binding_uses_registered_socket_and_session(self):
        roster = {"lead": dict(session="private", backend="tmux")}
        environment = {"TMUX": "/tmp/sample,1,0", "TMUX_PANE": "%0", "FLEET_TMUX_SOCKET": "/tmp/sample"}
        with (
            patch.dict("os.environ", environment, clear=True),
            patch("subprocess.check_output", return_value="private\n"),
        ):
            self.assertEqual(CLI["identify"](roster), "lead")
            with (
                patch.dict("os.environ", {"FLEET_TMUX_SOCKET": "/tmp/other"}),
                self.assertRaises(ValueError),
            ):
                CLI["identify"](roster)
            with self.assertRaises(ValueError):
                CLI["identify"](dict(roster, crew=roster["lead"]))

    def test_iterm_ask_rebinds_only_the_proved_member_in_the_configured_table(self):
        from sessions import current_iterm

        old, live, neighbor = (str(UUID(int=index << 96)) for index in (1, 2, 3))
        crew = dict(backend="iterm", iterm=old, agent_session="original", name="样例")
        other = dict(backend="iterm", iterm=neighbor, name="邻居")
        roster = {"crew": crew, "neighbor": other}
        agent = dict(iterm=live, tty="tty-own", process_iterm=old, vendor="claude",
                     proof="original", session="original", procs=[], tabs=[
                         (live, "tty-own"), (neighbor, "tty-other"),
                     ])
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            table = root / "copy.json"
            table.write_text(json.dumps(roster))
            original = table.read_bytes()
            env = {"FLEET_HOME": tmp, "FLEET_TABLE": str(table), "ITERM_SESSION_ID": old}
            with patch.dict(os.environ, env, clear=True), \
                    patch.object(current_iterm, "calling_agent", return_value=agent), \
                    patch.object(sys, "argv", ["fleet-matter", "提题", "样例题", "--id", "sample"]), \
                    redirect_stderr(StringIO()) as logs, redirect_stdout(StringIO()) as output:
                CLI["main"]()
                CLI["main"]()
                agent.update(session="another-thread", proof="another-thread")
                with self.assertRaisesRegex(current_iterm.MemberError, "未唯一绑定成员"):
                    CLI["main"]()
            expected = {"member": "crew", "id": "sample"}
            self.assertEqual(list(map(json.loads, output.getvalue().splitlines())), [expected, expected])
            self.assertEqual(logs.getvalue(), f"窗号改绑 {old}→{live}\n")
            self.assertEqual(json.loads(table.read_bytes()), {**roster, "crew": {**crew, "iterm": live}})
            self.assertEqual(table.with_suffix(".json.bak").read_bytes(), original)
            self.assertEqual([p.stem for p in (root / "matters").glob("*.jsonl")], ["crew"])
            self.assertEqual(len((root / "matters" / "crew.jsonl").read_bytes().splitlines()), 1)


class GroupRelease(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.groups = self.root / "lines"
        self.groups.mkdir()
        self.review = self.root / "review.json"
        self.original = b'{ "rows": {}, "lines": {"stock": {"member": "lead"}} }\n'
        self.review.write_bytes(self.original)
        self.roster = {"lead": {"name": "库存舰长", "role": "captain"}}
        (self.root / "fleet-table.json").write_text(json.dumps(self.roster))
        self.raw = dict(gid="one", project="库存注册", next="等召回反馈", status="等人")
        self.rows = [self.raw, dict(gid="two", project="其他注册")]
        self.save()
        board = self.root / "board.json"
        board.write_text(json.dumps(dict(asks_open=[], asks_done=[], alerts=[], groups=[], items=[])))
        self.cli("导入", "--board", board, "--groups", self.groups, "--review", self.review)

    def save(self):
        (self.groups / "stock.json").write_text(json.dumps(dict(items=self.rows)))

    def command(self, *args):
        return [sys.executable, CLI["__file__"], *map(str, args)]

    def cli(self, *args, check=True):
        return subprocess.run(self.command(*args), env=dict(os.environ, FLEET_HOME=str(self.root)),
                              check=check, capture_output=True, text=True)

    def state(self):
        return CLI["matters"].snapshot(self.root, self.roster, 0)

    def test_release_dirty_clean_dirty_and_rereview(self):
        backups = lambda: list(self.root.glob("review.json.*.bak"))
        bad = self.cli("放行", "group/one", "--改", "注册=清点", check=False)
        self.assertNotEqual(bad.returncode, 0)
        self.assertIn("召回", bad.stderr)
        self.assertEqual(self.review.read_bytes(), self.original)
        self.assertFalse(backups())
        inode = self.review.stat().st_ino
        cmd = ("放行", "group/one", "--改", "注册=清点", "--改", "召回=库房")
        reply = self.cli(*cmd).stdout.splitlines()
        self.assertEqual(len(reply), 1)
        self.assertIn("已放行 group/one 库存清点", reply[0])
        self.assertNotEqual(self.review.stat().st_ino, inode)
        self.assertEqual(backups()[0].read_bytes(), self.original)
        self.cli(*cmd)
        self.assertEqual(len(backups()), 1)
        rule = json.loads(self.review.read_text())["rows"]["group/one"]
        self.assertEqual(rule["fingerprint"], CLI["fingerprint"](self.raw))
        self.assertEqual(rule["public"], dict(project="库存清点", status="等人", next="等库房反馈"))
        row = self.state()["lines"][0]["items"][0]
        self.assertEqual(row["title"], rule["public"]["project"])
        self.assertNotIn("reviewPending", row)

        self.raw.update(project="一楼复点", next="今晚完成")
        self.save()
        row = self.state()["lines"][0]["items"][0]
        self.assertEqual((row["title"], row["next"]), ("一楼复点", "今晚完成"))
        self.assertNotIn("reviewPending", row)
        self.raw.update(next="有召回，注册资料单独处理", status="卡住")
        self.save()
        state = self.state()
        row = state["lines"][0]["items"][0]
        self.assertEqual((row["title"], row["next"], row["status"], row["releasedAt"]),
                         ("库存清点", "等库房反馈", "等人", rule["releasedAt"]))
        self.assertTrue(row["reviewPending"])
        self.assertEqual(state["withheldCount"], 1)
        for word in ("一楼复点", "单独处理", "召回", "注册"):
            self.assertNotIn(word, json.dumps(state, ensure_ascii=False))
            self.assertNotIn(word, (self.root / "matters/imported/legacy.json").read_text())
        held, pending = json.loads(self.cli("挡掉", "--json").stdout)
        self.assertEqual(held["id"], "group/two")
        self.assertEqual(pending, dict(id="group/one", line="stock", reviewPending=True, matches=["召回", "注册"]))
        listing = self.cli("挡掉").stdout
        self.assertIn("放过、更新后待再核\ngroup/one\tstock\t召回、注册", listing)
        self.assertNotIn("单独处理", listing)
        excerpt = self.root / "excerpt.json"
        excerpt.write_text(json.dumps(dict(project="重新核对", next="等库房")))
        self.cli("放行", "group/one", "--摘录文件", excerpt)
        self.assertNotIn("待再核", self.cli("挡掉").stdout)
        row = self.state()["lines"][0]["items"][0]
        self.assertEqual(row["title"], "重新核对")
        self.assertNotIn("reviewPending", row)

    def test_concurrent_releases_preserve_both_rules_and_prior_versions(self):
        commands = [self.command("放行", ident, "--改", "注册=库房", "召回=清点") for ident in ("group/one", "group/two")]
        jobs = [subprocess.Popen(cmd, env=dict(os.environ, FLEET_HOME=str(self.root)),
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE) for cmd in commands]
        for job in jobs:
            _, err = job.communicate(timeout=10)
            self.assertEqual(job.returncode, 0, err)
        self.assertEqual(set(json.loads(self.review.read_text())["rows"]), {"group/one", "group/two"})
        backups = [json.loads(p.read_text()) for p in self.root.glob("review.json.*.bak")]
        self.assertEqual(sorted(len(b["rows"]) for b in backups), [0, 1])
        self.assertEqual(self.state()["withheldCount"], 0)

    def test_failed_atomic_replace_keeps_review_and_exact_backup(self):
        with patch("matter_import.os.replace", side_effect=OSError("写入失败")), self.assertRaisesRegex(OSError, "写入失败"):
            CLI["release_group"](self.root, self.roster, "group/two", ["注册=库房"], None)
        self.assertEqual(self.review.read_bytes(), self.original)
        self.assertEqual([p.read_bytes() for p in self.root.glob("*.bak")], [self.original])
        self.assertFalse(list(self.root.rglob(".import-*")))

    def test_excluded_ambiguous_and_bad_excerpts_cannot_release(self):
        file = self.root / "excerpt.json"
        for public in ({"project": ""}, {"project": "召回"}, {"project": "复点", "extra": "无关"}, {"next": "复点"}):
            file.write_text(json.dumps(public))
            self.assertNotEqual(self.cli("放行", "group/one", "--摘录文件", file, check=False).returncode, 0)
        self.rows.append(dict(self.raw))
        self.save()
        file.write_text(json.dumps({"project": "复点"}))
        self.assertNotEqual(self.cli("放行", "group/one", "--摘录文件", file, check=False).returncode, 0)
        (self.groups / "_不用跟.json").write_text(json.dumps(dict(items=[dict(gid="two")])))
        self.assertNotEqual(self.cli("放行", "group/two", "--摘录文件", file, check=False).returncode, 0)
        self.assertEqual(self.review.read_bytes(), self.original)

    def test_explicit_skip_removal_and_summary_only_preserve_privacy(self):
        self.cli("放行", "group/two", "--改", "注册=盘点")
        self.rows[1].update(project="新注册事项")
        self.save()
        review = json.loads(self.review.read_text())
        review["lines"]["stock"]["summaryOnly"] = True
        self.review.write_text(json.dumps(review))
        self.assertEqual(self.state()["lines"][0]["items"], [])
        self.assertIn("放过、更新后待再核", self.cli("挡掉").stdout)
        review["rows"]["group/two"] = {"skip": True}
        self.review.write_text(json.dumps(review))
        self.assertEqual(self.state()["withheldCount"], 2)
        self.assertNotIn("待再核", self.cli("挡掉").stdout)
        self.rows.pop()
        self.save()
        self.assertNotIn("group/two", self.cli("挡掉").stdout)

    def test_answers_command_surfaces_owner_dismissed_question(self):
        folder = self.root / "matters"
        folder.mkdir(exist_ok=True)
        (folder / "lead.jsonl").write_text(
            json.dumps(dict(kind="ask", id="route", title="走哪条？", options=["甲", "乙"]), ensure_ascii=False) + "\n"
        )
        (folder / "owner.jsonl").write_text(
            json.dumps(dict(kind="dismiss", id="lead/route", token="d1", text="负责人关掉了", at="12:10"), ensure_ascii=False) + "\n"
        )
        rows = json.loads(self.cli("answers").stdout)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["id"], "lead/route")
        self.assertEqual(rows[0]["text"], "负责人关掉了")
        self.assertTrue(rows[0]["dismissed"])


class MineAndCloseAsk(unittest.TestCase):
    def test_close_allows_the_callers_own_ask(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "matters"

            def run(argv):
                args = CLI["parser"]().parse_args(argv)
                return CLI["append"](folder, "lead", args, args.command)

            run(["ask", "走哪条", "--id", "route", "--option", "甲", "--option", "乙"])
            run(["alert", "旧提醒还在", "--id", "bell"])
            with self.assertRaisesRegex(ValueError, "本人名下无此事项"):
                run(["update", "route", "--next", "不行"])
            with self.assertRaisesRegex(ValueError, "本人名下无此事项"):
                run(["update", "bell", "--status", "已完"])
            run(["close", "route"])
            self.assertEqual(run(["close", "route"]), "route")
            run(["close", "bell"])
            self.assertEqual(run(["close", "bell"]), "bell")
            with self.assertRaisesRegex(ValueError, "事项已结束"):
                run(["update", "route", "--status", "已完"])
            import matters
            shown = matters.snapshot(root, {}, 1_700_000_000)
            self.assertEqual(shown["questions"], [])
            self.assertEqual(shown["alerts"], [])

    def test_mine_lists_open_work_and_skips_finished_or_answered(self):
        script = Path(__file__).resolve().parents[1] / "fleet-matter.py"
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "matters"
            folder.mkdir()
            lead = [
                dict(kind="item", id="stock", title="核量", status="在跟", next="对账", due="1999-01-02"),
                dict(kind="item", id="old", title="旧事", status="已完"),
                dict(kind="ask", id="route", title="走哪条"),
                dict(kind="ask", id="shut", title="已关的题"),
                dict(kind="close", id="shut"),
                dict(kind="held", id="stock", next="复核"),
            ]
            (folder / "lead.jsonl").write_text(
                "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in lead), encoding="utf-8")
            (folder / "owner.jsonl").write_text(json.dumps(dict(
                kind="answer", id="crew/q", text="甲", at="1999-01-02T07:30:00Z",
                targets={}, token="t1")) + "\n", encoding="utf-8")
            (folder / "crew.jsonl").write_text(
                json.dumps(dict(kind="ask", id="q", title="答过了")) + "\n", encoding="utf-8")
            env = os.environ.copy()
            env["FLEET_HOME"] = str(root)
            env.pop("FLEET_TABLE", None)
            env.pop("TMUX", None)
            env.pop("TMUX_PANE", None)

            def run(argv):
                return subprocess.run(
                    [sys.executable, str(script), *argv], env=env,
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=False)

            listed = run(["mine", "--member", "lead"])
            self.assertEqual(listed.returncode, 0, listed.stderr)
            self.assertEqual(listed.stdout.splitlines(), ["stock｜在跟｜核量｜下一步：复核｜到期：1999-01-02", "route｜待负责人答｜走哪条"])
            empty = run(["mine", "--member", "nobody"])
            self.assertEqual(empty.stdout.strip(), "名下没有没结的事项")
            payload = json.loads(run(["mine", "--member", "lead", "--json"]).stdout)
            self.assertEqual([row["id"] for row in payload], ["stock", "route"])
            self.assertNotIn("next", payload[1])
            self.assertEqual(run(["mine", "--member", "crew"]).stdout.strip(), "名下没有没结的事项")
            refused = run(["mine", "--member", "../lead"])
            self.assertNotEqual(refused.returncode, 0)
            self.assertIn("成员键无效", refused.stderr)
