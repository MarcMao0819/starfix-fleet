"""Exercise the packaged client against the frozen owner-room wire format."""
import argparse
import base64
import json
import re
import struct
import zlib
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import expect, sync_playwright

WEB = Path(__file__).resolve().parent.parent / 'Sources/FleetApp/Resources/web'
ORIGIN = 'http://localhost'

def image_fixture():
    width, height = 168, 92
    def pixel(x, y):
        if y in (26, 48, 70) and 14 <= x < 154:
            return (218, 228, 248)
        bars = [25, 37, 30, 48, 54, 62]
        bar = (x - 20) // 22
        if 0 <= bar < len(bars) and (x - 20) % 22 < 14 and 70 - bars[bar] <= y < 70:
            return (62, 103 + bar * 11, 211)
        return (241, 246, 255)
    def chunk(kind, payload):
        return struct.pack('>I', len(payload)) + kind + payload + struct.pack('>I', zlib.crc32(kind + payload))
    scan = b''.join(b'\0' + bytes(value for x in range(width) for value in pixel(x, y)) for y in range(height))
    return base64.b64encode(b'\x89PNG\r\n\x1a\n' +
                           chunk(b'IHDR', struct.pack('>IIBBBBB', width,height,8,2,0,0,0)) +
                           chunk(b'IDAT', zlib.compress(scan)) + chunk(b'IEND', b'')).decode()

BRIDGE = """() => {
  window.sent = [];
  window.reads = [];
  window.revoked = [];
  const revoke = URL.revokeObjectURL.bind(URL);
  URL.revokeObjectURL = id => { revoked.push(id); revoke(id); };
  const set = window.setInterval;
  const clear = window.clearInterval;
  window.clocks = new Map();
  window.setInterval = (fn, ms) => {
    const id = set(fn, ms);
    if (ms === 30000) clocks.set(id, fn);
    return id;
  };
  window.clearInterval = id => { clocks.delete(id); clear(id); };
  window.webkit = {messageHandlers:{
    fleet:{postMessage:m => sent.push(m)},
    boardRequest:{postMessage:async m => {
      reads.push(m);
      const url = new URL(m.url);
      const key = url.searchParams.get('member');
      if (url.pathname.endsWith('/owner-room/log')) {
        const room = rooms[key], since = Number(url.searchParams.get('since'));
        if (!room) return {status:404, body:{}};
        const page = structuredClone(room);
        page.rows = page.rows.filter(row => page.reset || row.rev > since);
        room.reset = false;
        return {status:200, body:page};
      }
      if (url.pathname.endsWith('/owner-room/file')) {
        const index = Number(url.searchParams.get('i'));
        if (index === 0) return {status:200,imageBase64:sampleImage,contentType:'image/png'};
        return {status:{4:404,5:413,6:415}[index],body:{}};
      }
      if (url.pathname.endsWith('/delivery-dismiss')) {
        return {status:200, body:{id:m.body.id,status:'recalled'}};
      }
      if (url.pathname.endsWith('/peer-chat/peers')) return {status:200, body:{peers:[]}};
      return {status:404, body:{}};
    }}
  }};
}"""

SETUP = """([lang, image]) => {
  window.sampleImage = image;
  const en = lang === 'en';
  const member = (key, name, role, enabled) => ({key, name, role, backend:'tmux',
    ...(enabled ? {capabilities:['owner_room']} : {})});
  window.roster = [
    member('sample-sec', en ? 'Secretary' : '书记', 'secretary', true),
    member('sample-lead', en ? 'Captain' : '示例舰长', 'captain', true),
    member('sample-crew', en ? 'Crew member' : '示例舰员', 'crew', false),
    member('sample-deputy', 'Deputy', 'deputy', false),
    member('sample-excluded', 'Excluded', 'captain', false),
    {...member('sample-off', 'Off', 'captain', false), room:false},
  ];
  window.wireRow = (key, id, rev, from, text, state, files = []) => ({
    id,rev,at:new Date().toISOString(),from,from_key:from === 'member' ? key : null,
    text,re:null,files,delivery:state ? {id,state,reason:null} : null,
  });
  window.wireFile = (i, name, kind, ok = true) => ({i,name,path:'/fixture/'+name,kind,ok});
  window.rooms = Object.fromEntries(roster.slice(0,2).map(({key, name}) => [key,{
    enabled:true,member_key:key,member_name:name,rev:2,reset:false,
    waiting_since:new Date(Date.now()-3*60000).toISOString(),
    reply_template:'/fixture/python /fixture/local-say.py --room --home /fixture --from '+key+' - --re {re}',
    rows:[
      wireRow(key,'say-initial',2,'owner',key === 'sample-sec'
        ? en ? 'Please check the reply.' : '请核一下回话。'
        : en ? 'Please review the handoff.' : '请看一下交接。','delivered'),
      wireRow(key,'ignored',1,'tool','Transcript-only marker',null)
    ],
  }]));
  window.board = {members:roster,chat:[]};
  Fleet.setLang(lang, true);
  Fleet.setMembers(roster);
  Fleet.setBoard(location.origin);
  Fleet.receiveBoard(board);
  window.openFixture = key => FleetClient.openMember({key,name:roster.find(member=>member.key===key).name,restoring:true});
  FleetClient.openMember({key:roster[0].key,name:roster[0].name,restoring:true});
}"""


