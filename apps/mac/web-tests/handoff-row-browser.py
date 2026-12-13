"""Keep the member's handoff controls inside the composer after restoring or narrowing it."""
import argparse
import json
import runpy
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

fixture = runpy.run_path(str(Path(__file__).with_name("drafts-browser.py")))
minimum = json.loads((fixture["WEB"] / "module-tokens.json").read_text())["modules"]["composer"]["minWidth"]


def run(browser, screenshots):
    page = browser.new_page(viewport={"width": 1040, "height": 740}, reduced_motion="reduce")
    page.route("**/*", fixture["fixture"])
    sample = {"settings": {"model": "claude-fable-5-2[1m]", "effort": "xhigh", "can": {"handoff": True}},
              "after": "1", "messages": [{"id": "1", "role": "assistant", "type": "text", "text": "已记录。"}]}
    page.route("**/api/transcripts?*", lambda route: route.fulfill(json={"members": {"a": sample}}))
    page.route("**/api/transcript?*", lambda route: route.fulfill(json=sample))
    page.goto(fixture["ORIGIN"] + "/client.html")
    page.evaluate("""roster => {
        Fleet.state.boardUrl = location.origin + '/api/board';
        Fleet.setMembers(roster);
        Fleet.receiveBoard({members: [{key:'a', vendor:'Claude', auto_handoff:true, handoff_percent:50,
            handoff_status:'watching', handoff_meter:{
                threshold:{percent:50}, tokens:360000, window:1000000}}]});
        FleetClient.openMember({key:'a', name:'观测员甲'});
    }""", fixture["ROSTER"])
    composer = page.locator("#memberComposer")
    controls = composer.locator(".composer-extras")
    expect(controls).to_contain_text("Fable 5.2")
    page.locator("#memberModelBtn").click()
    expect(controls.get_by_role("switch")).to_be_checked()
    expect(controls.locator("select")).to_have_value("50")
    height = composer.bounding_box()["height"]
    for name, width in [("常规", 440), ("最窄", minimum), ("长说明", minimum)]:
        if name == "长说明":
            page.evaluate("""() => {
                const member = Fleet.state.board.members[0];
                Fleet.receiveBoard({...Fleet.state.board, members: [{...member, handoff_meter: {
                    threshold:{percent:50}, tokens:360000, window:1000000,
                    idle_trigger:{idle_minutes:30, min_tokens:250000}
                }}]});
                Fleet.setLang('en', true);
            }""")
            expect(controls).to_contain_text("Also hands off")
        # The saved height comes from the wider member page. Only the width changes.
        page.evaluate("""([width,height]) => FleetModules.restore({composer:{layer:1, rect:{
            x:0.36,y:0.47,width:width/innerWidth,height:height/innerHeight}}})""", [width, height])
        rect = composer.bounding_box()
        assert abs(rect["width"] - width) < 1
        edges = controls.evaluate("""row => {
            const frame = row.parentElement.getBoundingClientRect();
            const elements = [row, ...row.querySelectorAll('label, select, button, b, span, small')];
            const rects = elements.map(el => el.getBoundingClientRect());
            for (const el of elements.filter(el => !el.children.length && el.textContent)) {
                const text = document.createRange();
                text.selectNodeContents(el);
                rects.push(...text.getClientRects());
            }
            const right = Math.max(...rects.map(r => r.right));
            const bottom = Math.max(...rects.map(r => r.bottom));
            return {right: right-frame.right, bottom: bottom-frame.bottom};
        }""")
        print(f'{name} width={width} height={rect["height"]:.1f} right={edges["right"]:.1f} bottom={edges["bottom"]:.1f}')
        if screenshots and name != "长说明":
            screenshots.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=screenshots / (name + ".png"), clip={
                "x": rect["x"]-8, "y": rect["y"]-8,
                "width": rect["width"]+max(0, edges["right"])+16,
                "height": rect["height"]+max(0, edges["bottom"])+20})
        assert max(edges.values()) <= 0, f"交接控件越过输入框边框 {edges}"
    for conflict, message in ((False, 'Context window unknown'),
                              (True, 'Context limits disagree. Handoff notices paused.')):
        page.evaluate("""conflict => {
            const member = Fleet.state.board.members[0];
            Fleet.receiveBoard({...Fleet.state.board, members: [{...member, handoff_status:'window_unknown',
                handoff_meter:{window_unknown:true, window_conflict:conflict}}]});
        }""", conflict)
        expect(controls).to_contain_text(message)
        if screenshots:
            composer.screenshot(path=screenshots / ('窗口冲突.png' if conflict else '窗口不明.png'))
    page.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--screenshots", type=Path)
    args = parser.parse_args()
    with sync_playwright() as runner:
        with runner.chromium.launch(headless=True) as browser:
            run(browser, args.screenshots)
