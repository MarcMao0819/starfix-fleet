"""Verify automatic handoff keeps previous messages, renders segment/missing notices, pages earlier history across gaps, parks queued planes in the current segment, keeps backend cursors through trims, keeps the old segment across a split-window handoff, and clears old delivery marks."""
import argparse
import json
from pathlib import Path
import re
import time
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import expect, sync_playwright

WEB = Path(__file__).resolve().parents[1] / 'Sources/FleetApp/Resources/web'
ORIGIN = 'http://localhost'
ROSTER = [
    dict(key='pilot', name='Pilot', vendor='Codex', backend='tmux', role='captain', main=True),
    dict(key='scribe', name='Scribe', role='secretary'),
]
TEXTS = {
    'zh': {
        'segment': '从这里起是新的一段对话',
        'missing': '更早的记录找不到了',
        's0_1': '更早段消息：确认环境初始化完成',
        'a_older_1': '旧会话第一段：核对初始清单',
        'a_older_2': '旧会话第二段：已补齐前置检查',
        'a1': '上一轮需求：整理交接摘要',
        'a2': '已整理完当前阶段进度与待办项。',
        'a3': '请保留上下文，准备自动交接。',
        'b0': '新会话第一条较早消息。',
        'b1': '交接卡已读取，继续当前任务。',
        'b2': '已进入新一轮会话，历史记录保持可翻阅。',
        'same': '继续核对下一项',
    },
    'en': {
        'segment': 'A new conversation starts here',
        'missing': 'Earlier history could not be found',
        's0_1': 'Earliest segment: environment initialized',
        'a_older_1': 'Older session 1: verify initial checklist',
        'a_older_2': 'Older session 2: completed pre-checks',
        'a1': 'Previous session: summarize handoff notes',
        'a2': 'Summarized current progress and open items.',
        'a3': 'Keep context intact for automatic handoff.',
        'b0': 'Earlier message in the new session.',
        'b1': 'Handoff note loaded; continuing work.',
        'b2': 'New session active while earlier messages stay visible.',
        'same': 'Continue checking the next item',
    },
}


def make_client(browser, lang, handler):
    context = browser.new_context(viewport=dict(width=1080, height=700), timezone_id='Asia/Singapore')

    def serve(route):
        url = urlparse(route.request.url)
        path = (WEB / url.path.lstrip('/')).resolve()
        if url.netloc == 'localhost' and WEB in path.parents and path.is_file():
            route.fulfill(path=path)
        elif url.path in ('/api/transcript', '/api/transcripts'):
            payload = handler(url)
            route.fulfill(json=payload)
        else:
            route.abort()

    context.route('**/*', serve)
    context.add_init_script(
        "window.posted = [];"
        "window.webkit = {messageHandlers: {fleet: {postMessage(msg) { posted.push(msg); }}}};"
    )
    page = context.new_page()
    errors = []
    page.on('pageerror', lambda err: errors.append(str(err)))
    page.goto(ORIGIN + '/client.html')
    page.evaluate(
        '([roster, lang]) => { Fleet.state.boardUrl = location.origin + "/api/board"; '
        'Fleet.setMembers(roster); Fleet.setLang(lang); }',
        [ROSTER, lang],
    )
    return page, errors


def msg(mid, text, role='assistant', **extra):
    row = dict(id=mid, type='text', role=role, text=text)
    row.update(extra)
    return row


def seg_notice(mid='segment-ab', at='1999-01-01T15:35:00.000001+08:00'):
    return dict(id=mid, type='notice', kind='segment',
                text='从这里起是新的一段对话', at=at)


def missing_notice(mid='history-missing-mid', at='1999-01-01T14:10:00.000001+08:00'):
    return dict(id=mid, type='notice', kind='history-missing',
                text='更早的记录找不到了', at=at)


