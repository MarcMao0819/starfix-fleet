"""Exercise the client with a headless browser, synthetic roster and in-process bridge."""
import argparse
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import expect, sync_playwright

WEB = Path(__file__).resolve().parents[1] / 'Sources/FleetApp/Resources/web'
ORIGIN = 'http://127.0.0.1:8793'
ROSTER = [
    {'key': 'secretary', 'role': 'secretary', 'name': '值班书记'},
    {'key': 'captain', 'role': 'captain', 'main': True, 'name': '观测舰长'},
    {'key': 'a', 'role': 'crew', 'captain': 'captain', 'name': '观测员甲'},
    {'key': 'b', 'role': 'crew', 'captain': 'captain', 'name': '记录员乙'},
]
TEXT = '请核对今晚的观测时间，确认后再发给全组。'
FILE = {'name': '观测清单.txt', 'mimeType': 'text/plain', 'buffer': b'demo'}

def fixture(route):
    url = urlparse(route.request.url)
    path = (WEB / url.path.lstrip('/')).resolve()
    if url.netloc != urlparse(ORIGIN).netloc:
        route.abort()
    elif url.path == '/api/transcripts':
        route.fulfill(json={'members': {m['key']: {
            'after': '1', 'messages': [{'id': 'sample', 'role': 'assistant', 'type': 'text',
                                        'text': '观测窗口已经整理好了，等你确认。' if m['key'] == 'a'
                                        else '记录表已准备好，等你发来安排。'}],
        } for m in ROSTER}})
    elif path.is_file() and WEB in path.parents:
        route.fulfill(path=path)
    else:
        route.fulfill(status=404, body='')

def check_dialogs(page):
    cloud = page.locator('#cloudSendDialog')
    captain = page.locator('#newCaptainDialog')
    for dialog in page.locator('dialog.first-card').all():
        assert dialog.evaluate("el => !el.open && getComputedStyle(el).display === 'none'"), dialog.get_attribute('id')

    page.locator('#sayInput').fill('普通发话')
    page.locator('#sendBtn').click()
    assert page.evaluate("posted.some(m => m.type === 'say' && m.text === '普通发话')")
    expect(cloud).to_be_hidden()

    for choice in ('cancel', 'send'):
        page.evaluate("""() => {
            window.cloudChoice = MemberChat.confirmCloud(document.getElementById('cloudSendDialog'), '云端成员', '测试发话');
        }""")
        expect(cloud).to_be_visible()
        cloud.locator(f'button[value="{choice}"]').click()
        assert page.evaluate('window.cloudChoice') == (choice == 'send')
        expect(cloud).to_have_css('display', 'none')

    page.locator('#newCaptainBtn').click()
    expect(captain).to_be_visible()
    captain.locator('#newCaptainClose').click()
    expect(captain).to_have_css('display', 'none')


