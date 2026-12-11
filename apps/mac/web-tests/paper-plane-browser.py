"""Drive the paper-plane demo page in a headless browser: every effect, both themes, reduced motion."""
import argparse
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

DEMO = Path(__file__).resolve().with_name('paper-plane-demo.html')
VIEW = {'width': 1240, 'height': 800}


def run(browser, screenshots):
    errors = []

    def open_page(query='', reduced=False):
        context = browser.new_context(viewport=VIEW, device_scale_factor=2,
                                      reduced_motion='reduce' if reduced else 'no-preference')
        page = context.new_page()
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.goto(DEMO.as_uri() + query)
        return context, page

    def shot(page, name):
        if screenshots:
            screenshots.mkdir(exist_ok=True, parents=True)
            page.screenshot(path=screenshots / (name + '.png'))

    def stats(page):
        return page.evaluate('demoPlanes.stats()')

    def queue_of(page):
        return page.evaluate('demoSent.map(s => [s.id, s.to, s.text, s.status])')

    def poses(page):
        return page.evaluate("[...document.querySelectorAll('.pp-plane')].map(e => getComputedStyle(e).transform)")

    def center(page, selector):
        box = page.locator(selector).first.bounding_box()
        return box['x'] + box['width'] / 2, box['y'] + box['height'] / 2

    def drag_into_composer(page, selector):
        page.mouse.move(*center(page, selector))       # 指上去飞机会慢下来，再对一次位置
        page.wait_for_timeout(350)
        page.mouse.move(*center(page, selector))
        page.mouse.down()
        target = center(page, '#composer')
        page.mouse.move(*target, steps=10)
        return target

    # ---- 发出、送达：飞进成员栏，闪一下，成员栏照原样收回去；没有飞机以后什么都不留 ----
    context, page = open_page('?fast=1&orbit=0')       # 这一长段验绕飞本身，先不设「绕多久」的上限；上限在后面单独验
    planes = page.locator('.pp-plane')
    rail = page.locator('#edgeRail')
    assert stats(page) == {'planes': 0, 'shown': 0, 'more': 0, 'running': 0, 'timers': 0, 'layer': False}
    page.locator('#input').fill('先把今晚的观测窗口对一遍')
    page.locator('#input').press('Enter')
    expect(planes).to_have_count(1)
    expect(planes).to_have_attribute('data-phase', 'holding')
    page.wait_for_timeout(330)
    shot(page, '01-发出-从发送钮起飞')
    expect(rail).to_have_class('edge-rail is-out', timeout=4000)      # 成员栏自己弹出来
    expect(page.locator('.pp-bling.on-glass')).to_have_count(1, timeout=4000)
    shot(page, '03-送达-飞进成员栏闪一下')
    expect(planes).to_have_count(0)
    expect(rail).to_have_class('edge-rail', timeout=4000)             # 闪完收回去
    expect(page.locator('.pp-layer')).to_have_count(0, timeout=4000)
    assert stats(page) == {'planes': 0, 'shown': 0, 'more': 0, 'running': 0, 'timers': 0, 'layer': False}

    # ---- 排队：一直绕着输入框飞；两架以上互射，被打中的接着飞，真实的排队一点不变 ----
    page.locator('#busyBox').check()
    page.evaluate("demoScene('queue3')")
    expect(page.locator('.pp-plane[data-phase="queued"]')).to_have_count(3, timeout=5000)
    page.wait_for_function('demoPlanes.stats().running === 3')
    before = queue_of(page)
    first = poses(page)
    page.wait_for_timeout(600)
    assert all(a != b for a, b in zip(first, poses(page))), '排队的飞机要一直在飞'
    shot(page, '02-排队-绕输入框飞')
    page.wait_for_selector('.pp-missile', state='attached', timeout=8000)
    shot(page, '04-多架互射-导弹')
    page.wait_for_selector('.pp-smoke', state='attached', timeout=4000)
    shot(page, '04-多架互射-打中冒烟')
    page.wait_for_timeout(3200)                                        # 再挨一两发
    assert queue_of(page) == before, '互射不许动真实的排队'
    expect(page.locator('.pp-plane[data-phase="queued"]')).to_have_count(3)
    assert stats(page)['running'] == 3

    # ---- 窗口看不见：全停，计时器也撤；回来接着飞 ----
    page.evaluate('demoPlanes.setCovered(true)')
    assert stats(page)['running'] == 0 and stats(page)['timers'] == 0
    page.wait_for_timeout(120)                                         # 暂停到下一帧才落定
    frozen = poses(page)
    page.wait_for_timeout(700)
    assert poses(page) == frozen, '窗口看不见时飞机要停住'
    assert page.locator('.pp-missile').count() == 0
    page.evaluate('demoPlanes.setCovered(false)')
    assert stats(page)['running'] == 3 and stats(page)['timers'] >= 1
    page.wait_for_timeout(300)
    assert poses(page) != frozen

    # ---- 窗口看不见时发出去的：不演起飞，停在入圈的地方等着，露出来就飞 ----
    page.evaluate('demoPlanes.setCovered(true)')
    page.evaluate("demoScene('queue1')")
    expect(page.locator('.pp-plane[data-phase="queued"]')).to_have_count(4, timeout=5000)
    assert stats(page)['running'] == 0
    assert page.evaluate("[...document.querySelectorAll('.pp-plane')].every(e => getComputedStyle(e).opacity === '1')")
    page.evaluate('demoPlanes.setCovered(false)')
    assert stats(page)['running'] == 4
    page.evaluate("(() => { const last = demoSent.at(-1); last.status = 'delivered'; demoPlanes.status(last.id, 'delivered'); })()")
    expect(planes).to_have_count(3, timeout=6000)

    # ---- 关掉「互射」开关：不再发导弹 ----
    page.locator('#missilesBox').uncheck()
    page.wait_for_timeout(4000)
    assert page.locator('.pp-missile').count() == 0 and page.locator('.pp-smoke').count() == 0
    page.locator('#missilesBox').check()

    # ---- 拽回来改：真从排队里撤掉，原文回到输入框 ----
    grab = '.pp-plane[data-grab="yes"] .pp-body'
    drag_into_composer(page, grab)
    recalled_id = page.locator('.pp-plane.is-held').get_attribute('data-id')      # 两架叠着时抓到的是上面那架：抓到哪架认哪架
    expect(page.locator('.pp-drop.is-over')).to_have_count(1)
    shot(page, '05-拽回-拖进输入框')
    page.mouse.up()
    recalled_text = next(row[2] for row in queue_of(page) if row[0] == recalled_id)
    expect(page.locator('#input')).to_have_value(recalled_text, timeout=4000)
    assert [row[3] for row in queue_of(page) if row[0] == recalled_id] == ['recalled']
    assert [row[3] for row in queue_of(page)].count('queued') == 2
    expect(planes).to_have_count(2)
    shot(page, '05-拽回-原文回到输入框')
    page.locator('#input').fill('')

    # ---- 松手没落进输入框：飞回去接着绕，什么都不撤 ----
    page.mouse.move(*center(page, grab))
    page.wait_for_timeout(350)
    page.mouse.move(*center(page, grab))
    page.mouse.down()
    page.mouse.move(300, 300, steps=6)
    page.mouse.up()
    page.wait_for_function('demoPlanes.stats().running === 2')
    assert [row[3] for row in queue_of(page)].count('queued') == 2

    # ---- 已经送到的撤不回：说一句，飞机直接飞进成员栏 ----
    page.locator('#recallMode').select_option('delivered')
    drag_into_composer(page, grab)
    page.mouse.up()
    expect(page.locator('.pp-tip')).to_have_text('已经送到，撤不回了', timeout=4000)
    shot(page, '06-送到了撤不回')
    expect(page.locator('.pp-bling')).to_have_count(1, timeout=4000)
    expect(page.locator('#input')).to_have_value('')
    expect(planes).to_have_count(1, timeout=4000)

    # ---- 没撤成：飞回去接着排，说清原因 ----
    page.locator('#recallMode').select_option('failed')
    drag_into_composer(page, grab)
    page.mouse.up()
    expect(page.locator('.pp-tip')).to_have_text('对方输入框里正有字，没敢动', timeout=4000)
    page.wait_for_function('demoPlanes.stats().running === 1')
    expect(page.locator('.pp-plane[data-phase="queued"]')).to_have_count(1)
    page.locator('#recallMode').select_option('recalled')

    # ---- 书记追回：防空导弹把飞机打下来 ----
    page.evaluate("demoScene('sam')")
    page.wait_for_selector('.pp-missile.is-sam', state='attached', timeout=4000)
    shot(page, '07-书记追回-防空导弹')
    page.wait_for_selector('.pp-burst', state='attached', timeout=4000)
    expect(planes).to_have_count(0, timeout=4000)
    expect(page.locator('.pp-layer')).to_have_count(0, timeout=4000)

    # ---- 撤不了的不让拽：Codex 命令行只有最后一条能撤 ----
    page.evaluate("demoScene('clear')")
    page.locator('.mrow[data-key="b"]').click()
    page.evaluate("demoScene('queue3')")
    expect(page.locator('.pp-plane[data-phase="queued"]')).to_have_count(3, timeout=5000)
    assert page.evaluate("[...document.querySelectorAll('.pp-plane')].map(e => e.dataset.grab)") == ['no', 'no', 'yes']
    locked = '.pp-plane[data-grab="no"] .pp-body'
    before = queue_of(page)
    # 三架刚起飞时叠在一起：等都绕起来、要点的那架跟另外两架分开了再点
    page.wait_for_function("""() => {
        const planes = [...document.querySelectorAll('.pp-plane')];
        if (planes.length !== 3 || demoPlanes.stats().running !== 3) return false;
        const [a, b, c] = planes.map(e => new DOMMatrix(getComputedStyle(e).transform));
        return Math.hypot(a.e - b.e, a.f - b.f) > 44 && Math.hypot(a.e - c.e, a.f - c.f) > 44;
    }""", timeout=20 * 1000)
    drag_into_composer(page, locked)
    page.mouse.up()
    expect(page.locator('.pp-tip')).to_contain_text('Codex 只能撤回最后排进去的那条，先撤后面的')   # 悬停出的是整张牌，原因在最后一行
    shot(page, '08-撤不了的不让拽')
    assert queue_of(page) == before
    expect(page.locator('#input')).to_have_value('')
    expect(page.locator('.pp-tip')).to_be_hidden(timeout=2000)         # 离开飞机，牌留一下就收，飞机接着绕
    page.wait_for_function('demoPlanes.stats().running === 3', timeout=3000)

    # ---- 停在排队飞机上：出一张牌，谁 → 谁 · 排了多久 · 话的前几个字；牌上「撤回」走拖回那条路 ----
    page.evaluate("demoScene('clear')")
    page.locator('#recallMode').select_option('recalled')
    page.locator('.mrow[data-key="a"]').click()
    page.evaluate("demoScene('queue1')")
    expect(page.locator('.pp-plane[data-phase="queued"]')).to_have_count(1, timeout=5000)
    page.wait_for_function('demoPlanes.stats().running === 1')
    grab = '.pp-plane[data-grab="yes"] .pp-body'
    page.mouse.move(*center(page, grab))                              # 指上去飞机会停下，再对一次位置
    page.wait_for_timeout(350)
    page.mouse.move(*center(page, grab))
    expect(page.locator('.pp-tip.is-card')).to_be_visible()
    expect(page.locator('.pp-tip-head')).to_have_text('负责人 → 观测员甲 · 刚排上')
    text = queue_of(page)[0][2]
    expect(page.locator('.pp-tip-text')).to_have_text(text if len(text) <= 20 else text[:20] + '…')
    expect(page.locator('.pp-tip-foot')).to_contain_text('在对方输入框排队，可撤回')
    assert stats(page)['running'] == 0, '指着的时候飞机不飞'
    shot(page, '14-排队飞机悬停-看得出是谁的')
    page.locator('.pp-tip-btn').click()
    expect(page.locator('#input')).to_have_value(text, timeout=4000)
    assert [row[3] for row in queue_of(page)] == ['recalled']
    expect(planes).to_have_count(0, timeout=4000)

    # ---- 点一下飞机：换到收话人的聊天，不撤、飞机接着绕 ----
    page.locator('#input').fill('')
    page.evaluate("demoScene('queue1')")                              # 还是发给甲
    expect(page.locator('.pp-plane[data-phase="queued"]')).to_have_count(1, timeout=5000)
    page.wait_for_function('demoPlanes.stats().running === 1')
    page.locator('.mrow[data-key="b"]').click()                       # 人这会儿在看乙的聊天
    expect(page.locator('#toName')).to_have_text('记录员乙')
    page.mouse.move(*center(page, grab))
    page.wait_for_timeout(350)
    page.mouse.move(*center(page, grab))
    page.mouse.down()
    page.mouse.up()
    expect(page.locator('#toName')).to_have_text('观测员甲')           # 切到收话人
    expect(page.locator('.mrow[data-key="a"]')).to_have_class('mrow selected')
    assert queue_of(page)[-1][3] == 'queued', '点一下不撤'           # 上一段从牌上撤回的那条还记在队列里，看最后这架
    expect(page.locator('#input')).to_have_value('')
    expect(planes).to_have_count(1)
    expect(page.locator('.pp-tip')).to_be_hidden()
    page.wait_for_function('demoPlanes.stats().running === 1', timeout=3000)
    page.mouse.move(*center(page, '#input'))                          # 鼠标挪回输入框里，别挡着后面绕飞的飞机

    # ---- 同时超过 8 架：只画 8 架，多的显示 +N ----
    page.evaluate("demoScene('clear')")
    page.locator('.mrow[data-key="a"]').click()
    page.evaluate("demoScene('queue10')")
    expect(page.locator('.pp-more')).to_have_text('+2', timeout=8000)
    page.wait_for_function('demoPlanes.stats().running === 8', timeout=8000)
    assert stats(page)['planes'] == 10 and stats(page)['shown'] == 8 and stats(page)['more'] == 2
    page.wait_for_timeout(7000)
    shot(page, '09-超过八架显示+N')
    page.evaluate("demoScene('deliver')")
    expect(planes).to_have_count(0, timeout=15 * 1000)
    expect(page.locator('.pp-more')).to_have_count(0)
    expect(page.locator('.pp-layer')).to_have_count(0, timeout=4000)
    assert all(row[3] == 'delivered' for row in queue_of(page))

    # ---- 发送失败：掉头回输入框，原文还在 ----
    page.evaluate("demoScene('fail')")
    expect(page.locator('.pp-plane[data-phase="failed"]')).to_have_count(1, timeout=4000)
    expect(planes).to_have_count(0, timeout=4000)
    assert page.locator('#input').input_value() != ''

    # ---- 关掉「发送动画」：一架都不起 ----
    page.locator('#planesBox').uncheck()
    page.evaluate("demoScene('queue1')")
    page.wait_for_timeout(1300)
    assert stats(page) == {'planes': 0, 'shown': 0, 'more': 0, 'running': 0, 'timers': 0, 'layer': False}
    context.close()

    # ---- 深色 ----
    context, page = open_page('?theme=dark&busy=1&fast=1')
    page.evaluate("demoScene('queue3')")
    page.wait_for_selector('.pp-missile', state='attached', timeout=12 * 1000)
    shot(page, '10-深色-排队互射')
    page.evaluate("demoScene('deliver')")
    expect(page.locator('.pp-bling.on-glass')).to_have_count(1, timeout=5000)
    shot(page, '10-深色-送达')
    context.close()

    # ---- 排队：超过 20 秒仍在绕，不停到输入框右上角 ----
    context, page = open_page('?busy=1&fast=1')                                      # 默认 orbit 20 秒，只限发送中
    page.evaluate("demoScene('queue3')")
    page.wait_for_function("demoPlanes.stats().running === 3")
    first_orbit = poses(page)
    page.wait_for_timeout(22_000)
    assert page.locator('.pp-plane.is-parked[data-phase="queued"]').count() == 0, '排队的不许因绕够而停一排'
    assert page.locator('.pp-plane[data-phase="queued"]').count() == 3
    assert all(a != b for a, b in zip(first_orbit, poses(page))), '排队超过 20 秒仍要一直在飞'
    assert stats(page)['running'] == 3
    shot(page, '12-排队超过20秒仍在绕')

    # ---- 送达后才落，不是时间到了就停 ----
    page.evaluate("demoScene('deliver')")
    expect(page.locator('.pp-plane')).to_have_count(0, timeout=15_000)
    expect(page.locator('.pp-layer')).to_have_count(0, timeout=4000)
    assert all(row[3] == 'delivered' for row in queue_of(page))
    shot(page, '13-送达后才落')
    context.close()

    # ---- 系统开了「减少动态效果」：不绕、不打，一排小图标淡入淡出 ----
    context, page = open_page('?busy=1&fast=1', reduced=True)
    page.evaluate("demoScene('queue3')")
    expect(page.locator('.pp-plane.is-parked[data-phase="queued"]')).to_have_count(3, timeout=5000)
    parked = poses(page)
    page.wait_for_timeout(3200)
    assert parked == poses(page), '减弱动态效果时不许绕'
    assert stats(page)['running'] == 0 and stats(page)['timers'] == 0
    assert page.locator('.pp-missile').count() == 0
    shot(page, '11-减弱动态-停成一排小图标')
    drag_into_composer(page, '.pp-plane[data-grab="yes"] .pp-body')    # 拽回来改照样能用
    page.mouse.up()
    expect(page.locator('#input')).to_have_value('先把今晚的观测窗口对一遍', timeout=4000)
    page.evaluate("demoScene('deliver')")
    expect(page.locator('.pp-bling.is-soft')).to_have_count(1, timeout=4000)
    shot(page, '11-减弱动态-送达只淡一下')
    expect(page.locator('.pp-plane')).to_have_count(0, timeout=6000)
    context.close()

    assert not errors, errors


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--screenshots', type=Path)
    parser.add_argument('--browser', choices=['chromium', 'webkit'], default='chromium')
    args = parser.parse_args()
    with sync_playwright() as runner:
        browser = getattr(runner, args.browser).launch(headless=True)
        run(browser, args.screenshots)
        browser.close()
    print('PAPER PLANE BROWSER PASS')
