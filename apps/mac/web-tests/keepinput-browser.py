"""Exercise both composer documents against one native message recorder."""
from pathlib import Path
import runpy

from playwright.sync_api import expect, sync_playwright

fixture = runpy.run_path(str(Path(__file__).with_name('delivery-queue-browser.py')))


def check(browser):
    page, errors = fixture['open_client'](browser, 'en')
    home = page.locator('.composer-input:visible')
    def select(key):
        page.locator(f'.mrow[data-key="{key}"]').click()
    select('pilot')
    home.fill('First half')
    page.evaluate("""FleetModules.restore({composer:{desktop:true,layer:1,
        rect:{x:100,y:100,width:400,height:180}}})""")
    desk = next(p for p in page.context.pages if p.evaluate("document.body.dataset.module === 'composer'"))
    outside = desk.locator('textarea:visible')
    expect(home, 'detaching must leave an editable composer in the main window').to_be_editable()
    expect(outside).to_have_value('First half')
    home.dispatch_event('compositionstart')
    home.press('Enter')
    assert not fixture['sends'](page)
    home.dispatch_event('compositionend')
    outside.fill('First half continued')
    expect(home).to_have_value('First half continued')
    select('scribe')
    expect(home).to_have_value('')
    home.fill('Other recipient')
    expect(outside).to_have_value('Other recipient')
    select('pilot')
    expect(outside).to_have_value('First half continued')
    outside.press('Enter')
    expect(home).to_have_value('')
    expect(outside).to_have_value('')
    select('scribe')
    expect(home).to_have_value('Other recipient')
    home.evaluate("""el => {
        const send = el.closest('.composer').querySelector('.send-btn');
        // A local edit and submit can happen in the same turn.
        for (const text of ['', 'Other recipient']) {
            el.value = text;
            el.dispatchEvent(new Event('input', {bubbles:true}));
            if (send.disabled === Boolean(text)) throw Error('stale main send button');
        }
        send.click();
    }""")
    expect(home).to_have_value('')
    expect(outside).to_have_value('')
    first, second = fixture['sends'](page)
    assert [(m['to'], m['text']) for m in (first, second)] == [
        ('pilot', 'First half continued'), ('scribe', 'Other recipient')]
    assert first['id'] != second['id']
    expect(page.locator('.pp-plane[data-id="' + second['id'] + '"]')).to_have_count(1)
    # The active receipt, including its retry action, stays on the sending side.
    fixture['board'](page, [dict(deliveryId=second['id'], recipientKey='scribe',
        text='Other recipient', deliveryStatus='queue-failed', to='Scribe', **{'from': '负责人'})])
    retry = page.locator('.composer:visible .note button[data-retry]')
    expect(retry).to_be_enabled()
    expect(desk.locator('.note button[data-retry]')).to_have_count(0)
    expect(desk.locator('.note')).to_contain_text('Not delivered')
    retry.evaluate('(b) => { b.click(); b.click(); }')
    resent = fixture['sends'](page)
    assert len(resent) == 3 and resent[-1]['text'] == second['text']
    expect(page.locator('.pp-plane[data-id="' + resent[-1]['id'] + '"]')).to_have_count(1)
    home.evaluate("""el => {
        const files = new DataTransfer();
        files.items.add(new File(['sample'], 'sample.txt'));
        el.dispatchEvent(new DragEvent('drop', {bubbles:true, dataTransfer:files}));
    }""")
    expect(desk.locator('.attach-name')).to_contain_text('sample.txt')
    expect(page.locator('.composer:visible .attach-name')).to_contain_text('sample.txt')
    saves = page.evaluate("posted.filter(m => m.type === 'saveAttachment')")
    assert len(saves) == 1
    page.evaluate("id => FleetClient.attachmentSaved({id, path:'sample.txt'})", saves[0]['id'])
    desk.locator('.attach-x').click()
    expect(page.locator('.composer:visible .attach-chip')).to_have_count(0)
    home.fill('Keep after return')
    page.evaluate('FleetModules.restore({})')
    expect(home).to_have_count(1)
    expect(home).to_have_value('Keep after return')
    home.press('Enter')
    assert len(fixture['sends'](page)) == 4
    page.evaluate("FleetModules.restore({composer:{desktop:true,layer:1,rect:{x:60,y:60,width:400,height:180}}})")
    popup = next(p for p in page.context.pages if p.evaluate("document.body.dataset.module === 'composer'"))
    home.fill('Keep after close')
    popup.evaluate('window.close()')
    expect(page.locator('#memberInput')).to_have_value('Keep after close')
    expect(home).to_have_count(1)
    home.press('Enter')
    assert len(fixture['sends'](page)) == 5
    assert not errors, errors
    page.context.close()


def check_report(browser, paired):
    page, errors = fixture['open_client'](browser, 'en')
    if not paired:
        page.route('**/composer-pair.js', lambda route: route.abort())
        page.reload()
        page.evaluate('members => Fleet.setMembers(members)', fixture['ROSTER'])
    assert page.evaluate("typeof FleetComposerPair === 'object'") == paired
    page.evaluate("""FleetModules.restore({composer:{desktop:true, layer:1,
        rect:{x:100,y:100,width:400,height:180}}})""")
    popup = next(p for p in page.context.pages if p.evaluate("document.body.dataset.module === 'composer'"))
    page.evaluate('FleetClient.showReport()')
    expect(popup.locator('#reportComposer')).to_be_visible()
    assert not popup.locator('body').evaluate("el => el.classList.contains('module-unavailable')")
    expect(page.locator('#reportComposer')).to_have_count(0)
    outside = popup.locator('#reportInput')
    home = page.locator('#reportPane .composer-input:visible')
    if paired:
        expect(home).to_be_editable()
        home.fill('Report draft')
        expect(outside).to_have_value('Report draft')
    outside.fill('Report reply')
    if paired:
        expect(home).to_have_value('Report reply')
    outside.press('Enter')
    expect(outside).to_have_value('')
    if paired:
        expect(home).to_have_value('')
    sent, = fixture['sends'](page)
    assert (sent['to'], sent['text']) == ('scribe', 'Report reply')
    page.evaluate('FleetModules.restore({})')
    expect(page.locator('#reportPane .composer-input:visible')).to_have_count(1)
    assert not errors, errors
    page.context.close()


if __name__ == '__main__':
    with sync_playwright() as driver:
        with driver.chromium.launch() as browser:
            check(browser)
            check_report(browser, paired=True)
            check_report(browser, paired=False)
