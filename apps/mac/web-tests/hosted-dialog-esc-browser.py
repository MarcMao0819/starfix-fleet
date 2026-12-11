"""Escape on member, seat and case dialogs, in the main window and hosted in a standalone dialog panel."""
import runpy
from pathlib import Path

from playwright.sync_api import Error, expect, sync_playwright

fixture = runpy.run_path(str(Path(__file__).with_name("drafts-browser.py")))
roster = [
    dict(key="sec", name="值班书记", role="secretary", backend="tmux", vendor="codex"),
    dict(key="lead", name="观测舰长", role="captain", main=True, backend="tmux", vendor="claude",
         seat="main", can_reseat=True, reseat_reason=None),
    dict(key="cal", name="校准员", role="crew", captain="lead", backend="tmux", vendor="claude",
         seat="main", can_reseat=True, reseat_reason=None),
]
layers = [dict(kind="private", path="$FLEET_HOME/captains/cal/战例集", exists=True,
               count=1, items=[dict(name="alignment.md", lines=40)])]


def esc(doc):
    # A hosted panel closes itself on Escape; pressing into a closed panel is fine.
    try:
        doc.keyboard.press("Escape")
        doc.wait_for_timeout(200)
    except Error:
        if not doc.is_closed():
            raise


def check(browser):
    page = browser.new_page(viewport={"width": 1100, "height": 820}, reduced_motion="reduce")
    page.set_default_timeout(4000)
    faults, held = [], []
    page.on("pageerror", lambda error: faults.append(str(error)))
    page.route("**/*", fixture["fixture"])
    page.route("**/api/board", lambda route: route.fulfill(json={"members": roster}))
    page.route("**/api/transcripts?*", lambda route: route.fulfill(json={"members": {}}))
    page.route("**/api/member-rules?*", lambda route: route.fulfill(json={"member": "cal", "layers": layers}))
    page.route("**/api/member-options*", lambda route: route.fulfill(json=dict(
        roles=["crew"], parents=roster[1:2], vendors=[dict(id="claude", models=[])])))
    page.route("**/api/member-close-preview?*", lambda route: route.fulfill(json=dict(
        member="cal", name="校准员", role="crew", children=[], live="idle", reason=None,
        allowed=True, confirmation="double", preview_id="review-cal")))
    # Hold the close request so the dialog stays busy until the test releases it.
    page.route("**/api/member-close", lambda route: held.append(route))
    page.route("**/api/member-operation?*", lambda route: route.fulfill(json=dict(
        action="close", request_id=route.request.url.split("request_id=")[-1], state="done",
        member="cal", step="verify_terminal", code="FAILED", reason="operation_failed")))
    page.add_init_script("window.webkit={messageHandlers:{fleet:{postMessage(){}}}}")
    page.goto(fixture["ORIGIN"] + "/client.html")
    page.evaluate("""rows => { Fleet.state.boardUrl = location.origin + '/api/board';
        Fleet.setMembers(rows); Fleet.receiveBoard({members: rows}); Fleet.setLang('zh', true); }""", roster)

    def dialog_panel():
        for _ in range(80):
            for p in page.context.pages:
                if p is not page and not p.is_closed() and p.evaluate(
                        "document.body?.classList.contains('module-dialog-detail')"):
                    return p
            page.wait_for_timeout(25)
        raise AssertionError("no standalone dialog panel")

    def module_page(key):
        for _ in range(80):
            for p in page.context.pages:
                if p is not page and not p.is_closed() and p.evaluate(f"document.body?.dataset?.module === '{key}'"):
                    return p
            page.wait_for_timeout(25)
        raise AssertionError("no panel for " + key)

    def member_ops(tree, host, busy):
        tree.locator('.mrow[data-key="cal"] .member-close').click()
        doc = dialog_panel() if host else page
        box = doc.locator("dialog.member-ops-dialog[open]")
        expect(box.get_by_role("button", name="下一步")).to_be_enabled()
        if busy:
            box.get_by_role("button", name="下一步").click()
            box.locator("input").fill("校准员")
            box.get_by_role("button", name="确认关闭").click()
            for _ in range(80):
                if held:
                    break
                page.wait_for_timeout(25)
            assert held, "close request was not sent"
        esc(doc)
        if busy:
            assert not doc.is_closed() and box.count() == 1, "busy member dialog must stay open on Escape"
            route = held.pop()
            route.fulfill(status=202, json={"request_id": route.request.post_data_json["request_id"]})
            # Once the operation settles, Escape closes the dialog again.
            for _ in range(40):
                if doc.is_closed() or box.count() == 0:
                    break
                esc(doc)
        assert doc.is_closed() or box.count() == 0, "idle member dialog must close on Escape"

    def seat(member, host):
        member.get_by_role("button", name="切到 2 号").click()
        doc = dialog_panel() if host else member
        box = doc.locator(".seat-confirm[open]")
        expect(box).to_be_visible()
        esc(doc)
        assert doc.is_closed() or box.count() == 0, "seat confirmation must close on Escape"

    def case(member, host):
        rules = member.locator("details.member-rules")
        if rules.get_attribute("open") is None:
            rules.locator("summary").click()
        rules.locator(".rules-case button").click()
        doc = dialog_panel() if host else member
        box = doc.locator("dialog.rules-confirm[open]")
        expect(box).to_be_visible()
        esc(doc)
        assert doc.is_closed() or box.count() == 0, "case confirmation must close on Escape"

    # Main window: modal dialogs keep the browser's own cancel behaviour.
    page.locator('#membersCol .mrow[data-key="cal"]').click()
    info_btn = page.locator('#memberInfoBtn')
    if info_btn.is_visible() and info_btn.get_attribute('aria-expanded') != 'true':
        info_btn.click()
    member_ops(page, False, False)
    member_ops(page, False, True)
    seat(page, False)
    case(page, False)

    # Hosted: the dialog opens in its own standalone panel next to the detached module.
    page.evaluate("""FleetModules.restore({tree:{desktop:true,layer:1,rect:{x:600,y:40,width:320,height:360}},
        member:{desktop:true,layer:2,rect:{x:80,y:420,width:480,height:360}}})""")
    tree = module_page("tree")
    tree.wait_for_selector('.mrow[data-key="cal"] .member-close', state="attached")
    member_ops(tree, True, False)
    member_ops(tree, True, True)
    member = module_page("member")
    seat(member, True)
    case(member, True)
    assert not faults, faults
    page.close()
    print("hosted dialog escape: ok")


if __name__ == "__main__":
    with sync_playwright() as runner, runner.chromium.launch(headless=True) as browser:
        check(browser)
