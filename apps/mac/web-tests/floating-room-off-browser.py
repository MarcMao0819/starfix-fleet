"""Verify floating composer keeps rejected chat-room drafts in the visible recipient input."""
import argparse
import json
import os
import re
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import expect, sync_playwright

WEB = Path(__file__).resolve().parent.parent / 'Sources/FleetApp/Resources/web'
ORIGIN = 'http://localhost'
DRAFT_STORAGE_KEY = 'fleet.composer-drafts.v1'
ROOM_PREF_KEY = 'starfix.memberChatPages'
OFF = {'zh': '聊天室现在没开，话没发出去', 'en': 'The chat room is off; your message was not sent'}
TOO_LARGE = {'zh': '正文超过 16000 字节', 'en': 'Message exceeds 16000 bytes'}  # 非端口：正文字节上限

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


def revoke_on_open(page):
    page.evaluate("""() => {
        const bridge = window.webkit.messageHandlers.fleet;
        const post = bridge.postMessage;
        bridge.postMessage = message => {
            if (message.type === 'memberOpened' && message.key === 'beta') {
                roster[1].capabilities = [];
                Fleet.state.board.members.find(m => m.key === 'beta').capabilities = [];
            }
            post(message);
        };
    }""")


def run_lang(browser, lang):
    en = lang == 'en'
    off_msg = OFF[lang]
    large_msg = TOO_LARGE[lang]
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

        # 已按聊天室选了乙，切到乙的同时看板撤掉聊天室。不能改成普通直投。
        member_win.locator('.owner-room-tabs button').last.click()
        expect(member_win.locator('#ownerRoomPane')).to_be_visible()
        page.locator('#clientTitle').click()
        editor.locator('#sayInput').fill(hello)
        page.evaluate('sent.length = boardSays.length = 0')
        revoke_on_open(page)
        note = pick_beta_and_read_note(page)
        assert count_says(page) == 0, (lang, 'room-lost', count_says(page))
        expect(editor.locator('#memberInput')).to_have_value(hello)
        assert note == off_msg, (lang, 'room-lost', note)
        assert not errors, (lang, errors)
    finally:
        ctx.close()


def trigger_board_repaint(page, member_win, live, expected_state):
    """Feed a real board refresh and prove paintMember() actually ran via #memberState data-state."""
    page.evaluate(
        """live => {
          board = {
            ...board,
            members: roster.map(m => m.key === 'beta' ? {...m, live} : m),
          };
          Fleet.receiveBoard(board);
        }""",
        live,
    )
    expect(member_win.locator('#memberState')).to_have_attribute('data-state', expected_state)