def check_handoff_and_scroll(browser, lang, shots_dir):
    t = TEXTS[lang]
    state = {'phase': 'session_a', 'before_calls': [], 'after_calls': []}

    def handler(url):
        if url.path == '/api/transcripts':
            batch = json.loads(parse_qs(url.query).get('batch', ['[]'])[0])
            req = next((item for item in batch if item.get('member') == 'pilot'), {})
            after = req.get('after', '')
            if after:
                state['after_calls'].append(after)
            if state['phase'] == 'session_a':
                pilot = dict(
                    messages=[
                        msg('a1', t['a1'], 'user'),
                        msg('a2', t['a2'], 'assistant'),
                        msg('a3', t['a3'], 'user'),
                    ],
                    before='h1.segA.b.0001',
                    after='h1.segA.f.0003',
                    switched=False,
                )
            elif state['phase'] == 'switched':
                state['phase'] = 'session_b_dup'
                pilot = dict(
                    messages=[
                        seg_notice('segment-ab', '1999-01-01T15:35:00.000001+08:00'),
                        msg('b1', t['b1'], 'assistant'),
                        msg('b2', t['b2'], 'assistant'),
                    ],
                    before='h1.segB.b.0001',
                    after='h1.segB.f.0002',
                    switched=True,
                )
            elif state['phase'] == 'session_b_dup':
                state['phase'] = 'session_b_idle'
                pilot = dict(
                    messages=[seg_notice('segment-ab', '1999-01-01T15:35:00.000001+08:00')],
                    after='h1.segB.f.0002b',
                    switched=False,
                )
            else:
                pilot = dict(messages=[], after='h1.segB.f.0002b', switched=False)
            return dict(
                members=dict(
                    pilot=pilot,
                    scribe=dict(messages=[], after='h1.scribe.f.0', switched=False),
                ),
                sends=dict(events=[]),
            )
        qs = parse_qs(url.query)
        cursor = qs.get('before', [''])[0]
        state['before_calls'].append(cursor)
        if cursor == 'h1.segA.b.0001':
            return dict(
                messages=[
                    msg('a0a', t['a_older_1'], 'user'),
                    msg('a0b', t['a_older_2'], 'assistant'),
                ],
                before='h1.segA.b.0000',
                after=None,
                switched=False,
            )
        if cursor == 'h1.segA.b.0000':
            # Middle segment missing: returns history-missing plus non-null before cursor for older segment.
            return dict(
                messages=[missing_notice('history-missing-mid', '1999-01-01T14:10:00.000001+08:00')],
                before='h1.seg0.b.0001',
                after=None,
                switched=False,
            )
        if cursor == 'h1.seg0.b.0001':
            # Earlier surviving segment above the missing gap, reaching history end (before: null).
            return dict(
                messages=[
                    missing_notice('history-missing-end', '1999-01-01T12:00:00.000001+08:00'),
                    msg('s0-1', t['s0_1'], 'user'),
                ],
                before=None,
                after=None,
                switched=False,
            )
        raise AssertionError(f'Unexpected before cursor: {cursor}')

    page, errors = make_client(browser, lang, handler)
    page.locator('.mrow[data-key="pilot"]').click()
    transcript = page.locator('#memberTranscript')
    expect(transcript).to_contain_text(t['a3'])
    expect(transcript.locator('article')).to_have_count(3)
    if shots_dir:
        shots_dir.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=shots_dir / f'fe-{lang}-before.png')

    # Trigger automatic handoff on the next poll.
    state['phase'] = 'switched'
    expect(transcript).to_contain_text(t['b2'], timeout=5000)

    # All 3 messages from A remain, 1 segment divider in between, 2 messages from B below.
    ids = transcript.locator('article').evaluate_all('els => els.map(e => e.dataset.messageId)')
    assert ids == ['a1', 'a2', 'a3', 'segment-ab', 'b1', 'b2'], ids
    divider = transcript.locator('.chat-notice-segment')
    expect(divider).to_have_count(1)
    expect(divider.locator('.chat-notice-text')).to_have_text(t['segment'])
    expect(divider.locator('.chat-notice-time')).to_have_text('15:35')
    if shots_dir:
        page.screenshot(path=shots_dir / f'fe-{lang}-after.png')

    # Wait for duplicate segment poll (same notice id) to arrive and confirm only one divider stays rendered.
    deadline = time.monotonic() + 4
    while state['phase'] != 'session_b_idle' and time.monotonic() < deadline:
        page.wait_for_timeout(100)
    assert state['phase'] == 'session_b_idle'
    expect(divider).to_have_count(1)
    assert 'h1.segB.f.0002' in state['after_calls'], state['after_calls']

    # 1st scroll up: frontend must send original before cursor (h1.segA.b.0001) and prepend A's older 2 messages.
    transcript.evaluate('el => { el.scrollTop = 0; el.dispatchEvent(new Event("scroll")); }')
    expect(transcript).to_contain_text(t['a_older_1'], timeout=3000)
    assert state['before_calls'] == ['h1.segA.b.0001'], state['before_calls']
    ids = transcript.locator('article').evaluate_all('els => els.map(e => e.dataset.messageId)')
    assert ids == ['a0a', 'a0b', 'a1', 'a2', 'a3', 'segment-ab', 'b1', 'b2'], ids

    # 2nd scroll up: middle segment missing (history-missing + non-null before) -> renders muted notice, keeps paging.
    transcript.evaluate('el => { el.scrollTop = 0; el.dispatchEvent(new Event("scroll")); }')
    missing_el = transcript.locator('.chat-notice-missing')
    expect(missing_el).to_have_count(1, timeout=3000)
    expect(missing_el.first).to_have_text(t['missing'])
    before_display = missing_el.first.evaluate('el => getComputedStyle(el, "::before").display')
    assert before_display == 'none', before_display
    assert state['before_calls'] == ['h1.segA.b.0001', 'h1.segA.b.0000'], state['before_calls']

    # 3rd scroll up: continues past the middle missing notice into the earlier surviving segment, then stops at before:null.
    transcript.evaluate('el => { el.scrollTop = 0; el.dispatchEvent(new Event("scroll")); }')
    expect(transcript).to_contain_text(t['s0_1'], timeout=3000)
    expect(missing_el).to_have_count(2)
    ids = transcript.locator('article').evaluate_all('els => els.map(e => e.dataset.messageId)')
    assert ids == [
        'history-missing-end', 's0-1', 'history-missing-mid',
        'a0a', 'a0b', 'a1', 'a2', 'a3', 'segment-ab', 'b1', 'b2',
    ], ids
    assert state['before_calls'] == ['h1.segA.b.0001', 'h1.segA.b.0000', 'h1.seg0.b.0001'], state['before_calls']
    if shots_dir:
        transcript.evaluate('el => { el.scrollTop = 0; }')
        page.screenshot(path=shots_dir / f'fe-{lang}-missing.png')

    # Additional scroll-to-top and wheel events after before:null must not trigger any more before requests.
    for _ in range(2):
        transcript.evaluate(
            'el => { el.scrollTop = 0; el.dispatchEvent(new Event("scroll")); '
            'el.dispatchEvent(new WheelEvent("wheel", { deltaY: -120 })); }'
        )
        page.wait_for_timeout(150)
    assert state['before_calls'] == ['h1.segA.b.0001', 'h1.segA.b.0000', 'h1.seg0.b.0001'], state['before_calls']

    assert not errors, errors
    page.context.close()


