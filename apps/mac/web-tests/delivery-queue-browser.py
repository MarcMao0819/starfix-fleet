"""Replay board settlements in the real chat UI with an isolated, in-memory native bridge."""
import argparse
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import expect, sync_playwright

WEB = Path(__file__).resolve().parents[1] / 'Sources/FleetApp/Resources/web'
ORIGIN = 'http://localhost'
ROSTER = [dict(key='pilot', name='Pilot', vendor='Codex', backend='tmux', role='captain', main=True),
          dict(key='scribe', name='Scribe', role='secretary')]
WORDS = {
    'zh': ['对方正忙，等它空下来自动送', '已进对方排队', '没送到，点重发', '已送达'],
    'en': ['Recipient is busy; will send when free', 'In the recipient’s queue', 'Not delivered. Tap to resend.', 'Delivered'],
}


def open_client(browser, lang, roster=ROSTER, pages=None, events=None):
    context = browser.new_context(viewport=dict(width=1080, height=700), timezone_id='Asia/Singapore')
    def serve(route):
        url = urlparse(route.request.url)
        path = (WEB / url.path.lstrip('/')).resolve()
        if url.netloc == 'localhost' and WEB in path.parents and path.is_file():
            route.fulfill(path=path)
        elif url.path in ('/api/transcript', '/api/transcripts'):
            sample = {'after': 'one', 'messages': [dict(id='sample', role='assistant', type='text', text='Ready.')]}
            members = pages if pages is not None else {m['key']: sample for m in roster or []}
            if url.path == '/api/transcript':
                key = parse_qs(url.query).get('member', ['pilot'])[0]
                route.fulfill(json=members.get(key, sample))
            else:
                route.fulfill(json={'members': members, 'sends': {'events': list(events or [])}})
        else:
            route.abort()
    context.route('**/*', serve)
    context.add_init_script("""window.posted = [];
        window.webkit = {messageHandlers: {fleet: {postMessage(msg) { posted.push(msg); }}}};""")
    page = context.new_page()
    errors = []
    page.on('pageerror', lambda error: errors.append(str(error)))
    page.goto(ORIGIN + '/client.html')
    page.evaluate('([roster, lang]) => { Fleet.state.boardUrl = location.origin + "/api/board"; if (roster) Fleet.setMembers(roster); Fleet.setLang(lang); }', [roster, lang])
    return page, errors


def board(page, rows):
    page.evaluate('chat => Fleet.receiveBoard({chat})', rows)


def sends(page):
    return page.evaluate("posted.filter(m => m.type === 'say')")


