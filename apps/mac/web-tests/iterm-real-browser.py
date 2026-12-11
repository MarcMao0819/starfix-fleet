"""Replay the paired iTerm backend fields through the real seat and closure screens."""
import argparse
import runpy
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

assets = runpy.run_path(str(Path(__file__).with_name("drafts-browser.py")))
# Field shapes recorded from the paired backend. An unproven iTerm row is refused
# before any terminal is touched; a proven one previews and completes like a tmux row.
UNPROVEN = dict(backend="iterm", live="unknown", confirmation="double", allowed=False,
                reason="binding_unknown", preview_id=None)


def run(browser, dest, lang):
    zh = lang == "zh"
    names = ["观测舰长", "绑定不全", "换座样本", "记录员", "补核样本"] if zh else [
        "Observatory", "Unproven", "Seat sample", "Records", "Late check"]
    lead, ghost, seat, tmux, late = roster = [
        dict(key=key, name=name, role=role, vendor=vendor, backend=backend,
             captain=None if key == "lead" else "lead", main=key == "lead")
        for (key, role, vendor, backend), name in zip([
            ("lead", "captain", "codex", "tmux"), ("ghost", "crew", "claude", "iterm"),
            ("seat", "crew", "claude", "iterm"), ("tmux", "crew", "claude", "tmux"),
            ("late", "crew", "claude", "iterm")], names)]
    for member in (seat, tmux, late):
        member.update(seat="main", can_reseat=True, reseat_reason=None)
    ghost.update(seat=None, can_reseat=False, reseat_reason="binding_required")
    posts, polls, writes, reads, faults = [], [], [], [], []
    ambiguity = False
    page = browser.new_page(viewport={"width": 1100, "height": 820}, reduced_motion="reduce")
    page.set_default_timeout(3500)
    page.on("pageerror", lambda error: faults.append(str(error)))
    page.route("**/*", assets["fixture"])

    def status(request, done):
        results = []
        for key in request["members"]:
            member = next(row for row in roster if row["key"] == key)
            if done and member["can_reseat"]:
                member["seat"] = request["seat"]
            results.append(dict(member=key, state="done" if done else "running", code="OK" if done else None,
                                reason=None, recovery="none" if done else None, seat=member.get("seat")))
        return dict(request_id=request["request_id"], state="done" if done else "running", results=results)

    def serve(route):
        nonlocal ambiguity
        url = urlsplit(route.request.url)
        query = parse_qs(url.query)
        path = url.path.split("/")[-1]
        if path == "board":
            reads.append(True)
            data = {"members": roster}
        elif path == "reseat":
            posts.append(route.request.post_data_json)
            route.fulfill(status=202, json=status(posts[-1], True))
            return
        elif path == "reseat-status":
            assert query == {"request_id": [posts[-1]["request_id"]]}
            polls.append(query)
            route.fulfill(json=status(posts[-1], True))
            return
        elif path == "member-close-preview":
            key = query["member"][0]
            member = next(row for row in roster if row["key"] == key)
            data = dict(member=key, name=member["name"], role=member["role"], children=[])
            if member["backend"] == "iterm" and not member["can_reseat"]:
                data.update(UNPROVEN, reason="ambiguous_terminal" if ambiguity else "binding_unknown")
            else:
                data.update(backend=member["backend"], live="idle", confirmation="single",
                            allowed=True, reason=None, preview_id="review-" + key)
        elif path in ("member-create", "member-close"):
            writes.append((path[7:], route.request.post_data_json))
            if writes[-1][1]["member"] == "late":
                # The terminal could be previewed but not proven again at confirmation.
                route.fulfill(status=409, json={"error": "binding_unknown"})
                return
            route.fulfill(status=202, json={"request_id": writes[-1][1]["request_id"]})
            return
        elif path == "member-operation":
            action, payload = writes[-1]
            assert query["request_id"] == [payload["request_id"]]
            data = dict(action=action, request_id=payload["request_id"], state="done",
                        member=payload.get("member", "new"), code="OK", reason=None)
            roster[:] = [row for row in roster if row["key"] != payload.get("member")]
        else:
            data = {}
        route.fulfill(json=data)

    page.route("**/api/**", serve)
    page.route("**/api/transcripts?*", lambda route: route.fulfill(json={"members": {}}))
    page.add_init_script("window.imports=[];window.webkit={messageHandlers:{fleet:{postMessage(m){"
                         "if(m.type==='importFleet') imports.push(m)}}}};")
    page.goto(assets["ORIGIN"] + "/client.html")
    page.evaluate("""([roster,lang])=>{Fleet.state.boardUrl=location.origin+'/api/board';
        Fleet.setMembers([...roster,{key:'clerk',name:'Desk',role:'secretary'}]);
        Fleet.setLang(lang,true); Fleet.refreshBoard();}""", [roster, lang])
    page.wait_for_function("Fleet.state.board?.members?.length===5")
    dialog = page.locator("dialog.member-ops-dialog[open]")
    panel = page.locator("#memberSeat")
    confirm = page.locator(".seat-confirm[open]")
    migrate = "迁入 tmux" if zh else "Move into tmux"
    switch = "切到 2 号" if zh else "Switch to Seat 2"

    def shot(name):
        if dest:
            page.screenshot(path=dest / f"{name}-{lang}.png", animations="disabled")

    def select(key):
        row = page.locator(f'#membersCol .mrow[data-key="{key}"]')
        if not row.is_visible():
            page.locator('#membersCol .lead[data-key="lead"] .cap-chev').click()
        row.click()
        info_btn = page.locator('#memberInfoBtn')
        if info_btn.is_visible() and info_btn.get_attribute('aria-expanded') != 'true':
            info_btn.click()

    def row_close(key):
        page.locator(f'#membersCol .mrow[data-key="{key}"] .member-close').click()

    def message(reason):
        return page.evaluate("([reason,lang])=>MemberOps.message(reason,lang)", [reason, lang])

    def click(zh_text, en_text):
        dialog.get_by_role("button", name=zh_text if zh else en_text, exact=True).click()

    # An unproven iTerm member: the seat panel explains and offers migration.
    select("ghost")
    expect(panel.get_by_role("button", name="切座" if zh else "Switch seat")).to_be_disabled()
    hint = "需要先核实会话绑定，可迁入 tmux" if zh else "Verify the session binding or move the session into tmux."
    expect(panel.locator(".seat-reason")).to_have_text(hint)
    panel.get_by_role("button", name=migrate).click()
    assert page.evaluate("imports") == [{"type": "importFleet"}]
    assert not posts
    shot("ghost-reseat")

    # Its closure preview is refused without a ticket; migration is the only way on.
    row_close("ghost")
    text = "无法核实终端归属，已保留登记。" if zh else "Terminal ownership is unclear. The registration was kept."
    assert message("binding_unknown") == text
    expect(dialog.get_by_role("status")).to_have_text(text)
    expect(dialog.locator("footer button.primary")).to_have_count(0)
    expect(dialog.get_by_role("button", name=migrate, exact=True)).to_be_visible()
    shot("ghost-close")
    dialog.get_by_role("button", name=migrate, exact=True).click()
    assert page.evaluate("imports") == [{"type": "importFleet"}] * 2
    assert not writes
    click("返回", "Back")
    ambiguity = True
    row_close("ghost")
    assert message("ambiguous_terminal") == (
        "终端由多个会话共用，无法单独安全关闭。" if zh else "The terminal is shared and cannot be closed independently.")
    expect(dialog.get_by_role("status")).to_have_text(message("ambiguous_terminal"))
    expect(dialog.get_by_role("button", name=migrate, exact=True)).to_be_visible()
    shot("ambiguous-close")
    click("返回", "Back")
    ambiguity = False

    # A proven iTerm member: the board row allows the switch and the result shows the new seat.
    select("seat")
    expect(panel.get_by_role("button", name=switch)).to_be_enabled()
    expect(panel.get_by_role("button", name=migrate)).to_have_count(0)
    panel.get_by_role("button", name=switch).click()
    expect(confirm).to_contain_text(names[2] + " · " + ("主号 → 2 号" if zh else "Main → Seat 2"))
    confirm.locator("button").last.click()
    expect(panel.locator(".seat-result")).to_contain_text("切座成功 · 2 号" if zh else "Switched · Seat 2")
    assert posts[-1] == {"request_id": posts[-1]["request_id"], "members": ["seat"], "seat": "pro"}
    assert seat["seat"] == "pro" and ghost["seat"] is None
    shot("verified-reseat")

    # Its closure preview carries a ticket and completes after one confirmation.
    row_close("seat")
    expect(dialog.locator("footer button.primary")).to_be_enabled()
    expect(dialog.get_by_role("button", name=migrate)).to_have_count(0)
    click("确认关闭", "Confirm closure")
    expect(dialog).to_contain_text("名单移除" if zh else "has been removed")
    assert writes[-1][1] == {"member": "seat", "preview_id": "review-seat", "confirmation": "single",
                             "request_id": writes[-1][1]["request_id"]}
    shot("verified-close")
    click("完成", "Done")
    page.wait_for_function("!Fleet.state.board?.members?.some(m=>m.key==='seat')")

    # A preview that cannot be proven again at confirmation keeps the roster and offers migration.
    row_close("late")
    expect(dialog.locator("footer button.primary")).to_be_enabled()
    click("确认关闭", "Confirm closure")
    expect(dialog.get_by_role("status")).to_have_text(message("binding_unknown"))
    expect(dialog.get_by_role("button", name=migrate, exact=True)).to_be_visible()
    assert len(writes) == 2 and page.evaluate("imports.length") == 2
    shot("late-close")
    click("返回", "Back")

    # A tmux member keeps both operations.
    select("tmux")
    expect(panel.get_by_role("button", name=switch)).to_be_enabled()
    panel.get_by_role("button", name=switch).click()
    confirm.locator("button").last.click()
    expect(panel.locator(".seat-result")).to_contain_text("切座成功" if zh else "Switched")
    assert posts[-1]["members"] == ["tmux"] and tmux["seat"] == "pro"
    shot("tmux-reseat")
    row_close("tmux")
    expect(dialog.locator("footer button.primary")).to_be_enabled()
    click("确认关闭", "Confirm closure")
    expect(dialog).to_contain_text("名单移除" if zh else "has been removed")
    assert writes[-1][1]["member"] == "tmux" and writes[-1][1]["confirmation"] == "single"
    shot("tmux-close")
    click("完成", "Done")
    assert not faults, faults
    assert len({op["request_id"] for op in posts}) == len(posts) == 2
    assert len({body["request_id"] for _, body in writes}) == len(writes) == 3
    print(lang, len(posts), "seat switches,", len(writes), "closure submits,", len(reads), "board reads")
    page.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", nargs="?", type=Path)
    directory = parser.parse_args().directory
    if directory:
        directory.mkdir(exist_ok=True, parents=True)
    with sync_playwright() as runner, runner.chromium.launch(headless=True) as browser:
        for language in ("zh", "en"):
            run(browser, directory, language)
