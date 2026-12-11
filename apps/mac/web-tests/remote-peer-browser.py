"""Render the peer secretary block of a remote host card in each state, Chinese and English, light and dark.

Headless only. The native bridge is a stub that records messages; nothing connects anywhere.
Usage: python3 remote-peer-browser.py --shots <directory>
"""
import argparse
import json
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[3]
WEB = ROOT / 'apps/mac/Sources/FleetApp/Resources/web'
ORIGIN = 'http://peer.test'
LONG_ADDRESS = 'someone-with-a-long-user-name@desk-with-a-very-long-hostname-for-layout'
LONG_NAME = '名字特别特别长的同事书记用来检查截断效果'
ROSTER = [
    {'key': 'sec', 'name': '值班书记', 'live': 'idle', 'role': 'secretary'},
    {'key': 'crew', 'name': '记录组', 'live': 'busy', 'role': 'captain'},
]
CODES = ['DELIVERED', 'QUEUED', 'prompted', 'UNREACHABLE', 'up_to_date', 'NOT_PAIRED']
DIRS = ['out', 'report_in', 'push', 'in', 'out']


def log(count):
    return [{'ts': '1999-01-02T%02d:%02d:00+08:00' % (9 + i // 6, (i * 7) % 60), 'dir': DIRS[i % len(DIRS)],
             'code': CODES[i % len(CODES)], 'preview': '第 %d 条：今天的进度和明天的安排，请看一下' % (20 - i)}
            for i in range(count)]


def peer(**fields):
    base = {'secretary': None, 'release': '1076', 'log': [], 'running': None, 'result': None,
            'online': True, 'manual_off': False, 'push': True}
    base.update(fields)
    return base


REGISTERED = {'key': 'sec', 'name': '值班书记'}
STATES = [
    ('1-未登记', {'id': 'a', 'address': 'peer@desk', 'alias': '旁边那台'}, {}, peer(online=False), None),
    ('2-预选一位', {'id': 'b', 'address': LONG_ADDRESS, 'alias': LONG_ADDRESS}, {'members': ROSTER}, peer(), '值班书记'),
    ('3-多位要挑', {'id': 'c', 'address': 'peer@desk', 'alias': '旁边那台'},
     {'members': ROSTER + [{'key': 'sec2', 'name': '副书记', 'live': 'idle', 'role': 'secretary'}]}, peer(), None),
    ('4-已登记在线', {'id': 'd', 'address': LONG_ADDRESS, 'alias': LONG_ADDRESS},
     {'members': [{**ROSTER[0], 'name': LONG_NAME}], 'version': 1070},
     peer(secretary={'key': 'sec', 'name': LONG_NAME}, log=log(3),
          result={'action': 'say', 'code': 'DELIVERED', 'text': ''}), None),
    ('5-离线退避中', {'id': 'e', 'address': 'peer@desk', 'alias': '旁边那台'},
     {'error': 'SSH 连接失败，请核对主机指纹、钥匙和转发权限'},
     peer(secretary=REGISTERED, push=False, online=False, retry={'seconds': 60, 'attempt': 3}, log=log(2)), None),
    ('6-有待投汇报', {'id': 'f', 'address': 'peer@desk', 'alias': '旁边那台'},
     {'members': ROSTER, 'version': 1070, 'peer_outbox': {'pending': 3, 'last_error': 'UNREACHABLE', 'last_ok_at': None}},
     peer(secretary=REGISTERED, release=None, log=log(4)), None),
    ('7-打开对话记录', {'id': 'g', 'address': 'peer@desk', 'alias': '旁边那台'},
     {'members': ROSTER, 'version': 1076}, peer(secretary=REGISTERED, log=log(20)), None),
    ('9-对方零位书记', {'id': 'i', 'address': 'peer@desk', 'alias': '旁边那台'},
     {'members': [{**ROSTER[0], 'role': 'captain'}, ROSTER[1]]}, peer(), None),
    ('8-已登记书记换人', {'id': 'h', 'address': 'peer@desk', 'alias': '旁边那台'},
     {'members': [{'key': 'new', 'name': '新书记', 'live': 'idle', 'role': 'secretary'}, ROSTER[1]], 'version': 1076},
     peer(secretary=REGISTERED, log=log(2)), '新书记'),
    ('10-登记角色为空', {'id': 'j', 'address': 'Sample desk'},
     {'members': [{'key': 'sec', 'name': 'Desk A', 'live': 'idle', 'role': ''}],
      'peer_outbox': {'pending': 1, 'last_error': 'TARGET_INTERACTIVE'}},
     peer(secretary={'key': 'sec', 'name': 'Desk A'}), None),
]


def render(browser, shots, lang, scheme):
    context = browser.new_context(viewport={'width': 1090, 'height': 2200}, color_scheme=scheme,
                                  reduced_motion='reduce')

    fixtures = Path(__file__).with_name('fixtures')
    peers = json.loads((fixtures / 'peer-chat-peers.json').read_text())
    chat = json.loads((fixtures / 'peer-chat-log.json').read_text())
    peers['peers'] = [{**peers['peers'][0], 'id': row['id'], 'alias': 'Desk'} for _, row, _, _, _ in STATES]

    def fixture(route):
        url = urlparse(route.request.url)
        path = (WEB / url.path.lstrip('/')).resolve()
        if url.path == '/api/peer-chat/peers':
            route.fulfill(json=peers)
        elif url.path == '/api/peer-chat/log':
            query = parse_qs(url.query)
            since = int(query['since'][0])
            route.fulfill(json={**chat, 'peer': query['peer'][0],
                                'messages': [row for row in chat['messages'] if row['rev'] > since]})
        elif url.hostname == 'peer.test' and WEB in path.parents and path.is_file():
            route.fulfill(path=path)
        else:
            route.fulfill(status=404, body='')

    context.route('**/*', fixture)
    context.add_init_script("""window.sends = [];
        window.webkit = {messageHandlers: {fleet: {postMessage(p) { window.sends.push(p); }}}};""")
    page = context.new_page()
    errors = []
    page.on('pageerror', lambda err: errors.append(str(err)))
    page.goto(ORIGIN + '/client.html')
    page.evaluate("lang => {Fleet.setLang(lang, true); Fleet.setBoard(location.origin)}", lang)
    for name, row, data, state, preselected in STATES:
        page.evaluate("""([row, data, state]) => {
            FleetRemote.list([row]);
            FleetRemote.update({host: row.id, data});
            FleetRemote.update({host: row.id, data: {peer: state}});
        }""", [row, data, state])
        card = page.locator('#remoteControls > details:not([hidden])').last
        block = card.locator('.peer-card')
        expect(block).to_have_count(1)
        if preselected and lang == 'zh':
            expect(block).to_contain_text('对方的书记是 ' + preselected)
        if name.startswith('7'):
            block.locator('.peer-open-chat').click()
            panel = page.locator('#peerChatPane')
            expect(panel.locator('.peer-chat-message')).to_have_count(18)
            expect(block.locator('.peer-log')).to_have_count(0)
            panel.locator('header button').click()
        box = card.bounding_box()
        assert box and box['width'] <= 400, (name, box)
        overflow = card.evaluate("node => [...node.querySelectorAll('*')].some(e => e.getBoundingClientRect().right > node.getBoundingClientRect().right + 1)")
        assert not overflow, name + ': something sticks out of the card'
        expect(block.locator('.peer-push')).to_have_count(int(bool(state['secretary'] and state['push'])))
        if block.locator('.peer-push').count():
            clipped = block.locator('.peer-push').evaluate('b => b.scrollWidth > b.clientWidth + 1')
            assert not clipped, name + ': push button label is cut off'
        if lang == 'en':
            text = block.inner_text()
            visible = text.replace(LONG_NAME, '').replace('值班书记', '').replace('副书记', '').replace('新书记', '').replace('记录组', '')
            for row_text in [r['preview'] for r in state['log']]:
                visible = visible.replace(row_text, '')
            assert not any('一' <= ch <= '鿿' for ch in visible), (name, visible)
        card.screenshot(path=shots / f'{name}-{lang}-{scheme}.png', animations='disabled')
        if name == '10-登记角色为空':
            expect(block.locator('.peer-stale')).to_contain_text('已不是书记' if lang == 'zh' else 'no longer a secretary')
            expect(block).to_contain_text('终端正在等人确认或选择' if lang == 'zh' else 'waiting for a confirmation or a choice')
            block.locator('.peer-say').click()
            panel = page.locator('#peerChatPane')
            box = panel.locator('textarea')
            draft = '请核对称呼' if lang == 'zh' else 'Please check the name'
            box.fill(draft)
            panel.locator('.send-btn').click()
            expect(box).to_have_value('')
            page.evaluate("Fleet.receivePeerSay({id:sends.filter(m=>m.type==='peerSay').at(-1).id,code:'INVALID',exit:1})")
            expect(panel.locator('.hint')).to_have_text('发不进：这句话不能发' if lang == 'zh'
                                                       else "Not sent: this message can't be sent")
            expect(box).to_have_value(draft)
            panel.screenshot(path=shots / f'11-发话未送出-{lang}-{scheme}.png', animations='disabled')
            panel.locator('header button').click()
    if scheme == 'light':
        host = 'route'
        page.evaluate("id => FleetRemote.list([{id, address:'Sample desk'}])", host)
        for mode in ('secretary', 'member', 'missing'):
            data = {'members': [{'key': 'review', 'name': 'Desk B', 'live': 'idle'}]}
            if mode != 'missing':
                data['delivery'] = mode
            page.evaluate("""([host, data]) => {
                FleetRemote.update({host, data});
                FleetRemote.update({host, data: {send_status: {code: 'paired'}}});
            }""", [host, data])
            page.locator('#remoteControls .person').click()
            dialog = page.locator('#remoteRead')
            expect(dialog.locator('textarea')).to_be_visible()
            notice = dialog.locator('#remoteDeliveryNote')
            if mode == 'secretary':
                expect(notice).to_have_text('这台机会把话一律转给对方书记' if lang == 'zh'
                                           else 'This machine forwards every message to its secretary.')
                expect(notice).to_be_visible()
            else:
                expect(notice).to_be_hidden()
            dialog.screenshot(path=shots / f'delivery-{mode}-{lang}.png', animations='disabled')
            dialog.locator('button:not(.primary)').click()
    # Unregistered state's register button sends only after a click.
    assert not [s for s in page.evaluate('window.sends') if s.get('type') == 'remotePeerRegister']
    page.evaluate("""() => {
        FleetRemote.list([{id: 'b', address: 'peer@desk', alias: 'x'}]);
        FleetRemote.update({host: 'b', data: {members: %s}});
        FleetRemote.update({host: 'b', data: {peer: %s}});
    }""" % (str(ROSTER).replace("'", '"'), '{"secretary":null,"release":"1076","log":[],"online":true}'))
    page.locator('.peer-register').click()
    assert page.evaluate('window.sends.at(-1)') == {'type': 'remotePeerRegister', 'host': 'b', 'member': 'sec'}
    real = [e for e in errors if 'remote' in e.lower() or 'peer' in e.lower()]
    assert not real, real
    context.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--shots', required=True, type=Path)
    args = parser.parse_args()
    args.shots.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            for lang in ('zh', 'en'):
                for scheme in ('light', 'dark'):
                    render(browser, args.shots, lang, scheme)
        finally:
            browser.close()
    print('remote-peer-browser: ok', len(list(args.shots.glob('*.png'))), 'shots')


if __name__ == '__main__':
    main()
