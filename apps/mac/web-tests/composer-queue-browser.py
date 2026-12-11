"""Headless check that queued delivery status in the main-window composer gets its own row.

Verifies Chinese and English at 900px and 1120px widths:
- #memberInput sits at the top-left of .composer-well (no blank hole above it).
- #memberNote sits on its own full-width row between #memberInput and the toolbar buttons.
- #memberFileBtn and #memberImgBtn remain flush left on the bottom toolbar row, opposite .cright.
- Clicking queue-now to expand the longer confirmation text still keeps all controls non-overlapping.
"""
import runpy
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

assets = runpy.run_path(str(Path(__file__).with_name('drafts-browser.py')))
ORIGIN = assets['ORIGIN']
WIDTHS = (900, 1120)
ROSTER = [
    {'key': 'secretary', 'role': 'secretary', 'name': '值班书记'},
    {'key': 'captain', 'role': 'captain', 'main': True, 'name': 'Starfix舰长',
     'backend': 'tmux', 'vendor': 'claude', 'state': 'working', 'status': '施工中'},
]

MEASURE = """() => {
  const box = (el) => {
    const r = el.getBoundingClientRect();
    return { x: r.x, y: r.y, w: r.width, h: r.height };
  };
  const composer = document.getElementById('memberComposer');
  const well = document.getElementById('memberWell');
  const input = document.getElementById('memberInput');
  const note = document.getElementById('memberNote');
  const fileBtn = document.getElementById('memberFileBtn');
  const imgBtn = document.getElementById('memberImgBtn');
  const sendBtn = document.getElementById('memberSend');
  const ctx = document.getElementById('memberContext');
  const queueBtn = note.querySelector('.queue-now');
  return {
    composer: box(composer),
    well: box(well),
    input: box(input),
    note: box(note),
    fileBtn: box(fileBtn),
    imgBtn: box(imgBtn),
    sendBtn: box(sendBtn),
    ctx: box(ctx),
    queueBtn: queueBtn ? box(queueBtn) : null,
    noteText: note.textContent || '',
  };
}"""


def overlaps(a, b):
    return (min(a['x'] + a['w'], b['x'] + b['w']) - max(a['x'], b['x']) > 0.5
            and min(a['y'] + a['h'], b['y'] + b['h']) - max(a['y'], b['y']) > 0.5)


def inside(node, box):
    return (node['x'] >= box['x'] - 1.5
            and node['y'] >= box['y'] - 1.5
            and node['x'] + node['w'] <= box['x'] + box['w'] + 1.5
            and node['y'] + node['h'] <= box['y'] + box['h'] + 1.5)


def check_layout(data, tag, problems):
    well = data['well']
    inp = data['input']
    note = data['note']
    file_btn = data['fileBtn']
    img_btn = data['imgBtn']
    send_btn = data['sendBtn']
    ctx = data['ctx']
    if note['w'] <= 0 or note['h'] <= 0:
        problems.append(f'{tag} #memberNote 不可见 {note}')
        return
    # Input sits at the top-left of .composer-well (no blank gap above it).
    if inp['y'] - well['y'] > 14:
        problems.append(f'{tag} #memberInput 被顶到下方 well.y={well["y"]:.1f} input.y={inp["y"]:.1f}')
    if inp['x'] - well['x'] > 20:
        problems.append(f'{tag} #memberInput 未贴左 well.x={well["x"]:.1f} input.x={inp["x"]:.1f}')
    # Note sits on its own row below input and above the attach/image toolbar row.
    if note['y'] < inp['y'] + inp['h'] - 2:
        problems.append(f'{tag} #memberNote 未落在输入框下方 note.y={note["y"]:.1f} input.bottom={inp["y"]+inp["h"]:.1f}')
    if note['y'] + note['h'] > file_btn['y'] + 2:
        problems.append(f'{tag} #memberNote 挤进了工具按钮行 note.bottom={note["y"]+note["h"]:.1f} fileBtn.y={file_btn["y"]:.1f}')
    # Attach and image buttons stay flush left on the toolbar row, not pushed to the center.
    if file_btn['x'] - well['x'] > 24:
        problems.append(f'{tag} 附件按钮被顶离左边 well.x={well["x"]:.1f} fileBtn.x={file_btn["x"]:.1f}')
    if img_btn['x'] < file_btn['x'] + file_btn['w'] - 1 or img_btn['x'] - (file_btn['x'] + file_btn['w']) > 16:
        problems.append(f'{tag} 图片按钮未紧挨附件按钮 file={file_btn} img={img_btn}')
    if abs(file_btn['y'] - send_btn['y']) > 10:
        problems.append(f'{tag} 附件按钮与发送按钮不在同一工具行 file.y={file_btn["y"]:.1f} send.y={send_btn["y"]:.1f}')
    # All pieces fit inside the composer and never overlap.
    pieces = [('input', inp), ('note', note), ('fileBtn', file_btn), ('imgBtn', img_btn), ('sendBtn', send_btn)]
    if ctx['w'] > 0 and ctx['h'] > 0:
        pieces.append(('ctx', ctx))
    for name, piece in pieces:
        if not inside(piece, data['composer']):
            problems.append(f'{tag} {name} 超出输入框 {piece} vs {data["composer"]}')
    for i, (left_name, left) in enumerate(pieces):
        for right_name, right in pieces[i + 1:]:
            if overlaps(left, right):
                problems.append(f'{tag} {left_name} 压住 {right_name}: {left} / {right}')