def check_initial_open_cross_boundary(browser):
    t = TEXTS['zh']
    before_calls = []

    def handler(url):
        if url.path == '/api/transcripts':
            return dict(
                members=dict(
                    pilot=dict(
                        messages=[msg('b1', t['b1']), msg('b2', t['b2'])],
                        before='h1.segB.b.0002',
                        after='h1.segB.f.0003',
                        switched=False,
                    ),
                    scribe=dict(messages=[], after='h1.scribe.f.0', switched=False),
                ),
                sends=dict(events=[]),
            )
        cursor = parse_qs(url.query).get('before', [''])[0]
        before_calls.append(cursor)
        if cursor == 'h1.segB.b.0002':
            # Cross-segment page in backend order: older messages, segment divider, newer messages.
            return dict(
                messages=[
                    msg('a2', t['a2']),
                    msg('a3', t['a3'], 'user'),
                    seg_notice('segment-open', '1999-01-01T15:35:00.000001+08:00'),
                    msg('b0', t['b0']),
                ],
                before='h1.segA.b.0002',
                after=None,
                switched=False,
            )
        if cursor == 'h1.segA.b.0002':
            return dict(
                messages=[
                    msg('a1', t['a1'], 'user'),
                    seg_notice('segment-open', '1999-01-01T15:35:00.000001+08:00'),
                ],
                before=None,
                after=None,
                switched=False,
            )
        raise AssertionError(f'Unexpected cursor: {cursor}')

    page, errors = make_client(browser, 'zh', handler)
    page.locator('.mrow[data-key="pilot"]').click()
    transcript = page.locator('#memberTranscript')
    expect(transcript.locator('article')).to_have_count(2)
    expect(transcript.locator('.chat-notice-segment')).to_have_count(0)

    transcript.evaluate('el => { el.scrollTop = 0; el.dispatchEvent(new Event("scroll")); }')
    expect(transcript).to_contain_text(t['a2'], timeout=3000)
    ids = transcript.locator('article').evaluate_all('els => els.map(e => e.dataset.messageId)')
    assert ids == ['a2', 'a3', 'segment-open', 'b0', 'b1', 'b2'], ids
    expect(transcript.locator('.chat-notice-segment')).to_have_count(1)

    transcript.evaluate('el => { el.scrollTop = 0; el.dispatchEvent(new Event("scroll")); }')
    expect(transcript).to_contain_text(t['a1'], timeout=3000)
    ids = transcript.locator('article').evaluate_all('els => els.map(e => e.dataset.messageId)')
    assert ids == ['a1', 'a2', 'a3', 'segment-open', 'b0', 'b1', 'b2'], ids
    expect(transcript.locator('.chat-notice-segment')).to_have_count(1)
    assert before_calls == ['h1.segB.b.0002', 'h1.segA.b.0002'], before_calls

    assert not errors, errors
    page.context.close()


