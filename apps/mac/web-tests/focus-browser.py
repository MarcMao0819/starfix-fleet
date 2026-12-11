"""Exercise editing through the installed page and its board bridge in a headless browser."""
from pathlib import Path
import runpy
import sys
import time

from playwright.sync_api import sync_playwright

fixture = runpy.run_path(str(Path(__file__).with_name('drafts-browser.py')))
roster = fixture['ROSTER']
question = dict(id='check', title='核对草稿', who='值班', options=[])


def board(number):
    return dict(members=[], crew=[], questions=[], chat=[dict(text=str(number))],
                matters=dict(questions=[question], lines=[], alerts=[dict(title=str(number))]))


def watch(field):
    field.evaluate("""el => {
      el.focus();
      el.value = '草稿abcdef';
      el.setSelectionRange(2,5,'backward');
      window.watched = el;
      window.lost = 0;
      window.changed = [];
      new MutationObserver(records=>window.changed.push(...records.map(r=>r.attributeName)))
        .observe(el,{attributes:true});
      el.addEventListener('blur', () => window.lost++);
      el.dispatchEvent(new CompositionEvent('compositionstart',{bubbles:true,data:'候'}));
    }""")


def check(field):
    assert field.evaluate("""el => el === window.watched && document.activeElement === el &&
      !window.lost && el.value === '草稿abcdef' && el.selectionStart === 2 &&
      el.selectionEnd === 5 && el.selectionDirection === 'backward' && !window.changed.length"""), '输入框、焦点或选区改变'


def check_popup(page, module):
    with page.expect_popup() as opened:
        page.evaluate("""id=>FleetModules.restore({[id]:{desktop:true,layer:1,
            rect:{x:100,y:100,width:480,height:360}}})""", module)
    child = opened.value
    child.locator('.custom-answer summary').first.click()
    field = child.locator('.custom-answer input').first
    field.focus()
    for typing in [True, False]:
        if not typing:
            field.evaluate('el=>el.blur()')
        page.wait_for_function("""([id,typing])=>messages.filter(m=>m.id===id && m.command==='moduleFocus').at(-1)?.typing===typing""", arg=[module, typing])


