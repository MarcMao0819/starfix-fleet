"""Exercise the sidebar, dock and picker against an intercepted board."""
import runpy
import unittest
from pathlib import Path

from playwright.sync_api import sync_playwright

fixture = runpy.run_path(str(Path(__file__).with_name("drafts-browser.py")))
roster = [dict(key=k, name=k, role=r, captain=p, main=k=="lead") for k,r,p in [
    ("sec","secretary",None), ("lead","captain",None), ("dep","deputy","lead"),
    ("worker","crew","dep"), ("log1","crew",None), ("log2","crew",None)]]


class MemberReview(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.driver = sync_playwright().start()
        cls.browser = cls.driver.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.driver.stop()

    def setUp(self):
        page = self.page = self.browser.new_page(viewport={"width":1100,"height":760}, reduced_motion="reduce")
        self.addCleanup(page.close)
        page.route("**/*",fixture["fixture"])
        page.add_init_script("window.webkit={messageHandlers:{fleet:{postMessage(){}}}}")
        page.goto(fixture["ORIGIN"] + "/client.html")
        page.evaluate("""rows => {
            Fleet.setLang('en',true); Fleet.setMembers(rows);
            Fleet.receiveBoard({members:rows, crew:[{role:'worker',status:'卡住'}]});
        }""",roster)
        self.root = self.row("lead")
        self.dep = self.row("dep")
        self.worker = self.row("worker")

    def row(self, key):
        return self.page.locator(f'#membersCol .mrow[data-key="{key}"]')

    def picker(self):
        self.page.set_viewport_size({"width":600,"height":760})
        self.root.click()

    def test_standalone_toggle_preserves_open_branch(self):
        self.dep.click()
        self.page.evaluate("FleetClient.dockAction({action:'toggleGroup',key:'sec'})")
        self.assertEqual(self.dep.get_attribute("aria-expanded"),"true")
        self.assertTrue(self.worker.is_visible())

    def test_picker_reopens_to_selected_grandchild(self):
        self.picker()
        self.dep.click()
        self.worker.click()
        self.root.click()
        self.assertTrue(self.worker.is_visible())
        self.assertIn("selected",self.worker.get_attribute("class"))

    def test_nested_disclosure_and_attention_marker(self):
        self.picker()
        arrow = self.dep.locator(".cap-chev")
        marker = self.dep.locator(".cap-need.blocked")
        self.assertTrue(arrow.is_visible())
        self.assertTrue(marker.is_visible())
        arrow.click()
        self.assertTrue(self.worker.is_visible())
        self.assertFalse(marker.is_visible())
        arrow.click()
        self.assertFalse(self.worker.is_visible())

    def test_role_options(self):
        self.page.locator("#newCaptainBtn").click()
        self.assertEqual(self.page.locator("#newMemberParent select").first.locator("option").all_text_contents(),
                         ["Captain","Deputy"])
        self.assertEqual(self.page.evaluate("Fleet.tr('舰长','en')"),"captain")

    def test_unassigned_drag_survives_refresh(self):
        self.page.locator(".unassigned .lead").click()
        self.row("log2").drag_to(self.row("log1"))
        self.page.evaluate("rows=>Fleet.setMembers(rows)",roster)
        self.assertEqual(self.page.locator(".unassigned .cap-crew .mrow").evaluate_all("rows=>rows.map(r=>r.dataset.key)"),
                         ["log2","log1"])

    def test_magnification_uses_only_visible_ancestors(self):
        # Keep the captain expanded and the deputy collapsed, then sample a real pointer event.
        self.assertEqual(self.root.get_attribute("aria-expanded"),"true")
        self.assertEqual(self.dep.get_attribute("aria-expanded"),"false")
        scaled = self.page.evaluate("""async () => {
            const list=document.querySelector('#membersCol');
            for (const row of list.querySelectorAll('.mrow')) row.style.removeProperty('--dock');
            list.querySelector('[data-key=dep]').dispatchEvent(new PointerEvent('pointermove',{bubbles:true}));
            await new Promise(requestAnimationFrame);
            return [...list.querySelectorAll('.mrow')].filter(r=>r.style.getPropertyValue('--dock')).map(r=>r.dataset.key);
        }""")
        self.assertIn("dep",scaled)
        self.assertNotIn("worker",scaled)
        self.assertNotIn("log1",scaled)


if __name__ == "__main__":
    unittest.main()