def run_note_lang(browser, lang):
    en = lang == 'en'
    off_msg = OFF[lang]
    large_msg = TOO_LARGE[lang]
    delivered_label = 'Delivered' if en else '已送达'
    hello = 'Hello Beta' if en else '你好乙'

    ctx, page, editor, member_win, errors = open_fixture(browser, lang)
    try:
        # 预热乙的聊天室为 enabled:false，回到看板
        prime_beta_room(page, member_win, False)
        page.locator('#clientTitle').click()
        expect(page.locator('#boardPane')).to_be_visible()
        page.evaluate("sent.length = 0; boardSays.length = 0;")

        # a. 重画不清：拒发后真实触发多次重画（看板刷新切换状态 + 用量刷新），#memberNote 仍保留提示。
        editor.locator('#sayInput').fill(hello)
        page.evaluate("FleetClient.dockAction({action: 'pick', key: 'beta'})")
        expect(member_win.locator('#memberName')).to_have_text(page.evaluate('roster[1].name'))
        trigger_board_repaint(page, member_win, 'busy', 'working')
        page.evaluate("Fleet.receiveUsage({quota: [], tokens: {}})")
        trigger_board_repaint(page, member_win, 'idle', 'idle')
        expect(editor.locator('#memberNote')).to_have_text(off_msg)
        expect(editor.locator('#memberInput')).to_have_value(hello)

        # c. 打字就清：在乙框打一个字，提示立即清除，再重画也不回来。
        editor.locator('#memberInput').click()
        editor.locator('#memberInput').type('!')
        expect(editor.locator('#memberNote')).to_have_text('')
        trigger_board_repaint(page, member_win, 'busy', 'working')
        expect(editor.locator('#memberNote')).to_have_text('')

        # d. 切人就清：再次拒发后切到甲再切回乙，提示清空，乙框草稿保留。
        editor.locator('#memberInput').fill('')
        page.locator('#clientTitle').click()
        editor.locator('#sayInput').fill(hello)
        page.evaluate("FleetClient.dockAction({action: 'pick', key: 'beta'})")
        trigger_board_repaint(page, member_win, 'idle', 'idle')
        expect(editor.locator('#memberNote')).to_have_text(off_msg)
        page.evaluate("FleetClient.openMember({key: 'alpha', name: roster[0].name})")
        expect(member_win.locator('#memberName')).to_have_text(page.evaluate('roster[0].name'))
        page.evaluate("FleetClient.openMember({key: 'beta', name: roster[1].name})")
        expect(member_win.locator('#memberName')).to_have_text(page.evaluate('roster[1].name'))
        expect(editor.locator('#memberNote')).to_have_text('')
        expect(editor.locator('#memberInput')).to_have_value(hello)

        # b. 太长同样留着：聊天室开着但超长拒发，重画后提示仍在。
        editor.locator('#memberInput').fill('')
        prime_beta_room(page, member_win, True)
        page.locator('#clientTitle').click()
        too_long = '中' * 5334
        editor.locator('#sayInput').fill(too_long)
        page.evaluate("FleetClient.dockAction({action: 'pick', key: 'beta'})")
        trigger_board_repaint(page, member_win, 'busy', 'working')
        expect(editor.locator('#memberNote')).to_have_text(large_msg)
        expect(editor.locator('#memberInput')).to_have_value(too_long)

        # e. 发话回执照旧：先在聊天室开着时正常发出一句，旧提示清掉；再切到对话模式发一句，#memberNote 正常显示送达回执。
        normal_text = 'Normal room send' if en else '正常发给乙'
        page.evaluate("sent.length = 0;")
        editor.locator('#memberInput').fill(normal_text)
        editor.locator('#memberSend').evaluate('button => button.click()')
        expect(editor.locator('#memberInput')).to_have_value('')
        expect(editor.locator('#memberNote')).to_have_text('')
        room_says = page.evaluate("sent.filter(m => m.type === 'say' && m.room)")
        assert len(room_says) == 1 and room_says[0]['text'] == normal_text, (lang, 'case-e room send', room_says)

        member_win.locator('.owner-room-tabs button').first.click()
        expect(member_win.locator('#ownerRoomPane')).to_be_hidden()
        conv_text = 'Terminal send' if en else '对话模式发给乙'
        page.evaluate("sent.length = 0;")
        editor.locator('#memberInput').fill(conv_text)
        editor.locator('#memberSend').evaluate('button => button.click()')
        ident = page.evaluate("sent.findLast(m => m.type === 'say')?.id")
        assert ident, (lang, 'case-e missing say id')
        page.evaluate("id => Fleet.deliveryResult(id, 'delivered')", ident)
        expect(editor.locator('#memberNote')).to_have_text(delivered_label)

        assert not errors, (lang, errors)
    finally:
        ctx.close()


def repaint(page, member):
    trigger_board_repaint(page, member, 'busy', 'working')
    page.evaluate("Fleet.receiveUsage({quota:[],tokens:{}})")
    trigger_board_repaint(page, member, 'idle', 'idle')


def revoke(page, member):
    page.evaluate("""() => {
        roster[1].capabilities = [];
        Fleet.receiveBoard({...board, members: roster.map(m => ({...m}))});
    }""")
    expect(member.locator('#ownerRoomPane')).to_be_hidden()