def check_current_segment_plane_parking(browser):
    t = TEXTS['zh']
    same_text = t['same']
    state = {'phase': 'session_a'}

    def handler(url):
        if url.path == '/api/transcripts':
            if state['phase'] == 'session_a':
                pilot = dict(
                    messages=[
                        msg('a-same', same_text, 'user'),
                        msg('a-reply', t['a2'], 'assistant'),
                    ],
                    before='h1.segA.b.0001',
                    after='h1.segA.f.0002',
                    switched=False,
                )
            elif state['phase'] == 'switched':
                state['phase'] = 'session_b'
                pilot = dict(
                    messages=[
                        seg_notice('segment-park', '1999-01-01T15:35:00.000001+08:00'),
                        msg('b-reply', t['b1'], 'assistant'),
                    ],
                    before='h1.segB.b.0001',
                    after='h1.segB.f.0001',
                    switched=True,
                )
            elif state['phase'] == 'queued_b':
                pilot = dict(
                    messages=[],
                    after='h1.segB.f.0001',
                    switched=False,
                    pending=[dict(id='pend-b', text=same_text, status='queued')],
                )
            else:
                pilot = dict(messages=[], after='h1.segB.f.0001', switched=False)
            return dict(
                members=dict(
                    pilot=pilot,
                    scribe=dict(messages=[], after='h1.scribe.f.0', switched=False),
                ),
                sends=dict(events=[]),
            )
        return dict(messages=[], before=None, after=None, switched=False)

    page, errors = make_client(browser, 'zh', handler)
    page.evaluate(
        "() => {"
        "  FleetModules.restore(Object.fromEntries(['composer','member'].map(id => [id,"
        "    {desktop:true,layer:1,rect:{x:100,y:100,width:440,height:360}}])));"
        "  FleetModules.memberDock({joined:true,collapsed:false,edge:'bottom'});"
        "  FleetClient.openMember({key:'pilot',name:'Pilot'});"
        "}"
    )
    chat = next(p for p in page.context.pages if p.evaluate('document.body.dataset.module') == 'member')
    editor = next(p for p in page.context.pages if p.evaluate('document.body.dataset.module') == 'composer')
    chat.set_viewport_size(dict(width=440, height=360))
    editor.set_viewport_size(dict(width=440, height=150))

    transcript = chat.locator('#memberTranscript')
    expect(transcript).to_contain_text(t['a2'], timeout=5000)

    state['phase'] = 'switched'
    expect(transcript).to_contain_text(t['b1'], timeout=5000)
    expect(transcript.locator('.chat-notice-segment')).to_have_count(1)

    # Send identical text in session B; let queueParking match by text + .chat-queued.
    editor.locator('#memberInput').fill(same_text)
    editor.locator('#memberSend').evaluate('b => b.click()')
    ident = page.evaluate("posted.filter(m => m.type === 'say').at(-1).id")
    page.evaluate("id => Fleet.deliveryResult(id, 'queued')", ident)
    state['phase'] = 'queued_b'

    old_row = transcript.locator('article[data-message-id="a-same"]')
    new_row = transcript.locator('article[data-message-id="pend-b"]')
    expect(new_row).to_have_count(1, timeout=5000)
    expect(new_row.locator('.chat-queued')).to_have_count(1)
    expect(old_row.locator('.chat-queued')).to_have_count(0)

    plane_page = next(p for p in page.context.pages if p.locator('body.dock-planes').count())
    plane_page.set_viewport_size(dict(width=680, height=574))
    geometry = dict(width=680, composer=[64, 360, 440, 150], chat=[64, 0, 440, 360], members=[504, 0, 120, 360])
    page.evaluate(
        'g => FleetClient.dockAction({action:"planeLayout", geometry:JSON.stringify(g)})',
        geometry,
    )
    plane = plane_page.locator(f'.pp-plane[data-id="{ident}"]')
    expect(plane).to_have_class(re.compile('is-parked'), timeout=4000)

    old_box = old_row.locator('.chat-bubble').bounding_box()
    new_box = new_row.locator('.chat-bubble').bounding_box()
    div_box = transcript.locator('.chat-notice-segment').bounding_box()
    assert old_box and new_box and div_box
    assert old_box['y'] + old_box['height'] < div_box['y'] < new_box['y'], (old_box, div_box, new_box)

    deadline = time.monotonic() + 3
    glyph = None
    while time.monotonic() < deadline:
        glyph = plane.locator('.pp-body').bounding_box()
        if glyph and abs((glyph['y'] + glyph['height'] / 2) - (new_box['y'] + new_box['height'] / 2)) <= 3:
            break
        page.wait_for_timeout(50)
    assert glyph is not None
    plane_center = glyph['y'] + glyph['height'] / 2
    new_center = new_box['y'] + new_box['height'] / 2
    old_center = old_box['y'] + old_box['height'] / 2
    assert abs(plane_center - new_center) <= 3, (plane_center, new_center, old_center)
    assert abs(plane_center - old_center) > 20, (plane_center, new_center, old_center)

    assert not errors, errors
    page.context.close()


