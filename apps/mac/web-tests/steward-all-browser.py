"""Headless integration check and screenshots for the fleet-wide steward controls in client.html."""
import argparse
import runpy
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import expect, sync_playwright

fixture = runpy.run_path(str(Path(__file__).with_name("drafts-browser.py")))
WEB = fixture["WEB"]
ORIGIN = fixture["ORIGIN"]

ROSTER = [
    {"key": "secretary", "role": "secretary", "name": "值班书记", "vendor": "agy"},
    {"key": "captain", "role": "captain", "main": True, "name": "观测舰长", "vendor": "Claude"},
    {"key": "a", "role": "crew", "captain": "captain", "name": "观测员甲", "vendor": "agy"},
    {"key": "b", "role": "crew", "captain": "captain", "name": "记录员乙", "vendor": "cursor-agent"},
]

BOARD = {
    "handoff_percent": None,
    "handoff_fixed": ["记录员乙"],
    "members": [
        {
            "key": "secretary",
            "role": "secretary",
            "name": "值班书记",
            "vendor": "agy",
            "auto_handoff": False,
            "handoff_status": "unwatched",
        },
        {
            "key": "captain",
            "role": "captain",
            "main": True,
            "name": "观测舰长",
            "vendor": "Claude",
            "auto_handoff": True,
            "handoff_status": "watching",
            "handoff_meter": {
                "window": 1000000,
                "threshold": {"percent": 80, "tokens": 150000},
                "tokens": 90000,
                "used_percentage": 9,
                "estimated": True,
                "vendor": "agy",
                "roster_vendor": "claude",
                "swap_mode": True,
                "own_line": False,
            },
        },
        {
            "key": "a",
            "role": "crew",
            "captain": "captain",
            "name": "观测员甲",
            "vendor": "agy",
            "auto_handoff": True,
            "handoff_status": "watching",
            "handoff_meter": {
                "window": 1000000,
                "threshold": {"percent": 80, "tokens": 150000},
                "tokens": 0,
                "used_percentage": 0,
                "estimated": False,
                "vendor": "agy",
                "swap_mode": False,
                "own_line": False,
            },
        },
        {
            "key": "b",
            "role": "crew",
            "captain": "captain",
            "name": "记录员乙",
            "vendor": "cursor-agent",
            "auto_handoff": True,
            "handoff_tokens": 120000,
            "handoff_status": "watching",
            "handoff_meter": {
                "window": 200000,
                "threshold": {"tokens": 120000},
                "tokens": 60000,
                "estimated": True,
                "vendor": "cursor-agent",
                "swap_mode": False,
            },
        },
    ],
}

TRANSCRIPTS = {
    "secretary": {
        "settings": {"model": "demo-neon", "effort": "medium", "can": {"model": False, "effort": False, "handoff": True}},
        "after": "1",
        "messages": [{"id": "1", "role": "assistant", "type": "text", "text": "值班记录已归档。"}],
    },
    "captain": {
        "settings": {"model": "demo-neon", "effort": "high", "can": {"model": False, "effort": False, "handoff": True}},
        "after": "1",
        "messages": [{"id": "1", "role": "assistant", "type": "text", "text": "顶班会话正在处理当前任务，已接入自动交接管家。"}],
    },
    "a": {
        "settings": {"model": "demo-neon", "effort": "medium", "can": {"model": False, "effort": False, "handoff": True}},
        "after": "1",
        "messages": [{"id": "1", "role": "assistant", "type": "text", "text": "新会话刚建立，等待下一步指令。"}],
    },
    "b": {
        "settings": {"model": "demo-cursor", "effort": "high", "can": {"model": False, "effort": False, "handoff": True}},
        "after": "1",
        "messages": [{"id": "1", "role": "assistant", "type": "text", "text": "正在核对交接线配置。"}],
    },
}


def route_handler(route):
    url = urlparse(route.request.url)
    if url.netloc != urlparse(ORIGIN).netloc:
        route.abort()
        return
    if url.path == "/api/board":
        route.fulfill(json=BOARD)
        return
    if url.path == "/api/transcripts":
        route.fulfill(json={"members": TRANSCRIPTS})
        return
    if url.path == "/api/transcript":
        key = "captain"
        for pair in url.query.split("&"):
            if pair.startswith("key="):
                key = pair.split("=", 1)[1]
        route.fulfill(json=TRANSCRIPTS.get(key, TRANSCRIPTS["captain"]))
        return
    path = (WEB / url.path.lstrip("/")).resolve()
    if path.is_file() and WEB in path.parents:
        route.fulfill(path=path)
    else:
        route.fulfill(status=404, body="")


def check_no_overflow(locator, label):
    edges = locator.evaluate("""el => {
        const frame = el.parentElement.getBoundingClientRect();
        const nodes = [el, ...el.querySelectorAll('label, select, button, b, span, small')];
        const rects = nodes.map(node => node.getBoundingClientRect());
        for (const node of nodes.filter(node => !node.children.length && node.textContent)) {
            const range = document.createRange();
            range.selectNodeContents(node);
            rects.push(...range.getClientRects());
        }
        return {
            right: Math.max(...rects.map(r => r.right)) - frame.right,
            bottom: Math.max(...rects.map(r => r.bottom)) - frame.bottom,
        };
    }""")
    assert edges["right"] <= 1 and edges["bottom"] <= 1, f"{label} overflowed container: {edges}"


