"""Main-window info drawer orange dot (#memberInfoDot) tracks pending Claude seat notices."""
import runpy
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

fixture = runpy.run_path(str(Path(__file__).with_name("drafts-browser.py")))


def check_lang(browser, lang):
    context = browser.new_context(viewport={"width": 1120, "height": 820}, reduced_motion="reduce")
    page = context.new_page()
    page.set_default_timeout(5000)
    faults = []
    page.on("pageerror", lambda error: faults.append(str(error)))

    zh = lang == "zh"
    roster = [
        dict(key="sec", name="值班书记" if zh else "Secretary", role="secretary",
             backend="tmux", vendor="codex"),
        dict(key="lead", name="观测舰长" if zh else "Observatory", role="captain", main=True,
             backend="tmux", vendor="claude", seat="main", can_reseat=True, reseat_reason=None),
        dict(key="cal", name="校准员" if zh else "Calibration", role="crew", captain="lead",
             backend="tmux", vendor="claude", seat="main", can_reseat=True, reseat_reason=None),
        dict(key="unv", name="待核实员" if zh else "Unverified Crew", role="crew", captain="lead",
             backend="tmux", vendor="claude", seat=None, can_reseat=True, reseat_reason=None),
    ]
    held_submits = []
    posts = []

    def handle_submit(route):
        body = route.request.post_data_json
        posts.append(body)
        held_submits.append((route, body))

    page.route("**/*", fixture["fixture"])
    page.route("**/api/board", lambda route: route.fulfill(json={"members": roster}))
    page.route("**/api/transcripts?*", lambda route: route.fulfill(json={"members": {}}))
    page.route("**/api/member-rules?*", lambda route: route.fulfill(status=500, json={"error": "boom"}))
    page.route("**/api/reseat", handle_submit)
    page.add_init_script("window.webkit={messageHandlers:{fleet:{postMessage(){}}}};")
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
    seat_panel = page.locator("#memberSeat")
    dialog = page.locator(".seat-confirm[open]")

    def ensure_drawer(want_open):
        is_open = info_btn.get_attribute("aria-expanded") == "true"
        if is_open != want_open:
            info_btn.click()

    def trigger_reseat_while_collapsed(code, reason=None, recovery="none"):
        ensure_drawer(True)
        expect(seat_panel.locator(".seat-controls button")).to_be_enabled()
        seat_panel.locator(".seat-controls button").click()
        expect(dialog).to_be_visible()
        dialog.locator("button").last.click()
        for _ in range(40):
            if held_submits:
                break
            page.wait_for_timeout(25)
        assert held_submits, f"{lang}: expected in-flight reseat submit"
        ensure_drawer(False)
        expect(dot).to_be_hidden()

        route, body = held_submits.pop(0)
        key = body["members"][0]
        member = next(row for row in roster if row["key"] == key)
        if code in ("OK", "ALREADY"):
            member["seat"] = body["seat"]
        if recovery == "unverified":
            member["seat"] = None
        route.fulfill(
            status=202,
            json={
                "request_id": body["request_id"],
                "state": "done",
                "results": [
                    {
                        "member": key,
                        "state": "done",
                        "code": code,
                        "reason": reason,
                        "recovery": recovery,
                        "seat": member["seat"],
                    }
                ],
            },
        )

    # 1. Verified Claude member with no pending reseat result -> orange dot hidden.
    page.locator('#membersCol .mrow[data-key="cal"]').click()
    expect(info_btn).to_be_visible()
    ensure_drawer(False)
    page.wait_for_timeout(120)
    expect(dot).to_be_hidden()

    # 2. First reseat result arrives (OK) while drawer is collapsed -> orange dot visible.
    trigger_reseat_while_collapsed("OK")
    expect(dot).to_be_visible()

    # 3. Open drawer to view result, then collapse -> orange dot hidden.
    ensure_drawer(True)
    expect(seat_panel.locator(".seat-results")).to_be_visible()
    expect(dot).to_be_hidden()
    ensure_drawer(False)
    expect(dot).to_be_hidden()

    # 4. Second reseat result arrives (FAILED, seat remains verified) -> orange dot visible again.
    trigger_reseat_while_collapsed("FAILED", reason="pro_unavailable", recovery="none")
    expect(dot).to_be_visible()

    # Viewing the second result and collapsing hides the dot again.
    ensure_drawer(True)
    expect(seat_panel.locator(".seat-results")).to_be_visible()
    ensure_drawer(False)
    expect(dot).to_be_hidden()
    assert len({op["request_id"] for op in posts}) == 2, f"{lang}: expected 2 distinct reseat ops"

    # 5. Unverified Claude member (seat=None / 待核实) -> orange dot visible when collapsed.
    page.locator('#membersCol .mrow[data-key="unv"]').click()
    ensure_drawer(False)
    expect(dot).to_be_visible()

    assert not faults, f"{lang}: page errors: {faults}"
    context.close()


def check(browser):
    for lang in ("zh", "en"):
        check_lang(browser, lang)
    print("seat dot browser (zh, en): ok")


if __name__ == "__main__":
    with sync_playwright() as runner, runner.chromium.launch(headless=True) as browser:
        check(browser)
