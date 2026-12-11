"""Exercise the shipped client with an in-process owner bridge and frozen peer fixtures."""
import argparse
import json
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import expect, sync_playwright

TESTS = Path(__file__).resolve().parent
WEB = TESTS.parent / 'Sources/FleetApp/Resources/web'
ORIGIN = 'https://fixture.invalid'


def payload(name):
    return json.loads((TESTS / 'fixtures' / ('peer-chat-' + name + '.json')).read_text())


def render(browser, lang, shots):
    peers, history = payload('peers'), payload('log')
    if lang == 'en':
        bodies = {'上轮核对完了。': 'The last review is complete.', '请核对本轮记录。': 'Please review this round.',
                  '收到后回个话。': 'Let me know when it arrives.', '今天的交接已整理好。': 'The handoff is ready.'}
        for row in history['messages']:
            if row['kind'] == 'msg':
                row['text'] = bodies[row['text']]
    with browser.new_context(viewport={'width': 1100, 'height': 1040}, reduced_motion='reduce',
                             timezone_id='Asia/Singapore') as ctx:
        def asset(route):
            url = urlparse(route.request.url)
            path = (WEB / url.path.lstrip('/')).resolve()
            if url.hostname == 'fixture.invalid' and path.is_file() and WEB in path.parents:
                route.fulfill(path=path)
            else:
                route.fulfill(status=404, body='')
        ctx.route('**/*', asset)
        ctx.add_init_script("""window.sent = []; window.reads = [];
          window.webkit = {messageHandlers:{
            fleet:{postMessage:m => sent.push(m)},
            boardRequest:{postMessage:async m => {
              reads.push(m);
              const u = new URL(m.url);
              if (u.pathname.endsWith('/peers')) return {status:200, body: fixtures.peers};
              if (u.pathname.endsWith('/log')) {
                const peer = u.searchParams.get('peer'), since = Number(u.searchParams.get('since'));
                const messages = fixtures.log.peer === peer ? fixtures.log.messages.filter(i => i.rev > since) : [];
                const batch = messages.slice(0, 6);
                return {status:200, body:{peer, messages:batch, next:Math.max(since, ...batch.map(m=>m.rev)),
                  more:messages.length > batch.length}};
              }
              return {status:404};
            }}
          }};""")
        page = ctx.new_page()
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.goto(ORIGIN + '/client.html')
        page.evaluate("""([lang, peers, log]) => {
          window.fixtures = {peers, log};
          Fleet.setLang(lang, true);
          Fleet.setMembers([{key:'local', name:'Desk', role:'secretary'}]);
          Fleet.setBoard(location.origin);
        }""", [lang, peers, history])
        rows = page.locator('#peerChatGroup .peer-chat-row')
        expect(rows).to_have_count(6)
        assert rows.evaluate_all("rows => rows.map(r => r.dataset.live)") == [
            'busy', 'online', 'idle', 'offline', 'offline', 'offline']
        group = page.locator('#peerChatGroup')
        assert group.evaluate("""g => !!(g.compareDocumentPosition(document.querySelector('#remoteHosts'))
          & Node.DOCUMENT_POSITION_FOLLOWING)""")
        assert group.evaluate('n => n.clientHeight >= n.scrollHeight - 1')
        group.screenshot(path=shots / f'{lang}-rail.png')
        rows.nth(1).click(button='right')
        settings = page.locator('.peer-chat-menu button').last
        expect(settings).to_have_text('来话设置' if lang == 'zh' else 'Remote message settings')
        settings.click()
        assert page.evaluate("sent.at(-1)") == {'type': 'openPeerSettings'}
        rows.first.click(button='right')
        menu = page.locator('.peer-chat-menu')
        expect(menu.locator('button')).to_have_count(2)
        expect(menu.locator('button').last).to_have_text('远程主机设置' if lang == 'zh' else 'Remote host settings')
        menu.locator('button').first.click()
        panel = page.locator('#peerChatPane')
        log = panel.locator('.chat-transcript')
        name = 'Aster 的书记' if lang == 'zh' else "Aster's secretary"
        expect(panel.locator('.peer-chat-name')).to_have_text(name)
        expect(panel).to_be_visible()
        expect(page.locator('#boardPane')).to_be_hidden()
        expect(panel.locator('.peer-chat-message')).to_have_count(18)
        assert page.evaluate("reads.filter(m => m.url.includes('/peer-chat/log?')).every(m => m.method === 'GET')")
        assert panel.locator('[class*="plane"], [id*="Plane"]').count() == 0
        assert len(page.evaluate("reads.filter(m=>m.url.includes('/log?'))")) >= 4
        assert panel.locator('.chat-notice').count() == 3
        expect(panel.locator('.meta').last).to_contain_text('旧版' if lang == 'zh' else 'older version')
        height, total = log.evaluate('n => [n.clientHeight,n.scrollHeight]')
        assert height > 200
        for i, offset in enumerate(range(0, total, height - 60)):
            log.evaluate('(n,y) => { n.scrollTop = y; }', offset)
            panel.screenshot(path=shots / f'{lang}-chat-{i+1}.png')
        first_queued = panel.locator('.peer-chat-status[data-state=queued]').first
        first_queued.evaluate("n => window.originalRow = n.closest('.peer-chat-message')")
        page.evaluate("""() => {
          const row = fixtures.log.messages.find(m => m.reason === 'offline');
          row.rev = ++fixtures.log.next; row.state = 'delivered'; row.reason = null;
        }""")
        page.wait_for_function("originalRow.querySelector('.peer-chat-status').dataset.state === 'delivered'")
        assert page.evaluate('originalRow.isConnected')
        expect(panel.locator('.peer-chat-message')).to_have_count(18)
        # A send during disconnection can be recovered only in its own conversation.
        rows.nth(3).click()
        box = panel.locator('textarea')
        expect(panel.locator('.peer-chat-guidance')).to_contain_text('离线' if lang == 'zh' else 'offline')
        box.fill('Queue')
        panel.locator('.send-btn').click()
        expect(box).to_have_value('')
        request = page.evaluate("sent.filter(m => m.type === 'peerSay').at(-1)")
        assert request['peer'] == 'desk-c' and request['text'] == 'Queue'
        rows.nth(4).click()
        page.evaluate("id => Fleet.receivePeerSay({id,exit:1,code:'INVALID'})", request['id'])
        expect(box).to_have_value('')
        rows.nth(3).click()
        expect(box).to_have_value('Queue')
        panel.screenshot(path=shots / f'{lang}-offline.png')
        rows.nth(5).click()
        expect(box).to_be_disabled()
        panel.screenshot(path=shots / f'{lang}-revoked.png')
        # Drive the shipped dock. The bridge fixture models the native present command.
        with page.expect_popup() as opened:
            page.evaluate("""() => {
              FleetModules.composerOnDesktop = () => true;
              FleetModules.dockPopup = kind => {
                if (kind !== 'members') return null;
                const popup = window.open('', '_blank');
                for (const css of document.querySelectorAll('link[rel=stylesheet]'))
                  popup.document.head.append(css.cloneNode());
                popup.document.body.className = 'client-page sidebar-dock';
                return popup;
              };
              const bridge = window.webkit.messageHandlers.fleet;
              const record = bridge.postMessage;
              bridge.postMessage = msg => {
                record(msg);
                if (msg.type === 'moduleLayout' && msg.command === 'present' && msg.id === 'member') {
                  document.getElementById('shell').style.visibility = '';
                  FleetLive.setCovered({covered:false});
                }
              };
              FleetClient.dockAction({action:'side', side:'left'});
            }""")
        dock = opened.value
        dock.set_viewport_size({'width': 245, 'height': 810})
        dock_rows = dock.locator('.peer-chat-row')
        expect(dock_rows).to_have_count(6)
        hide_main = """() => {
          document.getElementById('shell').style.visibility = 'hidden';
          FleetLive.setCovered({covered:true});
        }"""
        page.evaluate(hide_main)
        expect(panel).to_be_hidden()
        dock_rows.nth(1).click()
        expect(panel).to_be_visible()
        expect(panel.locator('.peer-chat-name')).to_have_text(name + ' · AbCdEf12')
        box.fill('Reply from dock')
        panel.locator('.send-btn').click()
        request = page.evaluate("sent.filter(m => m.type === 'peerSay').at(-1)")
        assert (request['peer'], request['text']) == (peers['peers'][1]['id'], 'Reply from dock')
        page.evaluate(hide_main)
        dock_rows.nth(1).click(button='right')
        dock.locator('.peer-chat-menu button').first.click()
        expect(panel).to_be_visible()
        panel.screenshot(path=shots / f'{lang}-upstream.png')
        assert page.evaluate("document.querySelector('#peerChatGroup [aria-current=true]').dataset.peer") == peers['peers'][1]['id']
        dock.locator('body').screenshot(path=shots / f'{lang}-dock.png')
        page.locator('#clientTitle').click()
        expect(panel).to_be_hidden()
        assert not errors, errors


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--shots', required=True, type=Path)
    args = parser.parse_args()
    args.shots.mkdir(exist_ok=True, parents=True)
    with sync_playwright() as driver, driver.chromium.launch(headless=True) as browser:
        for language in ('zh', 'en'):
            render(browser, language, args.shots)
    print('peer-chat-browser: ok')
