"""Called by TestPackagedWindow. One isolated browser for the whole capture."""
from pathlib import Path
import sys

from playwright.sync_api import sync_playwright, expect


def capture(url, output):
    if output is not None:
        output.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1280, "height": 800}, reduced_motion="reduce")
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(url)
            expect(page).to_have_title("Starfix")
            expect(page.locator("#clientTitle")).to_have_text("Starfix")
            # The shared client may open the owner's Matters page first.
            page.wait_for_function("Array.isArray(window.Fleet?.state?.board?.members)")
            page.locator("#clientTitle").click()
            expect(page.locator("#boardHead .state-pill")).to_be_visible()
            expect(page.locator('#membersCol [data-key="captain"]').first).to_be_visible()
            expect(page.locator("#chatLog")).to_contain_text("T-A2")
            expect(page.locator("#boardPane .window-hint")).to_contain_text("主机还没开放发送接口")
            expect(page.locator("#sayInput")).to_be_disabled()
            assert page.evaluate("Fleet.postNative({type:'say',text:'fixture'})") is False
            print("Board:", page.locator("#boardHead").inner_text(), flush=True)
            if output is not None:
                page.screenshot(path=output / "board.png")
            page.locator('.mrow[data-key="captain"]').click()
            expect(page.locator("#memberReason")).to_contain_text("演示模式没有本地会话记录")
            expect(page.locator('#memberSend')).to_be_disabled()
            if output is not None:
                page.screenshot(path=output / "member.png")
            assert not errors, errors
        finally:
            browser.close()


def check_commander(url):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("requestfailed", lambda req: errors.append(req.failure)
                    if req.resource_type in ("stylesheet", "script") else None)
            page.goto(url)
            for _ in range(6):
                page.reload(wait_until="load")
                expect(page.locator("#membersCol")).to_contain_text("尚未登记终端成员")
                assert page.evaluate("Boolean(window.Fleet?.state?.board && window.FleetMatters && "
                                     "window.FleetReport && window.MemberChat && window.FleetRemote)")
            expect(page.get_by_role("button", name="打开舰员终端")).to_be_attached()
            assert not errors, errors
        finally:
            browser.close()


if __name__ == "__main__":
    if sys.argv[1] == "--commander":
        check_commander(sys.argv[2])
    else:
        capture(sys.argv[1], None if sys.argv[2] == "-" else Path(sys.argv[2]))