def check_send_change(page, editor, member, case):
    box, send = editor.locator('#memberInput'), editor.locator('#memberSend')
    alpha, beta = '甲的未发草稿', '乙的聊天室样本'
    open_alpha = "FleetClient.openMember({key:'alpha',name:roster[0].name})"
    page.evaluate(open_alpha)
    box.fill(alpha)
    prime_beta_room(page, member, True)
    box.fill(beta)
    if case == '键盘切换通道':
        member.locator('.owner-room-tabs button').first.click()
        box.press('Enter')
    elif case.startswith('按下'):
        bounds = send.bounding_box()
        editor.mouse.move(bounds['x'] + bounds['width']/2, bounds['y'] + bounds['height']/2)
        editor.mouse.down()
        if case == '按下后切人':
            page.evaluate(open_alpha)
            expect(box).to_have_value(alpha)
        elif case == '按下后改回原文':
            box.fill('另一句')
            box.fill(beta)
        else:
            revoke(page, member)
        editor.mouse.up()
    else:
        revoke(page, member)
        if case == '键盘撤权':
            box.press('Enter')
        else:
            send.click()
    page.evaluate("Fleet.receiveUsage({quota:[],tokens:{}})")
    assert count_says(page) == 0, '不应发话'
    assert read_drafts(page) == {'alpha': alpha, 'beta': beta}
    assert box.input_value() == (alpha if case == '按下后切人' else beta)
    assert '没发出去' in editor.locator('#memberNote').text_content()
    if case == '键盘切换通道':
        member.locator('.owner-room-tabs button').last.click()
        box.press('Enter')
        posted = page.evaluate("sent.filter(m => m.type === 'say')")
        assert count_says(page) == len(posted) == 1 and posted[0]['room'] and posted[0]['text'] == beta
    elif case == '键盘撤权':
        box.fill('确认改用对话')
        box.press('Enter')
        posted = page.evaluate("sent.filter(m => m.type === 'say')")
        assert count_says(page) == len(posted) == 1 and not posted[0].get('room') and posted[0]['to'] == 'beta'


def check_refusal(page, editor, member, case):
    if case in ('模板缺尾', '迟到拒发'):
        page.evaluate("rooms.beta.reply_template = '/fixture/local-say.py --room --from beta -'")
    prime_beta_room(page, member, True)
    box, send = editor.locator('#memberInput'), editor.locator('#memberSend')
    note = editor.locator('#memberNote')
    text = '回话样本'
    if case.startswith('旧回执') or case == '迟到直投':
        member.locator('.owner-room-tabs button').first.click()
        box.fill('先前的普通对话')
        send.click()
        page.evaluate("""late => {
            const old = sent.findLast(m => m.type === 'say');
            if (!old || old.room) throw Error('缺直投');
            if (late) window.previousDirect = old.id;
            else Fleet.deliveryResult(old.id, 'delivered');
        }""", case == '迟到直投')
        if case != '迟到直投':
            expect(note).to_have_text('已送达')
        member.locator('.owner-room-tabs button').last.click()
        if case == '旧回执后拒发':
            prime_beta_room(page, member, False)
        page.evaluate('sent.length = boardSays.length = 0')
    if case in ('模板缺尾', '迟到拒发', '迟到送达'):
        box.fill(text)
        send.click()
        posted = page.evaluate("sent.filter(m => m.type === 'say')")
        assert count_says(page) == len(posted) == 1 and posted[0]['room'] and posted[0]['to'] == 'beta'
        if case == '迟到拒发':
            box.fill('正在写的新话')
        if case == '迟到送达':
            box.fill('中' * 5334)
            send.click()
        status = 'delivered' if case == '迟到送达' else 'owner-room-disabled'
        page.evaluate('([id, status]) => Fleet.deliveryResult(id, status)', [posted[0]['id'], status])
        if case == '迟到拒发':
            repaint(page, member)
            assert note.text_content() == ''
            assert box.input_value() == '正在写的新话'
            assert member.locator('#ownerRoomPane textarea').input_value() == text
            return
        if case == '迟到送达':
            repaint(page, member)
            assert note.text_content() == TOO_LARGE['zh']
            assert box.input_value() == '中' * 5334
            return
        initial = note.text_content()
    else:
        page.locator('#clientTitle').click()
        editor.locator('#sayInput').fill(text)
        if case != '旧回执后拒发':
            revoke_on_open(page)
        initial = pick_beta_and_read_note(page)
        if case == '迟到直投':
            page.evaluate("Fleet.deliveryResult(previousDirect, 'delivered')")
        assert count_says(page) == 0
    repaint(page, member)
    if os.environ.get('RR_SHOTS'):
        editor.screenshot(path=str(Path(os.environ['RR_SHOTS']) / (case + '-重画.png')))
    assert editor.locator('#memberComposer .module-to-chip.delivered:visible').count() == 0, '旧送达占用收件人位置'
    assert box.input_value() == text
    assert (initial, note.text_content()) == (OFF['zh'], OFF['zh']), (initial, note.text_content())
    assert 'ok' not in note.get_attribute('class').split()
    box.fill('改写后')
    repaint(page, member)
    assert note.text_content() == ''