def batch_reply(pilot):
    return dict(
        members=dict(pilot=pilot, scribe=dict(messages=[], after='h1.scribe.f.0', switched=False)),
        sends=dict(events=[]),
    )


def oc_id(n):
    # OpenCode message ids are `<segment token>.<native position>`; the board rejects them as cursors.
    return f'ocB.{n:03d}'


def scroll_top(transcript):
    transcript.evaluate('el => { el.scrollTop = 0; el.dispatchEvent(new Event("scroll")); }')


def check_trim_keeps_backend_cursor(browser):
    t = TEXTS['zh']
    newer = [msg(oc_id(n), f'new row {n}') for n in range(1, 246)]
    state = {'switch': False, 'before_calls': []}
    pages = {
        'h1.segB.f.0080': (newer[80:160], 'h1.segB.f.0160'),
        'h1.segB.f.0160': (newer[160:], 'h1.segB.f.0245'),
        'h1.segB.f.0245': ([], 'h1.segB.f.0245'),
    }

    def handler(url):
        if url.path == '/api/transcripts':
            batch = json.loads(parse_qs(url.query).get('batch', ['[]'])[0])
            after = next((item for item in batch if item.get('member') == 'pilot'), {}).get('after', '')
            if after in pages:
                rows, nxt = pages[after]
                return batch_reply(dict(messages=rows, after=nxt, switched=False))
            if state['switch'] and after == 'h1.segA.f.0003':
                return batch_reply(dict(messages=[seg_notice(), *newer[:80]], before='h1.segB.b.start',
                                        after='h1.segB.f.0080', switched=True))
            return batch_reply(dict(messages=[msg('a1', t['a1'], 'user'), msg('a2', t['a2']), msg('a3', t['a3'], 'user')],
                                    before='h1.segA.b.0001', after='h1.segA.f.0003', switched=False))
        cursor = parse_qs(url.query).get('before', [''])[0]
        state['before_calls'].append(cursor)
        if cursor == 'h1.segA.b.0001':
            return dict(messages=[msg('a0', t['a_older_1'], 'user')], before=None, after=None, switched=False)
        return dict(error='游标格式无效')

    page, errors = make_client(browser, 'zh', handler)
    page.locator('.mrow[data-key="pilot"]').click()
    transcript = page.locator('#memberTranscript')
    expect(transcript.locator('article')).to_have_count(3)
    state['switch'] = True
    expect(transcript).to_contain_text('new row 245', timeout=8000)
    expect(transcript.locator('article')).to_have_count(240)
    ids = transcript.locator('article').evaluate_all('els => els.map(e => e.dataset.messageId)')
    assert ids[0] == oc_id(6), ids[:3]

    # Trimmed rows come back first, without a request built from a message id.
    scroll_top(transcript)
    expect(transcript.locator('article')).to_have_count(249)
    assert state['before_calls'] == [], state['before_calls']
    # Then the backend's own before cursor carries on above them.
    scroll_top(transcript)
    expect(transcript).to_contain_text(t['a_older_1'], timeout=3000)
    assert state['before_calls'] == ['h1.segA.b.0001'], state['before_calls']
    ids = transcript.locator('article').evaluate_all('els => els.map(e => e.dataset.messageId)')
    assert ids == ['a0', 'a1', 'a2', 'a3', 'segment-ab', *[row['id'] for row in newer]], ids[:8]
    expect(page.locator('#memberTranscript .chat-history')).to_be_hidden()

    assert not errors, errors
    page.context.close()


