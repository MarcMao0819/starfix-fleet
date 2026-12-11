import json
from datetime import date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import matters


class MatterState(unittest.TestCase):
    def test_empty_read_does_not_create_storage(self):
        with TemporaryDirectory() as tmp:
            self.assertFalse(matters.snapshot(tmp, {}, 0)["questions"])
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_questions_survive_midnight_and_partial_delivery(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "matters"
            folder.mkdir()
            (folder / "lead.jsonl").write_text('{"kind":"ask","id":"plan","title":"先做哪项？"}\n')
            journal = folder / "owner.jsonl"
            history = [
                dict(
                    kind="answer",
                    id="lead/plan",
                    text="先核数量",
                    at="12:00",
                    token="first",
                    targets={"lead": "unconfirmed", "sec": "unconfirmed"},
                ),
                dict(kind="receipt", id="lead/plan", token="first", target="lead", status="delivered"),
            ]
            journal.write_text("".join(json.dumps(r) + "\n" for r in history))
            for now in (0, 86400):
                (q,) = matters.snapshot(root, {}, now)["questions"]
                self.assertEqual(q["member"], "lead")
                self.assertEqual(q["answer"]["targets"], {"lead": "delivered", "sec": "unconfirmed"})
            history += [
                dict(
                    kind="answer",
                    id="lead/plan",
                    text="先核数量",
                    at="12:02",
                    token="next",
                    targets={"lead": "delivered", "sec": "unconfirmed"},
                ),
                dict(kind="receipt", id="lead/plan", token="first", target="sec", status="failed"),
                dict(kind="receipt", id="lead/plan", token="next", target="sec", status="delivered"),
            ]
            journal.write_text("".join(json.dumps(r) + "\n" for r in history))
            self.assertEqual(
                matters.snapshot(root, {}, 86400)["questions"][0]["answer"]["targets"]["sec"], "delivered"
            )

    def test_filed_copy_counts_as_complete_when_changing_an_answer(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            def answer(token, text):
                return dict(kind="answer", id="stock", at="10:00", text=text, token=token,
                            targets={"lead": "delivered", "@secretary-file": "unconfirmed"})
            def filed(token):
                return dict(kind="receipt", id="stock", token=token, target="@secretary-file", status="filed")
            rows = [answer("first", "一批"), filed("first"), answer("next", "两批")]
            journal = folder / "owner.jsonl"
            journal.write_text("".join(json.dumps(row) + "\n" for row in rows))
            answers, _ = matters.owner_state(folder)
            self.assertEqual(answers["stock"]["previous"]["text"], "一批")
            with journal.open("a") as handle:
                handle.write(json.dumps(filed("next")) + "\n")
            answers, _ = matters.owner_state(folder)
            self.assertEqual(answers["stock"]["targets"]["@secretary-file"], "filed")
            self.assertNotIn("previous", answers["stock"])

    def test_acknowledged_and_expired_alerts_disappear(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp) / "matters"
            folder.mkdir()
            rows = [
                dict(id="short", kind="alert", title="限时", expires=100),
                dict(id="notice", kind="alert", title="提醒"),
            ]
            (folder / "lead.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
            self.assertEqual(len(matters.snapshot(tmp, {}, 99)["alerts"]), 2)
            (folder / "owner.jsonl").write_text('{"kind":"ack","id":"lead/notice"}\n')
            self.assertEqual(matters.snapshot(tmp, {}, 100)["alerts"], [])

    def test_daily_questions_share_history_across_report_days(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "reports").mkdir()
            data = dict(asks=[dict(id="quantity", question="要几份？", options=["一份"], member="lead")])
            for day in (date.fromordinal(730000), date.fromordinal(730001)):
                (root / "reports" / (str(day) + ".json")).write_text(json.dumps(data))
            log = dict(
                ts=str(datetime.now()),
                text=f"【负责人答 日报 {date.fromordinal(730000)}】要几份？ → 一份",
                **{"from": "负责人"},
            )
            (root / "owner-chat.jsonl").write_text(json.dumps(log) + "\n")
            (q,) = matters.snapshot(tmp, {"lead": {"name": "舰长"}, "sec": {"role": "secretary"}}, 0)[
                "questions"
            ]
            self.assertEqual((q["member"], len(q["reports"]), q["answer"]["text"]), ("lead", 2, "一份"))


class LegacyMigration(unittest.TestCase):
    def test_repeated_import_updates_deletion_and_exclusions(self):
        from matter_import import migrate

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            groups = root / "source"
            groups.mkdir()
            group_file = groups / "shop.json"
            kept = dict(project="核对库存", role="仓管", next="等复点", status="等人", due="")
            private = dict(project="补材料", role="注册", status="在跟")
            sample = dict(captain="库存舰长", items=[kept, private])
            group_file.write_text(json.dumps(sample))
            board = dict(asks_open=[], asks_done=[], groups=[], alerts=[], items=[])
            roster = {"lead": {"role": "captain", "name": "库存舰长"}}
            result = migrate(root, board, groups, {}, roster)
            self.assertEqual(result["groupItems"], 1)
            self.assertEqual(len(result["skipped"]), 1)
            store = root / "matters/imported/legacy.json"
            before = store.stat().st_mtime_ns
            migrate(root, board, groups, {}, roster)
            self.assertEqual(before, store.stat().st_mtime_ns)
            self.assertNotIn("注册", store.read_text())
            sample["items"][0]["status"] = "卡住"
            group_file.write_text(json.dumps(sample))
            (line,) = matters.snapshot(root, roster, 0)["lines"]
            self.assertEqual((line["member"], line["active"], line["blocked"]), ("lead", 1, 1))
            gid = line["items"][0]["id"].split("/")[1]
            (groups / "_不用跟.json").write_text(json.dumps(dict(items=[dict(gid=gid)])))
            self.assertFalse(matters.snapshot(root, roster, 0)["lines"][0]["items"])

    def test_only_unique_captains_receive_line_details(self):
        from matter_import import migrate

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            roster = {
                "one": {"name": "库存", "role": "captain"},
                "two": {"name": "采购", "role": "captain"},
                "three": {"name": "采购", "role": "captain"},
                "crew": {"name": "质检", "role": "crew"},
            }
            names = {"stock": "库存", "buy": "采购", "quality": "质检", "gone": "库存"}
            board = dict(asks_open=[], asks_done=[], alerts=[], items=[],
                         group_caps=[dict(key=k, name=n) for k, n in names.items()],
                         groups=[dict(gid=k, cap=k, project="详情" + k, status="等人") for k in names])
            review = {"lines": {"gone": {"member": "one", "summaryOnly": True},
                                "quality": {"member": "crew"}}}
            result = migrate(root, board, None, review, roster)
            self.assertEqual(set(result["summaryOnly"]), {"buy", "quality", "gone"})
            lines = {g["id"]: g for g in matters.snapshot(root, roster, 0)["lines"]}
            self.assertEqual(lines["stock"]["items"][0]["member"], "one")
            persisted = (root / "matters/imported/legacy.json").read_text()
            for k in result["summaryOnly"]:
                self.assertEqual((lines[k]["member"], lines[k]["total"], lines[k]["waiting"], lines[k]["items"]),
                                 ("", 1, 1, []))
                self.assertNotIn("详情" + k, persisted)

    def test_old_terminal_identifies_renamed_captain(self):
        from matter_import import line_captain

        old = {"line": {"iterm": "tab", "session": "prior"}}
        roster = {"lead": {"role": "captain", "name": "新名称", "iterm": "tab"}}
        self.assertEqual(line_captain("line", "原名称", {}, roster, old), "lead")
        roster["other"] = {"role": "captain", "agent_session": "prior"}
        self.assertEqual(line_captain("line", "原名称", {}, roster, old), "")

    def test_review_is_invalid_after_change_and_does_not_store_original(self):
        from matter_import import fingerprint, migrate

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            row = dict(qid="q", question="流程讨论，举例提及召回", options=[])
            board = dict(asks_open=[row], asks_done=[], groups=[], alerts=[], items=[])
            review = dict(
                rows={"legacy/q": dict(fingerprint=fingerprint(row), public=dict(question="按哪套流程？"))}
            )
            migrate(root, board, None, review, {})
            (q,) = matters.snapshot(root, {}, 0)["questions"]
            self.assertEqual(q["title"], "按哪套流程？")
            row["question"] = "改过的文本"
            result = migrate(root, board, None, review, {})
            self.assertEqual(result["skipped"], [])
            self.assertEqual(matters.snapshot(root, {}, 0)["questions"][0]["title"], "改过的文本")
            row["question"] = "新原文写有召回"
            result = migrate(root, board, None, review, {})
            self.assertEqual(result["skipped"], [["书记", "legacy/q"]])
            self.assertEqual(matters.snapshot(root, {}, 0)["questions"], [])

    def test_live_sources_review_expiry_and_withheld_dates(self):
        from matter_import import fingerprint, migrate

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "board.json"
            group_dir = root / "groups"
            group_dir.mkdir()
            group = group_dir / "line.json"
            raw = dict(gid="one", project="注册核对", next="见原单", status="在跟")
            review = {"rows": {"group/one": {"fingerprint": fingerprint(raw), "public": {"project": "摘录"}}}}
            review_file = root / "review.json"
            review_file.write_text(json.dumps(review))
            board = dict(groups=[], asks_open=[], asks_done=[], alerts=[], items=[dict(id="two", text="召回")])
            source.write_text(json.dumps(board))
            group.write_text(json.dumps(dict(captain="舰长", items=[raw])))
            roster = {"lead": {"name": "舰长", "role": "captain"}}
            migrate(root, board, group_dir, review, roster, source, review_file)

            def state():
                return matters.snapshot(root, roster, 0)

            folder = root / "matters"
            self.assertEqual(state()["lines"][0]["items"][0]["title"], "摘录")
            self.assertEqual(state()["withheldCount"], 1)
            first_time = matters.source_records(folder, roster)[1]["secretary/two"]["at"]
            raw.update(project="已改成盘点", internal="仅内部使用")
            group.write_text(json.dumps(dict(captain="舰长", items=[raw])))
            self.assertEqual(state()["lines"][0]["items"][0]["title"], "已改成盘点")
            self.assertNotIn("internal", json.dumps(state()))
            raw.update(internal="注册", next="未核实的新安排")
            group.write_text(json.dumps(dict(captain="舰长", items=[raw])))
            line = state()["lines"][0]
            self.assertEqual(line["items"][0]["title"], "摘录")
            self.assertTrue(line["items"][0]["reviewPending"])
            self.assertFalse(line["items"][0]["releasedAt"])
            self.assertNotIn("未核实", json.dumps(state(), ensure_ascii=False))
            self.assertEqual(state()["withheldCount"], 1)
            self.assertEqual(matters.source_records(folder, roster)[1]["secretary/two"]["at"], first_time)
            board["items"] = []
            source.write_text(json.dumps(board))
            self.assertEqual(state()["withheldCount"], 0)
            review["rows"]["group/one"] = dict(fingerprint=fingerprint(raw), public=dict(project="重新核对"))
            review_file.write_text(json.dumps(review))
            self.assertEqual(state()["withheldCount"], 0)
            self.assertEqual(state()["lines"][0]["items"][0]["title"], "重新核对")
            raw.update(next="继续注册")
            group.write_text(json.dumps(dict(captain="舰长", items=[raw])))
            self.assertTrue(state()["lines"][0]["items"][0]["reviewPending"])
            self.assertEqual(state()["withheldCount"], 0)
            (group_dir / "_不用跟.json").write_text('{"items":[{"gid":"one"}]}')
            self.assertEqual(state()["withheldCount"], 0)
            self.assertFalse(matters.source_records(folder, roster)[1])

    def test_upgrade_uses_unique_reviewed_source_and_follows_later_decisions(self):
        from matter_import import fingerprint, migrate

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            directory = root / "lines" / "群线"
            directory.mkdir(parents=True)
            raw = dict(gid="one", project="注册核对", status="在跟")
            (directory / "work.json").write_text(json.dumps(dict(items=[raw])))
            board = dict(groups=[], asks_open=[], asks_done=[], alerts=[], items=[])
            review = {"rows": {"group/one": {"fingerprint": fingerprint(raw), "public": {"project": "摘录"}}}}
            migrate(root, board, directory, review, {})
            path = root / "matters/imported/legacy.json"
            old = json.loads(path.read_text())
            for key in ("boardPath", "reviewPath", "blockedSince"):
                old.pop(key)
            path.write_text(json.dumps(old))
            source = root / "team" / "matters-import"
            source.mkdir(parents=True)
            (source / "board.json").write_text(json.dumps(board))
            rules = source / "事项导入核对.json"
            rules.write_text(json.dumps(review))
            self.assertEqual(matters.snapshot(root, {}, 0)["withheldCount"], 0)
            self.assertEqual(json.loads(path.read_text())["reviewPath"], str(rules))
            review["rows"]["group/one"] = {"skip": True}
            rules.write_text(json.dumps(review))
            self.assertEqual(matters.snapshot(root, {}, 0)["withheldCount"], 1)

    def test_report_reference_and_old_board_share_one_question(self):
        from matter_import import migrate

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "reports").mkdir()
            day = str(date.today())
            (root / "reports" / (day + ".json")).write_text(
                json.dumps(dict(asks=[dict(id="qabc", question="选哪天？", **{"from": "书记 · 只看不答"})]))
            )
            board = dict(
                asks_open=[dict(qid="QABC", question="选哪天？", options=["明天"])],
                asks_done=[],
                groups=[],
                alerts=[],
                items=[],
            )
            migrate(root, board, None, {}, {})
            state = matters.snapshot(root, {}, 0)
            (q,) = state["questions"]
            self.assertEqual((q["id"], q["reports"]), ("legacy/QABC", [[day, "qabc"]]))
            self.assertEqual(state["reportNotes"], [])

    def test_dismissed_question_folds_as_closed_and_can_be_reanswered(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "matters"
            folder.mkdir()
            (folder / "lead.jsonl").write_text('{"kind":"ask","id":"route","title":"先走哪条？","options":["甲","乙"]}\n')
            journal = folder / "owner.jsonl"
            dismiss = dict(kind="dismiss", id="lead/route", token="d1", text="负责人关掉了", at="12:00")
            journal.write_text(json.dumps(dismiss, ensure_ascii=False) + "\n")
            (q,) = matters.snapshot(root, {"lead": {"name": "舰长"}}, 0)["questions"]
            self.assertTrue(q["answer"]["dismissed"])
            self.assertEqual(q["answer"]["text"], "负责人关掉了")
            self.assertEqual(q["answer"]["targets"], {})
            follow = dict(kind="answer", id="lead/route", token="a1", text="甲", at="12:05", targets={"lead": "delivered"})
            with journal.open("a") as f:
                f.write(json.dumps(follow, ensure_ascii=False) + "\n")
            (reanswered,) = matters.snapshot(root, {"lead": {"name": "舰长"}}, 0)["questions"]
            self.assertEqual(reanswered["answer"]["text"], "甲")
            self.assertNotIn("dismissed", reanswered["answer"])
            self.assertNotIn("previous", reanswered["answer"])
