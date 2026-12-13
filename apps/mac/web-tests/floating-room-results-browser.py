"""在浮窗和聊天室分别核对草稿、回执和附件通道。"""
import os
from pathlib import Path
import runpy

from playwright.sync_api import expect, sync_playwright

fixture = runpy.run_path(str(Path(__file__).with_name('floating-room-off-browser.py')))
OFF = fixture['OFF']['zh']
BUSY = '没送到，对方正忙，可以再点一次发送'
SAVING = '图片还在存，存好再发'


def post(page, editor, text):
    editor.locator('#memberInput').fill(text)
    editor.locator('#memberSend').click()
    return page.evaluate("sent.findLast(m => m.type === 'say')")


def result(page, msg, status):
    page.evaluate('([id,status]) => Fleet.deliveryResult(id,status)', [msg['id'], status])


def check_late(page, editor, member, case):
    box, note = editor.locator('#memberInput'), editor.locator('#memberNote')
    old = post(page, editor, '第一句急件')
    assert old['room']
    if case.startswith('撤权'):
        fixture['revoke'](page, member)
    elif case.startswith('切对话'):
        member.locator('.owner-room-tabs button').first.click()
    visible = case.startswith('聊天室')
    new = post(page, editor, '第二句新话')
    assert new['id'] != old['id'] and bool(new.get('room')) == visible
    assert fixture['count_says'](page) == 2
    if '在途' not in case:
        result(page, new, 'delivered')
        if not visible:
            expect(note).to_have_text('已送达')
    status = 'busy' if case.endswith('忙') else 'owner-room-disabled'
    reason = BUSY if status == 'busy' else OFF
    result(page, old, status)

    def verify():
        if visible:
            assert box.input_value() == '', '旧话进入浮窗'
            assert member.locator('#ownerRoomPane textarea').input_value() == old['text'], '聊天室缺旧话'
            assert member.locator('#ownerRoomPane .hint').text_content() == reason, '聊天室缺拒发原因'
        else:
            assert box.input_value() == old['text'] and fixture['beta_channel'](page) == 'room'
            assert note.text_content() == reason, ('旧话对应的提示', note.text_content())
            assert 'ok' not in note.get_attribute('class').split()
            assert not editor.locator('#memberComposer .module-to-chip.delivered:visible').count(), '残留绿色送达标记'

    verify()
    if '在途' in case:
        result(page, new, 'delivered')
        verify()
    fixture['repaint'](page, member)
    verify()
    if visible and os.environ.get('RR_SHOTS'):
        member.screenshot(path=str(Path(os.environ['RR_SHOTS']) / (case + '-房间.png')))


def add_file(page, editor, name, during_save=None):
    editor.locator('#memberFile').set_input_files(
        {'name': name, 'mimeType': 'image/png', 'buffer': b'fixture'})
    page.wait_for_function("name => sent.some(m => m.type === 'saveAttachment' && m.name === name)", arg=name)
    if during_save:
        during_save()
    page.evaluate("""name => {
        const save = sent.findLast(m => m.type === 'saveAttachment' && m.name === name);
        FleetClient.attachmentSaved({id:save.id, path:'/fixture/' + name, name});
    }""", name)


def check_files(page, editor, member, case):
    box, note = editor.locator('#memberInput'), editor.locator('#memberNote')
    send = editor.locator('#memberSend')
    box.fill('看附件')
    if case.startswith('撤权'):
        fixture['revoke'](page, member)
        send.click()
        assert '发送通道已变' in note.text_content()
    else:
        add_file(page, editor, 'a.png')
        send.click()
        assert '聊天室暂不支持发文件' in note.text_content()
        member.locator('.owner-room-tabs button').first.click()
    assert fixture['count_says'](page) == 0
    if case == '对话失败后撤权重发':
        send.click()
        first = page.evaluate("sent.findLast(m => m.type === 'say')")
        assert not first.get('room') and 'a.png' in first['text']
        result(page, first, 'busy')
        assert box.input_value() == '看附件'
        channel = fixture['beta_channel'](page)
        fixture['revoke'](page, member)
        send.click()
        posted = page.evaluate("sent.filter(m => m.type === 'say')")
        assert channel == 'conversation' and len(posted) == 2, (channel, len(posted))
        assert not posted[1].get('room') and posted[1]['text'] == first['text']
        assert posted[1]['id'] != first['id'] and posted[1]['to'] == 'beta'
        return

    def saving():
        if case == '撤权后存盘中回车':
            box.press('Enter')
            assert note.text_content() == SAVING, '缺少存盘中提示'
        else:
            assert note.text_content() == '', ('添加附件后仍提示', note.text_content())

    add_file(page, editor, 'b.png', saving)
    assert note.text_content() == '', ('存盘完成后仍提示', note.text_content())
    assert fixture['beta_channel'](page) == 'conversation' and send.is_enabled()
    assert fixture['count_says'](page) == 0


def check(case, page, editor, member):
    fixture['prime_beta_room'](page, member, True)
    if case == '回填光标':
        sent = post(page, editor, '拒发后继续写')
        result(page, sent, 'owner-room-disabled')
        box = editor.locator('#memberInput')
        assert box.input_value() == sent['text']
        selection = box.evaluate('b => [b.selectionStart, b.selectionEnd]')
        assert selection == [len(sent['text'])] * 2, selection
    elif case in FILE_CASES:
        check_files(page, editor, member, case)
    else:
        check_late(page, editor, member, case)


FILE_CASES = ('撤权后加附件', '切对话再加附件', '撤权后存盘中回车', '对话失败后撤权重发')
CASES = ('聊天室新话已送达旧话忙', '聊天室新话在途旧话拒发', '撤权直投已送达旧话拒发',
         '切对话直投已送达旧话忙', '撤权直投在途旧话拒发', *FILE_CASES, '回填光标')

if __name__ == '__main__':
    with sync_playwright() as driver, driver.chromium.launch(headless=True) as browser:
        fixture['scenarios'](browser, CASES, check)