def check_split_switch_returns_old_segment(browser):
    t = TEXTS['zh']
    state = {'switch': False, 'before_calls': []}

    def handler(url):
        if url.path == '/api/transcripts':
            batch = json.loads(parse_qs(url.query).get('batch', ['[]'])[0])
            after = next((item for item in batch if item.get('member') == 'pilot'), {}).get('after', '')
            if after == 'h1.new.f.1':
                return batch_reply(dict(messages=[], after='h1.new.f.1', switched=False))
            if state['switch'] and after == 'h1.old.f.1':
                return batch_reply(dict(messages=[seg_notice(), msg('b', t['b1'])], before='h1.new.b.start',
                                        after='h1.new.f.1', switched=True))
            return batch_reply(dict(messages=[msg('a', t['a1'], 'user')], before='h1.old.b.continue',
                                    after='h1.old.f.1', switched=False))
        state['before_calls'].append(parse_qs(url.query).get('before', [''])[0])
        return dict(messages=[], before=None, after=None, switched=False)

    page, errors = make_client(browser, 'zh', handler)
    page.evaluate(
        "() => {"
        "  FleetModules.restore(Object.fromEntries(['composer','member'].map(id => [id,"
        "    {desktop:true,layer:1,rect:{x:100,y:100,width:440,height:360}}])));"
        "  FleetModules.memberDock({joined:true,collapsed:false,edge:'bottom'});"
        "  FleetClient.openMember({key:'pilot',name:'Pilot'});"
        "}"
    )
    chat = next(p for p in page.context.pages if p.evaluate('document.body.dataset.module') == 'member')
    outside = chat.locator('#memberTranscript')
    expect(outside).to_contain_text(t['a1'], timeout=5000)

    # The main window is covered while the split window takes the handoff.
    page.evaluate('FleetLive.setCovered({covered:true})')
    state['switch'] = True
    expect(outside).to_contain_text(t['b1'], timeout=5000)
    ids = outside.locator('article').evaluate_all('els => els.map(e => e.dataset.messageId)')
    assert ids == ['a', 'segment-ab', 'b'], ids

    # Bring the chat back to the main window: it repaints from the shared cache.
    page.evaluate('FleetModules.restore({})')
    page.wait_for_function('!FleetModules.hasPanels()')
    page.evaluate('FleetLive.setCovered({covered:false})')
    home = page.locator('#memberTranscript')
    expect(home).to_contain_text(t['b1'], timeout=5000)
    ids = home.locator('article').evaluate_all('els => els.map(e => e.dataset.messageId)')
    assert ids == ['a', 'segment-ab', 'b'], ids
    scroll_top(home)
    deadline = time.monotonic() + 3
    while not state['before_calls'] and time.monotonic() < deadline:
        page.wait_for_timeout(50)
    assert state['before_calls'] == ['h1.old.b.continue'], state['before_calls']

    assert not errors, errors
    page.context.close()


