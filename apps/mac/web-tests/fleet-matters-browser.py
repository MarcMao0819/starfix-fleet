"""用临时事项快照和拦截请求的主窗口复现长清单，可选保存同视口的深浅色截图。"""
import argparse
from copy import deepcopy
from datetime import datetime
import json
from pathlib import Path
import runpy
import sys
from tempfile import TemporaryDirectory

from playwright.sync_api import expect, sync_playwright

HERE = Path(__file__).resolve().parent
client = runpy.run_path(str(HERE / "drafts-browser.py"))
sys.path.insert(0, str(HERE.parents[2] / "scripts/fleet-board"))
import matters


def sample(root):
    members = [
        dict(key="desk", name="值班书记", role="secretary", live="idle"),
        dict(key="lead", name="客户端舰长", role="captain", main=True, live="busy"),
        dict(key="tools", name="工具舰长", role="captain", live="idle"),
        dict(key="review", name="验收舰长", role="captain", live="busy"),
    ]
    crew = []
    for i, (name, live, task) in enumerate([
        ("UX-成员清单", "busy", ""),
        ("脚本入码-每日归档", "busy", ""),
        ("MCP-资料检索", "busy", ""),
        ("UX-事项详情", "idle", "卡住"),
        ("脚本入码-批量核对", "waiting", ""),
        ("MCP-连接检查", "exited", ""),
        ("UX-侧栏适配", "idle", ""),
        ("脚本入码-轮值交接", "idle", "交接中，暂时不能发话"),
        ("MCP-文档索引", "idle", "已交回执待验收"),
        ("UX-日报预览", "idle", "已完成"),
        ("脚本入码-记录去重", "idle", ""),
        ("MCP-文件预览", None, ""),
    ]):
        member = dict(key=f"seat{i}", name=name, captain="lead", role="crew", live=live,
                      backend="tmux", vendor=("codex", "claude", "opencode")[i % 3])
        if task.startswith("交接中"):
            member.update(live_hint=task, auto_handoff=True, handoff_status="watching")
        elif task:
            crew.append(dict(role=name, status=task, watermark=35 + i * 3))
        members.append(member)

    records = [
        dict(kind="ask", id="scope", member="lead", title="这轮先让哪一组试用新版清单？",
             detail="两组都在值守，先选一组试用，明早汇总反馈。", options=["值班组", "验收组", "两组一起"]),
        dict(kind="ask", id="range", member="tools", title="资料检索要包含已归档的记录吗？",
             options=["默认只看在办", "一起检索"]),
        dict(kind="alert", id="shift", member="desk", title="夜班交接中，轮值窗口暂时不能接新任务。"),
    ]
    long_step = ("等值班组发来窄窗口和深色模式的截图，逐条核对超长标题、交接提示和到期时间。"
                 "如果缩窄窗口后仍有内容被挡住，保留原始截图和操作顺序，注明窗口宽度，整理成一份复核清单，"
                 "交给下一班逐项确认后再归档。")
    for key, name, actor, items in [
        ("layout", "界面体验", "lead", [
            ("复核事项详情在窄窗里的排版", "等人", "05-17", long_step),
            ("补齐侧栏深色截图", "卡住", "05-18", "等测试窗口恢复。"),
            ("核对待定题的选项顺序", "在跟", "05-16", "逐题比对值班记录。"),
            ("成员清单分组", "等人", "", "等验收组确认。"),
            ("切换字号", "在跟", "", ""), ("日报预览", "已结", "05-15", ""),
        ]),
        ("scripts", "脚本入码", "lead", [
            ("比对两次归档结果", "等人", "05-19", "等上一班的清单。"),
            ("把轮值交接写入日报", "在跟", "", "交接中，完成后核对摘要。"),
            ("整理归档目录", "在跟", "", ""), ("补录轮值表", "在跟", "", ""),
            ("重复记录复核", "在跟", "", ""), ("检查日期显示", "已结", "", ""),
        ]),
        ("catalog", "资料检索", "tools", [
            ("恢复预览窗口", "卡住", "05-17", "等窗口恢复后重新打开文档。"),
            ("建立文档索引", "在跟", "", ""), ("同步目录", "在跟", "", ""),
            ("核对权限说明", "在跟", "", ""), ("补充检索示例", "已结", "", ""),
        ]),
        ("check", "使用验收", "review", [
            ("复核字号与行距", "在跟", "", ""), ("检查键盘导航", "在跟", "", ""),
            ("核对回执", "在跟", "", ""), ("检查长标题", "在跟", "", ""),
            ("归档截图", "已结", "", ""),
        ]),
    ]:
        records.append(dict(kind="line", id=key, line=key, member=actor, title=name))
        for i, (title, status, due, step) in enumerate(items):
            records.append(dict(kind="item", id=f"{key}/{i}", line=key, member=actor, role=("值班组", "验收组")[i % 2],
                                title=title, status=status, due=due, next=step))
    folder = root / "matters/imported"
    folder.mkdir(parents=True)
    (folder / "sample.json").write_text(json.dumps(dict(rows=records), ensure_ascii=False))
    roster = {m["key"]: m for m in members}
    data = matters.snapshot(root, roster, datetime(2001, 5, 18, 12).timestamp())
    assert sum(g["total"] for g in data["lines"]) == 22
    return dict(members=members, crew=crew, questions=[], matters=data)


