"""Open a real member transcript with a stubbed owner-management reply."""
import argparse
from pathlib import Path
import runpy
from playwright.sync_api import expect, sync_playwright

fixture = runpy.run_path(str(Path(__file__).with_name('delivery-queue-browser.py')))


def check(browser, lang, shots):
    text = 'Please check the handover.' if lang == 'en' else '请核对本次交接。'
    pending = [dict(id=ident, text=text, status='untracked') for ident in ('sample-a', 'sample-b', 'sample-c')]
    pending.append(dict(id='sample-q', text='queued sample', status='queued'))
    page, errors = fixture['open_client'](browser, lang, pages={'pilot':dict(after='one', messages=[], pending=pending)})
    page.evaluate("""() => {
      window.calls = [];
      window.webkit.messageHandlers.boardRequest = {postMessage(request) {
        if(request.method==='GET') return Promise.resolve({status:200,body:Fleet.state.board || {chat:[]}});
        calls.push(request);
        return Promise.resolve(window.answer);
      }};
    }""")
    page.locator('.mrow[data-key="pilot"]').click()
    row = lambda ident: page.locator('#memberTranscript [data-message-id="'+ident+'"]')
    first, other = row('sample-a'), row('sample-b')
    retry, dismiss = ('Resend', 'Dismiss') if lang == 'en' else ('重发','不要了')
    recalled = 'Withdrawn, not sent' if lang == 'en' else '已撤回，没发出去'
    expect(first.get_by_role('button',name=retry,exact=True)).to_be_enabled()
    expect(other.get_by_role('button',name=dismiss,exact=True)).to_be_enabled()
    for explanation in (('Send the message again', 'Mark it withdrawn') if lang=='en' else
                        ('话没送到，再发一次。','已在对方那边撤掉，或不需要这句话了。')):
        expect(first).to_contain_text(explanation)
    buttons = first.get_by_role('button')
    a, b = [buttons.nth(i).bounding_box() for i in range(2)]
    assert a and b and abs(a['y']-b['y']) <= 2 and b['x'] >= a['x']+a['width']
    expect(row('sample-q').get_by_role('button',name=dismiss)).to_have_count(0)
    if shots:
        shots.mkdir(exist_ok=True,parents=True)
        page.locator('#memberPane').screenshot(path=shots/(lang+'-actions.png'))
    first.get_by_role('button',name=retry,exact=True).evaluate('b=>{b.click();b.click()}')
    sent, = fixture['sends'](page)
    assert sent['to']=='pilot' and sent['text']==text and sent['id']!='sample-a'
    timeline_before = page.locator('#chatLog').inner_text()
    for code, body, reason in [
        (403, {'error':'demo_read_only'}, 'Demo mode is read-only' if lang=='en' else '演示模式只读'),
        (403, {'error':'forbidden'}, 'permission' if lang=='en' else '权限'),
        (403, {'error':'not_board_owner'}, 'Use the window that started the board.' if lang=='en' else '请在起看板的那个窗口操作。'),
        (503, {'error':'busy'}, 'The board is busy. Try again shortly.' if lang=='en' else '看板正忙，请稍后再点。'),
        (404, {'error':'not_found'}, 'found' if lang=='en' else '找不到'),
    ]:
        page.evaluate('a=>window.answer=a',dict(status=code,body=body))
        other.get_by_role('button',name=dismiss,exact=True).click()
        expect(other.get_by_role('status')).to_contain_text(reason)
        expect(other).not_to_contain_text(recalled)
        expect(other.get_by_role('button',name=dismiss,exact=True)).to_be_enabled()
        expect(other.locator('.delivery-tag')).to_have_attribute('data-delivery-status', 'untracked')
        if code == 503:
            expect(other.get_by_role('button',name=retry,exact=True)).to_be_enabled()
            assert page.locator('#chatLog').inner_text() == timeline_before
        if shots and body['error']=='demo_read_only':
            other.screenshot(path=shots/(lang+'-demo-readonly.png'))
    conflict = row('sample-c')
    page.evaluate('a=>window.answer=a',dict(status=409,body={'error':'not_untracked','status':'queued'}))
    conflict.get_by_role('button',name=dismiss,exact=True).click()
    expect(conflict.get_by_role('status')).to_contain_text('In the recipient’s queue' if lang=='en' else '已进对方排队')
    expect(conflict.get_by_role('button')).to_have_count(0)
    page.evaluate('a=>window.answer=a',dict(status=200,body={'id':'sample-b','status':'recalled','text':text}))
    other.get_by_role('button',name=dismiss,exact=True).click()
    expect(other).to_contain_text(recalled)
    expect(other.get_by_role('button')).to_have_count(0)
    expect(first.get_by_role('button',name=dismiss,exact=True)).to_be_enabled()
    if shots:
        page.locator('#memberPane').screenshot(path=shots/(lang+'-recalled.png'))
    page.evaluate('a=>window.answer=a',dict(status=409,body={'error':'not_untracked','status':'recalled'}))
    first.get_by_role('button',name=dismiss,exact=True).click()
    expect(first).to_contain_text(recalled)
    calls=page.evaluate("calls.filter(x=>new URL(x.url).pathname==='/api/delivery-dismiss')")
    assert len(calls)==8 and all(x['method']=='POST' and isinstance(x['url'],str) for x in calls)
    assert [x['body'] for x in calls]==[{'id':ident,'key':'pilot'} for ident in ('sample-b','sample-b','sample-b','sample-b','sample-b','sample-c','sample-b','sample-a')]
    pending.clear()
    page.reload()
    fixture['board'](page,[dict(deliveryId='sample-b',recipientKey='pilot',text=text,
                                 deliveryStatus='recalled',to='Pilot',**{'from':'负责人'})])
    page.evaluate('([r,l])=>{Fleet.setMembers(r);Fleet.setLang(l)}',[fixture['ROSTER'],lang])
    page.locator('.mrow[data-key="pilot"]').click()
    expect(other).to_contain_text(recalled)
    expect(other.get_by_role('button')).to_have_count(0)
    expect(other).to_be_visible()
    assert not errors, errors
    page.context.close()