def check_switch_clears_old_untracked(browser):
    t = TEXTS['zh']
    state = {'switch': False}

    def handler(url):
        if url.path == '/api/transcripts':
            batch = json.loads(parse_qs(url.query).get('batch', ['[]'])[0])
            after = next((item for item in batch if item.get('member') == 'pilot'), {}).get('after', '')
            if after == 'h1.segB.f.0001':
                return batch_reply(dict(messages=[], after='h1.segB.f.0001', switched=False, pending=[]))
            if state['switch'] and after == 'h1.segA.f.0001':
                return batch_reply(dict(messages=[seg_notice(), msg('b1', t['b1'])], before='h1.segB.b.0001',
                                        after='h1.segB.f.0001', switched=True, pending=[]))
            return batch_reply(dict(messages=[msg('a-user', t['same'], 'user')], before='h1.segA.b.0001',
                                    after='h1.segA.f.0001', switched=False,
                                    pending=[dict(id='lost-a', text=t['same'], status='untracked')]))
        return dict(messages=[], before=None, after=None, switched=False)

    page, errors = make_client(browser, 'zh', handler)
    page.locator('.mrow[data-key="pilot"]').click()
    transcript = page.locator('#memberTranscript')
    old = transcript.locator('article[data-message-id="a-user"]')
    # Train 925 paints an untracked member delivery as its own row with resend and dismiss.
    expect(transcript.locator('.delivery-tag')).to_contain_text('已不在排队，没核到送达')

    state['switch'] = True
    expect(transcript).to_contain_text(t['b1'], timeout=5000)
    expect(old.locator('.chat-bubble')).to_have_text(t['same'])
    for mark in ('.chat-untracked', '.chat-queued', '.chat-delivered', '.delivery-tag'):
        expect(transcript.locator(mark)).to_have_count(0)

    assert not errors, errors
    page.context.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--screenshots', type=Path, default=None)
    args = parser.parse_args()
    with sync_playwright() as driver:
        with driver.chromium.launch() as browser:
            for lang in ('zh', 'en'):
                check_handoff_and_scroll(browser, lang, args.screenshots)
            check_initial_open_cross_boundary(browser)
            check_current_segment_plane_parking(browser)
            check_trim_keeps_backend_cursor(browser)
            check_split_switch_returns_old_segment(browser)
            check_switch_clears_old_untracked(browser)


if __name__ == '__main__':
    main()