def snap(target, shots, language, name):
    if shots:
        target.screenshot(path=shots / f'{language}-{name}.png', animations='disabled')


def detach(page):
    page.evaluate('FleetClient.setMoveMode({active:true})')
    with page.expect_popup() as event:
        page.evaluate("""() => {
          const handle = document.querySelector('[data-module="member"]');
          handle.dispatchEvent(new PointerEvent('pointerdown',{
            bubbles:true,button:0,pointerId:1,clientX:20,clientY:20
          }));
          for (const type of ['pointermove','pointerup']) {
            window.dispatchEvent(new PointerEvent(type,{pointerId:1,clientX:innerWidth+66,clientY:100}));
          }
        }""")
    outside = event.value
    outside.set_viewport_size({'width':690, 'height':740})
    page.evaluate('FleetClient.setMoveMode({active:false})')
    return outside


def run(browser, lang, shots):
    with browser.new_context(viewport={'width':1120,'height':880}, color_scheme='light',
                             reduced_motion='reduce', timezone_id='Asia/Singapore') as ctx:
        transcript_reads = []
        def asset(route):
            url = urlparse(route.request.url)
            file = (WEB / url.path.lstrip('/')).resolve()
            if url.netloc != urlparse(ORIGIN).netloc:
                route.abort()
            elif url.path == '/api/board':
                route.fulfill(status=204)
            elif url.path == '/api/transcripts':
                transcript_reads.append(url.path)
                batch = json.loads(parse_qs(url.query)['batch'][0])
                members = {}
                for request in batch:
                    key = request['member']
                    rows = []
                    if not request.get('after'):
                        rows.append({'id':key + '-mock-transcript', 'type':'text', 'role':'assistant',
                                     'text':'The shift handoff is ready.' if lang == 'en' else '当班交接已整理好。'})
                    members[key] = {'messages':rows, 'pending':[], 'after':'1', 'reason':''}
                route.fulfill(json={'members':members, 'sends':{'after':'0', 'events':[]}})
            elif WEB in file.parents and file.is_file():
                route.fulfill(path=file)
            else:
                route.fulfill(status=404, body='')
        ctx.route('**/*', asset)
        ctx.add_init_script('('+BRIDGE+')()')
        page = ctx.new_page()
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.goto(ORIGIN + '/client.html')
        page.evaluate(SETUP, [lang, image_fixture()])
        panel = page.locator('#ownerRoomPane')
        rows = panel.locator('.peer-chat-message')
        waiting = panel.locator('.owner-room-waiting')
        box = panel.locator('textarea')
        tabs = page.locator('.owner-room-tabs')
        en = lang == 'en'

        expect(tabs.get_by_role('button', name='Chat Room' if en else '聊天室')).to_have_attribute('aria-pressed','true')
        expect(rows).to_have_count(1)
        expect(waiting).to_have_text("Secretary hasn't replied · 3 min" if en else '书记还没回 · 3 分钟')
        expect(panel.locator('[data-delivery-status=delivered]')).to_have_count(1)
        expect(page.locator('#memberTranscript')).to_be_hidden()
        expect(page.locator('#memberComposer')).to_be_hidden()
        assert panel.locator('[class*="plane"], [id*="Plane"], .member-ops-card').count() == 0
        assert not transcript_reads
        assert page.evaluate("!sent.some(m=>m.type==='fetchTranscript'||m.type==='openTerminal')")
        snap(page, shots, lang, 'secretary-main-waiting')
        page.evaluate("""() => {
          const realNow = Date.now.bind(Date);
          Date.now = () => realNow() + 7 * 60000;
          const count = reads.length;
          clocks.forEach(fn=>fn());
          if (reads.length !== count || clocks.size !== 1) throw new Error('clock must be local');
        }""")
        expect(waiting).to_have_class('owner-room-waiting is-late')
        expect(waiting).to_contain_text('10 min' if en else '10 分钟')
        snap(page, shots, lang, 'secretary-main-late')

        # The same panel follows the member module and keeps its own draft.
        box.fill('Secretary draft')
        outside = detach(page)
        expect(outside.locator('#ownerRoomPane textarea')).to_have_value('Secretary draft')
        expect(panel).to_have_count(0)
        snap(outside, shots, lang, 'secretary-detached')
        page.evaluate('FleetLive.setCovered({covered:true})')
        assert page.evaluate('clocks.size') == 1
        page.evaluate('FleetModules.restore({}); FleetLive.setCovered({covered:false})')
        expect(box).to_have_value('Secretary draft')

        page.evaluate("openFixture('sample-lead')")
        expect(panel.locator('.peer-chat-name')).to_have_text('Just you and Captain' if en else '只有你和 示例舰长')
        expect(rows).to_have_count(1)
        expect(rows).not_to_contain_text('Please check the reply.' if en else '请核一下回话。')
        expect(box).to_have_value('')
        assert not transcript_reads
        snap(page, shots, lang, 'captain-main')
        outside = detach(page)
        expect(outside.locator('#ownerRoomPane')).to_be_visible()
        snap(outside, shots, lang, 'captain-detached')
        page.evaluate('FleetModules.restore({})')

        page.evaluate("""() => {
          const room = rooms['sample-lead'];
          room.member_key = 'sample-sec';
          room.rows.push(wireRow('sample-sec','room-leak', ++room.rev, 'member','Wrong room marker',null));
        }""")
        page.wait_for_function("reads.filter(m=>m.url.includes('owner-room/log?member=sample-lead')).length >= 2")
        expect(rows).to_have_count(1)
        expect(panel).not_to_contain_text('Wrong room marker')
        page.evaluate("""() => {
          const room = rooms['sample-lead'];
          room.member_key = 'sample-lead';
          room.rows.pop();
          room.rows.push({...wireRow('sample-lead','room-leak', ++room.rev, 'member','Wrong row marker',null), member_key:'sample-sec'});
        }""")
        page.wait_for_function("reads.filter(m=>m.url.includes('owner-room/log?member=sample-lead')).length >= 3")
        expect(rows).to_have_count(1)
        expect(panel).not_to_contain_text('Wrong row marker')
        page.evaluate("""() => {
          const room = rooms['sample-lead'];
          room.rows.pop();
          room.waiting_since = null;
          room.rows.push(wireRow('sample-lead','room-assets', ++room.rev, 'member',
            Fleet.state.lang === 'en' ? 'Here are the files.' : '文件在这里。',null,[
              wireFile(0,'reply.png','image'),wireFile(1,'reply.html','html'),
              wireFile(2,'reply.pdf','other'),wireFile(3,'missing.pdf','other',false),
              wireFile(4,'vanished.png','image'),wireFile(5,'large.png','image'),wireFile(6,'invalid.png','image'),
            ]));
        }""")
        expect(waiting).to_be_hidden()
        expect(panel.locator('img')).to_have_attribute('src', re.compile(r'^blob:'))
        expect(panel.locator('img')).to_have_js_property('naturalWidth', 168)
        expect(panel.get_by_role('link', name='reply.html')).to_be_visible()
        expect(panel.get_by_role('link', name='reply.pdf')).to_be_visible()
        expect(panel.get_by_role('link', name='large.png')).to_be_visible()
        expect(panel.get_by_role('link', name='invalid.png')).to_be_visible()
        expect(panel.locator('.is-missing')).to_have_count(2)
        assert page.evaluate("reads.filter(m=>m.url.includes('/owner-room/file')).every(m=>!m.url.includes('token'))")
        snap(page, shots, lang, 'captain-reply-files')
        panel.get_by_role('link',name='reply.html').click()
        page.evaluate("""() => {
          const request = sent.findLast(m=>m.type==='openOwnerRoomFile');
          if (request.member !== 'sample-lead' || request.row !== 'room-assets' || request.index !== 1) throw new Error('file identity');
          FleetClient.ownerRoomFileResult({id:request.id,missing:true});
        }""")
        expect(panel.get_by_role('link', name='reply.html')).to_have_count(0)

        box.press('Enter')
        expect(panel.locator('.hint')).to_have_text('Type a message first' if en else '先写点什么')
        box.fill('中' * 5334)
        box.press('Enter')
        expect(panel.locator('.hint')).to_contain_text('16000')  # 非端口：正文字节上限
        box.fill('<b>first</b>')
        box.press('Shift+Enter')
        box.press('End')
        box.press('x')
        box.press('Enter')
        expect(panel.locator('[data-delivery-status=sending]')).to_have_count(1)
        tag = panel.locator('[data-delivery-status=sending]')
        tag.evaluate('node => window.originalBubble = node.closest(".peer-chat-message")')
        page.evaluate("""() => {
          const m = sent.findLast(m=>m.type==='say');
          if (m.room !== true || !/^[A-Za-z0-9._-]{1,80}$/.test(m.id || '') ||
              m.to !== 'sample-lead' || m.text !== '<b>first</b>\\nx') throw new Error('wire say');
          const room = rooms[m.to];
          room.rows.push(wireRow(m.to,m.id,++room.rev,'owner',m.text,'queued'));
          Fleet.deliveryResult(m.id,'queued');
        }""")
        expect(panel.locator('[data-delivery-status=queued]')).to_have_count(1)
        assert page.evaluate("originalBubble.isConnected && !originalBubble.querySelector('.chat-bubble b')")
        expect(rows).to_have_count(3)
        page.evaluate("""() => {
          const room = rooms['sample-lead'];
          const last = room.rows.at(-1);
          last.delivery = {id:last.id,state:'untracked',reason:null};
        }""")
        label = page.evaluate("Fleet.tr('不要了',Fleet.state.lang)")
        discard = panel.get_by_role('button', name=label, exact=True)
        discard.click(timeout=9500)
        assert page.evaluate("reads.some(m=>m.method==='POST'&&m.url.endsWith('/api/delivery-dismiss')&&m.body.key==='sample-lead')")
        expect(panel.locator('[data-delivery-status=recalled]')).to_have_count(1)

        box.fill('Draft after reset')
        page.evaluate("""() => {
          const room = rooms['sample-lead'];
          room.rows = [wireRow('sample-lead','room-reset',1,'member','Reset marker',null)];
          room.rev = 1;
          room.reset = true;
        }""")
        expect(rows).to_have_count(1)
        expect(rows).to_contain_text('Reset marker')
        expect(box).to_have_value('Draft after reset')
        assert page.evaluate('!originalBubble.isConnected && revoked.length > 0')

        box.fill('No delivery')
        box.press('Enter')
        page.evaluate("Fleet.deliveryResult(sent.findLast(m=>m.type==='say').id,'owner-room-disabled')")
        expect(box).to_have_value('No delivery')
        expect(panel.locator('.hint')).to_have_text(
            "The chat room is off; your message was not sent" if en else '聊天室现在没开，话没发出去')
        box.fill('Uncertain delivery')
        box.press('Enter')
        page.evaluate("Fleet.deliveryResult(sent.findLast(m=>m.type==='say').id,'unconfirmed')")
        expect(box).to_have_value('')
        expect(panel.locator('[data-delivery-status=unconfirmed]')).to_have_count(1)
        box.fill('Draft after reset')

        # Disable polling on cover, then on tab exit; the regular draft is retained.
        page.evaluate('FleetLive.setCovered({covered:true})')
        assert page.evaluate('clocks.size') == 0
        page.evaluate('FleetLive.setCovered({covered:false})')
        assert page.evaluate('clocks.size') == 1
        tabs.locator('button').first.click()
        assert page.evaluate('clocks.size') == 0
        expect(panel).to_be_hidden()
        page.locator('#memberInput').fill('Conversation draft')
        page.evaluate("openFixture('sample-sec')")
        expect(panel).to_be_visible()
        page.evaluate("openFixture('sample-lead')")
        expect(tabs.locator('button').first).to_have_attribute('aria-pressed','true')
        expect(panel).to_be_hidden()
        tabs.locator('button').last.click()
        expect(box).to_have_value('Draft after reset')
        assert page.evaluate('clocks.size') == 1
        page.evaluate("""() => {
          board.members = roster.map(m=>m.key==='sample-lead' ? {...m,capabilities:[]} : m);
          Fleet.receiveBoard(board);
        }""")
        expect(tabs).to_have_count(0)
        expect(panel).to_have_count(0)
        expect(page.locator('#memberInput')).to_have_value('Conversation draft')
        assert page.evaluate('clocks.size') == 0
        for key in ['sample-deputy','sample-excluded','sample-off','sample-crew']:
            page.evaluate('openFixture', key)
            expect(tabs).to_have_count(0)
            expect(panel).to_have_count(0)
        expect(page.locator('#memberTranscript')).to_contain_text(
            'The shift handoff is ready.' if en else '当班交接已整理好。')
        snap(page, shots, lang, 'crew-no-tabs')
        assert not errors, errors
        print(f'owner-room-browser: {lang} ok')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--shots', type=Path)
    parser.add_argument('--web', type=Path, help='Run the same case against an archived base')
    args = parser.parse_args()
    if args.shots:
        args.shots.mkdir(parents=True, exist_ok=True)
    if args.web:
        WEB = args.web.resolve()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        for language in ['zh', 'en']:
            run(browser, language, args.shots)