def check_plane(browser):
    page, errors = fixture['open_client'](browser, 'zh')
    page.locator('.mrow[data-key="pilot"]').click()
    page.locator('#memberInput').fill('Plane sample')
    page.locator('#memberSend').click()
    sent, = fixture['sends'](page)
    plane = page.locator('.pp-plane[data-id="' + sent['id'] + '"]')
    expect(plane).to_have_count(1)
    page.evaluate("""m => {
      const receipt = {deliveryId:m.id,recipientKey:'pilot',deliveryStatus:'recalled',
        text:m.text,from:'负责人',to:'Pilot'};
      window.webkit.messageHandlers.boardRequest = {postMessage:async r => r.method==='POST'
        ? {status:200,body:{id:m.id,status:'recalled',text:m.text}}
        : {status:200,body:{chat:[receipt]}}};
      FleetChat.syncPending(document.getElementById('memberTranscript'),
        [{id:m.id,text:m.text,status:'untracked'}], 'zh', [], () => {}, 'pilot');
    }""",sent)
    page.locator('#memberTranscript').get_by_role('button',name='不要了',exact=True).click()
    expect(plane).to_have_count(0)
    expect(page.locator('#memberTranscript')).to_contain_text('已撤回，没发出去')
    assert len(fixture['sends'](page))==1 and not errors
    page.context.close()


if __name__ == '__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--shots',type=Path)
    args=parser.parse_args()
    with sync_playwright() as pw, pw.chromium.launch() as browser:
        for lang in ('zh','en'):
            check(browser,lang,args.shots)
        check_plane(browser)
