"""Drive the shared member dialog through the sidebar against an intercepted board."""
import argparse
import runpy
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

assets = runpy.run_path(str(Path(__file__).with_name("drafts-browser.py")))
reasons = ("invalid_field invalid_parent invalid_model invalid_effort invalid_cwd read_only no_member "
           "no_operation confirmation_required stale_preview has_children binding_unknown ambiguous_terminal "
           "unsupported_backend closed_roster_pending request_id_conflict terminal_still_open "
           "register_failed launch_failed ready_failed terminal_exited trust_required welcome_failed finish_failed "
           "operation_failed").split()


def run(browser, dest, lang):
    zh = lang == "zh"
    page = browser.new_page(viewport={"width": 1080, "height": 760}, reduced_motion="reduce")
    page.set_default_timeout(3500)
    faults, writes, reads = [], [], []
    page.on("pageerror", lambda error: faults.append(str(error)))
    names = ["观测舰长", "校准员", "值班副舰长"] if zh else ["Observatory", "Calibration", "Watch lead"]
    rows = [dict(key=key, name=name, role=role, main=role == "captain", captain=None if role == "captain" else "lead",
                 backend="tmux", vendor="codex") for name, (key, role) in
            zip(names, [("lead", "captain"), ("sample", "crew"), ("deputy", "deputy")])]
    names[1] = "MiniMax QA"
    rows[1].update(name=names[1], vendor="opencode")
    live, blocked, failure, state = "idle", False, "", "done"
    create_error = None
    default_model = "minimax-cn-coding-plan/MiniMax-M4"
    flash_model = "minimax-cn-coding-plan/MiniMax-M3.1-Flash"
    profiles = {
        "google-ultra": "google-ai-plan/gemini-4-hydrogen",
        "gemini-api": "google/gemini-4-hydrogen",
        "openai-api": "openai/gpt-6.1-sol",
        "claude-api-1": "anthropic/claude-opus-5-5",
        "claude-api-2": "anthropic/claude-opus-5-5",
    }
    page.route("**/*", assets["fixture"])

    def serve(route):
        nonlocal blocked, create_error
        url = urlsplit(route.request.url)
        query = parse_qs(url.query)
        path = url.path.split("/")[-1]
        if path == "board":
            reads.append(True)
            data = {"members": rows}
        elif path == "member-options":
            data = dict(roles=["captain", "deputy", "crew"], parents=rows[:1] + rows[2:], vendors=[
                dict(id="codex", models=[dict(id="sample", efforts=["low", "high"])]),
                dict(id="claude", seats=["main", "pro"], default_seat="pro", models=[dict(id="default", efforts=[]), dict(id="sonnet", efforts=["low", "high"])]),
                dict(id="glm", models=[]),
                dict(id="minimax", default_model=default_model, models=[
                    dict(id=model, efforts=[]) for model in ("default", default_model, flash_model)]),
                dict(id="cursor-agent", models=[]),
                dict(id="agy", models=[]),
                dict(id="opencode", models=[], profiles=[dict(id=p, model=m) for p, m in profiles.items()]),
                dict(id="other", models=[])])
        elif path == "member-close-preview":
            key = query["member"][0]
            row = next(r for r in rows if r["key"] == key)
            children = [dict(**r, live="idle") for r in rows[1:]] if blocked and key == "lead" else []
            data = dict(member=key, name=row["name"], role=row["role"], children=children, live=live,
                        reason="has_children" if children else None, allowed=not children,
                        confirmation="single" if row["role"] == "crew" and live == "idle" else "double",
                        preview_id=None if children else "review-" + key)
            if row["backend"] == "iterm":
                data.update(backend="iterm", live="unknown", confirmation="double", allowed=False,
                            reason="unsupported_backend", preview_id=None)
        elif path in ("member-create", "member-close"):
            payload = route.request.post_data_json
            if path == "member-create" and create_error is not None:
                status, body = create_error
                create_error = None
                route.fulfill(status=status, json=body)
                return
            writes.append((path[7:], payload))
            if path == "member-close" and any(r["key"] == writes[-1][1]["member"] and r["backend"] == "iterm" for r in rows):
                route.fulfill(status=422, json={"error":"unsupported_backend","code":"UNSUPPORTED"})
                return
            route.fulfill(status=202, json={"request_id": writes[-1][1]["request_id"]})
            return
        elif path == "member-operation":
            action, payload = writes[-1]
            assert query["request_id"] == [payload["request_id"]]
            data = dict(action=action, request_id=payload["request_id"], state=state, member=payload.get("member", "new"),
                        step="verify_terminal", code="FAILED" if failure else "OK", reason=failure or None)
            if blocked and state == "done" and action == "close" and not failure:
                rows[:] = [r for r in rows if r["key"] != payload["member"]]
        else:
            data = {}
        route.fulfill(json=data)

    page.route("**/api/**", serve)
    page.add_init_script("window.imports=[];window.pickedPath='/fixture/selected';window.webkit={messageHandlers:{fleet:{postMessage(m){if(m.type==='importFleet') imports.push(m)}},memberWorkspace:{postMessage:async()=>window.pickedPath}}}")
    page.goto(assets["ORIGIN"] + "/client.html")
    page.evaluate("""([rows,lang])=>{Fleet.state.boardUrl=location.origin+'/api/board';
        Fleet.setMembers([...rows,{key:'clerk',name:'Desk',role:'secretary'}]); Fleet.setLang(lang,true); Fleet.refreshBoard();}""", [rows, lang])
    dialog = page.locator("dialog.member-ops-dialog[open]")
    def shot(name, prefix=None):
        if dest:
            filename = f"{prefix}-{lang}-{name}" if prefix else f"{lang}-{name}"
            page.screenshot(path=dest / (filename + ".png"), animations="disabled")
    def row_close(key):
        page.locator(f'#membersCol .mrow[data-key="{key}"] .member-close').click()
    def click(zh_text, en_text):
        dialog.get_by_role("button", name=zh_text if zh else en_text, exact=True).click()
    def cancel():
        click("取消", "Cancel")
        expect(dialog).to_have_count(0)
    def stamp(reason):
        return page.evaluate("([reason,lang])=>MemberOps.message(reason,lang)", [reason,lang])

    # The local row is missing a role; the board supplies it.
    page.wait_for_function("Fleet.state.board?.members?.some(m => m.key === 'sample')")
    page.evaluate("""Fleet.setMembers(Fleet.state.members.map(m =>
        m.key === 'sample' ? {...m,role:undefined} : m))""")
    clerk = page.locator('#membersCol .mrow[data-key="clerk"]')
    expect(clerk).to_be_visible()
    expect(clerk.locator(".member-close")).to_have_count(0)
    for key in ["lead", "deputy", "sample"]:
        expect(page.locator(f'#membersCol [data-key="{key}"] .member-close')).to_have_count(1)
    mm_row = page.locator('#membersCol .mrow[data-key="sample"]')
    expect(mm_row.locator(".mn")).to_contain_text("MiniMax QA")
    expect(mm_row.locator(".provider-icon")).to_have_attribute("href", "quota-icons/opencode.svg")
    expect(mm_row.locator(".ms .mx")).to_contain_text("opencode")
    def check_rail_foot():
        info = page.evaluate("""() => {
            const foot = document.querySelector('.rail-foot').getBoundingClientRect();
            const btns = [...document.querySelectorAll('.rail-foot button')].map(b => {
                const r = b.getBoundingClientRect();
                return { id: b.id, title: b.title, x: r.x, y: r.y, right: r.right, bottom: r.bottom,
                         w: r.width, h: r.height, sw: b.scrollWidth, cw: b.clientWidth };
            });
            return { footRight: foot.right, btns };
        }""")
        btns = info["btns"]
        assert len(btns) == 3, btns
        for b in btns:
            assert b["title"], b
            assert b["sw"] <= b["cw"] + 1, ("overflow", b)
            assert b["right"] <= info["footRight"] + 1, ("spill", b, info["footRight"])
        for i in range(len(btns)):
            for j in range(i + 1, len(btns)):
                a, b = btns[i], btns[j]
                overlap = a["x"] < b["right"] - 0.5 and b["x"] < a["right"] - 0.5 and a["y"] < b["bottom"] - 0.5 and b["y"] < a["bottom"] - 0.5
                assert not overlap, ("overlap", a, b)
    check_rail_foot()
    page.evaluate("document.documentElement.style.setProperty('--rail-w', '232px')")
    check_rail_foot()
    page.evaluate("document.documentElement.style.removeProperty('--rail-w')")
    page.set_viewport_size({"width": 680, "height": 700})
    check_rail_foot()
    page.set_viewport_size({"width": 1080, "height": 760})
    shot("secretary-row")
    page.locator('#membersCol .mrow[data-key="lead"]').click()
    page.locator("#addMemberBtn").click()
    assert dialog.locator("form").get_attribute("novalidate") is not None
    def field(key, tag="select"):
        return dialog.locator(f'.member-field[data-field="{key}"] {tag}')

    name = field("name", "input")
    role_select, parent, vendor, model, effort, seat, profile = (
        field(key) for key in ("role", "captain", "vendor", "model", "effort", "seat", "profile"))
    expect(name).to_have_attribute("maxlength", "40")
    # Custom validation reports inline field errors without native bubbles and clears on edit.
    name.fill("   ")
    parent.select_option("")
    click("新增成员", "Add member")
    expect(name).to_have_attribute("aria-invalid", "true")
    expect(name).to_have_attribute("aria-describedby", "memberOpsErr-name")
    expect(dialog.locator("#memberOpsErr-name")).to_be_visible()
    expect(dialog.locator("#memberOpsErr-name")).to_contain_text("成员名" if zh else "member name")
    expect(parent).to_have_attribute("aria-invalid", "true")
    expect(dialog.locator("#memberOpsErr-captain")).to_be_visible()
    shot("inline-validation")
    name.fill("!!!@@@###")
    parent.select_option("lead")
    click("新增成员", "Add member")
    expect(dialog.locator("#memberOpsErr-name")).to_be_visible()
    expect(dialog.locator("#memberOpsErr-name")).to_contain_text("字母、数字或汉字" if zh else "letter, digit")
    name.fill("Sample")
    expect(dialog.locator("#memberOpsErr-name")).to_be_hidden()
    expect(name).not_to_have_attribute("aria-invalid", "true")
    expect(dialog.locator("#memberOpsErr-captain")).to_be_hidden()
    name.fill("A" * 32)
    vendor.select_option("minimax")
    expect(dialog.locator("#memberOpsErr-name")).to_contain_text("31 个字" if zh else "31 characters")
    expect(name).to_have_value("A" * 32)
    click("新增成员", "Add member")
    expect(name).to_have_attribute("aria-invalid", "true")
    assert not writes
    vendor.select_option("codex")
    expect(dialog.locator("#memberOpsErr-name")).to_be_hidden()
    expect(name).to_have_value("A" * 32)
    name.fill("Sample")
    # Server 409 duplicate_name lands next to member name; 400 with field lands next to that field; without field lands at form top.
    create_error = (409, {"error": "duplicate_name", "field": "name"})
    click("新增成员", "Add member")
    expect(dialog.locator("#memberOpsErr-name")).to_be_visible()
    expect(dialog.locator("#memberOpsErr-name")).to_contain_text("同名" if zh else "already exists")
    expect(name).to_have_value("Sample")
    expect(name).to_have_attribute("aria-invalid", "true")
    create_error = (400, {"error": "invalid_cwd", "field": "cwd"})
    click("新增成员", "Add member")
    expect(dialog.locator("#memberOpsErr-cwd")).to_be_visible()
    expect(dialog.locator(".member-directory button").first).to_have_attribute("aria-invalid", "true")
    create_error = (400, {"error": "invalid_field"})
    click("新增成员", "Add member")
    expect(dialog.locator(".member-form-error")).to_be_visible()
    expect(dialog.locator(".member-form-error")).to_contain_text("成员名" if zh else "member name")
    # Grouped sections, vendor display names, equal heights, badges and no hole on captain role.
    assert dialog.locator("section.member-section").evaluate_all("els => els.map(e => e.dataset.section)") == ["basic", "terminal", "work"]
    assert dialog.locator("section[data-section='basic'] .member-field").evaluate_all("els => els.map(e => e.dataset.field)") == ["name", "role", "captain"]
    assert set(dialog.locator("section[data-section='terminal'] .member-field").evaluate_all(
        "els => els.map(e => e.dataset.field)")) == {"vendor", "model", "profile", "effort", "seat"}
    assert dialog.locator("section[data-section='work'] .member-field").evaluate_all("els => els.map(e => e.dataset.field)") == ["cwd", "brief"]
    assert vendor.locator("option").all_text_contents() == ["Codex", "Claude", "GLM", "MiniMax", "Cursor", "agy", "OpenCode", "other"]
    default_option = model.locator("option").first
    expect(default_option).to_have_text("默认" if zh else "Default")
    vendor.select_option("minimax")
    expect(default_option).to_have_text("默认（MiniMax-M4）" if zh else "Default (MiniMax-M4)")
    expect(model).to_have_value("")
    for choice in (default_model, flash_model, ""):
        model.select_option(choice)
        expect(effort).to_be_disabled()
    if dest:
        dialog.screenshot(path=dest / f"minimax-{lang}.png", animations="disabled")
    click("新增成员", "Add member")
    expect(dialog).to_contain_text("成员已新增" if zh else "Member added")
    assert {k: v for k, v in writes[-1][1].items() if k != "request_id"} == dict(
        name="Sample", role="crew", vendor="minimax", captain="lead")
    click("完成", "Done")
    for chosen, fixed_model in profiles.items():
        page.locator("#addMemberBtn").click()
        name.fill("Profile QA")
        expect(profile).to_be_hidden()
        vendor.select_option("opencode")
        expect(profile).to_be_visible()
        assert profile.locator("option").evaluate_all("els => els.map(e => e.value)") == ["", *profiles]
        profile.select_option(chosen)
        assert model.locator("option").evaluate_all("els => els.map(e => e.value)") == ["", fixed_model]
        model.select_option(fixed_model)
        expect(effort).to_be_disabled()
        click("新增成员", "Add member")
        expect(dialog).to_contain_text("成员已新增" if zh else "Member added")
        payload = writes[-1][1]
        assert (payload["vendor"], payload["profile"], payload["model"]) == ("opencode", chosen, fixed_model)
        click("完成", "Done")
    page.locator("#addMemberBtn").click()
    name.fill("Sample")
    expect(default_option).to_have_text("默认" if zh else "Default")
    heights = dialog.locator("form :is(input, select)").evaluate_all(
        "els => els.filter(e => e.getBoundingClientRect().height > 0).map(e => Math.round(e.getBoundingClientRect().height))"
    )
    assert len(set(heights)) == 1 and heights[0] >= 30, heights
    assert dialog.locator(".member-field .member-badge").count() == 10
    for role in ["captain", "deputy", "crew"]:
        role_select.select_option(role)
        if role != "captain":
            expect(parent).to_have_value("lead")
        else:
            expect(parent).to_be_hidden()
            assert abs(role_select.bounding_box()["width"] - name.bounding_box()["width"]) <= 2
        shot("create-" + role)
    model.select_option("sample")
    effort.select_option("high")
    expect(seat).to_be_hidden()
    vendor.select_option("claude")
    expect(seat).to_be_visible()
    expect(seat).to_have_value("pro")
    assert seat.locator("option").all_text_contents() == (["主号", "2 号"] if zh else ["Main", "Seat 2"])
    shot("claude-seat")
    seat.select_option("main")
    expect(seat).to_have_value("main")
    vendor.select_option("other")
    expect(model).to_be_disabled()
    expect(effort).to_be_disabled()
    expect(seat).to_be_hidden()
    disabled_style = model.evaluate("el => ({opacity: parseFloat(getComputedStyle(el).opacity), cursor: getComputedStyle(el).cursor, bg: getComputedStyle(el).backgroundColor})")
    enabled_style = vendor.evaluate("el => ({opacity: parseFloat(getComputedStyle(el).opacity), bg: getComputedStyle(el).backgroundColor})")
    assert disabled_style["opacity"] < enabled_style["opacity"] and disabled_style["cursor"] == "not-allowed" and disabled_style["bg"] != enabled_style["bg"], (disabled_style, enabled_style)
    expect(dialog.locator("#memberOpsHint-cwd")).to_have_text(
        "没有的文件夹请在选择面板里新建" if zh else "To use a new folder, create it in the folder picker."
    )
    expect(dialog.locator(".member-directory button").first).to_have_attribute("aria-describedby", "memberOpsHint-cwd")
    # Default create dialog with Claude seat visible fits in a 700px viewport without hiding its footer.
    vendor.select_option("claude")
    page.set_viewport_size({"width": 1120, "height": 700})
    fit = dialog.evaluate("""box => {
        const b = box.getBoundingClientRect();
        const f = box.querySelector('footer').getBoundingClientRect();
        return { sh: box.scrollHeight, ch: box.clientHeight, footBottom: f.bottom, boxBottom: b.bottom };
    }""")
    page.set_viewport_size({"width": 1080, "height": 760})
    assert fit["sh"] <= fit["ch"] + 2 and fit["footBottom"] <= fit["boxBottom"] + 1, fit
    vendor.select_option("other")
    # Very long chosen folder paths must stay strictly inside the card and middle-truncate cleanly.
    long_path = "/var/tmp/fixture/workspaces/team-alpha/nested-workspace/project-beta"
    page.evaluate("p => { window.pickedPath = p; }", long_path)
    click("选择文件夹…", "Choose folder…")
    dir_bounds = dialog.evaluate("""box => {
        const sec = box.querySelector('section[data-section="work"]').getBoundingClientRect();
        const dir = box.querySelector('.member-directory').getBoundingClientRect();
        const btns = [...box.querySelectorAll('.member-directory button')].map(b => b.getBoundingClientRect());
        return { secRight: sec.right, dirRight: dir.right, maxBtnRight: Math.max(...btns.map(r => r.right)) };
    }""")
    assert dir_bounds["dirRight"] <= dir_bounds["secRight"] + 1 and dir_bounds["maxBtnRight"] <= dir_bounds["dirRight"] + 1, dir_bounds
    click("恢复自动分配", "Use automatic workspace")
    page.evaluate("window.pickedPath = '/fixture/selected'")
    click("选择文件夹…", "Choose folder…")
    path_label = dialog.locator(".member-directory span")
    expect(path_label).to_have_text("/fixture/selected")
    expect(path_label).to_have_attribute("title", "/fixture/selected")
    expect(path_label.locator("bdi.member-path-head")).to_have_text("/fixture")
    expect(path_label.locator("bdi.member-path-tail")).to_have_text("/selected")
    shot("selected-folder")
    click("恢复自动分配", "Use automatic workspace")
    expect(path_label).not_to_have_attribute("title", "/fixture/selected")
    click("选择文件夹…", "Choose folder…")
    state = "running"
    click("新增成员", "Add member")
    expect(dialog.locator("button")).to_be_disabled()
    shot("progress")
    state = "done"
    expect(dialog).to_contain_text("成员已新增" if zh else "Member added")
    assert {k:v for k,v in writes[-1][1].items() if k != "request_id"} == dict(name="Sample",role="crew",vendor="other",captain="lead",cwd="/fixture/selected")
    shot("created")
    click("完成","Done")

    # Keep the lead expanded if the initial selection collapsed it.
    if not page.locator('#membersCol .mrow[data-key="sample"]').is_visible():
        page.locator('#membersCol .lead[data-key="lead"] .cap-chev').click()
    # Two identically named reports must be distinguishable at every confirmation.
    shared_name = "值班员" if zh else "Watch officer"
    for row in rows[1:]:
        row["name"] = shared_name
    live, blocked = "busy", True
    row_close("lead")
    expect(dialog.locator("li")).to_have_count(2)
    for item, key in zip(dialog.locator("li").all(), ["sample", "deputy"]):
        expect(item).to_contain_text(shared_name + " · " + key)
    shot("same-name-reports")
    cancel()
    for key in ["sample", "deputy"]:
        row_close(key)
        for second in [False, True]:
            expect(dialog.get_by_role("heading")).to_contain_text(shared_name + " · " + key)
            if second:
                dialog.locator("input").fill(key)
                expect(dialog.locator("footer button").last).to_be_disabled()
                dialog.locator("input").fill(shared_name)
                expect(dialog.locator("footer button").last).to_be_enabled()
            else:
                click("下一步", "Continue")
        cancel()
    for row, original in zip(rows, names):
        row["name"] = original
    live, blocked = "closed", False
    row_close("sample")
    expect(dialog).to_contain_text("已退出" if zh else "Exited")
    expect(dialog).not_to_contain_text("已关闭" if zh else "Closed")
    cancel()
    live, blocked = "idle", False
    row_close("sample")
    expect(dialog.get_by_role("button",name="确认关闭" if zh else "Confirm closure")).to_be_visible()
    rect=dialog.bounding_box()
    assert abs(rect["x"]+rect["width"]/2-540)<2 and abs(rect["y"]+rect["height"]/2-380)<2
    shot("crew-single")
    cancel()
    for key in ["lead","deputy"]:
        row_close(key)
        shot(key+"-first")
        click("下一步","Continue")
        expect(dialog.locator("footer button").last).to_be_disabled()
        dialog.locator("input").fill("incorrect")
        expect(dialog.locator("footer button").last).to_be_disabled()
        shot(key+"-name")
        cancel()
    for live in ["busy","draft","unknown"]:
        row_close("sample")
        click("下一步","Continue")
        expect(dialog).to_contain_text("以后能续接" if zh else "can be resumed")
        shot("crew-"+live)
        cancel()
    assert [(kind, body.get("vendor")) for kind, body in writes] == [
        ("create", "minimax"), *[("create", "opencode") for _ in profiles], ("create", "other")]
    live = "idle"
    for failure in reasons:
        row_close("sample")
        click("确认关闭","Confirm closure")
        expect(dialog).to_contain_text(stamp(failure))
        shot("error-"+failure)
        click("返回","Back")
    failure = ""
    # An outstanding close event from the child must not affect a freshly opened form.
    blocked = True
    row_close("lead")
    dialog.locator("li button").first.click()
    expect(dialog.get_by_role("heading")).to_contain_text(names[1] + " · sample")
    blocked = False
    click("确认关闭", "Confirm closure")
    expect(dialog).to_contain_text("名单移除" if zh else "has been removed")
    dialog.evaluate("""box => {
        box.close();
        FleetClient.openMemberOperation({action:'create',key:'lead'});
    }""")
    name.fill("New sample")
    vendor.select_option("claude")
    expect(seat).to_have_value("pro")
    click("新增成员", "Add member")
    expect(dialog).to_contain_text("成员已新增" if zh else "Member added")
    assert writes[-1][1].get("vendor") == "claude" and writes[-1][1].get("seat") == "pro"
    expect(dialog.get_by_role("button", name="返回上级，重新预览" if zh else "Review parent again")).to_have_count(0)
    expect(page.locator("dialog.member-ops-dialog")).to_have_count(1)
    click("完成", "Done")

    # Closing a native dialog outside its own Cancel/Done path must not transfer its poll.
    row_close("sample")
    state = "running"
    click("确认关闭", "Confirm closure")
    expect(dialog.locator("button")).to_be_disabled()
    dialog.evaluate("box => box.close()")
    row_close("deputy")
    opened_while_busy = dialog.count()
    with page.expect_response(lambda res: urlsplit(res.url).path == "/api/board"):
        state = "done"
    assert opened_while_busy == 0, "A second member dialog opened during the original poll"
    expect(page.locator("dialog.member-ops-dialog")).to_have_count(0)
    row_close("deputy")
    expect(dialog.get_by_role("heading")).to_contain_text(names[2] + " · deputy")
    cancel()

    blocked = True
    row_close("lead")
    expect(dialog.locator("li")).to_have_count(2)
    shot("direct-reports")
    for child in ["sample","deputy"]:
        dialog.locator("li button").first.click()
        if child=="deputy":
            click("下一步","Continue")
            dialog.locator("input").fill(names[2])
        click("确认关闭","Confirm closure")
        expect(dialog).to_contain_text("名单移除" if zh else "has been removed")
        assert writes[-1][1]["member"]==child and set(writes[-1][1])=={"member","request_id","preview_id","confirmation"}
        shot("removed-"+child)
        click("返回上级，重新预览","Review parent again")
    click("下一步","Continue")
    dialog.locator("input").fill(names[0])
    click("确认关闭","Confirm closure")
    expect(dialog).to_contain_text("名单移除" if zh else "has been removed")
    shot("lead-removed")
    click("完成", "Done")

    # An old tmux preview can also become an iTerm refusal at submit time.
    iterm = dict(key="iterm-sample", name="iTerm", role="crew", backend="iterm", vendor="codex", captain="lead")
    rows[:] = [dict(key="lead", name=names[0], role="captain", backend="tmux", vendor="codex", main=True),
               iterm, dict(iterm, key="tmux-sample", name="tmux", backend="tmux")]
    def refresh_fixture_roster():
        page.evaluate("""rows=>{Fleet.setMembers([...rows,{key:'clerk',name:'Desk',role:'secretary'}]);
            Fleet.refreshBoard();}""", rows)
    refresh_fixture_roster()
    page.wait_for_function("Fleet.state.board?.members?.some(m=>m.key==='iterm-sample')")
    if not page.locator('#membersCol .mrow[data-key="iterm-sample"]').is_visible():
        page.locator('#membersCol .lead[data-key="lead"] .cap-chev').click()
    start_writes = len(writes)
    move = dialog.get_by_role("button", name="迁入 tmux" if zh else "Move into tmux", exact=True)
    explanation = "暂不支持，先迁入 tmux" if zh else "Not supported yet. Move into tmux first."
    for attempt, stage in enumerate(["preview", "submit-422"]):
        if attempt:
            iterm["backend"] = "tmux"
        row_close("iterm-sample")
        if attempt:
            expect(dialog.locator("footer button.primary")).to_be_enabled()
            iterm["backend"] = "iterm"
            click("确认关闭", "Confirm closure")
        expect(dialog.get_by_role("status")).to_have_text(explanation)
        expect(dialog.locator("footer button.primary")).to_have_count(0)
        expect(move).to_be_visible()
        shot(stage, prefix="iterm")
        assert page.evaluate("imports.length") == attempt
        move.click()
        assert page.evaluate("imports") == [{"type":"importFleet"}] * (attempt + 1)
        assert len(writes) == start_writes + attempt
        click("返回", "Back")

    row_close("tmux-sample")
    expect(move).to_have_count(0)
    expect(dialog.locator("footer button.primary")).to_be_enabled()
    shot("confirm", prefix="tmux")
    click("确认关闭", "Confirm closure")
    expect(dialog).to_contain_text("名单移除" if zh else "has been removed")
    expect(move).to_have_count(0)
    assert writes[-1][1]["member"] == "tmux-sample" and len(writes) == start_writes + 2
    assert {r["key"] for r in rows} == {"lead", "iterm-sample"}
    refresh_fixture_roster()
    expect(page.locator('#membersCol .mrow[data-key="tmux-sample"]')).to_have_count(0)
    shot("closed", prefix="tmux")
    assert not faults and len({body["request_id"] for _,body in writes})==len(writes)
    assert len(reads)>=len(writes)
    print(lang,len(writes),"operations;",len(reads),"board reads")
    page.close()


