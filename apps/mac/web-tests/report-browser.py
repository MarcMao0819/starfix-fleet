"""Exercise the daily report with a temporary log and an in-process native bridge."""
import argparse
from datetime import date, timedelta
import json
from pathlib import Path
import sys
import tempfile
from urllib.parse import urlparse
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[3]
WEB = ROOT / 'apps/mac/Sources/FleetApp/Resources/web'
sys.path.insert(0, str(ROOT / 'scripts/fleet-board'))
import report

ORIGIN = 'http://report.test'
DAY = (date.today() - timedelta(days=1)).isoformat()
QUESTION = '明天从哪个窗口开始观测？'
OTHER = '记录表用哪一种格式？'
MORNING, AFTERNOON = '上午窗口', '下午窗口'
ROSTER = [{'key': 'desk', 'role': 'secretary', 'name': '值班书记'},
          {'key': 'team', 'role': 'captain', 'name': '记录组'}]


def run(browser, folder, shots):
    reports = folder / 'reports'
    reports.mkdir()
    (folder / 'fleet-table.json').write_text(json.dumps({m['key']: m for m in ROSTER}))
    (folder / 'matters').mkdir()
    data = {'summary': '两项安排需要确认。', 'asks': [
        {'id': 'window', 'question': QUESTION, 'from': '书记', 'options': [MORNING, AFTERNOON]},
        {'id': 'sheet', 'question': OTHER, 'from': '记录组', 'options': ['简表', '详表']},
    ]}
    (reports / (DAY + '.json')).write_text(json.dumps(data), encoding='utf-8')
    message = f'【负责人答 日报 {DAY}】{QUESTION} → '
    log = folder / 'owner-chat.jsonl'

    def append(time, text):
        with log.open('a', encoding='utf-8') as handle:
            print(json.dumps({'from': '负责人', 'to': '值班书记', 'ts': DAY + ' ' + time,
                              'text': text}, ensure_ascii=False), file=handle)

    append('11:17:04', '（没送到，对方正忙）' + message + MORNING)
    append('11:53:24', message + MORNING)
    append('14:46:16', message + AFTERNOON)
    context = browser.new_context(viewport={'width': 1090, 'height': 760}, reduced_motion='reduce')

    def fixture(route):
        url = urlparse(route.request.url)
        path = (WEB / url.path.lstrip('/')).resolve()
        if url.hostname != 'report.test':
            route.abort()
        elif url.path == '/api/report':
            route.fulfill(json=report.load(str(folder), url.query))
        elif WEB in path.parents and path.is_file():
            route.fulfill(path=path)
        else:
            route.fulfill(status=404, body='')

    context.route('**/*', fixture)
    context.add_init_script("""window.sends = [];
        window.webkit = {messageHandlers: {fleet: {postMessage(p) {
          if (['say', 'matterAnswer'].includes(p.type)) window.sends.push(p);
        }}}};""")
    errors = []

    def reopen():
        page = context.new_page()
        page.on('pageerror', lambda err: errors.append(str(err)))
        page.goto(ORIGIN + '/client.html')
        page.evaluate("""roster => {
            Fleet.setLang('zh', true);
            Fleet.state.boardUrl = location.origin + '/api/board';
            Fleet.setMembers(roster);
        }""", ROSTER)
        page.locator('.mrow.is-owner').click()
        return page

    def shot(name):
        page.screenshot(path=shots / (name + '.png'), animations='disabled')

    def card(ident):
        return page.locator(f'[data-question="report/{ident}"]')

    def sent():
        return page.evaluate('window.sends.at(-1)')

    def settle(asker_status, secretary_status=None):
        action = sent()
        assert action['type'] == 'matterAnswer'
        token = uuid4().hex
        asker = action['member']
        targets = {asker: asker_status}
        if asker != 'desk':
            targets['@secretary-file'] = 'filed'
            if secretary_status:
                targets['desk'] = secretary_status
        row = dict(kind='answer', id=action['id'], token=token, at=DAY + 'T16:00:00',
                   text=action['text'], targets=targets)
        with (folder / 'matters/owner.jsonl').open('a') as handle:
            print(json.dumps(row), file=handle)
        page.evaluate("id => FleetClient.matterChanged({id, busy:false, note:''})", action['id'])
        return token

    shots.mkdir(exist_ok=True, parents=True)
    page = reopen()
    expect(card('window')).to_contain_text('已答：' + AFTERNOON)
    expect(card('window')).to_contain_text('已送到 · 值班书记')
    assert page.evaluate('window.sends.length') == 0
    shot('01-已答')

    card('sheet').get_by_role('button', name='简表', exact=True).click()
    assert sent()['member'] == 'team'
    assert sent()['message'] == f'【负责人答 日报 {DAY}】{OTHER} → 简表'
    first = settle('failed', 'delivered')
    expect(card('sheet')).to_contain_text('没送到 · 记录组')
    expect(card('sheet')).to_contain_text('已记书记文件')
    shot('02-没送到')
    page.close()
    page = reopen()
    card('sheet').get_by_role('button', name='重送').click()
    assert sent()['previous'] == first and sent()['retry'] is True
    assert sent()['text'] == '简表' and sent()['member'] == 'team'
    settle('queued')
    expect(card('sheet')).to_contain_text('已排队 · 记录组')
    expect(card('sheet').get_by_role('button', name='重送')).to_have_count(0)

    card('window').get_by_role('button', name='改答案').click()
    shot('03-改答案')
    card('window').get_by_role('button', name=MORNING, exact=True).click()
    assert sent()['member'] == 'desk' and sent()['message'] == f'【负责人改答案 日报 {DAY}】{QUESTION} → {MORNING}'
    settle('delivered')
    expect(card('window')).to_contain_text('已答：' + MORNING)
    page.close()
    page = reopen()
    expect(card('window')).to_contain_text('已答：' + MORNING)
    expect(card('sheet')).to_contain_text('已记书记文件')
    assert page.evaluate('window.sends.length') == 0
    assert not errors, errors
    context.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('screenshots', type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as folder, sync_playwright() as runner:
        browser = runner.chromium.launch(headless=True)
        try:
            run(browser, Path(folder), args.screenshots)
        finally:
            browser.close()
    print('REPORT BROWSER PASS')