def check_room_routes(page, editor, member):
    prime_beta_room(page, member, True)
    panel = member.locator('#ownerRoomPane textarea')
    panel.fill('独立成员窗')
    panel.press('Enter')
    page.evaluate("Fleet.deliveryResult(sent.findLast(m=>m.type==='say').id,'delivered')")
    page.locator('#clientTitle').click()
    editor.locator('#sayInput').fill('浮窗选聊天室')
    pick_beta_and_read_note(page)
    page.evaluate("Fleet.deliveryResult(sent.findLast(m=>m.type==='say').id,'delivered')")
    page.evaluate('FleetModules.restore({});FleetLive.setCovered({covered:false})')
    main = page.locator('#ownerRoomPane textarea')
    main.fill('主窗口')
    main.press('Enter')
    posted = page.evaluate("sent.filter(m => m.type === 'say')")
    assert [m['text'] for m in posted] == ['独立成员窗', '浮窗选聊天室', '主窗口']
    assert all(m.get('room') is True and m['to'] == 'beta' and re.fullmatch('[A-Za-z0-9._-]{1,80}', m['id'])
               for m in posted)
    assert len({m['id'] for m in posted}) == count_says(page) == 3


def beta_channel(page):
    return page.evaluate("key => JSON.parse(localStorage.getItem(key)).find(d=>d[0]==='beta')[2]", DRAFT_STORAGE_KEY)


def check_file_channel(page, editor, member, case):
    box, send = editor.locator('#memberInput'), editor.locator('#memberSend')
    conversation = member.locator('.owner-room-tabs button').first
    box.fill('看附件')
    if case == '切对话后加附件':
        conversation.click()
    editor.locator('#memberFile').set_input_files(
        {'name': 'demo.png', 'mimeType': 'image/png', 'buffer': b'fixture'})
    page.wait_for_function("sent.some(m => m.type === 'saveAttachment')")
    page.evaluate("""() => {
        const {id} = sent.findLast(m => m.type === 'saveAttachment');
        FleetClient.attachmentSaved({id, path: '/fixture/demo.png', name: 'demo.png'});
    }""")
    expect(send).to_be_enabled()
    if case != '切对话后加附件':
        send.click()
        assert count_says(page) == 0
        assert '聊天室暂不支持发文件' in editor.locator('#memberNote').text_content()
        conversation.click()
    if case == '切对话后删附件':
        editor.locator('.attach-chip button').click()
    if case != '按提示切对话':
        assert beta_channel(page) == 'conversation', '增删附件未同步通道'
    if case == '按提示切对话':
        send.click()
    else:
        box.press('Enter')
    posted = page.evaluate("sent.filter(m => m.type === 'say')")
    assert count_says(page) == len(posted) == 1, editor.locator('#memberNote').text_content()
    assert posted[0]['to'] == 'beta' and not posted[0].get('room') and '看附件' in posted[0]['text']
    assert ('demo.png' in posted[0]['text']) == (case != '切对话后删附件')


def check_pending_room(page, editor, member, case):
    box, note = editor.locator('#memberInput'), editor.locator('#memberNote')
    text = '在途急件'
    box.fill(text)
    editor.locator('#memberSend').click()
    msg = page.evaluate("sent.findLast(m => m.type === 'say')")
    assert msg['room'] and msg['to'] == 'beta'
    if case == '回看板再回来':
        page.locator('#clientTitle').click()
    elif case not in ('撤权后另写', '原房间另写'):
        page.evaluate("FleetClient.openMember({key:'alpha',name:roster[0].name})")
        box.fill('甲的新稿')
    if case.startswith('撤权'):
        revoke(page, member)
    come_back = "FleetClient.openMember({key:'beta',name:roster[1].name})"
    if case.endswith('另写'):
        box.fill('第二句新对话')
    elif case != '停在甲收到拒发':
        page.evaluate(come_back)
    status = 'busy' if case == '回看板再回来' else 'owner-room-disabled'
    page.evaluate('([id, status]) => Fleet.deliveryResult(id, status)', [msg['id'], status])
    if case == '停在甲收到拒发':
        assert box.input_value() == '甲的新稿' and note.text_content() == ''
        page.evaluate(come_back)
    repaint(page, member)
    if case == '原房间另写':
        assert box.input_value() == '第二句新对话' and note.text_content() == ''
        assert member.locator('#ownerRoomPane textarea').input_value() == text
        assert member.locator('#ownerRoomPane .hint').text_content() == OFF['zh'], '聊天室缺拒发原因'
        return
    merged = case == '撤权后另写'
    expected = '第二句新对话\n' + text if merged else text
    assert box.input_value() == expected, '浮窗缺原文'
    assert read_drafts(page).get('beta') == expected, '草稿未持久化'
    assert beta_channel(page) == ('mixed' if merged else 'room'), '回填草稿通道不匹配'
    reason = '没送到，对方正忙，可以再点一次发送' if status == 'busy' else OFF['zh']
    assert note.text_content() == reason, '浮窗缺拒发原因'
    if case.startswith('撤权'):
        if os.environ.get('RR_SHOTS'):
            editor.screenshot(path=str(Path(os.environ['RR_SHOTS']) / (case + '-拒发.png')))
        box.press('Enter')
        assert count_says(page) == 1 and box.input_value() == expected


