"""The shipped sidebar feeds both the detached WebKit rows and the native edge bar."""
import importlib.util
from pathlib import Path
import unittest

from playwright.sync_api import expect, sync_playwright

spec = importlib.util.spec_from_file_location("drafts", Path(__file__).with_name("drafts-browser.py"))
drafts = importlib.util.module_from_spec(spec)
spec.loader.exec_module(drafts)


class SharedMemberRows(unittest.TestCase):
    def test_sidebar_drag_fold_and_live_roster(self):
        with sync_playwright() as driver, driver.chromium.launch() as browser:
            context = browser.new_context(viewport={"width": 1100, "height": 740})
            context.route("**/*", drafts.fixture)
            context.add_init_script("""window.posted=[];
                window.webkit={messageHandlers:{fleet:{postMessage:message=>posted.push(message)}}};""")
            page = context.new_page()
            page.goto(drafts.ORIGIN + "/client.html")
            people = [{**row, "backend": "tmux"} for row in drafts.ROSTER]
            people[2].update(backend="codex-desktop", display_vendor="GLM 5.4")
            page.evaluate("rows=>Fleet.setMembers(rows)", people)
            page.evaluate("""FleetClient.openMember({key:'a',name:'观测员甲'});
                FleetModules.composerOnDesktop=()=>true;
                FleetModules.dockPopup=kind=>kind==='members'?(window.bar=window.open('','_blank')):null;
                document.querySelector('#memberInput').dispatchEvent(new PointerEvent('pointerdown',{bubbles:true}))""")
            def contents():
                return page.evaluate("""()=>{
                    const source=document.getElementById('membersCol');
                    return [SidebarMembers.snapshot(source).filter(r=>r.visible).map(r=>r.key),
                        posted.filter(m=>m.sidebarRows).at(-1).sidebarRows.filter(r=>r.visible).map(r=>r.key),
                        Array.from(bar.document.querySelectorAll('.mrow'),r=>r.dataset.key)];
                }""")
            def agree():
                sidebar, native, floating = contents()
                self.assertEqual(sidebar, native)
                self.assertEqual(sidebar, floating)
                return sidebar
            self.assertEqual(agree(), ['secretary', 'captain', 'a', 'b'])
            def close_keys():
                return page.evaluate("""Array.from(bar.document.querySelectorAll('.member-close'),
                    button => button.closest('.mrow').dataset.key)""")
            self.assertEqual(close_keys(), ['captain', 'a', 'b'])
            self.assertIn('GLM 5.4', page.evaluate("bar.document.querySelector('[data-key=a]').title"))
            page.locator('#membersCol [data-key=a]').drag_to(page.locator('#membersCol [data-key=b]'))
            self.assertEqual(agree(), ['secretary', 'captain', 'b', 'a'])
            page.evaluate("bar.document.querySelector('[data-key=captain] .cap-chev').click()")
            self.assertEqual(agree(), ['secretary', 'captain'])
            page.evaluate("bar.document.querySelector('[data-key=captain] .cap-chev').click()")
            self.assertEqual(agree(), ['secretary', 'captain', 'b', 'a'])
            page.evaluate("rows=>Fleet.setMembers(rows)", [*people, {**people[3], 'key':'c', 'name':'新增成员'}])
            self.assertEqual(agree()[-3:], ['b', 'a', 'c'])
            page.evaluate("rows=>Fleet.setMembers(rows)", [r for r in people if r['key'] != 'b'])
            self.assertEqual(agree(), ['secretary', 'captain', 'a'])

            page.set_viewport_size({"width": 680, "height": 640})
            lead = page.locator("#membersCol .lead[data-key=captain]")
            picker = page.locator("#membersCol .cap-crew:popover-open")
            lead.click()
            picker.locator("[data-key=a]").click()
            expect(picker).to_have_count(0)
            self.assertEqual(page.evaluate("posted.filter(m => m.type === 'memberOpened').at(-1).key"), "a")
            lead.focus()
            page.keyboard.press("Enter")
            expect(picker.locator(".selected")).to_have_attribute("data-key", "a")
            page.keyboard.press("Escape")
            expect(picker).to_have_count(0)
            expect(lead).to_be_focused()
            lead.click()
            page.evaluate("FleetClient.openMember({key:'a', name:'观测员甲'})")
            expect(picker).to_have_count(0)


if __name__ == '__main__':
    unittest.main()
