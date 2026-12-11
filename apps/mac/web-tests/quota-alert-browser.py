"""Drive the real client with quota alert fixtures in a headless browser and save the screenshots.

top bar alert chip, popover rows, member card strips at the 80, 90 and 95 levels, in Chinese and English.
"""
import argparse
import re
from datetime import datetime
import runpy
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

assets = runpy.run_path(str(Path(__file__).with_name('drafts-browser.py')))
ORIGIN, ROSTER = assets['ORIGIN'], assets['ROSTER']
SINCE = datetime.now().astimezone().isoformat(timespec='seconds')
CJK = re.compile('[⺀-鿿　-〿＀-￯]')

# Quota alert fixture. b sits on the 80 level, captain on 90, a on 95 (with a ready swap).
USAGE = {
    'quota': [
        {'name': 'Claude', 'week': 40, 'short': 83, 'reset': '12-08 09:00', 'short_reset': '21:40'},
        {'name': 'Claude 2', 'week': 51, 'short': 96, 'reset': '12-07 14:00', 'short_reset': '23:10'},
        {'name': 'MiniMax', 'week': 30, 'short': 92, 'reset': '12-09 00:00', 'short_reset': ''},
        {'name': 'Codex', 'week': 12, 'short': 5, 'reset': '12-06 08:00'},
    ],
    'tokens': {'total': {'all': 1200000}, 'per_min': 8500, 'spark': [3, 5, 8, 6, 9], 'live': []},
    'quota_alerts': {
        'enabled': True, 'thresholds': {'short': [80, 90, 95], 'week': [85, 95]},
        'active': [
            {'account': 'Claude 2', 'window': 'short', 'level': 95, 'pct': 96, 'reset': '23:10',
             'since': SINCE, 'members': ['a']},
            {'account': 'MiniMax', 'window': 'short', 'level': 90, 'pct': 92, 'reset': '',
             'since': SINCE, 'members': ['captain']},
            {'account': 'Claude', 'window': 'short', 'level': 80, 'pct': 83, 'reset': '21:40',
             'since': SINCE, 'members': ['b']},
        ],
        'push': {'mode': 'yield', 'heartbeat_age': 12, 'last_push': None, 'note': ''},
    },
}
# 顶班可用时的配对数据。
SWAP_READY = {'available': True, 'reason': '', 'reason_code': None, 'active': False, 'vendor': 'agy', 'since': None,
              'return': 'manual', 'return_hint': '手动换回', 'swap_mode': False, 'roster_vendor': 'claude', 'live': False}
BOARD = {'members': [{**member, 'swap': SWAP_READY} if member['key'] == 'a' else member for member in ROSTER]}
STRIPS = {
    'zh': {'b': ('amber', '额度 83%·21:40 重置'), 'captain': ('orange', '额度高危'),
           'a': ('red', '这个座位快满了，回复可能变慢或中断换顶班')},
    'en': {'b': ('amber', 'Quota 83% · resets 21:40'), 'captain': ('orange', 'Quota critical'),
           'a': ('red', 'This seat is nearly out of quota. Replies may slow down or stop.Swap in a stand-in')},
}
LEVEL = {'b': '80', 'captain': '90', 'a': '95'}


