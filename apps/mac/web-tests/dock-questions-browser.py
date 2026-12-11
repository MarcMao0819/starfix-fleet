"""Read-only targets through the three composer entry points, using the shipped client."""
import importlib.util
from pathlib import Path
import unittest

from playwright.sync_api import expect, sync_playwright

spec = importlib.util.spec_from_file_location("drafts", Path(__file__).with_name("drafts-browser.py"))
drafts = importlib.util.module_from_spec(spec)
spec.loader.exec_module(drafts)

REASON = "Cursor 桌面版只读，不能发话"
CURSOR = {"key": "reader", "name": "只读舰长", "role": "captain", "backend": "cursor-desktop",
          "execution_location": "local"}


class ReadOnlyComposer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        driver = sync_playwright().start()
        cls.addClassCleanup(driver.stop)
        cls.browser = driver.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        context = self.browser.new_context()
        self.addCleanup(context.close)
        context.route("**/*", drafts.fixture)
        context.add_init_script("""window.posted=[];
            window.webkit={messageHandlers:{fleet:{postMessage: message=>posted.push(message)}}};""")
        self.page = context.new_page()
        self.page.goto(drafts.ORIGIN + "/client.html")
        self.page.evaluate("rows=>Fleet.setMembers(rows)", [*drafts.ROSTER, CURSOR])
        self.input = self.page.locator("#memberInput")
        self.page.evaluate("FleetClient.openMember({key:'b',name:'记录员乙'})")
        self.input.fill("原收件人的草稿")
        self.page.locator("#memberFile").set_input_files(drafts.FILE)
        self.page.wait_for_function("posted.some(m=>m.type==='saveAttachment')")
        self.page.evaluate("""FleetClient.attachmentSaved({id:posted.find(m=>m.type==='saveAttachment').id,
            path:'/demo/original.txt'})""")
        self.page.evaluate("""FleetModules.composerOnDesktop=()=>true;
            FleetModules.dockPopup=kind=>kind==='members'?null:window.open('','_blank')""")

    def tearDown(self):
        self.assertEqual(self.page.evaluate("posted.filter(m=>m.type==='say')"), [])

    def expect_original(self):
        expect(self.input).to_have_value("原收件人的草稿")
        expect(self.page.locator("#memberComposer .attach-chip")).to_contain_text(drafts.FILE["name"])

    def test_regular_send_to_cursor_preserves_drafts(self):
        self.page.evaluate("FleetClient.openMember({key:'reader',name:'只读舰长'})")
        expect(self.page.locator("#memberComposer")).to_be_hidden()
        self.input.evaluate("""input=>{input.value='未发出的旧草稿';input.dispatchEvent(new Event('input'));
            input.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true,cancelable:true}))}""")
        expect(self.input).to_have_value("未发出的旧草稿")
        expect(self.page.locator("#memberNote")).to_have_text(REASON)
        self.page.evaluate("FleetClient.openMember({key:'b',name:'记录员乙'})")
        self.expect_original()

    def test_avatar_redirect_checks_cursor_before_consuming_source(self):
        self.page.evaluate("FleetClient.dockAction({action:'pick',key:'reader'})")
        expect(self.page.locator("#memberNote")).to_have_text(REASON)
        self.assertEqual(self.page.evaluate("posted.filter(m=>m.type==='memberOpened').at(-1).key"), "b")
        self.expect_original()

    def test_last_answer_closes_the_question_list_after_confirmation(self):
        self.page.evaluate("""FleetClient.dockQuestionRows([{id:'last',title:'核对记录',member:'b',
            who:'记录员乙',askedAt:'11:46',choices:[{value:'done',title:'完成'}]}])""")
        with self.page.expect_popup() as opened:
            self.page.evaluate("FleetClient.dockAction({action:'questions'})")
        opened.value.get_by_role("button", name="完成").click()
        self.assertEqual(self.page.evaluate("posted.filter(m=>m.type==='dockAnswer').at(-1).qid"), "last")
        self.page.evaluate("FleetClient.dockQuestionRows([])")
        expect(opened.value.locator("[data-question=last]")).to_be_visible()
        self.page.evaluate("FleetClient.dockAnswerResult({id:'last',ok:true}); FleetClient.dockQuestionRows([])")
        self.assertEqual(self.page.evaluate("posted.filter(m=>m.command==='dockRail' && m.mode).at(-1).mode"), "hidden")

    def test_cursor_question_supplement_is_disabled_with_reason(self):
        self.page.evaluate("""FleetClient.dockQuestionRows([{id:'review',title:'核对记录',member:'reader',
            who:'只读舰长',unavailable:'',choices:[{value:'first',title:'继续'}]}])""")
        with self.page.expect_popup() as opened:
            self.page.evaluate("FleetClient.dockAction({action:'questions'})")
        card = opened.value.locator("[data-question=review]")
        expect(card.get_by_role("button", name="我要补充")).to_be_disabled()
        expect(card).to_contain_text(REASON)
        card.locator(".supplement").evaluate("button=>button.click()")
        expect(card.get_by_role("button", name="继续")).to_be_enabled()
        self.assertEqual(self.page.evaluate("posted.filter(m=>m.type==='memberOpened').at(-1).key"), "b")
        self.expect_original()

    def test_dock_dismiss_works_even_when_unavailable_and_failure_reopens_notice(self):
        self.page.evaluate("""FleetClient.dockQuestionRows([{id:'matter:lead/q1',title:'先走哪一步？',member:'reader',
            who:'只读舰长',unavailable:'提题人的会话已关闭',choices:[{value:'a',title:'先做甲'}]}])""")
        with self.page.expect_popup() as opened:
            self.page.evaluate("FleetClient.dockAction({action:'openQuestions'})")
        card = opened.value.locator('[data-question="matter:lead/q1"]')
        dismiss = card.get_by_role("button", name="不用答了", exact=True)
        expect(dismiss).to_be_enabled()
        dismiss.click()
        self.assertEqual(self.page.evaluate("posted.filter(m=>m.type==='dockDismiss').at(-1)"),
                         {"type": "dockDismiss", "qid": "matter:lead/q1"})
        self.page.evaluate("FleetClient.dockAction({action:'dismiss'})")
        self.page.evaluate("FleetClient.dockAnswerResult({id:'matter:lead/q1',ok:false,cancelled:false,note:'没关上，请再试'})")
        expect(opened.value.locator(".dock-question-list")).to_contain_text("没关上，请再试")
        self.page.evaluate("FleetClient.dockAnswerResult({id:'matter:lead/q1',ok:true,note:'已关掉「先走哪一步？」'}); FleetClient.dockQuestionRows([])")
        self.assertEqual(self.page.evaluate("posted.filter(m=>m.command==='dockRail' && m.mode).at(-1).mode"), "hidden")

    def test_long_option_grows_its_button_and_keeps_every_line(self):
        # 像真的 dockPopup 那样把样式带进小窗，再把它压窄，长选项才会折行。
        self.page.evaluate("""()=>{FleetModules.dockPopup=kind=>{
            if(kind==='members') return null;
            const popup=window.open('','_blank');
            const style=popup.document.createElement('style');
            style.textContent=[...document.styleSheets].flatMap(sheet=>{try{return [...sheet.cssRules].map(rule=>rule.cssText)}catch{return []}}).join('\\n');
            popup.document.head.append(style);
            popup.document.body.className='client-page dock-detail';
            popup.document.documentElement.style.width='420px';
            return popup;
        }}""")
        long = "今晚关窗之前先把当班要走的几步逐条写进本子，再让接手的人照着本子从头到尾走一遍，走通了才锁门，第二天一早由当班的人回一句结果，没回的由夜班再催一次，最后把本子归到架子上"
        self.page.evaluate("rows=>FleetClient.dockQuestionRows(rows)", [
            {"id": "wrap", "title": "关窗前怎么放行？", "member": "b", "who": "记录员乙", "askedAt": "17:50",
             "choices": [{"value": "a", "title": long}, {"value": "b", "title": "先做甲"}]}])
        with self.page.expect_popup() as opened:
            self.page.evaluate("FleetClient.dockAction({action:'questions'})")
        card = opened.value.locator("[data-question=wrap]")
        boxes = card.evaluate("""card=>[...card.querySelectorAll('.opts button')].map(button=>{
            const range=document.createRange(); range.selectNodeContents(button);
            const text=range.getBoundingClientRect(), box=button.getBoundingClientRect();
            return {text:button.textContent, height:box.height, overflow:button.scrollHeight-button.clientHeight,
                    top:text.top-box.top, bottom:box.bottom-text.bottom, align:getComputedStyle(button).textAlign};
        })""")
        long_button, short_button = boxes[:2]
        self.assertEqual(long_button["text"], long)
        self.assertGreater(long_button["height"], 28)
        self.assertGreaterEqual(long_button["top"], 0)
        self.assertGreaterEqual(long_button["bottom"], 0)
        self.assertLessEqual(long_button["overflow"], 0)
        self.assertEqual(long_button["align"], "start")
        self.assertEqual(short_button["text"], "先做甲")
        self.assertAlmostEqual(short_button["height"], 28, delta=0.5)


if __name__ == "__main__":
    unittest.main()