def check_motion(browser, reduced):
    page = browser.new_page(viewport={"width": 1080, "height": 760}, reduced_motion="reduce" if reduced else "no-preference")
    page.set_default_timeout(3500)
    faults, step_seq = [], ["register", "ready", "welcome"]
    step_idx, op_state = 0, "running"
    page.on("pageerror", lambda error: faults.append(str(error)))
    rows = [dict(key="lead", name="观测舰长", role="captain", main=True, backend="tmux", vendor="codex")]
    page.route("**/*", assets["fixture"])

    def serve(route):
        nonlocal step_idx
        url = urlsplit(route.request.url)
        path = url.path.split("/")[-1]
        if path == "board":
            route.fulfill(json={"members": rows})
        elif path == "member-options":
            route.fulfill(json=dict(roles=["captain", "deputy", "crew"], parents=rows, vendors=[
                dict(id="codex", models=[dict(id="default", efforts=[])]),
                dict(id="claude", seats=["main", "pro"], default_seat="pro", models=[dict(id="default", efforts=[])]),
            ]))
        elif path == "member-create":
            route.fulfill(status=202, json={"request_id": route.request.post_data_json["request_id"]})
        elif path == "member-operation":
            req_id = parse_qs(url.query)["request_id"][0]
            cur_step = step_seq[min(step_idx, len(step_seq) - 1)]
            if step_idx < len(step_seq) - 1:
                step_idx += 1
            route.fulfill(json=dict(action="create", request_id=req_id, state=op_state,
                                    member="new", step=cur_step, code="OK", reason=None))
        else:
            route.fulfill(json={})

    page.route("**/api/**", serve)
    page.add_init_script("window.webkit={messageHandlers:{fleet:{postMessage(){}}}}")
    page.goto(assets["ORIGIN"] + "/client.html")
    page.evaluate("""rows=>{Fleet.state.boardUrl=location.origin+'/api/board';
        Fleet.setMembers([...rows,{key:'clerk',name:'Desk',role:'secretary'}]); Fleet.setLang('zh',true); Fleet.refreshBoard();}""", rows)
    page.wait_for_function("Fleet.state.board?.members?.some(m => m.key === 'lead')")

    def dur(selector, prop):
        raw = page.locator(selector).first.evaluate(f"el => getComputedStyle(el).{prop}")
        first = raw.split(",")[0].strip()
        return float(first[:-2]) if first.endswith("ms") else float(first[:-1]) * 1000.0

    def check_ms(val, label):
        if reduced:
            assert val == 0.0, (label, val)
        else:
            assert 150.0 <= val <= 250.0, (label, val)

    page.locator("#addMemberBtn").click()
    dialog = page.locator("dialog.member-ops-dialog[open]")
    expect(dialog.locator("form")).to_be_visible()
    expect(dialog.locator('select option[value="minimax"]')).to_have_count(0)
    check_ms(dur("dialog.member-ops-dialog[open]", "animationDuration"), "dialogIn")
    check_ms(dur(".member-row-split", "transitionDuration"), "row")

    # Inline error animation duration
    dialog.get_by_role("button", name="新增成员", exact=True).click()
    expect(dialog.locator("#memberOpsErr-name")).to_be_visible()
    check_ms(dur("#memberOpsErr-name", "animationDuration"), "error")

    # Role toggle hides parent cleanly (instant under reduced motion, animated otherwise)
    dialog.locator('[data-field="role"] select').select_option("captain")
    if reduced:
        assert dialog.locator('.member-field[data-field="captain"]').evaluate("el => el.hidden") is True
    else:
        expect(dialog.locator('.member-field[data-field="captain"]')).to_be_hidden()

    # Cancel closes dialog.open synchronously without blocking; exit animation respects reduced motion
    close_info = dialog.evaluate("""box => {
        box.querySelector('footer button').click();
        const closing = document.querySelector('dialog.member-ops-dialog.is-closing');
        const dur = closing ? getComputedStyle(closing).animationDuration : '0s';
        return { openAfterClick: box.open, hasClosing: Boolean(closing), dur };
    }""")
    assert close_info["openAfterClick"] is False, close_info
    if reduced:
        assert close_info["hasClosing"] is False, close_info
        expect(page.locator("dialog.member-ops-dialog")).to_have_count(0)
    else:
        assert close_info["hasClosing"] is True, close_info
        raw_out = close_info["dur"].split(",")[0].strip()
        out_ms = float(raw_out[:-2]) if raw_out.endswith("ms") else float(raw_out[:-1]) * 1000.0
        assert 150.0 <= out_ms <= 250.0, out_ms
        expect(page.locator("dialog.member-ops-dialog")).to_have_count(0)

    # Progress step transitions
    page.locator("#addMemberBtn").click()
    expect(dialog.locator("form")).to_be_visible()
    dialog.locator('[data-field="name"] input').fill("Motion test")
    dialog.locator('[data-field="role"] select').select_option("captain")
    dialog.get_by_role("button", name="新增成员", exact=True).click()
    expect(dialog.locator(".member-progress-fill")).to_be_visible()
    check_ms(dur(".member-progress-fill", "transitionDuration"), "stepBar")
    expect(dialog.locator('.member-steps li[data-step="welcome"]')).to_have_class("is-active")
    expect(dialog.locator('.member-steps li[data-step="register"]')).to_have_class("is-done")
    expect(dialog.locator(".member-progress-status")).to_have_text("正在发送欢迎语")
    check_ms(dur(".member-progress-status.is-step-changed", "animationDuration"), "stepText")
    op_state = "done"
    expect(dialog).to_contain_text("成员已新增")
    dialog.get_by_role("button", name="完成", exact=True).click()
    expect(page.locator("dialog.member-ops-dialog")).to_have_count(0)
    assert not faults, faults
    page.close()


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("directory",nargs="?",type=Path)
    dest=parser.parse_args().directory
    if dest:
        dest.mkdir(exist_ok=True,parents=True)
    with sync_playwright() as runner, runner.chromium.launch(headless=True) as browser:
        for language in ("zh","en"):
            run(browser,dest,language)
        for reduced in (False, True):
            check_motion(browser, reduced)
