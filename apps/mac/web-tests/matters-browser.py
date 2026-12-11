"""Run the installed client HTML and matters.js in Chromium, with disposable native receipts."""

import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from urllib.parse import urlparse

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[3]
WEB = ROOT / "apps/mac/Sources/FleetApp/Resources/web"
sys.path.insert(0, str(ROOT / "scripts/fleet-board"))
import matters

ORIGIN = "http://fleet.test"
ROSTER = {"lead": {"name": "库存舰长", "role": "captain"}, "sec": {"name": "书记", "role": "secretary"}}


class MatterPage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.driver = sync_playwright().start()
        cls.browser = cls.driver.chromium.launch()
        cls.addClassCleanup(cls.driver.stop)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        folder = self.root / "matters"
        folder.mkdir()
        rows = [
            dict(
                kind="ask",
                id="count",
                title="先核哪一批？",
                options=["第一批", "第二批"],
                detail="先核一批，再约下一批。",
            ),
            dict(kind="alert", id="time", title="明早复点库存"),
        ]
        (folder / "lead.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
        self.owner = folder / "owner.jsonl"
        self.questions = []
        self.roster = ROSTER
        self.context = self.browser.new_context(viewport={"width": 1100, "height": 760})
        self.addCleanup(self.context.close)
        self.errors = []
        self.context.route("**/*", self.fixture)
        self.context.add_init_script("""window.actions=[]; window.native=[];
          window.webkit={messageHandlers:{fleet:{postMessage(p) {
            window.native.push(p);
            if (['matterAnswer','matterAck','matterDismiss'].includes(p.type)) window.actions.push(p);
          }}}};""")
        self.open()

    def fixture(self, route):
        url = urlparse(route.request.url)
        path = (WEB / url.path.lstrip("/")).resolve()
        if url.hostname != "fleet.test":
            route.abort()
        elif url.path == "/api/board":
            route.fulfill(
                json={
                    "members": [],
                    "questions": self.questions,
                    "crew": [],
                    "matters": matters.snapshot(self.root, self.roster, time.time()),
                }
            )
        elif path.is_file() and WEB in path.parents:
            route.fulfill(path=path)
        else:
            route.fulfill(status=404, body="")

    def open(self):
        self.page = self.context.new_page()
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))
        self.page.goto(ORIGIN + "/client.html")
        self.boot()

    def boot(self):
        self.page.evaluate(
            """members=>{
          Fleet.setMembers(members); Fleet.setLang('zh',true); Fleet.setBoard(location.origin);
        }""",
            [dict(v, key=k) for k, v in self.roster.items()],
        )
        self.main = self.page.locator("#matterPage")
        expect(self.main).to_be_visible()
        self.card = self.main.locator('[data-question="lead/count"]')
        expect(self.card).to_have_count(1)

    def terminal(self, suffix, question):
        return dict(qid="terminal-" + suffix, source="terminal", unanswered=True, asker_key="crew-x", who="舰员甲",
                    question=question, options=["甲", "乙"], tasks=[], answer="", elapsed_seconds=60)

    def tearDown(self):
        self.assertFalse(self.errors, self.errors)

    def button(self, label):
        return self.main.get_by_role("button", name=label, exact=True)

    def action(self):
        return self.page.evaluate("window.actions.at(-1)")

    def record(self, failed=False):
        action = self.action()
        entry = dict(
            kind="answer",
            id=action["id"],
            text=action["text"],
            token="attempt",
            at="12:00",
            targets={"lead": "failed" if failed else "delivered", "sec": "delivered"},
        )
        with self.owner.open("a") as f:
            print(json.dumps(entry), file=f)
        self.page.evaluate("FleetClient.matterChanged({id:'lead/count',note:'',busy:false})")

    def test_before_answer_shows_details_options_and_owner_count(self):
        expect(self.page.locator(".is-owner")).to_contain_text("1 题等你定")
        self.card.get_by_text("展开详情", exact=True).click()
        expect(self.card.get_by_text("先核一批，再约下一批。")).to_be_visible()
        expect(self.button("第一批")).to_be_enabled()
        self.assertEqual(self.page.evaluate("window.actions.length"), 0)

    def test_withheld_note_tracks_current_items_and_owner_language(self):
        section = self.main.locator("section").filter(has=self.page.get_by_role("heading", name="各线手上的事"))
        note = section.locator("p.matter-meta").last
        chinese = "另有 1 件质量和注册类的事不在这里显示，见书记的飞书日结"
        expect(self.main.get_by_text(chinese)).to_have_count(0)
        journal = self.root / "matters" / "sec.jsonl"
        journal.write_text(json.dumps(dict(id="private", kind="item", title="召回办理")) + "\n")
        self.page.evaluate("Fleet.refreshBoard()")
        expect(note).to_have_text(chinese)
        expect(self.main.get_by_text("召回办理")).to_have_count(0)
        self.page.evaluate("Fleet.setLang('en',true)")
        english = "For 1 other quality and registration matter, see the secretary’s daily Feishu report."
        expect(self.main.get_by_text(english, exact=True)).to_be_visible()
        journal.unlink()
        self.page.evaluate("Fleet.refreshBoard()")
        expect(self.main.get_by_text(english, exact=True)).to_have_count(0)

    def test_answer_records_the_selected_option_and_both_receipts(self):
        self.button("第二批").click()
        self.assertEqual((self.action()["text"], self.action()["member"]), ("第二批", "lead"))
        self.record()
        expect(self.card).to_contain_text("已答：第二批")
        expect(self.card.get_by_text("已送到 · 库存舰长", exact=False)).to_be_visible()
        expect(self.card).to_contain_text("已送到 · 书记")
        expect(self.button("第二批")).to_have_count(0)

    def test_retry_reuses_saved_answer_and_revision(self):
        self.button("第一批").click()
        first = self.action()
        self.record(failed=True)
        expect(self.card).to_contain_text("没送到 · 库存舰长")
        self.button("重送").click()
        retry = self.action()
        self.assertTrue(retry["retry"])
        self.assertEqual(
            (retry["previous"], retry["text"], retry["message"]),
            ("attempt", first["text"], first["message"]),
        )

    def test_free_text_is_a_complete_answer(self):
        self.card.get_by_text("自己写一句", exact=True).click()
        self.card.get_by_placeholder("写下你的答案").fill("先核下午到的")
        self.button("发送答案").click()
        self.assertEqual(self.action()["text"], "先核下午到的")
        self.record()
        expect(self.card).to_contain_text("已答：先核下午到的")

    def test_acknowledged_reminder_stays_closed(self):
        self.button("知道了").click()
        action = self.action()
        self.assertEqual(action, dict(type="matterAck", id="lead/time"))
        self.owner.write_text(json.dumps(dict(kind="ack", id=action["id"])) + "\n")
        self.page.evaluate("Fleet.refreshBoard()")
        expect(self.button("知道了")).to_have_count(0)
        self.page.close()
        self.open()
        expect(self.main).to_contain_text("提醒已看完")

    def test_dismissed_terminal_question_stays_hidden_and_new_questions_still_show(self):
        self.page.close()
        self.roster = {**ROSTER, "crew-x": {"name": "舰员甲", "role": "crew"}}
        first = self.terminal("0123456789abcdef0123456789abcdef", "走哪条路？")
        self.questions = [first]
        self.open()
        card = self.main.locator('[data-question="' + first["qid"] + '"]')
        expect(card).to_be_visible()
        expect(card).to_contain_text("舰员甲 · 终端里问的")
        expect(self.page.locator(".is-owner")).to_contain_text("2 题等你定")
        sent = self.page.evaluate("window.native.length")
        card.get_by_role("button", name="不用答了", exact=True).click()
        expect(card).to_have_count(0)
        expect(self.page.locator(".is-owner")).to_contain_text("1 题等你定")
        self.assertEqual(self.page.evaluate("window.native.length"), sent)
        self.page.reload()
        self.boot()
        expect(card).to_have_count(0)
        expect(self.page.locator(".is-owner")).to_contain_text("1 题等你定")
        second = self.terminal("fedcba9876543210fedcba9876543210", "下一单走哪条？")
        self.questions = [first, second]
        self.page.evaluate("Fleet.refreshBoard()")
        new_card = self.main.locator('[data-question="' + second["qid"] + '"]')
        expect(new_card).to_be_visible()
        expect(new_card).to_contain_text("下一单走哪条？")
        expect(card).to_have_count(0)
        expect(self.page.locator(".is-owner")).to_contain_text("2 题等你定")
        self.page.evaluate("Fleet.setLang('en', true)")
        expect(new_card.get_by_role("button", name="Dismiss", exact=True)).to_be_visible()
        expect(new_card.get_by_role("button", name="View terminal", exact=True)).to_be_visible()
        self.assertEqual(self.page.evaluate(
            "window.native.filter(p => ['openTerminal','say','matterAnswer'].includes(p.type)).length"), 0)

    def test_reopen_recovers_answer_without_sending_again(self):
        self.button("第一批").click()
        self.record()
        expect(self.card).to_contain_text("已答：第一批")
        self.page.close()
        self.open()
        expect(self.card.get_by_text("已答：第一批", exact=False)).to_be_visible()
        expect(self.page.locator(".is-owner")).not_to_contain_text("1 题等你定")
        self.assertEqual(self.page.evaluate("window.actions.length"), 0)

    def test_dismiss_matter_reports_failure_and_closes_when_persisted(self):
        snap = matters.snapshot(self.root, self.roster, time.time())
        self.questions = [matters.island(q) for q in snap["questions"] if not q.get("answer")]
        self.page.evaluate("Fleet.refreshBoard()")
        self.page.evaluate("FleetClient.openMember({key:'sec',name:'书记'})")
        self.page.locator('#pulse [data-jump="asking"]').click()
        expect(self.main).to_be_visible()
        self.card.get_by_role("button", name="不用答了", exact=True).click()
        self.assertEqual(self.action(), dict(type="matterDismiss", id="lead/count", previous=""))
        self.page.evaluate("FleetClient.matterChanged({id:'lead/count',note:'没关上，请再试',busy:false})")
        expect(self.page.locator("#matterNotice")).to_have_text("没关上，请再试")
        expect(self.card.get_by_role("button", name="第一批", exact=True)).to_be_visible()
        with self.owner.open("a") as f:
            print(json.dumps(dict(kind="dismiss", id="lead/count", token="d1", text="负责人关掉了", at="12:05")), file=f)
        self.questions = []
        self.page.evaluate("FleetClient.matterChanged({id:'lead/count',note:'',busy:false})")
        expect(self.page.locator("#matterNotice")).to_be_hidden()
        expect(self.page.locator(".is-owner")).not_to_contain_text("1 题等你定")
        expect(self.card).to_contain_text("负责人关掉了")
        self.page.evaluate("Fleet.setLang('en', true)")
        expect(self.card).to_contain_text("Closed by owner")


if __name__ == "__main__":
    unittest.main()
