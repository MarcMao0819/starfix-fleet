"""Main-window info drawer orange dot (#memberInfoDot) tracks unread member-rules signature changes."""
import runpy
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

fixture = runpy.run_path(str(Path(__file__).with_name("drafts-browser.py")))
# Verified Claude members have no pending seat action, so #memberInfoDot is driven solely by #memberRules.
roster = [
    dict(key="sec", name="值班书记", role="secretary", backend="tmux", vendor="codex"),
    dict(key="lead", name="观测舰长", role="captain", main=True, backend="tmux", vendor="claude",
         seat="main", can_reseat=True, reseat_reason=None),
    dict(key="cal", name="校准员", role="crew", captain="lead", backend="tmux", vendor="claude",
         seat="main", can_reseat=True, reseat_reason=None),
]

RULES_A = [
    dict(kind="common", path="$FLEET_HOME/shared/CLAUDE.md", exists=True, lines=80),
    dict(kind="own", path="$FLEET_HOME/captains/cal/CLAUDE.md", exists=True, lines=40),
    dict(kind="private", path="$FLEET_HOME/captains/cal/战例集", exists=True, count=1,
         items=[dict(name="case-1.md", lines=20)]),
    dict(kind="shared", path="$FLEET_HOME/shared/公共战例集/INDEX.md", exists=False),
]
RULES_B = [
    dict(kind="common", path="$FLEET_HOME/shared/CLAUDE.md", exists=True, lines=80),
    dict(kind="own", path="$FLEET_HOME/captains/cal/CLAUDE.md", exists=True, lines=88),
    dict(kind="private", path="$FLEET_HOME/captains/cal/战例集", exists=True, count=1,
         items=[dict(name="case-1.md", lines=20)]),
    dict(kind="shared", path="$FLEET_HOME/shared/公共战例集/INDEX.md", exists=False),
]
RULES_C = [
    dict(kind="common", path="$FLEET_HOME/shared/CLAUDE.md", exists=True, lines=80),
    dict(kind="own", path="$FLEET_HOME/captains/cal/CLAUDE.md", exists=True, lines=88),
    dict(kind="private", path="$FLEET_HOME/captains/cal/战例集", exists=True, count=2,
         items=[dict(name="case-1.md", lines=20), dict(name="case-2.md", lines=35)]),
    dict(kind="shared", path="$FLEET_HOME/shared/公共战例集/INDEX.md", exists=False),
]

FAKE_CLOCK_SCRIPT = """
(() => {
  let offset = 0;
  const origNow = Date.now.bind(Date);
  Date.now = () => origNow() + offset;
  window.__advanceClock = ms => { offset += ms; };
})();
window.webkit = {messageHandlers: {fleet: {postMessage() {}}}};
"""


def check_lang(browser, lang):
    context = browser.new_context(viewport={"width": 1120, "height": 820}, reduced_motion="reduce")
    page = context.new_page()
    page.set_default_timeout(5000)
    faults = []
    page.on("pageerror", lambda error: faults.append(str(error)))

    state = {"mode": "error", "layers": RULES_A, "held": []}

    def handle_rules(route):
        if state["mode"] == "hold":
            state["held"].append(route)
            return
        if state["mode"] == "error":
            route.fulfill(status=500, json={"error": "boom"})
            return
        member = "cal" if "member=cal" in route.request.url else "lead"
        route.fulfill(json={"member": member, "layers": state["layers"]})

    page.route("**/*", fixture["fixture"])
    page.route("**/api/board", lambda route: route.fulfill(json={"members": roster}))
    page.route("**/api/transcripts?*", lambda route: route.fulfill(json={"members": {}}))
    page.route("**/api/member-rules?*", handle_rules)
    page.add_init_script(FAKE_CLOCK_SCRIPT)
    page.goto(fixture["ORIGIN"] + "/client.html")
    page.evaluate(
        """({rows, lang}) => {
            localStorage.clear();
            Fleet.state.boardUrl = location.origin + '/api/board';
            Fleet.setMembers(rows);
            Fleet.receiveBoard({members: rows});
            Fleet.setLang(lang, true);
        }""",
        {"rows": roster, "lang": lang},
    )

    dot = page.locator("#memberInfoDot")
    info_btn = page.locator("#memberInfoBtn")
    rules = page.locator("#memberRules")

    def refresh_board(advance_ms=0):
        if advance_ms:
            page.evaluate("ms => window.__advanceClock(ms)", advance_ms)
        page.evaluate("rows => Fleet.receiveBoard({members: rows.map(r => ({...r}))})", roster)

    def ensure_drawer(want_open):
        is_open = info_btn.get_attribute("aria-expanded") == "true"
        if is_open != want_open:
            info_btn.click()

    def view_rules_and_collapse():
        ensure_drawer(True)
        if rules.get_attribute("open") is None:
            rules.locator("summary").click()
        expect(rules.locator(".rules-layer").first).to_be_visible()
        rules.locator("summary").click()
        ensure_drawer(False)

    # 1. Unavailable / error rules must NOT light the orange dot.
    page.locator('#membersCol .mrow[data-key="cal"]').click()
    expect(info_btn).to_be_visible()
    ensure_drawer(False)
    page.wait_for_timeout(150)
    expect(dot).to_be_hidden()

    # 2. Rules A arrive after 60s throttle window while drawer is collapsed -> dot becomes visible.
    state["mode"] = "ok"
    state["layers"] = RULES_A
    refresh_board(61000)
    expect(dot).to_be_visible()

    # 3. Opening and closing drawer WITHOUT expanding #memberRules does NOT mark seen.
    ensure_drawer(True)
    expect(dot).to_be_hidden()
    ensure_drawer(False)
    expect(dot).to_be_visible()

    # 4. Expand #memberRules to view A, then collapse rules and drawer -> dot hidden.
    view_rules_and_collapse()
    expect(dot).to_be_hidden()

    # 5. Rules change A -> B (own lines 40 -> 88) -> repaint after 60s -> dot becomes visible.
    state["layers"] = RULES_B
    refresh_board(61000)
    expect(dot).to_be_visible()

    # 6. Expand #memberRules to view B, then collapse -> dot hidden.
    view_rules_and_collapse()
    expect(dot).to_be_hidden()

    # 7. Rules change B -> C (private case count 1 -> 2) -> repaint after 60s -> dot becomes visible.
    state["layers"] = RULES_C
    refresh_board(61000)
    expect(dot).to_be_visible()

    # 8. Loading state ("正在读取规矩…") on another member must NOT light the dot.
    state["mode"] = "hold"
    page.locator('#membersCol .mrow[data-key="lead"]').click()
    for _ in range(40):
        if state["held"]:
            break
        page.wait_for_timeout(25)
    assert state["held"], f"{lang}: expected in-flight member-rules request for lead"
    expect(dot).to_be_hidden()
    while state["held"]:
        state["held"].pop().fulfill(status=500, json={"error": "boom"})
    page.wait_for_timeout(100)
    expect(dot).to_be_hidden()

    assert not faults, f"{lang}: page errors: {faults}"
    context.close()