def check_cancelled_press(page, editor, case):
    box, send = editor.locator('#memberInput'), editor.locator('#memberSend')
    box.fill('旧话')
    if case == '右键':
        send.click(button='right')
    elif case == '拖出':
        send.hover()
        editor.mouse.down()
        editor.mouse.move(12, 12)
        editor.mouse.up()
        editor.evaluate('new Promise(resolve => setTimeout(resolve, 0))')
    else:
        send.dispatch_event('pointerdown', {'button': 0})
        if case == '失焦':
            send.dispatch_event('blur')
        else:
            send.evaluate('async b => { b.disabled = true; await Promise.resolve(); b.disabled = false; }')
    assert count_says(page) == 0
    box.fill('改好的合法新话')
    send.evaluate('b => b.click()')
    posted = page.evaluate("sent.filter(m => m.type === 'say')")
    assert count_says(page) == len(posted) == 1, editor.locator('#memberNote').text_content()
    assert posted[0]['room'] and posted[0]['to'] == 'beta' and posted[0]['text'] == '改好的合法新话'


def run_recovery(browser):
    files = ('按提示切对话', '切对话后加附件', '切对话后删附件')
    pending = ('切甲再回来', '回看板再回来', '撤权后回来', '撤权后另写', '停在甲收到拒发', '原房间另写')

    def check(case, page, editor, member):
        prime_beta_room(page, member, True)
        if case in files:
            check_file_channel(page, editor, member, case)
        elif case in pending:
            check_pending_room(page, editor, member, case)
        else:
            check_cancelled_press(page, editor, case)


    scenarios(browser, (*files, *pending, '右键', '拖出', '失焦', '按钮禁用'), check)


def run_safety(browser):
    changes = ('按下后撤权', '按下后切人', '按下后改回原文', '键盘撤权', '写完后撤权', '键盘切换通道')

    def check(case, page, editor, member):
        if case in changes:
            check_send_change(page, editor, member, case)
        elif case == '正常路径':
            check_room_routes(page, editor, member)
        else:
            check_refusal(page, editor, member, case)

    scenarios(browser, (*changes, '选人中撤权', '旧回执后撤权', '旧回执后拒发', '模板缺尾', '迟到直投', '迟到拒发', '迟到送达', '正常路径'), check)


def scenarios(browser, cases, check):
    failures = []
    for case in cases:
        ctx, page, editor, member, errors = open_fixture(browser, 'zh')
        try:
            check(case, page, editor, member)
            assert not errors, errors
        except AssertionError as error:
            failures.append((case, str(error)))
        finally:
            if os.environ.get('RR_SHOTS'):
                target = page if editor.is_closed() else editor
                target.screenshot(path=str(Path(os.environ['RR_SHOTS']) / (case + '.png')))
            ctx.close()
    assert not failures, failures


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--note', action='store_true')
    parser.add_argument('--safety', action='store_true')
    parser.add_argument('--recovery', action='store_true')
    args = parser.parse_args()
    with sync_playwright() as driver:
        with driver.chromium.launch(headless=True) as browser:
            if args.recovery:
                run_recovery(browser)
                raise SystemExit
            if args.safety:
                run_safety(browser)
                raise SystemExit
            runner = run_note_lang if args.note else run_lang
            for language in ('zh', 'en'):
                runner(browser, language)
