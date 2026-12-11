"""Verify floating composer keeps rejected chat-room drafts in the visible recipient input."""
import json
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import expect, sync_playwright

WEB = Path(__file__).resolve().parent.parent / 'Sources/FleetApp/Resources/web'
ORIGIN = 'http://localhost'
DRAFT_STORAGE_KEY = 'fleet.composer-drafts.v1'
ROOM_PREF_KEY = 'starfix.memberChatPages'

BRIDGE = """() => {
  window.sent = [];
  window.reads = [];
  window.boardSays = [];
  window.webkit = {messageHandlers: {
    fleet: {postMessage: m => sent.push(m)},
    boardRequest: {postMessage: async m => {
      reads.push(m);
      const url = new URL(m.url);
      if (url.pathname.endsWith('/say')) {
        boardSays.push(m);
        return {status: 200, body: {ok: true}};
      }
      if (url.pathname.endsWith('/owner-room/log')) {
        const key = url.searchParams.get('member');
        const room = rooms[key];
        if (!room) return {status: 404, body: {}};
        return {status: 200, body: structuredClone(room)};
      }
      if (url.pathname.endsWith('/peer-chat/peers')) {
        return {status: 200, body: {peers: []}};
      }
      return {status: 404, body: {}};
    }},
  }};
}"""

SETUP = """([lang]) => {
  const en = lang === 'en';
  window.roster = [
    {key: 'alpha', name: en ? 'Alpha' : '甲', role: 'captain', main: true, backend: 'tmux'},
    {key: 'beta', name: en ? 'Beta' : '乙', role: 'secretary', backend: 'tmux', capabilities: ['owner_room']},
  ];
  window.rooms = {
    beta: {
      enabled: false,
      member_key: 'beta',
      member_name: en ? 'Beta' : '乙',
      rev: 1,
      reset: false,
      waiting_since: null,
      reply_template: '/fixture/python /fixture/local-say.py --room --home /fixture --from beta - --re {re}',
      rows: [],
    },
  };
  window.board = {members: roster, chat: []};
  Fleet.setLang(lang, true);
  Fleet.setMembers(roster);
  Fleet.setBoard(location.origin + '/api/board');
  Fleet.receiveBoard(board);
  FleetModules.restore({
    composer: {desktop: true, layer: 1, rect: {x: 80, y: 100, width: 440, height: 150}},
    member: {desktop: true, layer: 1, rect: {x: 80, y: 270, width: 440, height: 280}},
  });
}"""


def popup(page, kind):
    return next(p for p in page.context.pages if p.evaluate('document.body.dataset.module') == kind)


def read_drafts(page):
    return page.evaluate(
        """key => {
          const raw = localStorage.getItem(key);
          return raw ? Object.fromEntries(JSON.parse(raw)) : {};
        }""",
        DRAFT_STORAGE_KEY,
    )


def count_says(page):
    return page.evaluate("sent.filter(m => m.type === 'say').length + boardSays.length")


def open_fixture(browser, lang):
    ctx = browser.new_context(
        viewport={'width': 1120, 'height': 840},
        color_scheme='light',
        reduced_motion='reduce',
        timezone_id='Asia/Singapore',
    )

    def serve(route):
        url = urlparse(route.request.url)
        file = (WEB / url.path.lstrip('/')).resolve()
        if url.netloc != urlparse(ORIGIN).netloc:
            route.abort()
        elif url.path == '/api/board':
            route.fulfill(status=204)
        elif url.path in ('/api/transcript', '/api/transcripts'):
            sample = {'after': '1', 'messages': [{'id': 'm1', 'role': 'assistant', 'type': 'text', 'text': 'Ready.'}]}
            if url.path == '/api/transcript':
                route.fulfill(json=sample)
            else:
                batch = json.loads(parse_qs(url.query)['batch'][0])
                members = {item['member']: sample for item in batch}
                route.fulfill(json={'members': members, 'sends': {'after': '0', 'events': []}})
        elif WEB in file.parents and file.is_file():
            route.fulfill(path=file)
        else:
            route.fulfill(status=404, body='')

    ctx.route('**/*', serve)
    ctx.add_init_script('(' + BRIDGE + ')()')
    page = ctx.new_page()
    errors = []
    page.on('pageerror', lambda err: errors.append(str(err)))
    page.goto(ORIGIN + '/client.html')
    page.evaluate(SETUP, [lang])
    editor = popup(page, 'composer')
    member_win = popup(page, 'member')
    editor.set_viewport_size({'width': 440, 'height': 150})
    member_win.set_viewport_size({'width': 440, 'height': 280})
    return ctx, page, editor, member_win, errors