def run(browser, screenshots):
    context = browser.new_context(viewport={'width': 1100, 'height': 730}, reduced_motion='reduce')
    context.route('**/*', fixture)
    context.add_init_script("""window.posted = [];
        window.webkit = {messageHandlers: {fleet: {postMessage(data) { posted.push(data); }}}};""")
    page = context.new_page()
    errors = []
    page.on('pageerror', lambda error: errors.append(str(error)))

    def open_client():
        page.goto(ORIGIN + '/client.html')
        page.evaluate("""roster => {
            Fleet.state.boardUrl = location.origin + '/api/board';
            Fleet.setMembers(roster);
        }""", ROSTER)

    def shot(name):
        if screenshots:
            screenshots.mkdir(exist_ok=True, parents=True)
            page.screenshot(path=screenshots / (name + '.png'), animations='disabled')

    def row(key):
        return page.locator(f'.mrow[data-key="{key}"]')

    open_client()
    check_dialogs(page)
    board = page.locator('#sayInput')
    box = page.locator('#memberInput')
    chip = page.locator('#memberComposer .attach-chip')
    board.fill('舰长往来的单独草稿')
    board.evaluate("el => el.setSelectionRange(1, 4, 'backward')")
    row('a').click()
    box.fill(TEXT)
    box.evaluate("el => el.setSelectionRange(2, 5, 'backward')")
    page.locator('#memberFile').set_input_files(FILE)
    page.wait_for_function("posted.some(m => m.type === 'saveAttachment')")
    saved_id = page.evaluate("posted.find(m => m.type === 'saveAttachment').id")
    expect(row('a').locator('.draft-dot')).to_have_attribute('title', '有没发出的话')
    expect(page.locator('#memberTranscript')).to_contain_text('观测窗口')
    shot('01-甲的草稿与附件')
    row('b').click()
    expect(box).to_have_value('')
    expect(chip).to_have_count(0)
    page.evaluate("id => FleetClient.attachmentSaved({id, path: '/demo/list.txt'})", saved_id)
    expect(page.locator('#memberTranscript')).to_contain_text('记录表')
    shot('02-切到乙时甲仍有草稿标记')
    page.locator('#langBtn').click()
    expect(row('a').locator('.draft-dot')).to_have_attribute('title', 'Unsent draft')
    page.locator('#langBtn').click()
    box.fill('乙的记录')
    row('a').click()
    expect(box).to_have_value(TEXT)
    assert box.evaluate('e => [e.selectionStart, e.selectionEnd, e.selectionDirection]') == [2, 5, 'backward']
    expect(chip).to_contain_text(FILE['name'])
    box.press('Enter')
    sent = page.evaluate("posted.filter(m => m.type === 'say').at(-1)")
    assert sent['to'] == 'a' and sent['text'] == TEXT + '\n\n[文件] /demo/list.txt'
    expect(row('a').locator('.draft-dot')).to_have_count(0)
    row('b').click()
    page.evaluate("id => Fleet.deliveryResult(id, 'draft-present')", sent['id'])
    expect(box).to_have_value('乙的记录')
    expect(chip).to_have_count(0)
    expect(row('a').locator('.draft-dot')).to_be_visible()
    row('a').click()
    expect(box).to_have_value(TEXT)
    expect(chip).to_contain_text(FILE['name'])
    expect(page.locator('#memberNote')).to_contain_text('没送到')
    shot('03-切回甲查看退回的草稿')
    page.locator('#clientTitle').click()
    expect(board).to_have_value('舰长往来的单独草稿')
    assert board.evaluate('e => [e.selectionStart, e.selectionEnd]') == [1, 4]

    page.close()
    page = context.new_page()
    page.on('pageerror', lambda error: errors.append(str(error)))
    open_client()
    expect(page.locator('#sayInput')).to_have_value('舰长往来的单独草稿')
    row('a').click()
    box = page.locator('#memberInput')
    expect(box).to_have_value(TEXT)
    expect(page.locator('#memberComposer .attach-chip')).to_have_count(0)
    box.press('Enter')
    late_id = page.evaluate("posted.filter(m => m.type === 'say').at(-1).id")
    box.fill('即将撤掉的草稿')
    page.evaluate('members => Fleet.setMembers(members)', [m for m in ROSTER if m['key'] != 'a'])
    page.evaluate("id => Fleet.deliveryResult(id, 'busy')", late_id)
    open_client()
    row('a').click()
    expect(box).to_have_value('')
    expect(row('a').locator('.draft-dot')).to_have_count(0)
    row('b').click()
    expect(box).to_have_value('乙的记录')
    # A file alone marks a draft. Its chip and marker disappear together.
    row('a').click()
    page.locator('#memberFile').set_input_files(FILE)
    expect(row('a').locator('.draft-dot')).to_be_visible()
    page.locator('#memberComposer .attach-x').click()
    expect(row('a').locator('.draft-dot')).to_have_count(0)

    # A late board failure also keeps the member's active composer intact.
    page.locator('#clientTitle').click()
    page.locator('#sayInput').press('Enter')
    board_send = page.evaluate("posted.filter(m => m.type === 'say').at(-1)")
    assert 'to' not in board_send
    row('b').click()
    page.evaluate("id => Fleet.deliveryResult(id, 'busy')", board_send['id'])
    expect(box).to_have_value('乙的记录')
    page.locator('#clientTitle').click()
    expect(page.locator('#sayInput')).to_have_value('舰长往来的单独草稿')
    # A failure arriving in another chat must restore the raw textarea value,
    # not the trimmed text sent over the bridge. Exercise both composer routes.
    long_text = '  原文第一行\n' + '含空白的内容\n' * 400 + '最后一行  \n'
    for key, button, editor, note, status in [
        ('a', '#memberSend', box, '#memberNote', 'paste-not-verified'),
        ('', '#sendBtn', page.locator('#sayInput'), '#sayNote', 'unconfirmed'),
    ]:
        if key:
            row(key).click()
        else:
            page.locator('#clientTitle').click()
        editor.fill(long_text)
        page.locator(button).click()
        delivery_id = page.evaluate("posted.filter(m => m.type === 'say').at(-1).id")
        row('b').click()
        page.evaluate("([id, status]) => Fleet.deliveryResult(id, status)", [delivery_id, status])
        expect(box).to_have_value('乙的记录')
        if key:
            row(key).click()
        else:
            page.locator('#clientTitle').click()
        expect(editor).to_have_value(long_text)
        assert page.locator(note).evaluate("el => el.classList.contains('busy')")
        expect(page.locator(note)).to_contain_text('没送到' if key else '暂未确认送达')
    # After a reload the receipt still addresses the original member, even with a different captain draft.
    receipt = {'from': '负责人', 'to': ROSTER[2]['name'], 'recipientKey': 'a', 'deliveryId': 'sample',
               'text': '（没送到，排队失败）' + TEXT}
    page.evaluate('row => Fleet.receiveBoard({chat: [row]})', receipt)
    failed = page.locator('#chatLog .bubble').filter(has_text=TEXT)
    expect(failed).to_contain_text('没送到')
    shot('04-排队失败可重发')
    failed.get_by_role('button', name='重发').click()
    resent = page.evaluate("posted.filter(m => m.type === 'say').at(-1)")
    assert (resent['to'], resent['text']) == ('a', TEXT)
    expect(page.locator('#sayInput')).to_have_value(long_text)
    receipt['text'] = '（已排队，对方这一步做完就看到）' + TEXT
    page.evaluate('row => Fleet.receiveBoard({chat: [row]})', receipt)
    expect(failed).to_contain_text('对方正忙，等它空下来自动送')
    shot('05-等待输入框空闲')
    receipt['deliveryStatus'] = 'delivered'
    page.evaluate('row => Fleet.receiveBoard({chat: [row]})', receipt)
    expect(failed).to_contain_text('已送达')
    shot('06-补投已送达')
    timeout_text = '这句等到超时'
    timeout = dict(receipt, deliveryId='timeout', text='（已排队，对方这一步做完就看到）' + timeout_text)
    del timeout['deliveryStatus']
    page.evaluate('row => Fleet.receiveBoard({chat: [row]})', timeout)
    bubble = page.locator('#chatLog .bubble').filter(has_text=timeout_text)
    expect(bubble).to_contain_text('对方正忙，等它空下来自动送')
    timeout['deliveryStatus'] = 'queue-failed'
    page.evaluate('row => Fleet.receiveBoard({chat: [row]})', timeout)
    expect(bubble).to_contain_text('没送到')
    shot('07-排队超时可重发')
    bubble.get_by_role('button', name='重发').click()
    resent = page.evaluate("posted.filter(m => m.type === 'say').at(-1)")
    assert (resent['to'], resent['text']) == ('a', timeout_text)
    expect(page.locator('#sayInput')).to_have_value(long_text)
    assert not errors, errors
    context.close()

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--screenshots', type=Path)
    parser.add_argument('--browser', choices=['chromium', 'webkit'], default='chromium')
    args = parser.parse_args()
    with sync_playwright() as runner:
        browser = getattr(runner, args.browser).launch(headless=True)
        run(browser, args.screenshots)
        browser.close()
    print('DRAFTS BROWSER PASS')