def run(browser, screenshots):
    context = browser.new_context(viewport={"width": 1160, "height": 760}, reduced_motion="reduce")
    context.route("**/*", route_handler)
    context.add_init_script("""window.posted = [];
        window.webkit = {messageHandlers: {fleet: {postMessage(data) { posted.push(data); }}}};""")
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))

    page.goto(ORIGIN + "/client.html")
    page.evaluate("""([roster, board]) => {
        Fleet.state.boardUrl = location.origin + '/api/board';
        Fleet.setMembers(roster);
        Fleet.receiveBoard(board);
    }""", [ROSTER, BOARD])

    team_line = page.locator("#teamLine")
    member_handoff = page.locator("#memberHandoff")
    composer_extras = page.locator("#memberComposer .composer-extras")

    # 1) agy zero-usage member (zh)
    page.evaluate("() => FleetClient.openMember({key: 'a', name: '观测员甲'})")
    expect(member_handoff).to_contain_text("在盯，用到 15 万（约 15%）交接，现在 0 万")
    expect(member_handoff.get_by_role("switch")).to_be_enabled()
    expect(member_handoff.get_by_role("switch")).to_be_checked()
    expect(member_handoff.locator("select option").first).to_have_text("跟全队")
    assert "管不了" not in member_handoff.inner_text()

    # 2) cursor-agent with member handoff_tokens (zh)
    page.evaluate("() => FleetClient.openMember({key: 'b', name: '记录员乙'})")
    expect(member_handoff).to_contain_text("在盯，用到 12 万交接，现在约 6 万（估算）")
    expect(member_handoff.locator("select option").first).to_have_text("自己的线（不跟全队）")
    assert "管不了" not in member_handoff.inner_text()

    # 3) agy swap-mode captain + fleet default dropdown (zh)
    page.evaluate("() => FleetClient.openMember({key: 'captain', name: '观测舰长'})")
    expect(member_handoff).to_contain_text("在盯，用到 15 万或 80% 交接，现在约 9 万（估算）（顶班按 agy 盯）")
    expect(member_handoff.get_by_role("switch")).to_be_enabled()
    expect(member_handoff.locator("select")).to_be_enabled()
    expect(member_handoff.locator("select option").first).to_have_text("跟全队")
    expect(team_line.locator("select option").first).to_have_text("管家按模型默认")
    expect(team_line).to_contain_text("这几位有自己的线，不跟着变：记录员乙")
    assert "85%" not in team_line.inner_text()
    assert "管不了" not in member_handoff.inner_text()
    check_no_overflow(composer_extras, "zh composer extras")
    check_no_overflow(team_line, "zh team line")
    if screenshots:
        screenshots.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=screenshots / "fe-zh-steward-all.png", animations="disabled")

    # 4) Switch to English and verify all elements + capture screenshot
    page.evaluate("() => Fleet.setLang('en', true)")
    expect(member_handoff).to_contain_text("Watching, hands off at 150k or 80%, now est. 90k (swap: agy)")
    expect(member_handoff.locator("select option").first).to_have_text("Follow the fleet")
    expect(team_line.locator("select option").first).to_have_text("Steward defaults by model")
    expect(team_line).to_contain_text("These people keep their own line: 记录员乙")
    assert "85%" not in team_line.inner_text()
    assert "cannot manage" not in member_handoff.inner_text()
    check_no_overflow(composer_extras, "en composer extras")
    check_no_overflow(team_line, "en team line")
    if screenshots:
        page.screenshot(path=screenshots / "fe-en-steward-all.png", animations="disabled")

    # 5) Check zero-usage and own-line in English as well
    page.evaluate("() => FleetClient.openMember({key: 'a', name: '观测员甲'})")
    expect(member_handoff).to_contain_text("Watching, hands off at 150k (about 15%), now 0k")
    expect(member_handoff.locator("select option").first).to_have_text("Follow the fleet")

    page.evaluate("() => FleetClient.openMember({key: 'b', name: '记录员乙'})")
    expect(member_handoff).to_contain_text("Watching, hands off at 120k, now est. 60k")
    expect(member_handoff.locator("select option").first).to_have_text("Own line (not following fleet)")

    # 6) Pausing auto handoff keeps the saved own line in the disabled picker, then resuming restores it
    member_b = next(member for member in BOARD["members"] if member["key"] == "b")
    paused_b = {key: value for key, value in member_b.items() if key != "handoff_meter"}
    paused_b.update({"auto_handoff": False, "handoff_status": "unwatched"})
    paused_board = {**BOARD, "members": [paused_b if member is member_b else member for member in BOARD["members"]]}
    select = member_handoff.locator("select")
    for lang, own, open_first in [
        ("en", "Own line (not following fleet)", "Turn on auto handoff first"),
        ("zh", "自己的线（不跟全队）", "先打开自动交接"),
    ]:
        page.evaluate("lang => Fleet.setLang(lang, true)", lang)
        page.evaluate("board => Fleet.receiveBoard(board)", paused_board)
        expect(member_handoff).to_contain_text(open_first)
        expect(select).to_be_disabled()
        expect(select).to_have_value("")
        expect(select.locator("option:checked")).to_have_text(own)
        page.evaluate("board => Fleet.receiveBoard(board)", BOARD)
        expect(select).to_be_enabled()
        expect(select.locator("option:checked")).to_have_text(own)

    assert not errors, f"unexpected page errors: {errors}"
    context.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--screenshots", type=Path)
    args = parser.parse_args()
    with sync_playwright() as runner:
        with runner.chromium.launch(headless=True) as browser:
            run(browser, args.screenshots)
    print("steward-all-browser PASS")
