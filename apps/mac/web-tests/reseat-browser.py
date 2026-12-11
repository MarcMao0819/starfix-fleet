"""Run the real seat controls against intercepted board, submit and status responses."""
import argparse
import runpy
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

assets = runpy.run_path(str(Path(__file__).with_name("drafts-browser.py")))
matrix = [
    ("SKIP_BUSY", "draft", "none"), ("SKIP_BUSY", "interactive", "none"),
    ("SKIP_BUSY", "state_unknown", "none"), ("SKIP_BUSY", "operation_in_progress", "none"),
    ("SKIP_BUSY", "turn_busy", "none"), ("SKIP_BUSY", "not_foreground", "none"),
    ("NOT_FOUND", "member_missing", "none"), ("UNSUPPORTED", "not_claude", "none"),
    ("UNSUPPORTED", "binding_required", "none"), ("UNSUPPORTED", "unsupported_backend", "none"),
    ("SKIP_BIG", None, "none"), ("ALREADY", None, "none"),
    ("FAILED", "verification_failed", "restored_original"), ("FAILED", "startup_failed", "restored_original"),
    ("FAILED", "pro_unavailable", "none"), ("FAILED", "binding_changed", "none"),
    ("FAILED", "recovery_failed", "unverified"),
]


def run(browser, dest, lang):
    zh = lang == "zh"
    names = ["观测舰长", "校准员", "资料员"] if zh else ["Observatory", "Calibration", "Records"]
    a, b, other = roster = [
        dict(key=key, name=name, role=role, vendor=vendor, backend="tmux", main=role == "captain",
             captain=None if role == "captain" else "lead")
        for (key, role, vendor), name in zip([
            ("lead", "captain", "claude"), ("crew", "crew", "Claude"), ("log", "secretary", "codex")], names)]
    for member in (a, b):
        member.update(seat="main", can_reseat=True, reseat_reason=None)
    posts, polls, reads, faults = [], [], [], []
    outcomes = [("OK", None, "none"), ("SKIP_BUSY", "background_task", "none")]
    review = {}

    def refresh():
        page.evaluate("""async () => Fleet.receiveBoard(await (await fetch(Fleet.state.boardUrl)).json())""")

    mode = "poll"
    page = browser.new_page(viewport={"width": 1100, "height": 820}, reduced_motion="reduce")
    page.on("pageerror", lambda error: faults.append(str(error)))
    page.route("**/*", assets["fixture"])

    def board(route):
        reads.append(True)
        route.fulfill(json={"members": roster})

    def status(done):
        request = posts[-1]
        results = []
        for index, key in enumerate(request["members"]):
            member = next(row for row in roster if row["key"] == key)
            code, reason, recovery = outcomes[index]
            if done and code in ("OK", "ALREADY"):
                member["seat"] = request["seat"]
            if done and recovery == "unverified":
                member["seat"] = None
            results.append(dict(member=key, state="done" if done else "running" if index == 0 else "pending",
                                code=code if done else None, reason=reason if done else None,
                                recovery=recovery if done else "none", seat=member.get("seat")))
        return dict(request_id=request["request_id"], state="done" if done else "running", results=results)

    def submit(route):
        posts.append(route.request.post_data_json)
        if mode in ("timeout", "missing"):
            route.abort("timedout")
        elif isinstance(mode, int):
            route.fulfill(status=mode, json={})
        elif mode == "partial":
            snapshot = status(False)
            a["seat"] = posts[-1]["seat"]
            snapshot["results"][0].update(state="done", code="OK", seat=a["seat"])
            route.fulfill(status=202, json=snapshot)
        else:
            route.fulfill(status=202, json=status(mode == "immediate"))

    def poll(route):
        q = parse_qs(urlsplit(route.request.url).query)
        assert q == {"request_id": [posts[-1]["request_id"]]}
        polls.append(q)
        if mode in ("missing", "partial"):
            route.fulfill(status=404, json={})
        elif mode == 503:
            route.fulfill(status=503, json={})
        else:
            route.fulfill(json=status(True))

    page.route("**/api/board", board)
    page.route("**/api/reseat", submit)
    page.route("**/api/reseat-status?*", poll)
    page.route("**/api/transcripts?*", lambda route: route.fulfill(json={"members": {}}))
    page.add_init_script("window.sent=[];window.webkit={messageHandlers:{fleet:{postMessage:m=>sent.push(m)}}};")
    page.goto(assets["ORIGIN"] + "/client.html")
    page.evaluate("""([roster,lang])=>{
      Fleet.state.boardUrl=location.origin+'/api/board'; Fleet.setMembers(roster); Fleet.setLang(lang,true);
      Fleet.receiveUsage({quota:[{name:'Claude',week:62,short:78}],tokens:{live:[],spark:[]}});
      Fleet.refreshBoard();
    }""", [roster, lang])
    row = page.locator('#membersCol .mrow[data-key="lead"]')
    panel = page.locator("#memberSeat")
    batch = page.locator("#usagePop .seat-panel")
    dialog = page.locator(".seat-confirm[open]")
    shot = lambda name: page.screenshot(path=dest / f"{lang}-{name}.png", animations="disabled")
    main = "主号" if zh else "Main"
    pro = "2 号" if zh else "Seat 2"
    unknown = "待核实" if zh else "Unverified"
    go = batch.locator(".seat-controls button")
    expect(row.locator(".rail-seat")).to_have_text(main)
    row.click()
    expect(panel.locator(".seat-badge")).to_have_text(main)
    expect(panel.get_by_role("button")).to_have_text("切到 2 号" if zh else "Switch to Seat 2")
    shot("01-member")
    panel.get_by_role("button").click()
    expect(dialog).to_contain_text(names[0] + " · " + main + " → " + pro)
    expect(dialog).to_contain_text("会等它空闲后退出再用原会话续上" if zh else "resume the original conversation")
    rect = dialog.bounding_box()
    assert abs(rect["x"] + rect["width"]/2 - 550) < 2 and abs(rect["y"] + rect["height"]/2 - 410) < 2
    shot("02-confirm")
    dialog.locator("button").first.click()
    assert not posts
    page.locator("#usageCluster").click()
    expect(batch.locator("input")).to_have_count(2)

    def choose(keys):
        for key in keys:
            batch.locator(f'input[value="{key}"]').check()
        go.click()
        assert dialog.locator("li").count() == len(keys)
        for key in keys:
            expect(dialog).to_contain_text(next(row["name"] for row in roster if row["key"] == key))

    for box in batch.locator("input").all():
        box.check()
    shot("03-selected")
    choose(["lead", "crew"])
    shot("04-batch-confirm")
    dialog.locator("button").last.click()
    expect(batch.locator(".seat-result")).to_have_count(2)
    expect(go).to_be_disabled()
    shot("05-progress")
    expect(batch).to_contain_text("先停下监听" if zh else "Stop the listener")
    expect(batch).to_contain_text("检查是否需要重挂" if zh else "scheduled tasks or listeners")
    assert posts[-1]["members"] == ["lead", "crew"] and posts[-1]["seat"] == "pro"
    assert set(posts[-1]) == {"request_id", "members", "seat"}
    expect(batch.locator("input:checked")).to_have_count(0)
    shot("06-mixed")
    expect(row.locator(".rail-seat")).to_have_text(pro)

    review["batch result hidden on lead"] = panel.locator(".seat-results").count() == 0
    page.locator("#usageCluster").click()
    page.locator('#membersCol .mrow[data-key="crew"]').click()
    review["skipped member has no foreign result or reminder"] = panel.locator(".seat-results").count() == 0
    row.click()
    page.locator("#usageCluster").click()

    mode, outcomes = "timeout", [("ALREADY", None, "none")]
    choose(["crew"])
    dialog.locator("button").last.click()
    expect(batch).to_contain_text("正在用原请求编号" if zh else "original request ID")
    shot("07-rechecking")
    expect(batch.locator(".seat-result")).to_contain_text("已在目标座" if zh else "Already on target")
    assert posts[-1]["members"] == ["crew"] and len(posts) == 2 and len(polls) == 2

    mode = "immediate"
    for index in range(0, len(matrix), 2):
        outcomes = matrix[index:index+2]
        keys = ["lead", "crew"][:len(outcomes)]
        choose(keys)
        dialog.locator("button").last.click()
        lines = batch.locator(".seat-result")
        expect(lines).to_have_count(len(keys))
        for i, (code, reason, recovery) in enumerate(outcomes):
            words = page.evaluate("""([code,reason,recovery]) =>
                ClaudeSeats.resultText({state:'done',code,reason,recovery}).map(s=>Fleet.tr(s,Fleet.state.lang))""",
                                   [code, reason, recovery])
            for word in words:
                expect(lines.nth(i)).to_contain_text(word)
            if recovery == "unverified":
                expect(lines.nth(i)).to_contain_text(unknown)
            if reason == "unsupported_backend":
                expect(lines.nth(i)).to_contain_text("暂不支持，先迁入 tmux" if zh else "Not supported yet. Move into tmux first.")
            if reason in ("binding_required", "unsupported_backend"):
                lines.nth(i).get_by_role("button").click()
                assert page.evaluate("sent.at(-1).type") == "importFleet"
        shot(f"08-result-{index//2+1:02d}")

    for mode in (400, 413, 403, 409, "missing"):
        before = len(reads)
        choose(["lead"])
        dialog.locator("button").last.click()
        status_code = 404 if mode == "missing" else mode
        expected = page.evaluate("n=>Fleet.tr(ClaudeSeats.errors[n],Fleet.state.lang)", status_code)
        expect(batch.locator(".seat-results")).to_contain_text(expected)
        if mode == "missing":
            assert len(reads) > before
        shot(f"09-http-{status_code}")

    page.locator("#usageCluster").click()
    a.update(seat="pro", can_reseat=True, reseat_reason=None)
    page.evaluate("Fleet.refreshBoard()")
    reverse = panel.get_by_role("button", name="切到主号" if zh else "Switch to Main")
    expect(reverse).to_be_enabled()
    reverse.click()
    expect(dialog).to_contain_text(names[0] + " · " + pro + " → " + main)
    mode, outcomes = "immediate", [("OK", None, "none")]
    dialog.locator("button").last.click()
    expect(panel.locator(".seat-badge")).to_have_text(main)
    assert posts[-1]["seat"] == "main" and posts[-1]["members"] == ["lead"]
    shot("09-single-reverse")
    panel.locator(".seat-controls button").click()
    count_before = len(posts)
    a.update(can_reseat=False, reseat_reason="read_only")
    page.evaluate("Fleet.refreshBoard()")
    expect(dialog).to_have_count(0)
    assert len(posts) == count_before
    page.locator("#usageCluster").click()
    review["single result hidden in quota"] = batch.locator(".seat-results").count() == 0
    for reason in ("binding_required", "unsupported", "read_only", "legacy"):
        a.update(can_reseat=False, reseat_reason=reason)
        if reason == "legacy":
            for field in ("seat", "can_reseat", "reseat_reason"):
                a.pop(field)
        page.evaluate("Fleet.refreshBoard()")
        hint = page.evaluate("k=>Fleet.tr(ClaudeSeats.reasons[k],Fleet.state.lang)", reason)
        expect(batch.locator(".seat-entry").first).to_contain_text(hint)
        expect(batch.locator("input").first).to_be_disabled()
        shot("10-" + reason)
    page.locator("#usageCluster").click()
    expect(panel.locator(".seat-controls button").first).to_be_disabled()
    expect(panel.locator(".seat-badge")).to_have_text(unknown)
    shot("11-legacy-member")
    a.update(seat=None, can_reseat=True, reseat_reason=None)
    other.update(vendor="claude", seat="main", can_reseat=True, reseat_reason=None)
    refresh()
    page.locator("#usageCluster").click()
    choose(["lead"])
    other.update(can_reseat=False, reseat_reason="read_only")
    refresh()
    refresh()
    review["unrelated board refresh preserves confirmation"] = dialog.count() == 1
    page.evaluate("FleetModules.dismissUsage()")
    review["closing quota dismisses confirmation"] = dialog.count() == 0
    if dialog.count():
        dialog.locator("button").first.click()
    page.locator("#usageCluster").click()
    batch.locator('input[value="lead"]').uncheck()
    outcomes = [("ALREADY", None, "none")]
    mode = "poll"
    choose(["crew"])
    dialog.locator("button").last.click()
    expect(panel.locator(".seat-controls button")).to_be_disabled()
    review["unknown seat target disabled while busy"] = panel.locator("select").is_disabled()
    expect(batch.locator(".seat-result")).to_contain_text("已在目标座" if zh else "Already on target")
    expect(panel.locator("select")).to_be_enabled()

    mode = "partial"
    outcomes = [("OK", None, "none"), ("ALREADY", None, "none")]
    choose(["lead", "crew"])
    dialog.locator("button").last.click()
    expect(batch).to_contain_text(page.evaluate("Fleet.tr(ClaudeSeats.errors[404],Fleet.state.lang)"))
    lines = batch.locator(".seat-result")
    review["partial 404 preserves ordered names"] = lines.locator("b").all_text_contents() == names[:2]
    review["partial 404 identifies unknown row"] = lines.count() == 2 and (
        "状态待核实" if zh else "Status unverified") in lines.last.inner_text()
    review["partial 404 counts unknown separately"] = (
        "待核实 1" if zh else "Unverified 1") in batch.locator(".seat-results strong").inner_text()
    shot("12-partial-404")

    mode = 503
    choose(["crew"])
    dialog.locator("button").last.click()
    expect(batch).to_contain_text("正在用原请求编号" if zh else "original request ID")
    page.evaluate("FleetModules.dismissUsage(); Fleet.setBoard(location.origin+'/next/api/board')")
    refresh()
    polls_before = len(polls)
    page.wait_for_timeout(1800)
    review["old board polling stops"] = len(polls) == polls_before
    review["new board unlocked"] = panel.locator(".seat-controls button").is_enabled()
    iterm = dict(b, name="iTerm · " + names[1], backend="iterm", seat="main",
                 can_reseat=False, reseat_reason="unsupported_backend")
    tmux = dict(a, name="tmux · " + names[0], seat="main", can_reseat=True, reseat_reason=None)
    roster[:] = [tmux, iterm, dict(other, vendor="codex")]
    page.evaluate("rows => Fleet.setMembers(rows)", roster)
    refresh()
    hint = "暂不支持，先迁入 tmux" if zh else "Not supported yet. Move into tmux first."
    migrate = "迁入 tmux" if zh else "Move into tmux"
    switch = "切到 2 号" if zh else "Switch to Seat 2"
    page.locator('#membersCol .mrow[data-key="crew"]').click()
    expect(panel.get_by_role("button", name=switch)).to_be_disabled()
    expect(panel.locator(".seat-reason")).to_have_text(hint)
    def verify_migration(host):
        before = page.evaluate("sent.length")
        host.get_by_role("button", name=migrate).click()
        assert page.evaluate("n => sent.slice(n).some(m => m.type === 'importFleet')", before)

    verify_migration(panel)
    page.screenshot(path=dest / f"iterm-{lang}.png", animations="disabled")
    row.click()
    expect(panel.get_by_role("button", name=switch)).to_be_enabled()
    expect(panel.get_by_role("button", name=migrate)).to_have_count(0)
    page.screenshot(path=dest / f"tmux-{lang}.png", animations="disabled")
    page.locator("#usageCluster").click()
    entry = batch.locator(".seat-entry").filter(has_text=iterm["name"])
    expect(entry.locator("input")).to_be_disabled()
    expect(entry.locator(".seat-reason")).to_have_text(hint)
    verify_migration(entry)
    mode, outcomes = "immediate", [("OK", None, "none")]
    choose(["lead"])
    dialog.locator("button").last.click()
    expect(batch.locator(".seat-result")).to_contain_text("切座成功" if zh else "Switched")
    assert posts[-1]["members"] == ["lead"] and tmux["seat"] == "pro" and iterm["seat"] == "main"
    assert all(review.values()), [name for name, passed in review.items() if not passed]
    assert not faults, faults
    assert len({op["request_id"] for op in posts}) == len(posts)
    print(lang, len(posts), "submissions,", len(polls), "status reads,", len(reads), "board reads")
    page.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    directory = parser.parse_args().directory
    directory.mkdir(exist_ok=True, parents=True)
    with sync_playwright() as runner:
        with runner.chromium.launch(headless=True) as browser:
            for language in ("zh", "en"):
                run(browser, directory, language)
