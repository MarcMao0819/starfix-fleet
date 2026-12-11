"""「我要补充」不能吃掉输入框里打了一半的字：点下去字还在，发完、取消、切成员回来都还在。"""
import importlib.util
from pathlib import Path
import unittest

from playwright.sync_api import expect, sync_playwright

spec = importlib.util.spec_from_file_location("drafts", Path(__file__).with_name("drafts-browser.py"))
drafts = importlib.util.module_from_spec(spec)
spec.loader.exec_module(drafts)

DRAFT_B = "还没发出去的半句话"
DRAFT_A = "甲那边打了一半的安排"
NOTE = "补充：今晚九点前给你回话"
NAMES = {"a": "观测员甲", "b": "记录员乙"}
QUESTION_B = {"id": "check", "title": "核对观测记录", "member": "b", "who": NAMES["b"],
              "askedAt": "11:46", "choices": [{"value": "done", "title": "完成"}]}
QUESTION_A = {"id": "plan", "title": "安排今晚观测", "member": "a", "who": NAMES["a"],
              "askedAt": "11:50", "choices": [{"value": "ok", "title": "可以"}]}


class SupplementDraft(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        driver = sync_playwright().start()
        cls.addClassCleanup(driver.stop)
        cls.browser = driver.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        context = self.browser.new_context()
        self.context = context
        self.addCleanup(context.close)
        context.route("**/*", drafts.fixture)
        context.add_init_script("""window.posted=[];
            window.webkit={messageHandlers:{fleet:{postMessage: message=>posted.push(message)}}};""")
        self.page = context.new_page()
        self.page.goto(drafts.ORIGIN + "/client.html")
        self.page.evaluate("rows=>Fleet.setMembers(rows)", drafts.ROSTER)
        self.page.evaluate("""FleetModules.composerOnDesktop=()=>true;
            FleetModules.dockPopup=kind=>kind==='members'?null:window.open('','_blank')""")
        self.box = self.page.locator("#memberInput")
        self.bar = self.page.locator(".supplement-ref")
        self.send = self.page.locator("#memberSend")
        self.open("b", DRAFT_B)

    def open(self, key, text=None):
        self.page.evaluate("member=>FleetClient.openMember(member)", {"key": key, "name": NAMES[key]})
        if text is not None:
            self.box.fill(text)

    def says(self):
        return self.page.evaluate("posted.filter(m=>m.type==='say')")

    def question_card(self, question):
        """打开答题卡（弹窗只开一次，之后复用），返回这道题的卡片。"""
        self.page.evaluate("row=>FleetClient.dockQuestionRows([row])", question)
        self.page.evaluate("FleetClient.dockAction({action:'questions'})")
        # 页面加载后本来就有一个空的 about:blank（气泡用），按卡片认弹窗。
        for candidate in self.context.pages:
            if candidate is self.page:
                continue
            card = candidate.locator(f"[data-question={question['id']}]")
            if card.count():
                return card
        raise AssertionError("答题卡弹窗里没有这道题")

    def add_note(self, question=QUESTION_B):
        self.question_card(question).get_by_role("button", name="我要补充").click()

    def test_add_note_keeps_half_typed_text_before_and_after_sending(self):
        self.add_note()
        expect(self.box).to_have_value(DRAFT_B)
        expect(self.bar).to_be_visible()
        expect(self.bar).to_contain_text("补充给 " + NAMES["b"])
        expect(self.bar).to_contain_text(QUESTION_B["title"])
        end = len(DRAFT_B)
        assert self.box.evaluate("e => [e.selectionStart, e.selectionEnd]") == [end, end]
        # 原来那句话不是补充：没写补充之前发送键不亮。
        expect(self.send).to_be_disabled()
        self.box.press_sequentially(NOTE)
        expect(self.send).to_be_enabled()
        self.box.press("Enter")
        sent = self.says()[-1]
        assert sent["questionID"] == QUESTION_B["id"] and sent["answerText"] == NOTE
        assert sent["text"] == "关于你提的『核对观测记录』（check）：" + NOTE
        self.page.evaluate("id=>Fleet.deliveryResult(id,'delivered')", sent["id"])
        expect(self.box).to_have_value(DRAFT_B)
        expect(self.bar).to_be_hidden()
        expect(self.send).to_be_enabled()
        assert self.box.evaluate("e => e.readOnly") is False

    def test_cancelling_add_note_keeps_half_typed_text(self):
        self.add_note()
        self.box.press_sequentially(NOTE)
        self.bar.locator("button").click()
        expect(self.box).to_have_value(DRAFT_B)
        expect(self.bar).to_be_hidden()
        assert self.says() == []
        # 取消以后回车就是普通发话，发出去的只有原来那句话。
        self.box.press("Enter")
        sent = self.says()[-1]
        assert "questionID" not in sent and sent["text"] == DRAFT_B

    def test_each_member_keeps_their_own_draft_across_switches(self):
        self.open("a", DRAFT_A)
        self.open("b")
        expect(self.box).to_have_value(DRAFT_B)
        self.add_note()
        self.box.press_sequentially(NOTE)
        self.open("a")
        expect(self.box).to_have_value(DRAFT_A)
        expect(self.bar).to_be_hidden()
        self.open("b")
        expect(self.box).to_have_value(DRAFT_B)
        assert self.says() == []
        # 切走时搁下的补充，再点同一道题的「我要补充」接在原来的字后面。
        self.add_note()
        expect(self.box).to_have_value(DRAFT_B + NOTE)
        assert self.box.evaluate("e => [e.selectionStart, e.selectionEnd]") == [len(DRAFT_B + NOTE)] * 2

    def test_late_failure_while_writing_a_note_keeps_note_and_draft_apart(self):
        # 先普通发一句（回执没到），再写新的半句话、进补充；这时旧的那句失败回来了。
        self.box.press("Enter")
        first = self.says()[-1]
        assert first["text"] == DRAFT_B and "questionID" not in first
        expect(self.box).to_have_value("")
        second = "第二句还没发的话"
        self.box.fill(second)
        self.add_note()
        self.box.press_sequentially(NOTE)
        self.page.evaluate("id=>Fleet.deliveryResult(id,'busy')", first["id"])
        expect(self.box).to_have_value(second + NOTE)
        expect(self.bar).to_be_visible()
        # 取消补充以后，退回的那句接在当前草稿后面；补充没有混进草稿。
        self.bar.locator("button").click()
        expect(self.box).to_have_value(second + "\n" + DRAFT_B)
        expect(self.page.locator("#memberNote")).to_contain_text("没送到")
        assert len(self.says()) == 1

    def test_answering_and_a_question_from_another_member_keep_both_drafts(self):
        self.open("a", DRAFT_A)
        self.open("b")
        expect(self.box).to_have_value(DRAFT_B)
        # 答完题（点选项）不碰输入框。
        self.question_card(QUESTION_B).get_by_role("button", name="完成").click()
        answer = self.page.evaluate("posted.filter(m=>m.type==='dockAnswer').at(-1)")
        self.page.evaluate("id=>FleetClient.dockAnswerResult({id, ok:true})", answer["qid"])
        self.page.evaluate("FleetClient.dockQuestionRows([])")
        expect(self.box).to_have_value(DRAFT_B)
        # 题是甲提的：切到甲去补充，甲自己的字留着，乙的字也留着。
        self.add_note(QUESTION_A)
        expect(self.box).to_have_value(DRAFT_A)
        expect(self.bar).to_contain_text("补充给 " + NAMES["a"])
        self.box.press_sequentially(NOTE)
        self.box.press("Enter")
        sent = self.says()[-1]
        assert sent["to"] == "a" and sent["answerText"] == NOTE
        self.page.evaluate("id=>Fleet.deliveryResult(id,'delivered')", sent["id"])
        # 发完回到原来所在的乙；两个人的字各归各。
        expect(self.bar).to_be_hidden()
        expect(self.box).to_have_value(DRAFT_B)
        self.open("a")
        expect(self.box).to_have_value(DRAFT_A)

    def test_supplement_save_failure_reports_and_keeps_note(self):
        self.add_note()
        self.box.press_sequentially(NOTE)
        self.box.press("Enter")
        sent = self.says()[-1]
        self.page.evaluate("id=>Fleet.deliveryResult(id,'answer-save-failed')", sent["id"])
        expect(self.bar).to_be_visible()
        expect(self.box).to_have_value(DRAFT_B + NOTE)
        assert self.box.evaluate("e => e.readOnly") is False
        expect(self.page.locator("#memberNote")).to_have_text("没答上，请再试")


if __name__ == "__main__":
    unittest.main()