def run(browser, shots):
    context = browser.new_context(viewport={'width': 1280, 'height': 800}, reduced_motion='reduce')
    context.route('**/*', assets['fixture'])
    context.add_init_script("""window.posted = [];
        window.webkit = {messageHandlers: {fleet: {postMessage(data) { posted.push(data); }}}};""")
    page = context.new_page()
    errors, writes = [], []
    page.on('pageerror', lambda error: errors.append(str(error)))
    page.on('request', lambda request: writes.append(request.url) if request.method != 'GET' else None)
    page.goto(ORIGIN + '/client.html')
    page.evaluate("""([roster, board, usage]) => {
        Fleet.state.boardUrl = location.origin + '/api/board';
        Fleet.setMembers(roster);
        Fleet.receiveBoard(board);
        Fleet.receiveUsage(usage);
    }""", [ROSTER, BOARD, USAGE])
    # FleetSwap 可用时验证真实确认框。模块未加载时用桩记录按钮调用。
    real_swap = page.evaluate("typeof window.FleetSwap?.trigger === 'function'")
    if not real_swap:
        page.evaluate("window.swapCalls = []; window.FleetSwap = {requestSwap(key) { swapCalls.push(key); }};")

    def shot(name, locator):
        if shots:
            shots.mkdir(exist_ok=True, parents=True)
            locator.screenshot(path=shots / (name + '.png'), animations='disabled')

    for lang in ('zh', 'en'):
        if lang == 'en':
            page.locator('#langBtn').click()
        chip = page.locator('#quotaModule .uc-alert')
        expect(chip).to_have_text('额度告警 3' if lang == 'zh' else 'Quota alert 3')
        assert 't-red' in chip.get_attribute('class')
        shot(f'{lang}-topbar', page.locator('.commandbar'))

        page.locator('#usageCluster').click()
        pop = page.locator('#usagePop')
        expect(pop).to_be_visible()
        expect(pop.locator('.usage-alert')).to_have_count(3)
        expect(pop.locator('.usage-short-reset')).to_have_count(2)
        expect(pop.locator('.usage-level.t-red').first).to_have_text('已触顶' if lang == 'zh' else 'At limit')
        expect(pop.locator('.usage-level.t-orange').first).to_have_text('临近上限' if lang == 'zh' else 'Near limit')
        if lang == 'en':
            assert not CJK.search(pop.locator('.usage-alerts').inner_text())
            assert not CJK.search(pop.locator('.usage-reset').all_inner_texts().__str__())
        shot(f'{lang}-popover', pop)
        page.locator('#usageCluster').click()
        expect(pop).to_be_hidden()

        for key in ('b', 'captain', 'a'):
            page.locator(f'.mrow[data-key="{key}"]').click()
            strip = page.locator('#memberQuota')
            tone, text = STRIPS[lang][key]
            expect(strip).to_be_visible()
            expect(strip).to_have_attribute('data-tone', tone)
            expect(strip).to_have_text(text)
            mark = page.locator(f'.mrow[data-key="{key}"] .av-wrap .quota-mark')
            expect(mark).to_have_attribute('data-tone', tone)
            if lang == 'en':
                assert not CJK.search(strip.inner_text() + (strip.get_attribute('title') or ''))
            shot(f'{lang}-member-{LEVEL[key]}', page.locator('#memberContent'))

        # 点击「换顶班」确认对话框可以打开和取消，或验证桩收到成员键。这两条路径均不发送写请求。
        page.locator('#memberQuota .quota-swap[data-swap-key="a"]').click()
        if real_swap:
            box = page.locator('.swap-confirm[open]')
            expect(box).to_have_count(1)
            expect(box.locator('h3')).to_have_text('确认换顶班' if lang == 'zh' else 'Confirm substitution')
            box.locator('button', has_text='取消' if lang == 'zh' else 'Cancel').click()
            expect(page.locator('.swap-confirm')).to_have_count(0)
        else:
            assert page.evaluate('swapCalls') == ['a'] * (1 if lang == 'zh' else 2)
        assert not writes, writes
        page.locator('.mrow[data-key="secretary"]').click()
        expect(page.locator('#memberQuota')).to_be_hidden()

    assert not errors, errors
    context.close()
    return real_swap


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--screenshots', type=Path)
    parser.add_argument('--browser', choices=['chromium', 'webkit'], default='chromium')
    args = parser.parse_args()
    with sync_playwright() as runner:
        browser = getattr(runner, args.browser).launch(headless=True)
        real_swap = run(browser, args.screenshots)
        browser.close()
    print('QUOTA ALERT BROWSER PASS (seam: ' + ('swap confirmation dialog' if real_swap else 'FleetSwap stub') + ')')
