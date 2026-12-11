"""无头浏览器验证用量详情的关闭行为。

主窗或模块窗失焦、应用不活跃时，用量详情保持打开。
两种摆法各走一遍：
  主窗里的详情；配额模块外置成小窗后、点模块开在自己小窗里的详情。
每一步：点里面不关；主窗 blur、模块窗 blur／focusout、FleetModules.activity(active:false) 都不关；点外面关。
详情小窗自己走人（pagehide）才收尾：节点还回主窗、aria-expanded 复位。
"""
import argparse
import runpy
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

assets = runpy.run_path(str(Path(__file__).with_name('drafts-browser.py')))
ORIGIN, ROSTER = assets['ORIGIN'], assets['ROSTER']
USAGE = {
    'quota': [
        {'name': 'Claude', 'week': 40, 'short': 83, 'reset': '12-08 09:00', 'short_reset': '21:40'},
        {'name': 'Codex', 'week': 12, 'short': 5, 'reset': '12-06 08:00'},
    ],
    'tokens': {'total': {'all': 1200000}, 'per_min': 8500, 'spark': [3, 5, 8, 6, 9], 'live': []},
}
LAYOUT = {'quota': {'desktop': True, 'rect': {'x': 40, 'y': 40, 'width': 320, 'height': 120}, 'layer': 1}}


def expanded(page):
    return page.evaluate("document.getElementById('usageCluster').getAttribute('aria-expanded')")


def lose_focus(pages, page, detail):
    """切到别的 App 时网页能收到的事件：窗口 blur、文档 focusout。挨个发，发一步查一步详情还开着。

    aria-expanded 是关详情时同步改的，拿它当即时判据；小窗关掉要晚几拍，最后再等一下查。"""
    for name, target in pages:
        for event, script in (('window blur', "window.dispatchEvent(new Event('blur'))"),
                              ('document focusout', "document.dispatchEvent(new Event('focusout'))")):
            target.evaluate(script)
            assert expanded(page) == 'true', f'{name} {event} 把用量详情关了'
    page.wait_for_timeout(50)
    assert not detail.is_closed(), '失焦以后详情小窗被关了'


def click_outside(page):
    """在主窗详情外面的空白处（看板聊天记录的左下角，离详情浮层远远的）真点一下。"""
    box = page.locator('#chatLog').bounding_box()
    page.mouse.click(box['x'] + box['width'] / 4, box['y'] + box['height'] * 3 / 4)


def stays_open(detail_page, page):
    expect(detail_page.locator('#usagePop')).to_be_visible()
    assert expanded(page) == 'true', '失焦后 aria-expanded 掉了'
    assert not detail_page.is_closed(), '失焦后详情小窗被关了'


def run(browser):
    context = browser.new_context(viewport={'width': 1280, 'height': 800}, reduced_motion='reduce')
    context.route('**/*', assets['fixture'])
    context.add_init_script("""window.posted = [];
        window.webkit = {messageHandlers: {fleet: {postMessage(data) { posted.push(data); }}}};""")
    errors = []
    context.on('page', lambda opened: opened.on('pageerror', lambda error: errors.append(str(error))))
    page = context.new_page()
    page.on('pageerror', lambda error: errors.append(str(error)))
    page.goto(ORIGIN + '/client.html')
    page.evaluate("""([roster, usage]) => {
        Fleet.state.boardUrl = location.origin + '/api/board';
        Fleet.setMembers(roster);
        Fleet.receiveUsage(usage);
    }""", [ROSTER, USAGE])

    # 一、主窗里的详情。
    page.locator('#usageCluster').click()
    pop = page.locator('#usagePop')
    expect(pop).to_be_visible()
    assert expanded(page) == 'true'
    pop.click(position={'x': 12, 'y': 12})
    expect(pop).to_be_visible()
    lose_focus([('主窗', page)], page, page)
    page.evaluate("FleetModules.activity({active: false, key: 'composer'})")
    stays_open(page, page)
    page.evaluate("FleetModules.activity({active: true, key: 'composer'})")
    click_outside(page)
    expect(pop).to_be_hidden()
    assert expanded(page) == 'false'

    # 二、配额模块外置成小窗，在小窗里点模块：详情开在自己的小窗里。
    with context.expect_page() as opened:
        page.evaluate("layout => FleetModules.restore(layout)", LAYOUT)
    module = opened.value
    module.wait_for_load_state()
    expect(module.locator('#quotaModule')).to_be_visible()
    with context.expect_page() as opened_detail:
        module.locator('#quotaModule').click()
    detail = opened_detail.value
    detail.wait_for_load_state()
    expect(detail.locator('#usagePop')).to_be_visible()
    assert page.locator('#usagePop').count() == 0, '详情节点没搬进小窗'
    assert expanded(page) == 'true'

    lose_focus([('主窗', page), ('模块窗', module), ('详情窗', detail)], page, detail)
    page.evaluate("FleetModules.activity({active: false, key: 'composer'})")
    assert expanded(page) == 'true', 'App 不活跃把用量详情关了'
    page.wait_for_timeout(50)
    assert not detail.is_closed(), 'App 不活跃把详情小窗关了'
    stays_open(detail, page)
    # App 不活跃时模块小窗只是变暗（module-app-inactive），详情照样开着。
    assert 'module-app-inactive' in module.locator('body').get_attribute('class')
    page.evaluate("FleetModules.activity({active: true, key: 'composer'})")
    assert 'module-app-inactive' not in module.locator('body').get_attribute('class')

    detail.locator('#usagePop').click(position={'x': 12, 'y': 12})
    stays_open(detail, page)
    # 在主窗点详情外面：关，节点还回主窗，标记复位，小窗自己收掉。
    click_outside(page)
    # 机器负载高的时候小窗收得慢：等 15 秒；已经收掉了就不必再等。
    if not detail.is_closed():
        detail.wait_for_event('close', timeout=15 * 1000)
    expect(page.locator('#usagePop')).to_be_hidden()
    assert page.locator('#usagePop').count() == 1, '关了以后详情节点没还回主窗'
    assert expanded(page) == 'false'
    expect(module.locator('#quotaModule')).to_be_visible()

    # 三、再开一次，这回关的是详情小窗本身（pagehide）：同样收尾。
    with context.expect_page() as reopened:
        module.locator('#quotaModule').click()
    again = reopened.value
    again.wait_for_load_state()
    expect(again.locator('#usagePop')).to_be_visible()
    again.close()
    page.wait_for_function("!!document.getElementById('usagePop')")
    expect(page.locator('#usagePop')).to_be_hidden()
    assert expanded(page) == 'false'

    # 四、模块回家，主窗里的详情照旧：点开、点里面不关、点外面关。
    page.evaluate("FleetModules.restore({})")
    expect(page.locator('#usageCluster #quotaModule')).to_be_visible()
    page.locator('#usageCluster').click()
    expect(pop).to_be_visible()
    pop.click(position={'x': 12, 'y': 12})
    lose_focus([('主窗', page)], page, page)
    stays_open(page, page)
    click_outside(page)
    expect(pop).to_be_hidden()
    assert expanded(page) == 'false'

    assert not errors, errors
    context.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--browser', choices=['chromium', 'webkit'], default='chromium')
    args = parser.parse_args()
    with sync_playwright() as runner:
        browser = getattr(runner, args.browser).launch(headless=True)
        run(browser)
        browser.close()
    print('USAGE DETAIL BROWSER PASS')