def prime_beta_room(page, member_win, enabled):
    """Open beta once so owner-room.js has already read enabled=false/true from the board."""
    page.evaluate(
        """enabled => {
          rooms.beta.enabled = enabled;
          rooms.beta.rev += 1;
          window._readsBefore = reads.filter(m => m.url.includes('owner-room/log?member=beta')).length;
          FleetClient.openMember({key: 'beta', name: roster[1].name});
        }""",
        enabled,
    )
    page.wait_for_function(
        "reads.filter(m => m.url.includes('owner-room/log?member=beta')).length > window._readsBefore"
    )
    expect(member_win.locator('#ownerRoomPane')).to_be_visible()
    if not enabled:
        expect(member_win.locator('#ownerRoomPane .send-btn')).to_be_disabled()
    else:
        expect(member_win.locator('#ownerRoomPane .send-btn')).to_be_enabled()


def pick_beta_and_read_note(page):
    """Trigger floating pick for beta and synchronously capture #memberNote before async repaint."""
    return page.evaluate(
        """() => {
          FleetClient.dockAction({action: 'pick', key: 'beta'});
          return FleetModules.find('memberNote')?.textContent || '';
        }"""
    )


def run_lang(browser, lang):
    en = lang == 'en'
    off_msg = 'The chat room is off; your message was not sent' if en else '聊天室现在没开，话没发出去'
    large_msg = 'Message exceeds 16000 bytes' if en else '正文超过 16000 字节'  # 非端口：正文字节上限
    attach_msg = (
        'Chat Room sends text only — switch to Conversation to send files'
        if en
        else '聊天室暂不支持发文件，请切到「对话」发送'
    )
    hello = 'Hello Beta' if en else '你好乙'
    old_draft = 'Old draft' if en else '旧草稿'

    ctx, page, editor, member_win, errors = open_fixture(browser, lang)
    try:
        # 1) 预热乙的聊天室状态为 enabled:false，再回到看板。
        prime_beta_room(page, member_win, False)
        page.locator('#clientTitle').click()
        expect(page.locator('#boardPane')).to_be_visible()
        expect(editor.locator('#sayInput')).to_be_visible()
        page.evaluate("sent.length = 0; boardSays.length = 0;")

        # a. 看板 -> 乙（聊天室没开）：字留在眼前的乙框，看板草稿库无残留，0 次发话。
        editor.locator('#sayInput').fill(hello)
        note_a = pick_beta_and_read_note(page)
        expect(page.locator('#memberPane')).to_be_visible()
        expect(member_win.locator('#memberName')).to_have_text(page.evaluate('roster[1].name'))
        expect(editor.locator('#memberInput')).to_have_value(hello)
        assert note_a == off_msg, (lang, 'case-a memberNote', note_a)
        expect(member_win.locator('#ownerRoomPane .hint')).to_have_text(off_msg)
        assert '' not in read_drafts(page), (lang, 'case-a board draft leaked', read_drafts(page))
        assert count_says(page) == 0, (lang, 'case-a unexpected say')
        # 切回看板确认看板输入框已空
        page.locator('#clientTitle').click()
        expect(editor.locator('#sayInput')).to_have_value('')

        # 清空乙草稿，准备 case-b
        page.evaluate("FleetClient.openMember({key: 'beta', name: roster[1].name})")
        editor.locator('#memberInput').fill('')

        # b. 成员甲 -> 乙（聊天室没开）：字留在乙框，甲草稿库无残留，0 次发话。
        page.evaluate("FleetClient.openMember({key: 'alpha', name: roster[0].name})")
        expect(member_win.locator('#memberName')).to_have_text(page.evaluate('roster[0].name'))
        editor.locator('#memberInput').fill(hello)
        note_b = pick_beta_and_read_note(page)
        expect(member_win.locator('#memberName')).to_have_text(page.evaluate('roster[1].name'))
        expect(editor.locator('#memberInput')).to_have_value(hello)
        assert note_b == off_msg, (lang, 'case-b memberNote', note_b)
        expect(member_win.locator('#ownerRoomPane .hint')).to_have_text(off_msg)
        assert 'alpha' not in read_drafts(page), (lang, 'case-b alpha draft leaked', read_drafts(page))
        assert count_says(page) == 0, (lang, 'case-b unexpected say')
        page.evaluate("FleetClient.openMember({key: 'alpha', name: roster[0].name})")
        expect(editor.locator('#memberInput')).to_have_value('')

        # c. 乙本来有草稿（旧草稿），再从看板发「你好乙」-> 乙框变为「旧草稿\n你好乙」。
        page.evaluate("FleetClient.openMember({key: 'beta', name: roster[1].name})")
        editor.locator('#memberInput').fill(old_draft)
        page.locator('#clientTitle').click()
        editor.locator('#sayInput').fill(hello)
        note_c = pick_beta_and_read_note(page)
        expect(member_win.locator('#memberName')).to_have_text(page.evaluate('roster[1].name'))
        expect(editor.locator('#memberInput')).to_have_value(f'{old_draft}\n{hello}')
        assert note_c == off_msg, (lang, 'case-c memberNote', note_c)
        expect(member_win.locator('#ownerRoomPane .hint')).to_have_text(off_msg)
        assert '' not in read_drafts(page), (lang, 'case-c board draft leaked', read_drafts(page))
        assert count_says(page) == 0, (lang, 'case-c unexpected say')

        # 回归 4：在乙自己的框里发给乙（key === boundMember）被拒时，字回乙的框。
        same_room_text = 'Stay in beta' if en else '原地被拒'
        editor.locator('#memberInput').fill(same_room_text)
        note_self = pick_beta_and_read_note(page)
        expect(editor.locator('#memberInput')).to_have_value(same_room_text)
        assert note_self == off_msg, (lang, 'regression-self memberNote', note_self)
        expect(member_win.locator('#ownerRoomPane .hint')).to_have_text(off_msg)
        assert count_says(page) == 0, (lang, 'regression-self-reject unexpected say')
        editor.locator('#memberInput').fill('')

        # d. 太长：乙的聊天室开着，正文超过 maxMessageBytes -> 拒发，字留在乙的框里，提示太长。
        prime_beta_room(page, member_win, True)
        page.locator('#clientTitle').click()
        page.evaluate("sent.length = 0; boardSays.length = 0;")
        too_long = '中' * 5334
        editor.locator('#sayInput').fill(too_long)
        note_d = pick_beta_and_read_note(page)
        expect(member_win.locator('#memberName')).to_have_text(page.evaluate('roster[1].name'))
        expect(editor.locator('#memberInput')).to_have_value(too_long)
        assert note_d == large_msg, (lang, 'case-d memberNote', note_d)
        expect(member_win.locator('#ownerRoomPane .hint')).to_have_text(large_msg)
        assert '' not in read_drafts(page), (lang, 'case-d board draft leaked', read_drafts(page))
        assert count_says(page) == 0, (lang, 'case-d unexpected say')
        editor.locator('#memberInput').fill('')

        # 回归 3：带附件时只提示「聊天室暂不支持发文件」、不切人、字留在原框。
        page.locator('#clientTitle').click()
        expect(page.locator('#boardPane')).to_be_visible()
        with_file_text = 'With file' if en else '带附件试发'
        editor.locator('#sayInput').fill(with_file_text)
        editor.locator('#sayFile').set_input_files(
            {'name': 'note.txt', 'mimeType': 'text/plain', 'buffer': b'hello'}
        )
        page.wait_for_function("sent.some(m => m.type === 'saveAttachment')")
        page.evaluate(
            """() => {
              const save = sent.findLast(m => m.type === 'saveAttachment');
              if (!save) throw new Error('expected saveAttachment');
              FleetClient.attachmentSaved({id: save.id, path: '/tmp/note.txt', name: 'note.txt'});
            }"""
        )
        page.evaluate("sent.length = 0; boardSays.length = 0;")
        page.evaluate("FleetClient.dockAction({action: 'pick', key: 'beta'})")
        expect(page.locator('#boardPane')).to_be_visible()
        expect(editor.locator('#sayInput')).to_have_value(with_file_text)
        expect(editor.locator('#sayNote')).to_have_text(attach_msg)
        assert count_says(page) == 0, (lang, 'regression-attach unexpected say')
        # 移除附件，恢复干净状态
        editor.locator('.attach-chip button').click()

        # 回归 1：乙的聊天室开着时照常发出去、乙的框清空。
        normal_text = 'Normal room send' if en else '正常发给乙'
        editor.locator('#sayInput').fill(normal_text)
        page.evaluate("sent.length = 0; boardSays.length = 0;")
        page.evaluate("FleetClient.dockAction({action: 'pick', key: 'beta'})")
        expect(member_win.locator('#memberName')).to_have_text(page.evaluate('roster[1].name'))
        expect(editor.locator('#memberInput')).to_have_value('')
        says = page.evaluate("sent.filter(m => m.type === 'say')")
        assert len(says) == 1 and says[0]['to'] == 'beta' and says[0].get('room') is True and says[0]['text'] == normal_text, (
            lang,
            'regression-open-room',
            says,
        )

        # 回归 2：乙偏好「对话」时照旧走终端。
        member_win.locator('.owner-room-tabs button').first.click()
        expect(member_win.locator('#ownerRoomPane')).to_be_hidden()
        page.locator('#clientTitle').click()
        conv_text = 'Send to terminal' if en else '走终端发给乙'
        editor.locator('#sayInput').fill(conv_text)
        page.evaluate("sent.length = 0; boardSays.length = 0;")
        page.evaluate("FleetClient.dockAction({action: 'pick', key: 'beta'})")
        expect(member_win.locator('#memberName')).to_have_text(page.evaluate('roster[1].name'))
        expect(editor.locator('#memberInput')).to_have_value('')
        says = page.evaluate("sent.filter(m => m.type === 'say')")
        assert len(says) == 1 and says[0]['to'] == 'beta' and not says[0].get('room') and says[0]['text'] == conv_text, (
            lang,
            'regression-conversation',
            says,
        )

        assert not errors, (lang, errors)
    finally:
        ctx.close()


if __name__ == '__main__':
    with sync_playwright() as driver:
        with driver.chromium.launch(headless=True) as browser:
            for language in ('zh', 'en'):
                run_lang(browser, language)
