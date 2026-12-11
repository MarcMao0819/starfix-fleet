"""Exercise the real client using only intercepted requests and a synthetic roster."""
import argparse
import runpy
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

fixture = runpy.run_path(str(Path(__file__).with_name("drafts-browser.py")))
layers = [
    dict(kind="common", path="~/.codex/AGENTS.md", exists=True, lines=96),
    dict(kind="own", path="$FLEET_HOME/captains/optics/CLAUDE.md", exists=True, lines=212, warn="over-200"),
    dict(kind="private", path="$FLEET_HOME/captains/optics/战例集", exists=True,
         count=1, items=[dict(name="alignment.md", lines=40)]),
    dict(kind="shared", path="$FLEET_HOME/shared/公共战例集/INDEX.md", exists=True, lines=58, count=12),
]


def run(browser, directory, lang):
    page = browser.new_page(viewport={"width": 1120, "height": 840}, reduced_motion="reduce")
    page.route("**/*", fixture["fixture"])
    page.route("**/api/member-rules?member=optics", lambda route: route.fulfill(json={"member":"optics", "layers":layers}))
    messages = []
    def propose(route):
        messages.append(route.request.post_data_json)
        route.fulfill(json={"candidate":"$FLEET_HOME/shared/公共战例集/候选/sample.md", "delivery":"queued"})
    page.route("**/api/case-propose", propose)
    page.add_init_script("window.sent=[]; window.webkit={messageHandlers:{fleet:{postMessage:m=>sent.push(m)}}};")
    page.goto(fixture["ORIGIN"] + "/client.html")
    zh = lang == "zh"
    names = ["值班书记", "观测舰长", "光学副舰长", "校准员", "记录员", "直属舰员"] if zh else [
        "Duty secretary", "Observatory", "Optics", "Calibration", "Log keeper", "Direct crew"]
    roster = [dict(key=key, name=name, role=role, captain=parent, main=key=="lead", backend="tmux")
              for name, (key, role, parent) in zip(names, [
                  ("sec","secretary",None), ("lead","captain",None), ("optics","deputy","lead"),
                  ("cal","crew","optics"), ("log","crew","retired"), ("direct","crew","lead")])]
    page.evaluate("""([roster,lang])=>{
        Fleet.state.boardUrl=location.origin+'/api/board';
        Fleet.setMembers(roster); Fleet.receiveBoard({members:roster}); Fleet.setLang(lang,true);
    }""", [roster, lang])
    rail = page.locator("#membersCol")
    deputy = rail.locator('.mrow[data-key="optics"]')
    root = rail.locator('.mrow[data-key="lead"]')
    child = rail.locator('.mrow[data-key="cal"]')
    def shot(name):
        page.screenshot(path=directory / f"{lang}-{name}.png", animations="disabled")
    def visible_keys():
        return rail.evaluate("el=>SidebarMembers.snapshot(el).filter(m=>m.visible).map(m=>m.key)")
    deputy.click()
    expect(deputy).to_have_attribute("aria-expanded","true")
    expect(root).to_have_attribute("aria-expanded","true")
    assert "cal" in visible_keys()
    for key, depth in {"sec":0, "lead":0, "optics":1, "direct":1, "cal":2}.items():
        expect(rail.locator(f'.mrow[data-key="{key}"]')).to_have_attribute("data-depth", str(depth))
    def left(row, selector):
        return row.locator(selector).first.evaluate("""node => {
            let x = 0;
            for (; node; node = node.offsetParent) x += node.offsetLeft;
            return x;
        }""")
    assert left(deputy, ".cap-chev") - left(root, ".cap-chev") == 32
    assert left(child, ".av-wrap") - left(deputy, ".av-wrap") == 32, [left(r, ".av-wrap") for r in (root, deputy, child)]
    assert left(rail.locator('.mrow[data-key="direct"]'), ".av-wrap") == left(deputy, ".av-wrap")
    assert not rail.locator(".unassigned .lead .ms").inner_text().lstrip().startswith("·")
    shot("tree-expanded")
    deputy.locator(".cap-chev").click()
    expect(deputy).to_have_attribute("aria-expanded","false")
    expect(root).to_have_attribute("aria-expanded","true")
    assert "cal" not in visible_keys()
    shot("tree-collapsed")
    root.locator(".cap-chev").click()
    assert "optics" not in visible_keys()
    loose = rail.locator(".unassigned .lead")
    loose.click()
    assert "log" in visible_keys()
    root.click()
    deputy.click()
    panel = page.locator("#memberRules")
    panel.locator("summary").click()
    expect(panel.locator(".rules-layer")).to_have_count(4)
    expect(panel.locator(".rules-warning")).to_contain_text("超过 200 行" if zh else "Over 200 lines")
    shot("rules")
    panel.locator(".rules-case button").click()
    box = page.locator("dialog.rules-confirm")
    expect(box).to_be_visible()
    bounds = box.bounding_box()
    assert abs(bounds["x"] + bounds["width"]/2 - 560) < 2
    assert abs(bounds["y"] + bounds["height"]/2 - 420) < 2
    expect(box).to_contain_text("alignment.md")
    shot("confirm")
    box.locator("button").last.click()
    expect(panel.locator("[role=status]")).to_contain_text("已排队" if zh else "queued")
    assert messages == [{"member":"optics", "case":"alignment.md"}]
    shot("result")
    page.locator("#newCaptainBtn").click()
    form = page.locator("#newCaptainDialog")
    selects = form.locator("#newMemberParent select")
    selects.first.select_option("deputy")
    expect(form.locator("#newCaptainDirect")).to_be_disabled()
    assert selects.last.locator("option").evaluate_all("options=>options.map(o=>o.value)") == ["","lead"]
    selects.last.select_option("lead")
    form.locator("#newCaptainDirect").click()
    assert page.evaluate("sent.filter(m=>m.type==='newCaptain').at(-1)") == {
        "type":"newCaptain","role":"deputy","captain":"lead"}
    page.set_viewport_size({"width": 600, "height": 760})
    root.click()
    expect(rail.locator(".cap-crew:popover-open")).to_be_visible()
    deputy.click()
    expect(deputy).to_have_attribute("aria-expanded", "true")
    child.click()
    expect(page.locator("#memberName").first).to_have_text(names[3])
    page.locator("#newCaptainBtn").click()
    page.evaluate("roster => Fleet.setMembers(roster.filter(m=>m.role!=='captain'))", roster)
    expect(form.locator("#newCaptainDirect")).to_be_disabled()
    expect(form.locator("#newCaptainSend")).to_be_disabled()
    expect(form.locator("#newCaptainNote")).to_contain_text("先创建" if zh else "Create a captain")
    page.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    directory = parser.parse_args().directory
    directory.mkdir(exist_ok=True, parents=True)
    with sync_playwright() as runner:
        with runner.chromium.launch(headless=True) as browser:
            for language in ("zh","en"):
                run(browser, directory, language)
                print(language, "five screenshots and form verified")