def run(browser, lang, screenshots):
    page, errors = open_client(browser, lang)
    local, queued, failed, delivered = WORDS[lang]
    resent = '没送到，已重发' if lang == 'zh' else 'Not delivered. Resent.'
    text = '请核对下一班的交接时间。' if lang == 'zh' else 'Please confirm the next handover time.'
    page.locator('#sayInput').fill(text)
    page.locator('#sendBtn').click()
    original, = sends(page)
    ident = original['id']
    row = dict(deliveryId=ident, recipientKey='pilot', text='（这家不支持插话，做完这一步才看到）' + text,
               to='Pilot', **{'from': '负责人'})
    page.evaluate("id => Fleet.deliveryResult(id, 'queued-wait')", ident)
    tag = page.locator('#chatLog .delivery-tag').first
    plane = page.locator('.pp-plane')
    def shot(name, surface=page):
        if screenshots:
            screenshots.mkdir(exist_ok=True, parents=True)
            surface.screenshot(path=screenshots / f'{lang}-{name}.png')

    for status, label in [('pending-local', local), ('queued', queued), ('queue-failed', failed)]:
        row['deliveryStatus'] = status
        board(page, [row])
        expect(tag).to_have_text(label)
        expect(page.locator('#chatLog .b-text')).to_have_text(text)
        if status == 'queue-failed':
            expect(plane).to_have_count(0)
            page.evaluate("id => Fleet.deliveryResult(id, 'queued-wait')", ident)
            expect(tag).to_have_text(failed)
        else:
            expect(plane).to_have_attribute('data-phase', 'queued')
            tip = page.locator('.pp-tip.is-card')
            if status == 'pending-local':
                plane.dispatch_event('pointerenter')
                detail = '这句话还在你这台电脑上排着，没打进对方窗口；对方一空下来会自动送，也可以撤回' if lang == 'zh' else 'Still queued on this computer. It has not reached their window yet; it will be sent automatically when they are free, or you can withdraw it.'
            else:
                detail = '在对方输入框排队，可撤回' if lang == 'zh' else 'Queued in their composer. You can withdraw it.'
            expect(tip.locator('.pp-tip-head')).to_contain_text(label)
            expect(tip.locator('.pp-tip-foot > span')).to_have_text(detail)
            withdraw = tip.locator('button.pp-tip-btn')
            expect(withdraw).to_be_visible()
            expect(withdraw).to_be_enabled()
            expect(withdraw).to_have_text('撤回' if lang == 'zh' else 'Withdraw')
            tip.evaluate('(node) => Promise.all(node.getAnimations().map(a => a.finished))')
            shot(status + '-tip', tip)
        shot(status)
    assert len(sends(page)) == 1
    # Composer changes after the failed send must never become the retry payload.
    page.locator('#sayInput').fill('a separate draft')
    page.locator('.mrow[data-key="pilot"]').click()
    member_row = page.locator('#memberTranscript .chat-message').filter(has_text=text)
    expect(member_row).to_have_count(1)
    expect(member_row.get_by_role('button', name=failed)).to_be_enabled()
    page.locator('#clientTitle').click()
    button = tag.get_by_role('button', name=failed)
    button.evaluate('(b) => { b.click(); b.click(); }')
    expect(tag).to_have_text(resent)
    expect(tag.get_by_role('button')).to_have_count(0)
    board(page, [row])
    expect(tag).to_have_text(resent)
    expect(page.locator('#sayNote')).to_have_text('发送中…' if lang == 'zh' else 'Sending…')
    original, retry = sends(page)
    assert retry['to'] == 'pilot' and retry['text'] == text and retry['id'] != ident
    page.evaluate("id => Fleet.deliveryResult(id, 'delivered')", retry['id'])
    board(page, [row, dict(row, deliveryId=retry['id'], text=text, deliveryStatus='delivered')])
    expect(page.locator('#chatLog .delivery-tag').last).to_have_text(delivered)
    expect(tag).to_have_text(resent)
    page.evaluate("id => Fleet.deliveryResult(id, 'queued-wait')", ident)
    expect(page.locator('#sayNote')).to_have_text(delivered)
    expect(page.locator('#sayInput')).to_have_value('a separate draft')
    expect(plane).to_have_count(0)
    shot('resent-delivered')
    shot('resent-composer', page.locator('#boardPane'))
    page.locator('.mrow[data-key="pilot"]').click()
    expect(member_row.locator('.delivery-tag')).to_have_text(resent)
    expect(member_row.get_by_role('button')).to_have_count(0)
    page.reload()
    page.evaluate('([roster, lang]) => { Fleet.setMembers(roster); Fleet.setLang(lang); }', [ROSTER, lang])
    board(page, [row])
    expect(tag).to_have_text(resent)
    expect(tag.get_by_role('button')).to_have_count(0)
    assert not sends(page)
    assert not errors, errors
    page.context.close()


def failed_row():
    return dict(recipientKey='pilot', deliveryId='old', text='Pilot only', deliveryStatus='queue-failed',
                to='Pilot', **{'from': '负责人'})


def switch_members(browser):
    roster = [*ROSTER, dict(key='other', name='Other', role='member')]
    page, errors = open_client(browser, 'zh', roster)
    for key in ['pilot', 'other']:
        page.locator(f'.mrow[data-key="{key}"]').click()
        expect(page.locator('#memberTranscript')).to_contain_text('Ready.')
    page.locator('#clientTitle').click()
    board(page, [failed_row()])
    states = page.evaluate("""() => ['pilot','other'].map(key => {
        document.querySelector('.mrow[data-key="'+key+'"]').click();
        return document.querySelector('#memberTranscript').textContent.includes('Pilot only');
    })""")
    assert states == [True, False], states
    assert not errors, errors
    page.context.close()


def retry_permissions(browser):
    page, errors = open_client(browser, 'zh', roster=None)
    board(page, [failed_row()])
    tag = page.locator('#chatLog .delivery-tag')
    expect(tag).to_have_text('没送到')
    for roster in [ROSTER, [], ROSTER, [dict(ROSTER[0], backend='cursor-desktop')], ROSTER]:
        page.evaluate('members => Fleet.setMembers(members)', roster)
        allowed = roster == ROSTER
        expect(tag).to_have_text(WORDS['zh'][2] if allowed else '没送到')
        expect(tag.locator('button:enabled')).to_have_count(int(allowed))
    page.evaluate("delete window.webkit")
    tag.locator('button').evaluate('(b) => b.click()')
    board(page, [failed_row()])
    expect(tag).to_have_text('没送到')
    assert not sends(page)
    page.evaluate("window.webkit = {messageHandlers:{fleet:{postMessage(m){posted.push(m)}}}}")
    board(page, [failed_row()])
    expect(tag.locator('button')).to_be_enabled()
    row = failed_row()
    row['text'] = ''
    board(page, [row])
    expect(tag).to_have_text('没送到')
    expect(tag.locator('button')).to_have_count(0)
    assert not errors, errors
    page.context.close()