def run(browser, board, theme, output):
    page = browser.new_page(viewport=dict(width=1180, height=860), color_scheme=theme,
                            reduced_motion="reduce", device_scale_factor=1)
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.route("**/*", client["fixture"])
    page.route("**/api/board", lambda route: route.fulfill(json=board))
    page.add_init_script("window.webkit={messageHandlers:{fleet:{postMessage(){}}}}")
    page.goto(client["ORIGIN"] + "/client.html")
    page.evaluate("""members => {
        Fleet.setMembers(members); Fleet.setLang('zh', true); Fleet.setBoard(location.origin);
    }""", board["members"])
    panel = page.locator("#matterPage")
    rail = page.locator("#membersCol")
    expect(panel.locator(".asks [data-question]")).to_have_count(2)
    expect(rail.locator(".mrow[data-key=seat0]")).to_be_visible()
    expect(rail.locator(".mrow[data-key=seat7] .ms")).to_have_attribute("title", "交接中，暂时不能发话")
    lines = panel.locator(".matter-line")
    expect(lines).to_have_count(4)

    def shot(name, region=None):
        if output:
            output.mkdir(parents=True, exist_ok=True)
            clip = region.bounding_box() if region else None
            page.screenshot(path=output / f"{theme}-{name}.png", clip=clip, animations="disabled")

    page.evaluate("document.fonts.ready")
    shot("window")
    shot("rail", rail)
    shot("asks", panel.locator(".asks"))
    rail.evaluate("n => n.scrollTop=n.scrollHeight")
    shot("states", rail)
    rail.evaluate("n => n.scrollTop=0")
    log = page.locator("#matterContent .log")
    log.evaluate("n => n.scrollTop=n.scrollHeight")
    shot("lines", lines.first.locator(".."))
    lines.first.locator("summary").first.click()
    expect(lines.first.locator(".matter-item")).to_have_count(6)
    page.mouse.move(1, 1)
    lines.first.evaluate("n => n.scrollIntoView({block:'start'})")
    shot("items", log)
    page.set_viewport_size(dict(width=890, height=690))
    lines.first.evaluate("n => n.scrollIntoView({block:'start'})")
    shot("narrow", log)

    first = lines.first.locator(".matter-item").first
    expect(first.locator(".matter-due.is-overdue")).to_have_text("05-17 过期")
    assert first.locator(".matter-step").bounding_box()["y"] > first.locator(".matter-due").bounding_box()["y"]
    expect(lines.last.locator(".matter-count")).to_have_text(["在跟 4"])
    expect(rail.locator(".rail-direction")).to_have_count(12)
    for i, state in [(3, "blocked"), (4, "confirm"), (5, "exited"), (6, "idle")]:
        expect(rail.locator(f".mrow[data-key=seat{i}] .ms")).to_have_attribute("data-state", state)

    card = panel.locator(".asks [data-question]").first
    summary = card.locator(".custom-answer summary")
    dismiss = card.locator(".matter-dismiss")
    for lang in ("zh", "en"):
        page.evaluate("lang => Fleet.setLang(lang, true)", lang)
        a, b = summary.bounding_box(), dismiss.bounding_box()
        assert a["x"] + a["width"] <= b["x"]
        assert a["y"] < b["y"] + b["height"] and b["y"] < a["y"] + a["height"]
        expect(first.locator(".matter-step-label")).to_have_text("下一步" if lang == "zh" else "Next step")
    summary.click()
    field = card.locator(".custom-answer input")
    field.fill("等两组都确认再开始")
    assert dismiss.bounding_box()["y"] >= field.bounding_box()["y"] + field.bounding_box()["height"]
    # 以连续长串模拟不可按词分割的选项、标题和下一步，刷新时保留草稿与展开状态。
    board = deepcopy(board)
    text = "8" * 160
    board["matters"]["questions"][0]["options"].append(text)
    board["matters"]["questions"][1]["title"] = text
    board["matters"]["lines"][0]["items"][0]["next"] = text
    page.evaluate("Fleet.refreshBoard()")
    expect(first.locator(".matter-step")).to_contain_text(text)
    expect(field).to_have_value("等两组都确认再开始")
    expect(field).to_be_focused()
    assert log.evaluate("n => n.scrollWidth <= n.clientWidth")
    assert not errors, errors
    page.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--screenshots", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory() as directory, sync_playwright() as driver:
        data = sample(Path(directory))
        engine = driver.chromium.launch(headless=True)
        try:
            for mode in ("light", "dark"):
                run(engine, data, mode, args.screenshots)
        finally:
            engine.close()
