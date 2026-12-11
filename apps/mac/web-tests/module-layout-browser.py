"""Exercise the same hit targets, pointer capture and locked controls as the client."""
import runpy
import json
import os
from urllib.parse import parse_qs, urlparse
from pathlib import Path
from playwright.sync_api import sync_playwright, expect

fixture = runpy.run_path(str(Path(__file__).with_name("drafts-browser.py")))
with sync_playwright() as driver:
    browser = driver.chromium.launch(headless=True)
    page = browser.new_page(viewport={"width":1100, "height":730}, reduced_motion="reduce")
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.route("**/*", fixture["fixture"])
    records = {key: [
        {"id": key + "-question", "type": "text", "role": "user", "text": key + " question"},
        {"id": key + "-think", "type": "thinking", "role": "assistant", "text": "thinking"},
        {"id": key + "-tool", "type": "tool_call", "tool": {"call_id": "call", "name": "Read"}},
        {"id": key + "-answer", "type": "text", "role": "assistant", "text": key + " answer"},
    ] for key in ("a", "b")}
    pending = []
    events = []
    def transcripts(route):
        query = parse_qs(urlparse(route.request.url).query)
        batch = json.loads(query["batch"][0])
        members = {}
        for request in batch:
            key = request["member"]
            rows = records.get(key, [])
            members[key] = {"messages": rows[int(request.get("after", 0)):],
                            "after": str(len(rows)), "pending": pending if key == "b" else [],
                            "reason": "" if rows else "会话尚无可显示的消息"}
        start = int(query.get("sends_after", ["0"])[0])
        route.fulfill(json={"members": members, "sends": {"after": str(len(events)), "events": events[start:]}})
    page.route("**/api/transcripts?*", transcripts)
    page.add_init_script("""window.commands=[];window.webkit={messageHandlers:{fleet:{
        postMessage: message=>commands.push(message)}}}""")
    page.goto(fixture["ORIGIN"] + "/client.html")
    page.evaluate("roster=>{ Fleet.state.boardUrl = location.origin + '/api/board'; Fleet.setMembers(roster); }", fixture["ROSTER"])
    btn = page.locator("#newCaptainBtn")
    original = btn.bounding_box()
    page.evaluate("FleetClient.setMoveMode({active:true})")
    handle = page.locator('[data-module=captain]')
    expect(handle).to_be_visible()
    def drag(node, end_x, end_y):
        box = node.bounding_box()
        x,y = box["x"] + 5,box["y"] + 5
        page.mouse.move(x,y)
        page.mouse.down()
        page.mouse.move(end_x,end_y,steps=9)
        page.mouse.up()
        page.evaluate("new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))")
    drag(handle,1100-original["width"]+4,6)
    moved = btn.bounding_box()
    assert moved["x"] + moved["width"] >= 1090 and moved["y"] <= 10,moved
    assert handle.locator(".module-resize:visible").count() == 0
    tree=page.locator("#membersCol")
    tree_handle=page.locator('[data-module=tree]')
    drag(tree_handle,350,72)
    floating=tree.bounding_box()
    edge=tree_handle.locator('[data-edge=se]')
    expect(edge).to_be_visible()
    r=edge.bounding_box()
    drag(edge,r["x"]+46,r["y"]-42)
    resized=tree.bounding_box()
    assert resized["width"]>floating["width"]+20 and resized["height"]<floating["height"]-16,(resized,floating)
    tree_handle.focus()
    tree_handle.press("Shift+ArrowRight")
    page.wait_for_function("x=>Math.abs(document.querySelector('#membersCol').getBoundingClientRect().x-x)<1",arg=resized["x"]+10)
    tree_handle.press("ArrowLeft")
    resized=tree.bounding_box()
    page.evaluate("FleetClient.setMoveMode({active:false})")
    expect(handle).to_be_hidden()
    drag(btn,400,350)
    assert btn.bounding_box()==moved
    page.set_viewport_size({"width":880,"height":584})
    page.wait_for_function("document.querySelector('#newCaptainBtn').getBoundingClientRect().right<=881")
    page.wait_for_function("w=>Math.abs(document.querySelector('#membersCol').getBoundingClientRect().width-w)<1",arg=resized["width"]*.8)
    smaller=tree.bounding_box()
    assert abs(smaller["width"]-resized["width"]*.8)<1 and abs(smaller["x"]-resized["x"]*.8)<1,(smaller,resized)
    page.evaluate("FleetModules.restore({})")
    assert btn.bounding_box()["x"]<160
    btn.click()
    expect(page.locator("#newCaptainDialog")).to_be_visible()
    page.locator("#newCaptainDialog").evaluate("dialog=>dialog.close()")
    page.evaluate("""Fleet.receiveUsage({tokens:{per_min:12,spark:[1,3]},quota:[{name:'Codex',week:19}]});
                     FleetClient.setMoveMode({active:true})""")
    def detach(key):
        page.evaluate("""key=>{
          const handle=document.querySelector('[data-module="'+key+'"]');
          if (!handle) throw Error('Missing handle '+key);
          handle.dispatchEvent(new PointerEvent('pointerdown',{bubbles:true,button:0,pointerId:1,clientX:20,clientY:20}));
          for(const type of ['pointermove','pointerup']) window.dispatchEvent(new PointerEvent(type,{pointerId:1,clientX:innerWidth+66,clientY:100}));
        }""",key)
    page.keyboard.down("Alt")
    expect(page.locator('[data-module="quota-Codex"]')).to_be_visible()
    detach("quota-Codex")
    page.keyboard.up("Alt")
    page.evaluate("Fleet.receiveUsage({tokens:{per_min:15,spark:[2,5]},quota:[{name:'Codex',week:47}]})")
    page.wait_for_function("FleetModules.all('.module-pop .uc-meter').some(n=>n.textContent.includes('47%'))")
    page.evaluate("FleetClient.openMember({key:'a',name:'观测员甲'})")
    field=page.locator("#memberInput")
    expect(field).to_have_attribute("placeholder","发给 观测员甲…")
    field.fill("桌面草稿")
    chip=page.locator("#memberComposer .module-to-chip")
    expect(chip).to_contain_text("观测员甲")
    expect(chip.locator("svg")).to_be_visible()
    # The remaining visible modules on this screen can all be removed, including the mode switch itself.
    ids = ["title","status","tokens","quota","move","language","tree","team","captain","import","remote","member","composer"]
    for key in ids:
        detach(key)
    page.wait_for_function("!document.getElementById('memberInput') && !document.getElementById('newCaptainBtn')")
    assert page.evaluate("!document.querySelector('#shell #tokenModule,#shell #quotaModule,#shell #membersCol,#shell #clientTitle')")
    expect(page.locator("#moduleEmpty")).to_be_hidden()
    home = page.locator("#memberTranscript")
    desktop = next(p for p in page.context.pages if p != page and p.locator("#memberTranscript").count())
    outside = desktop.locator("#memberTranscript")
    for view in (home, outside):
        expect(view).to_be_visible()
        expect(view).to_contain_text("a answer")
    expect(home.locator(".chat-thinking")).to_have_count(1)
    expect(home.locator(".chat-tool")).to_have_count(1)
    expect(outside.locator(".chat-thinking,.chat-tool")).to_have_count(0)
    expect(page.locator("#viewTerminal")).to_be_visible()
    expect(page.locator("#memberInput")).to_have_count(0)
    expect(page.locator("#memberHint")).to_be_hidden()
    assert page.evaluate("FleetModules.find('memberInput').placeholder.includes('观测员甲')")
    assert page.evaluate("!!FleetModules.find('memberInput').closest('.composer').querySelector('#memberNote')")
    def send_result(status):
        page.evaluate("""status => {
            const input = FleetModules.find('memberInput');
            input.value = '核对记录';
            input.dispatchEvent(new Event('input', {bubbles:true}));
            FleetModules.find('memberSend').click();
            const request = commands.filter(m => m.id?.startsWith('say-')).at(-1);
            window.__onFleetDeliveryResult(request.id, status, 'a');
        }""", status)

    floating = next(p for p in page.context.pages if p.locator("#memberInput").count())
    note = floating.locator("#memberNote")
    chip = floating.locator(".module-to-chip")
    send_result("delivered")
    expect(chip).to_have_text("已送达")
    expect(chip).to_be_visible()
    expect(note).to_be_hidden()
    expect(chip).to_be_hidden(timeout=3500)
    expect(note).to_be_hidden()
    send_result("queued")
    expect(note.get_by_role("button", name="马上插话")).to_be_visible()
    send_result("failed")
    expect(note).to_have_text("发送失败")
    expect(note).to_be_visible()
    page.evaluate("document.documentElement.dataset.theme='dark'")
    page.wait_for_function("FleetModules.find('memberInput').ownerDocument.documentElement.dataset.theme==='dark'")
    # Pick from the detached member tree and send from the detached composer's only input.
    page.evaluate("FleetClient.setMoveMode({active:false})")
    tree_popup = next(p for p in page.context.pages if p.locator("#membersCol").count())
    if directory := os.environ.get("FLEET_DETACHCHAT_SHOTS_DIR"):
        shots = Path(directory)
        shots.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=shots / "main-while-detached.png")
        desktop.screenshot(path=shots / "desktop-dialogue.png")
    tree_popup.locator('.mrow[data-key="secretary"]').click()
    for surface in (page, desktop):
        expect(surface.locator("#memberEmpty")).to_be_visible()
        expect(surface.locator("#memberReason")).to_have_text("会话尚无可显示的消息")
    tree_popup.locator('.mrow[data-key="b"]').click()
    for view in (home, outside):
        expect(view).to_contain_text("b answer")
        expect(view).not_to_contain_text("a answer")
    floating.locator("#memberInput").fill("outside reply")
    floating.locator("#memberSend").click()
    sent = page.evaluate("commands.filter(m=>m.type==='say').at(-1)")
    assert sent["to"] == "b" and sent["text"] == "outside reply"
    pending.append({"id": sent["id"], "text": sent["text"], "status": "queued"})
    page.evaluate("id=>Fleet.deliveryResult(id, 'queued')", sent["id"])
    for view in (home, outside):
        expect(view.locator(".chat-queued")).to_have_text("排队中")
        expect(view).to_contain_text("outside reply")
    events.append({"id": sent["id"], "to": "b", "source": "client", "status": "recalled"})
    pending.clear()
    for view in (home, outside):
        expect(view).not_to_contain_text("outside reply")
    # The same bridge used by the question card delivers a supplement into both transcripts.
    question = {"id": "q", "title": "核对记录", "who": "记录员乙", "member": "b",
                "choices": [{"value": "ok", "title": "确认"}]}
    page.evaluate("row=>FleetClient.dockQuestionRows([row])", question)
    page.evaluate("FleetClient.dockAction({action:'questions'})")
    card = next(p.locator('[data-question=q]') for p in page.context.pages if p.locator('[data-question=q]').count())
    card.get_by_role("button", name="我要补充").click()
    floating.locator("#memberInput").press_sequentially("detail")
    floating.locator("#memberSend").click()
    supplement = page.evaluate("commands.filter(m=>m.questionID==='q').at(-1)")
    assert supplement["to"] == "b" and supplement["answerText"] == "detail"
    records["b"].append({"id": "b-detail", "type": "text", "role": "user", "text": supplement["text"]})
    events.append({"id": supplement["id"], "to": "b", "source": "client", "status": "delivered"})
    page.evaluate("id=>Fleet.deliveryResult(id, 'delivered')", supplement["id"])
    for view in (home, outside):
        expect(view).to_contain_text(supplement["text"])
    page.evaluate("FleetLive.setCovered({covered:true})")
    records["b"].append({"id": "b-next", "type": "text", "role": "assistant", "text": "later reply"})
    expect(outside).to_contain_text("later reply")
    expect(home).not_to_contain_text("later reply")
    page.evaluate("FleetLive.setCovered({covered:false})")
    expect(home).to_contain_text("later reply")
    expect(home.locator(".chat-thinking")).to_have_count(1)
    # A later poll can revise the same bubble in both live documents.
    paragraph = "a long line " * 700 + "end of reply"
    final_reply = ["| A | B |", "| --- | --- |", "| cell | last cell |", "```", "last code line", "```", paragraph]
    records["b"].append({"id": "b-next", "type": "text", "role": "assistant", "text": "\n".join(final_reply)})
    for view in (home, outside):
        bubble = view.locator('[data-message-id="b-next"]')
        expect(bubble).to_have_count(1)
        expect(bubble.locator("td").last).to_have_text("last cell")
        expect(bubble.locator("pre code")).to_have_text("last code line")
        expect(bubble.locator("p").last).to_have_text(paragraph)
        assert bubble.evaluate("el => el.scrollHeight <= el.clientHeight + 1")
        if directory:
            name = "stream-final-main" if view is home else "stream-final-desktop"
            view.screenshot(path=shots / (name + ".png"))
    for batch in range(7):
        records["b"].extend({"id": f"tail-{batch}-{n}", "type": "text", "role": "assistant",
                             "text": f"batch {batch} message {n}"} for n in range(80))
        for view in (home, outside):
            expect(view).to_contain_text(f"batch {batch} message 79")
            assert view.locator("article").count() <= 480
    page.evaluate("FleetModules.restore({})")
    assert desktop.is_closed() or page.evaluate("!FleetModules.memberOnDesktop()")
    assert page.evaluate("FleetModules.all('#memberTranscript').length") == 1
    page.wait_for_function("!FleetModules.hasPanels()")
    page.evaluate("FleetClient.setMoveMode({active:false})")
    assert page.locator("#memberComposer .cbar > #memberNote").count() == 1
    expect(page.locator("#memberInput")).to_be_visible()
    expect(page.locator("#memberHint")).to_be_visible()
    assert page.evaluate("!FleetModules.hasPanels() && !!document.querySelector('#quotaModule .uc-meter')")
    page.evaluate("""Fleet.receiveUsage({quota:['Claude','Codex','Cursor','OpenCode'].map((name,i)=>({name,week:65+i}))});
        FleetClient.setMoveMode({active:true}); window.commands.length=0""")
    detach("quota")
    page.wait_for_function("commands.some(m=>m.command==='fitNatural' && m.id==='quota' && m.width>200)")
    assert page.evaluate("""()=>{
        const rows=[...FleetModules.find('quotaModule').querySelectorAll('.uc-meter')].map(n=>n.getBoundingClientRect());
        return rows.length===4 && rows.every((r,i)=>r.width>35 && (!i || r.left>=rows[i-1].right-1));
    }""")
    assert not errors, errors
    browser.close()
print("MODULE LAYOUT BROWSER PASS")