def pending_retry(browser):
    original = '  original text  '
    sample = dict(after='one', messages=[], pending=[dict(id='old', text=original, status='failed')])
    page, errors = open_client(browser, 'en', pages={'pilot': sample})
    page.locator('.mrow[data-key="pilot"]').click()
    tag = page.locator('#memberTranscript .delivery-tag')
    expect(tag.locator('button')).to_have_text(WORDS['en'][2])
    tag.locator('button').evaluate('(b) => { b.click(); b.click(); }')
    retry, = sends(page)
    assert retry['to'] == 'pilot' and retry['text'] == original and retry['id'] != 'old'
    expect(tag).to_have_text('Not delivered. Resent.')
    assert not errors, errors
    page.context.close()


def remote_history(browser):
    body = 'A queued request'
    for vendor, backend, prefix in [('Claude', 'tmux', '（已进对方排队）'),
                                    ('Codex', 'iterm', '（这家不支持插话，做完这一步才看到）')]:
        member = dict(ROSTER[0], vendor=vendor, backend=backend)
        sample = dict(after='two', pending=[], messages=[
            dict(id='one', type='text', role='user', text=body),
            dict(id='two', type='text', role='assistant', text='Done.')])
        page, errors = open_client(browser, 'zh', [member], pages={'pilot': sample})
        # Older clients also attached identities to these remote receipts.
        row = dict(failed_row(), text=prefix + body)
        del row['deliveryStatus']
        board(page, [row])
        page.locator('.mrow[data-key="pilot"]').evaluate('(b) => b.click()')
        expect(page.locator('#memberTranscript')).to_contain_text('Done.')
        board(page, [row])
        expect(page.locator('#memberTranscript .chat-message').filter(has_text=body)).to_have_count(1)
        expect(page.locator('#memberTranscript .delivery-tag')).to_have_count(0)
        assert not errors, errors
        page.context.close()


def recall_during_settlement(browser):
    page, errors = open_client(browser, 'zh')
    box = page.locator('#sayInput')
    text = 'Return this message to its draft.'
    box.fill(text)
    page.locator('#sendBtn').click()
    ident = sends(page)[0]['id']
    page.evaluate("id => Fleet.deliveryResult(id, 'queued-wait')", ident)
    row = dict(failed_row(), deliveryId=ident, text=text)
    board(page, [dict(row, deliveryStatus='pending-local')])
    plane = page.locator('.pp-plane')
    expect(plane).to_have_attribute('data-phase', 'queued')
    # A failed receipt for another recipient must leave this return flight available.
    board(page, [dict(row, recipientKey='scribe', to='Scribe')])
    plane.dispatch_event('pointerenter')
    page.locator('.pp-tip-btn').evaluate('(b) => b.click()')
    expect(page.locator('.pp-plane.is-pending')).to_have_count(1)
    # The local recall owns the draft until the native reply arrives.
    board(page, [row])
    page.evaluate("([id,text]) => FleetClient.recallResult({id, text, status:'recalled'})", [ident, text])
    expect(plane).to_have_count(0)
    expect(box).to_have_value(text)
    assert not errors, errors
    page.context.close()


def report_receipts(browser):
    events = []
    page, errors = open_client(browser, 'zh', events=events)
    page.clock.install()
    page.locator('#readDaily').evaluate('(b) => b.click()')
    note = page.locator('#reportNote')
    for status in ['queue-failed', 'delivered', 'failed']:
        page.locator('#reportInput').fill(status)
        page.locator('#reportSend').click()
        ident = sends(page)[-1]['id']
        page.evaluate("id => Fleet.deliveryResult(id, 'queued-wait')", ident)
        expect(note).to_have_attribute('data-receipt', ident)
        expect(note.locator('button')).to_have_count(0)
        if status == 'queue-failed':
            board(page, [dict(failed_row(), recipientKey='scribe', deliveryId=ident, text=status, to='Scribe')])
        else:
            events[:] = [dict(id=ident, to='scribe', status=status)]
            page.clock.fast_forward(20000)  # 非端口：推进 20 秒，跨过空闲轮询间隔。
        expect(note).to_have_text('已送达' if status == 'delivered' else WORDS['zh'][2], timeout=10000)  # 非端口：页面断言等待毫秒数。
    assert not errors, errors
    page.context.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--screenshots', type=Path)
    args = parser.parse_args()
    with sync_playwright() as runner:
        browser = runner.chromium.launch(headless=True)
        for case in (switch_members, retry_permissions, pending_retry, remote_history, report_receipts, recall_during_settlement):
            case(browser)
        for language in WORDS:
            run(browser, language, args.screenshots)
        browser.close()