def run(browser):
    context = browser.new_context(viewport={'width': 1120, 'height': 800}, reduced_motion='reduce')
    context.route('**/*', assets['fixture'])
    context.add_init_script("""window.posted = [];
        window.webkit = {messageHandlers: {fleet: {postMessage(data) { window.posted.push(data); }}}};""")
    page = context.new_page()
    errors = []
    page.on('pageerror', lambda err: errors.append(str(err)))
    problems = []

    def settle():
        page.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")

    page.goto(ORIGIN + '/client.html')
    page.evaluate("""roster => {
        Fleet.state.boardUrl = location.origin + '/api/board';
        Fleet.setMembers(roster);
        Fleet.receiveBoard({ members: roster });
    }""", ROSTER)
    page.locator('.mrow[data-key="captain"]').click()
    expect(page.locator('#memberInput')).to_be_visible()

    # Send a message and mark it queued so #memberNote renders "已进对方排队 + 马上插话"
    page.locator('#memberInput').fill('请核对这一轮改动')
    page.locator('#memberSend').click()
    page.evaluate("""() => {
        const sent = window.posted.find(item => item && item.type === 'say' && item.to === 'captain');
        if (!sent) throw new Error('missing say payload');
        window.__onFleetDeliveryResult(sent.id, 'queued', 'captain');
        Fleet.receiveBoard({
          members: [
            { key: 'secretary', role: 'secretary', name: '值班书记' },
            { key: 'captain', role: 'captain', main: true, name: 'Starfix舰长',
              backend: 'tmux', vendor: 'claude', state: 'working', status: '施工中' },
          ],
          chat: [{ deliveryId: sent.id, recipientKey: 'captain', from: '负责人', to: 'Starfix舰长',
            deliveryStatus: 'queued', text: sent.text }],
        });
        const ctx = document.getElementById('memberContext');
        if (ctx) { ctx.hidden = false; ctx.textContent = '上下文 已用 19.5 万 词元'; }
    }""")
    expect(page.locator('#memberNote .queue-now')).to_be_visible()

    for width in WIDTHS:
        page.set_viewport_size({'width': width, 'height': 800})
        for lang in ('zh', 'en'):
            if (page.locator('#langBtn').inner_text() == '中文') != (lang == 'en'):
                page.locator('#langBtn').click()
                settle()
            page.evaluate("""lang => {
                const ctx = document.getElementById('memberContext');
                if (ctx) {
                  ctx.hidden = false;
                  ctx.textContent = lang === 'en' ? 'Context 195.0k tokens used' : '上下文 已用 19.5 万 词元';
                }
            }""", lang)
            settle()
            check_layout(page.evaluate(MEASURE), f'{width}-{lang}-queued', problems)

    # Click queue-now once to switch to the longer confirmation prompt and verify at 900px zh & en
    page.set_viewport_size({'width': 900, 'height': 800})
    page.locator('#memberNote .queue-now').click()
    settle()
    for lang in ('en', 'zh'):
        if (page.locator('#langBtn').inner_text() == '中文') != (lang == 'en'):
            page.locator('#langBtn').click()
            settle()
        check_layout(page.evaluate(MEASURE), f'900-{lang}-confirm', problems)

    context.close()
    assert not errors, errors
    if problems:
        print('COMPOSER QUEUE LAYOUT FAIL')
        print('\n'.join(problems))
        raise SystemExit(1)
    print('COMPOSER QUEUE LAYOUT PASS')


if __name__ == '__main__':
    with sync_playwright() as runner:
        browser = runner.chromium.launch(headless=True)
        try:
            run(browser)
        finally:
            browser.close()