def check_throttle(browser):
    context = browser.new_context(viewport={"width": 1120, "height": 820}, reduced_motion="reduce")
    page = context.new_page()
    page.set_default_timeout(5000)
    faults = []
    page.on("pageerror", lambda error: faults.append(str(error)))

    hits = []

    def handle_rules(route):
        hits.append(route.request.url)
        route.fulfill(json={"member": "cal", "layers": RULES_A})

    page.route("**/*", fixture["fixture"])
    page.route("**/api/board", lambda route: route.fulfill(json={"members": roster}))
    page.route("**/api/transcripts?*", lambda route: route.fulfill(json={"members": {}}))
    page.route("**/api/member-rules?*", handle_rules)
    page.add_init_script(FAKE_CLOCK_SCRIPT)
    page.goto(fixture["ORIGIN"] + "/client.html")
    page.evaluate(
        """rows => {
            localStorage.clear();
            Fleet.state.boardUrl = location.origin + '/api/board';
            Fleet.setMembers(rows);
            Fleet.receiveBoard({members: rows});
            Fleet.setLang('zh', true);
        }""",
        roster,
    )

    page.locator('#membersCol .mrow[data-key="cal"]').click()
    for _ in range(40):
        if len(hits) >= 1:
            break
        page.wait_for_timeout(25)
    assert len(hits) == 1, f"expected 1 initial member-rules request, got {len(hits)}"

    # 10 board polls with fresh board objects within < 60s must NOT trigger any extra fetch.
    for _ in range(10):
        page.evaluate("() => window.__advanceClock(5000)")
        page.evaluate("rows => Fleet.receiveBoard({members: rows.map(r => ({...r}))})", roster)
    page.wait_for_timeout(150)
    assert len(hits) <= 1, f"expected <= 1 member-rules requests within 60s across 10 board polls, got {len(hits)}"

    # Advancing past 60s and polling once triggers exactly 1 more request.
    page.evaluate("() => window.__advanceClock(15000)")  # 非端口：毫秒
    page.evaluate("rows => Fleet.receiveBoard({members: rows.map(r => ({...r}))})", roster)
    for _ in range(40):
        if len(hits) >= 2:
            break
        page.wait_for_timeout(25)
    assert len(hits) == 2, f"expected 2 member-rules requests after >60s, got {len(hits)}"

    # Expanding #memberRules reads immediately even within 60s.
    info_btn = page.locator("#memberInfoBtn")
    if info_btn.get_attribute("aria-expanded") != "true":
        info_btn.click()
    page.locator("#memberRules summary").click()
    for _ in range(40):
        if len(hits) >= 3:
            break
        page.wait_for_timeout(25)
    assert len(hits) == 3, f"expected immediate fetch when expanding #memberRules, got {len(hits)}"

    assert not faults, f"throttle: page errors: {faults}"
    context.close()


def check(browser):
    for lang in ("zh", "en"):
        check_lang(browser, lang)
    check_throttle(browser)
    print("rules dot browser (zh, en, throttle): ok")


if __name__ == "__main__":
    with sync_playwright() as runner, runner.chromium.launch(headless=True) as browser:
        check(browser)