def run(driver, scenario):
    browser = driver.chromium.launch()
    try:
        page = browser.new_page(viewport=dict(width=1100, height=730), reduced_motion='reduce')
        page.set_default_timeout(5000)
        page.route('**/*', fixture['fixture'])
        page.add_init_script("window.messages=[];window.webkit={messageHandlers:{fleet:{postMessage:m=>messages.push(m)}}}")
        page.goto(fixture['ORIGIN'] + ('/island.html' if scenario == 'island' else '/client.html'))
        page.evaluate('rows => Fleet.setMembers(rows)', roster)
        if scenario == 'island':
            page.evaluate("""Fleet.receiveBoard({questions:[{qid:'q',question:'核对？',unanswered:true}]});
                FleetIsland.hover(true)""")
            page.get_by_text('其他…', exact=True).click()
            field = page.locator('.other-input')
            watch(field)
            page.evaluate('Fleet.setApplyWatch(false); FleetIsland.hover(false)')
            page.wait_for_timeout(1200)
            check(field)
            field.evaluate('el=>el.blur()')
            page.locator('.phase-open').wait_for(state='hidden')
        elif scenario == 'dialog':
            page.evaluate("Fleet.receiveBoard({exchanges:[{id:'doc',kind:'receipt',title:'回执',detail:'测试原文'}]})")
            trigger = page.locator('.doc-btn').first
            trigger.click()
            assert page.locator('#docCloseBtn').evaluate('el=>el===document.activeElement')
            page.keyboard.press('Escape')
            assert trigger.evaluate('el=>el===document.activeElement')
            page.locator('#newCaptainBtn').click()
            field = page.locator('#newCaptainInput')
            watch(field)
            page.evaluate('rows=>Fleet.setMembers(rows)', [r for r in roster if r['role'] != 'secretary'])
            check(field)
            field.evaluate("el=>el.dispatchEvent(new CompositionEvent('compositionend',{bubbles:true}))")
            field.wait_for(state='hidden')
            page.locator('#newCaptainClose').click()
            assert page.locator('#newCaptainBtn').evaluate('el=>el===document.activeElement')
        elif scenario == 'initial':
            field = page.locator('#sayInput')
            watch(field)
            page.evaluate('b=>Fleet.receiveBoard(b)', board(1))
            check(field)
        elif scenario in ('report', 'placeholder', 'edge-report'):
            first = board(1)
            first['matters']['questions'][0] = dict(question, reports=[['today', 'check']])
            page.route('**/api/report*', lambda route: route.fulfill(json=dict(
                available=True, date='today', summary='报告', replies=[])))
            page.evaluate('b=>{Fleet.state.boardUrl = location.origin + "/api/board"; Fleet.receiveBoard(b); FleetClient.showReport()}', first)
            page.locator('#reportScroll .custom-answer summary').wait_for()
            if scenario == 'edge-report':
                check_popup(page, 'report')
                return
            if scenario == 'placeholder':
                field = page.locator('#reportInput')
                field.focus()
                field.evaluate("""el=>{window.ph=el.placeholder;window.writes=0;
                    new MutationObserver(r=>window.writes+=r.length).observe(el,
                        {attributes:true,attributeFilter:['placeholder']})}""")
                first['matters']['reportNotes'] = [dict(title='备注', reports=[['today', 'check']])]
                for _ in range(2):
                    page.evaluate('b=>Fleet.receiveBoard(b)', first)
                assert field.evaluate('el=>document.activeElement===el && el.placeholder===ph && !writes')
                watch(field)
                first['matters']['reportNotes'] = []
                page.evaluate('b=>Fleet.receiveBoard(b)', first)
                check(field)
                return
            page.locator('#reportScroll .custom-answer summary').click()
            field = page.locator('#reportScroll .custom-answer input')
            watch(field)
            first['matters']['reportNotes'] = [dict(title='新备注', reports=[['today', 'check']])]
            page.evaluate('b=>Fleet.receiveBoard(b)', first)
            check(field)
            field.evaluate("el=>el.dispatchEvent(new CompositionEvent('compositionend',{bubbles:true}))")
            page.get_by_text('新备注', exact=True).wait_for()
            check(field)
        elif scenario == 'archive':
            page.evaluate("""() => {
              const root=document.body.appendChild(document.createElement('div'));
              root.id='fixture';
              window.delivery=status=>FleetMatters.render(root,
                {questions:[{id:'q',title:'问题',answer:{text:'旧答案',targets:{crew:status}}}],alerts:[]},
                {editing:'q',name:k=>k});
              delivery('failed');
            }""")
            field = page.locator('#fixture .custom-answer input')
            page.locator('#fixture .custom-answer summary').click()
            field.fill('修改草稿')
            field.evaluate("el=>el.setSelectionRange(1,3,'backward')")
            page.evaluate("delivery('delivered')")
            assert field.evaluate("""el=>el.closest('[data-matter=answered]').open &&
                el===document.activeElement && el.value==='修改草稿' && el.selectionStart===1 &&
                el.selectionEnd===3 && el.selectionDirection==='backward'""")
        elif scenario == 'edge-matters':
            page.evaluate('b=>Fleet.receiveBoard(b)', board(1))
            check_popup(page, 'matters')
        elif scenario == 'matters':
            page.evaluate('b=>Fleet.receiveBoard(b)', board(1))
            page.locator('.custom-answer summary').click()
            field = page.locator('.custom-answer input')
            watch(field)
            page.evaluate('b=>Fleet.receiveBoard(b)', board(2))
            check(field)
            field.evaluate("el=>el.dispatchEvent(new CompositionEvent('compositionend',{bubbles:true}))")
            page.locator('.matter-alert span', has_text='2').wait_for()
            check(field)
            page.evaluate('b=>Fleet.receiveBoard(b)', board(3))
            check(field)
        else:
            page.evaluate("FleetClient.openMember({key:'a',name:'值班'})")
            field = page.locator('#memberInput')
            if scenario == 'floating':
                with page.expect_popup() as child:
                    page.evaluate('''FleetModules.restore({composer:{desktop:true,layer:1,
                        rect:{x:100,y:100,width:430,height:120}}})''')
                field = child.value.locator('#memberInput')
            watch(field)
            if scenario == 'floating':
                page.wait_for_function("""messages.some(m=>m.id==='composer' &&
                    m.command==='moduleFocus' && m.typing)""")
            for expr, arg in [('rows=>Fleet.setMembers(rows)', roster), ('b=>Fleet.receiveBoard(b)', board(1)),
                              ('u=>Fleet.receiveUsage(u)', dict(quota=[dict(name='Test', week=32)]))]:
                page.evaluate(expr, arg)
                check(field)
            if scenario in ('member', 'floating'):
                page.route('**/api/transcripts?*', lambda route: route.fulfill(json={'members': {
                    'a': {'after': '2', 'messages': [dict(id='next', role='assistant', type='text', text='新消息已到')]}}}))
                page.evaluate("Fleet.state.boardUrl=location.origin+'/api/board';FleetLive.setCovered({covered:false})")
                page.locator('#memberTranscript').get_by_text('新消息已到', exact=True).first.wait_for()
                check(field)
                # Chromium's text-input pipeline owns this marked range until it commits.
                field.evaluate("el=>{el.dispatchEvent(new CompositionEvent('compositionend'));el.setSelectionRange(2,5)}")
                target = child.value if scenario == 'floating' else page
                ime = page.context.new_cdp_session(target)
                ime.send('Input.imeSetComposition', dict(text='拼', selectionStart=1, selectionEnd=1))
                page.evaluate('rows=>Fleet.setMembers(rows)', roster)
                ime.send('Input.insertText', dict(text='拼音'))
                assert field.input_value() == '草稿拼音def'
                assert field.evaluate('el=>document.activeElement===el && !window.lost')
            if scenario == 'typing':
                field.evaluate("""el=>{el.dispatchEvent(new CompositionEvent('compositionend',{bubbles:true}));
                    el.setSelectionRange(el.value.length,el.value.length)}""")
                ticks = 0

                def update(route):
                    nonlocal ticks
                    ticks += 1
                    route.fulfill(json=board(ticks))

                page.route('**/api/board', update)
                page.evaluate("Fleet.setBoard(location.origin);window.timer=setInterval(Fleet.refreshBoard,150)")
                expected = field.input_value()
                end = time.monotonic() + 30
                while time.monotonic() < end:
                    page.keyboard.type('abc', delay=70)
                    expected += 'abc'
                page.evaluate('clearInterval(window.timer)')
                assert ticks >= 60 and field.input_value() == expected
                assert field.evaluate('el => el === document.activeElement && !window.lost')
                print(f'{ticks} 次看板请求，{len(expected)} 字符')
    finally:
        browser.close()


if __name__ == '__main__':
    with sync_playwright() as driver:
        for scenario in sys.argv[1:] or ['initial', 'member', 'floating', 'dialog', 'island', 'report',
                                        'matters', 'archive', 'placeholder', 'edge-report', 'edge-matters', 'typing']:
            run(driver, scenario)
            print(scenario, 'OK', flush=True)
