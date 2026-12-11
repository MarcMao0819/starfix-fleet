"""Verify the plane's screen position against the detached chat and composer viewports."""
import argparse
from pathlib import Path
import re
import runpy
import time

from playwright.sync_api import expect, sync_playwright

fixture = runpy.run_path(str(Path(__file__).with_name('delivery-queue-browser.py')))


def popup(page, kind):
    return next(p for p in page.context.pages if p.evaluate('document.body.dataset.module') == kind)


def open_group(browser):
    sample = dict(after='one', messages=[dict(id='ready', role='assistant', type='text', text='Ready.')],
                  activity=dict(working=True, action='tool', verb='Checking', since=time.time()-60, tokens=146))
    page, errors = fixture['open_client'](browser, 'en', pages={'pilot': sample})
    page.evaluate("""() => {
        FleetModules.restore(Object.fromEntries(['composer','member'].map(id => [id,
            {desktop:true,layer:1,rect:{x:100,y:100,width:440,height:280}}])));
        FleetModules.memberDock({joined:true,collapsed:false,edge:'bottom'});
        FleetClient.openMember({key:'pilot',name:'Pilot'});
    }""")
    chat = popup(page, 'member')
    editor = popup(page, 'composer')
    editor.set_viewport_size({'width': 440, 'height': 150})
    return page, errors, chat, editor


def check_duel(browser):
    page, errors, chat, editor = open_group(browser)
    working = chat.locator('#chatWorking')
    expect(working).to_be_visible()
    working.evaluate("""el => {
        const readings = new Set([el.textContent]);
        new MutationObserver(() => readings.add(el.textContent))
            .observe(el, {childList:true, subtree:true, characterData:true});
        window.activityReadings = readings;
    }""")
    for text in ('First message', 'Second message'):
        editor.locator('#memberInput').fill(text)
        editor.locator('#memberSend').evaluate('button => button.click()')
    overlay = next(p for p in page.context.pages if p.locator('body.dock-planes').count())
    page.evaluate("""() => FleetClient.dockAction({action:'planeLayout',geometry:JSON.stringify({
        width:680, composer:[64,280,440,150], chat:[64,0,440,280], members:[504,0,120,280]
    })})""")
    expect(overlay.locator('.pp-plane[data-phase="holding"]')).to_have_count(2)
    overlay.locator('.pp-missile:not(.is-sam)').first.wait_for(state='attached', timeout=15 * 1000)
    assert chat.evaluate('window.activityReadings.size') >= 3
    assert not errors, errors
    page.context.close()


def check(browser):
    page, errors, chat, editor = open_group(browser)
    message = 'Please check this queued message ' * 3
    editor.locator('#memberInput').fill(message)
    editor.locator('#memberSend').evaluate('button => button.click()')
    ident = fixture['sends'](page)[-1]['id']
    page.evaluate("id => Fleet.deliveryResult(id, 'queued')", ident)
    fixture['board'](page, [dict(deliveryId=ident, recipientKey='pilot', text=message,
                                 deliveryStatus='queued', to='Pilot', **{'from': '负责人'})])
    plane_page = next(p for p in page.context.pages if p.locator('body.dock-planes').count())
    row = chat.locator('.chat-user[data-delivery-id="' + ident + '"]')
    expect(row.locator('.delivery-tag')).to_be_visible()
    for side in ['left', 'right']:
        for height in [280, 430]:
            x = 140 if side == 'left' else 64
            chat.set_viewport_size(dict(width=440, height=height))
            plane_page.set_viewport_size(dict(width=680, height=height+214))
            geometry = dict(width=680, composer=[x, height, 440, 150], chat=[x, 0, 440, height],
                            members=[0 if side == 'left' else x+440, 0, 120, height])
            page.evaluate("""geometry => FleetClient.dockAction({action:'planeLayout',geometry:JSON.stringify(geometry)})""", geometry)
            plane = plane_page.locator('.pp-plane[data-id="' + ident + '"]')
            expect(plane).to_have_class(re.compile('is-parked'), timeout=3000)
            # Background WebKit may pause a CSS fade on its transparent first frame.
            assert plane.evaluate("el => getComputedStyle(el).animationName") == 'none'
            deadline = time.monotonic() + 3
            while True:
                bubble = row.locator('.chat-bubble').bounding_box()
                glyph = plane.locator('.pp-body').bounding_box()
                if bubble and glyph and abs(glyph['y'] + glyph['height']/2 - bubble['y'] - bubble['height']/2) <= 2:
                    break
                if time.monotonic() >= deadline:
                    raise AssertionError((side, height, 'vertical alignment timed out', glyph, bubble))
                time.sleep(0.05)
            assert bubble and glyph
            assert 0 <= x + bubble['x'] - glyph['x'] - glyph['width'] <= 16, (side, height, 'horizontal')
            working = chat.locator('#chatWorking')
            expect(working).to_be_visible()
            status = working.bounding_box()
            assert glyph['y'] + glyph['height'] <= status['y'], (side, height, 'covers activity')
            assert abs(glyph['y'] + glyph['height']/2 - bubble['y'] - bubble['height']/2) <= 2, (side, height, 'vertical')
    # A scroll can move the bubble without changing any native panel frame.
    row.evaluate("""row => {
        const filler = document.createElement('div');
        filler.style.height = '600px';
        row.after(filler);
        const transcript = row.closest('#memberTranscript');
        transcript.scrollTop = transcript.scrollHeight;
    }""")
    plane_page.wait_for_function("document.querySelector('.pp-plane .pp-body').getBoundingClientRect().bottom < 0")
    row.evaluate("row => row.scrollIntoView({block:'center'})")
    plane_page.wait_for_function("document.querySelector('.pp-plane .pp-body').getBoundingClientRect().top >= 0")
    expect(plane).to_have_attribute('data-grab', 'yes')
    assert not errors, errors
    page.context.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--duel', action='store_true')
    args = parser.parse_args()
    with sync_playwright() as driver:
        with driver.chromium.launch() as browser:
            (check_duel if args.duel else check)(browser)
