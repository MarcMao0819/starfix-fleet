"""Paper planes in the real client page: launch, queue, recall round trip, landing on the member, switches,
and messages other members sent with the send scripts (they ride along with the transcript pull)."""
import argparse
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import expect, sync_playwright

WEB = Path(__file__).resolve().parents[1] / 'Sources/FleetApp/Resources/web'
ORIGIN = 'http://127.0.0.1:8794'
ROSTER = [
    {'key': 'secretary', 'role': 'secretary', 'name': '值班书记', 'vendor': 'Claude', 'backend': 'iterm'},
    {'key': 'captain', 'role': 'captain', 'main': True, 'name': '观测舰长', 'vendor': 'Claude', 'backend': 'tmux'},
    {'key': 'a', 'role': 'crew', 'captain': 'captain', 'name': '观测员甲', 'vendor': 'Claude', 'backend': 'iterm'},
    {'key': 'b', 'role': 'crew', 'captain': 'captain', 'name': '记录员乙', 'vendor': 'Codex', 'backend': 'tmux'},
]
PAGES = {m['key']: [{'id': 'sample', 'role': 'assistant', 'type': 'text', 'text': '收到，等你安排。'}] for m in ROSTER}
SENDS = []       # 脚本发话的记录，第几条就是它的游标
ASKED = []       # 页面每次带来的游标
GIVEN = [0]      # 已经交给页面几条


def fixture(route):
    url = urlparse(route.request.url)
    path = (WEB / url.path.lstrip('/')).resolve()
    if url.netloc != urlparse(ORIGIN).netloc:
        route.abort()
    elif url.path == '/api/transcripts':
        payload = {'members': {key: {'after': str(len(rows)), 'messages': rows, 'activity': {'working': True}}
                               for key, rows in PAGES.items()}}
        cursor = parse_qs(url.query, keep_blank_values=True).get('sends_after')
        if cursor is not None:
            ASKED.append(cursor[0])
            payload['sends'] = {'after': str(len(SENDS)), 'events': SENDS[int(cursor[0]):] if cursor[0].isdigit() else []}
            GIVEN[0] = len(SENDS) if cursor[0].isdigit() else GIVEN[0]
        route.fulfill(json=payload)
    elif path.is_file() and WEB in path.parents:
        route.fulfill(path=path)
    else:
        route.fulfill(status=404, body='')


def run(browser, screenshots, theme):
    context = browser.new_context(viewport={'width': 1100, 'height': 730}, device_scale_factor=2, color_scheme=theme)
    context.route('**/*', fixture)
    context.add_init_script("""window.posted = [];
        window.webkit = {messageHandlers: {fleet: {postMessage(data) { posted.push(data); }}}};""")
    page = context.new_page()
    errors = []
    page.on('pageerror', lambda error: errors.append(str(error)))
    page.goto(ORIGIN + '/client.html')
    page.evaluate("""roster => {
        Fleet.state.boardUrl = location.origin + '/api/board';
        Fleet.setMembers(roster);
    }""", ROSTER)

    planes = page.locator('.pp-plane')
    board, box = page.locator('#sayInput'), page.locator('#memberInput')

    def shot(name):
        if screenshots:
            screenshots.mkdir(exist_ok=True, parents=True)
            page.screenshot(path=screenshots / f'{name}-{theme}.png')

    def last_say():
        return page.evaluate("posted.filter(m => m.type === 'say').at(-1)")

    def result(message, status, queued_for=None):
        page.evaluate("([id, status, who]) => Fleet.deliveryResult(id, status, who)", [message['id'], status, queued_for])

    def center(selector):
        rect = page.locator(selector).first.bounding_box()
        return rect['x'] + rect['width'] / 2, rect['y'] + rect['height'] / 2

    def drag_into(selector, composer):
        page.mouse.move(*center(selector))
        page.wait_for_timeout(350)
        page.mouse.move(*center(selector))
        page.mouse.down()
        page.mouse.move(*center(composer), steps=10)
        page.mouse.up()

    # ---- 总览往来的输入框：发出、排队绕飞、拽回来改 ----
    board.fill('先把今晚的观测窗口对一遍')
    page.locator('#sendBtn').click()
    first = last_say()
    assert 'to' not in first and first['text'] == '先把今晚的观测窗口对一遍'
    expect(planes).to_have_count(1)
    expect(planes).to_have_attribute('data-phase', 'holding')
    result(first, 'queued', '观测舰长')
    expect(planes).to_have_attribute('data-phase', 'queued')
    expect(planes).to_have_attribute('data-grab', 'yes')
    page.wait_for_function("document.querySelector('.pp-plane').getAnimations().some(a => a.playState === 'running')")
    page.wait_for_timeout(1600)
    shot('主窗口-排队绕飞')
    drag_into('.pp-plane[data-grab="yes"] .pp-body', '#sayComposer')
    recall = page.evaluate("posted.filter(m => m.type === 'recallQueued').at(-1)")
    assert recall == {'type': 'recallQueued', 'id': first['id']}, recall
    expect(board).to_have_value('')                                    # 没确认撤掉之前，原文不回来
    expect(page.locator('.pp-plane.is-pending')).to_have_count(1)
    page.evaluate("id => FleetClient.recallResult({id, status: 'recalled', text: '先把今晚的观测窗口对一遍'})", first['id'])
    expect(board).to_have_value('先把今晚的观测窗口对一遍', timeout=4000)
    expect(page.locator('#sayNote')).to_have_text('已撤回，没发出去')
    expect(planes).to_have_count(0)
    expect(page.locator('.pp-layer')).to_have_count(0, timeout=4000)
    shot('主窗口-撤回后原文回到输入框')
    board.fill('')

    # ---- 成员对话的输入框：送达飞进左栏那位成员的头像 ----
    page.locator('.mrow[data-key="a"]').click()
    box.fill('表格第三列的单位改成毫米')
    page.locator('#memberSend').click()
    sent = last_say()
    assert sent['to'] == 'a'
    expect(planes).to_have_count(1)
    result(sent, 'delivered')
    # 落地前先问原生接不接（屏幕边的成员栏）。原生说不接：照旧落在左栏头像上。
    page.wait_for_function("posted.some(m => m.type === 'planeLand')")
    assert page.evaluate("posted.filter(m => m.type === 'planeLand').at(-1)") == {'type': 'planeLand', 'id': sent['id'], 'key': 'a'}
    expect(page.locator('.pp-bling')).to_have_count(0)
    page.evaluate("id => FleetClient.planeStay(id)", sent['id'])
    expect(page.locator('.pp-bling')).to_have_count(1, timeout=5000)
    shot('主窗口-送达飞进成员头像')
    expect(planes).to_have_count(0)
    expect(page.locator('.pp-layer')).to_have_count(0, timeout=4000)

    # 原生说接：那架当场交出去（位置、朝向、大小、网页多宽），这边不再落、不再闪。
    box.fill('这句由屏幕边的成员栏接走')
    page.locator('#memberSend').click()
    away = last_say()
    result(away, 'delivered')
    page.wait_for_function("id => posted.some(m => m.type === 'planeLand' && m.id === id)", arg=away['id'])
    pose = page.evaluate("id => FleetClient.planeLeave(id)", away['id'])
    assert set(pose) == {'x', 'y', 'a', 's', 'width', 'view'} and pose['view'] == 'client' and pose['width'] == 1100, pose
    assert 0 < pose['x'] < 1100 and 0 < pose['y'] < 730, pose
    assert page.evaluate("id => FleetClient.planeLeave(id)", away['id']) is None          # 只交一次
    expect(planes).to_have_count(0)
    page.wait_for_timeout(900)
    expect(page.locator('.pp-bling')).to_have_count(0)
    expect(page.locator('.pp-layer')).to_have_count(0, timeout=4000)

    # ---- 排队的那句被对方收走（对话记录里出现了）：自己飞进去 ----
    box.fill('做完这一步先别提交')
    page.locator('#memberSend').click()
    queued = last_say()
    result(queued, 'queued', '观测员甲')
    expect(page.locator('.pp-plane[data-phase="queued"]')).to_have_count(1)
    PAGES['a'].append({'id': 'taken', 'role': 'user', 'type': 'text', 'text': '做完这一步先别提交'})
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    expect(page.locator('.pp-bling')).to_have_count(1, timeout=10 * 1000)
    expect(planes).to_have_count(0, timeout=4000)

    # ---- 撤不回的两种：对方说没撤成（飞回去接着排）；已经送到（飞进去） ----
    box.fill('日志里那条告警帮我查一下来源')
    page.locator('#memberSend').click()
    stuck = last_say()
    result(stuck, 'queued', '观测员甲')
    expect(page.locator('.pp-plane[data-grab="yes"]')).to_have_count(1)
    drag_into('.pp-plane[data-grab="yes"] .pp-body', '#memberComposer')
    page.evaluate("id => FleetClient.recallResult({id, status: 'failed', reason: '对方输入框里有字，或者正在确认、选择，没敢动'})", stuck['id'])
    expect(page.locator('.pp-tip')).to_have_text('对方输入框里有字，或者正在确认、选择，没敢动')
    expect(box).to_have_value('')
    page.wait_for_function("document.querySelector('.pp-plane').getAnimations().some(a => a.playState === 'running')")
    expect(page.locator('.pp-plane[data-phase="queued"]')).to_have_count(1)
    drag_into('.pp-plane[data-grab="yes"] .pp-body', '#memberComposer')
    page.evaluate("id => FleetClient.recallResult({id, status: 'delivered'})", stuck['id'])
    expect(page.locator('.pp-tip')).to_have_text('已经送到，撤不回了')
    expect(page.locator('.pp-bling')).to_have_count(1, timeout=5000)
    expect(box).to_have_value('')
    expect(planes).to_have_count(0, timeout=4000)

    # ---- Codex 命令行：两句在排，只有后一句能拽 ----
    page.locator('.mrow[data-key="b"]').click()
    for text in ('把截图也附上', '跑一遍全套测试再回我'):
        box.fill(text)
        page.locator('#memberSend').click()
        result(last_say(), 'queued')
    expect(page.locator('.pp-plane[data-phase="queued"]')).to_have_count(2)
    assert page.evaluate("[...document.querySelectorAll('.pp-plane')].map(e => e.dataset.grab)") == ['no', 'yes']
    # 两架都停住、不绕，彼此不叠在同一个点，再去点前面那架
    page.wait_for_function("""() => {
        const planes = [...document.querySelectorAll('.pp-plane')];
        if (planes.length !== 2) return false;
        if (!planes.every(e => e.classList.contains('is-parked') && !e.getAnimations().some(a => a.playState === 'running'))) return false;
        const [a, b] = planes.map(e => new DOMMatrix(getComputedStyle(e).transform));
        return Math.hypot(a.e - b.e, a.f - b.f) > 44;
    }""", timeout=15 * 1000)
    before = page.evaluate("posted.filter(m => m.type === 'recallQueued').length")
    drag_into('.pp-plane[data-grab="no"] .pp-body', '#memberComposer')
    expect(page.locator('.pp-tip')).to_contain_text('Codex 只能撤回最后排进去的那条，先撤后面的')   # 悬停出的是整张牌，原因在最后一行
    assert page.evaluate("posted.filter(m => m.type === 'recallQueued').length") == before
    shot('主窗口-撤不了的不让拽')

    # ---- 窗口被盖住、再露出来：排队的仍停着，不接着绕 ----
    page.wait_for_function("[...document.querySelectorAll('.pp-plane')].every(e => e.classList.contains('is-parked'))")
    page.evaluate("FleetLive.setCovered({covered: true})")
    page.wait_for_timeout(150)
    assert page.evaluate("[...document.querySelectorAll('.pp-plane')].every(e => e.classList.contains('is-parked') && !e.getAnimations().some(a => a.playState === 'running'))")
    page.evaluate("FleetLive.setCovered({covered: false})")
    assert page.evaluate("[...document.querySelectorAll('.pp-plane')].every(e => e.classList.contains('is-parked') && !e.getAnimations().some(a => a.playState === 'running'))")

    # ---- 设置里关掉「发送动画（纸飞机）」：在飞的收起，新发的不起 ----
    page.evaluate("Fleet.setFeatures({...Fleet.state.features, sendPlanes: false})")
    expect(planes).to_have_count(0)
    expect(page.locator('.pp-layer')).to_have_count(0, timeout=4000)
    box.fill('这句不起飞')
    page.locator('#memberSend').click()
    quiet = last_say()
    assert quiet['text'] == '这句不起飞'
    page.wait_for_timeout(400)
    expect(planes).to_have_count(0)
    result(quiet, 'delivered')
    page.evaluate("Fleet.setFeatures({...Fleet.state.features, sendPlanes: true})")

    # ---- 书记用脚本发给成员的话：从书记头像起飞，停在目标那一行旁边；送到就落，追回就被打下来 ----
    def pull(*events):
        SENDS.extend(events)
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        deadline = 240
        while (GIVEN[0] != len(SENDS) or not ASKED) and deadline:      # 等这批交到页面手里
            page.wait_for_timeout(50)
            deadline -= 1
        assert deadline, ASKED[-3:]

    pull()
    assert ASKED and all(a == '' or a.isdigit() for a in ASKED), ASKED[:3]
    rail = page.locator('.rail').bounding_box()
    pull({'id': 'q-s1', 'status': 'delivered', 'to': 'a', 'from': 'secretary', 'source': 'tmux'},
         {'id': 'say-mine', 'status': 'delivered', 'to': 'a', 'from': '', 'source': 'client'})        # 自己发的不重飞
    expect(planes).to_have_count(1)
    expect(page.locator('.pp-bling')).to_have_count(1, timeout=6000)
    expect(planes).to_have_count(0, timeout=4000)

    page.locator('.mrow[data-key="captain"]').click()
    box.fill('请确认收到直达发话')
    page.locator('#memberSend').click()
    direct = last_say()
    assert direct['to'] == 'captain'
    expect(planes).to_have_count(1)
    page.evaluate("id => Fleet.deliveryResult(id, 'delivered', null, 'captain')", direct['id'])
    page.wait_for_function("id => posted.some(m => m.type === 'planeLand' && m.id === id)", arg=direct['id'])
    page.evaluate("id => FleetClient.planeStay(id)", direct['id'])
    expect(planes).to_have_count(0, timeout=4000)
    page.locator('.mrow[data-key="b"]').click()

    # The script's receipt arrives after the original plane has already landed.
    # The secretary's plane in the same batch proves the page consumed the feed.
    pull({'id': direct['id'], 'status': 'delivered', 'to': 'captain', 'from': '', 'source': 'client'},
         {'id': 'q-s2', 'status': 'queued', 'to': 'a', 'from': 'secretary', 'source': 'tmux', 'text': '书记排着的一句'})
    guest = page.locator('.pp-plane[data-phase="queued"]')
    expect(guest).to_have_count(1)
    expect(planes).to_have_count(1)
    assert page.evaluate("id => posted.filter(m => m.type === 'planeLand' && m.id === id).length", direct['id']) == 1
    expect(guest).to_have_attribute('data-grab', 'no')
    page.wait_for_function("(() => { const e = document.querySelector('.pp-plane'); return !!e && e.classList.contains('is-parked') && !e.getAnimations().some(a => a.playState === 'running'); })()")
    spot = page.evaluate("(() => { const m = new DOMMatrix(getComputedStyle(document.querySelector('.pp-plane')).transform); return [m.e, m.f]; })()")
    row = page.locator('.mrow[data-key="a"]').bounding_box()
    assert rail['x'] - 2 <= spot[0] <= rail['x'] + rail['width'] + 2, (spot, rail)                   # 停在左栏里
    assert abs(spot[1] - (row['y'] + row['height'] / 2)) < 140, (spot, row)
    shot('主窗口-书记发的话绕着成员飞')
    asked = page.evaluate("posted.filter(m => m.type === 'recallQueued').length")
    drag_into('.pp-plane .pp-body', '#memberComposer')
    expect(page.locator('.pp-tip')).to_contain_text('这句不是从这里发的，谁发的谁追回')
    assert page.evaluate("posted.filter(m => m.type === 'recallQueued').length") == asked
    page.mouse.move(5, 5)
    pull({'id': 'q-s2', 'status': 'recalled', 'from': 'secretary'})
    expect(page.locator('.pp-missile.is-sam')).to_have_count(1, timeout=4000)
    shot('主窗口-书记追回打防空导弹')
    expect(planes).to_have_count(0, timeout=5000)
    expect(page.locator('.pp-layer')).to_have_count(0, timeout=4000)

    # 排着的那句被对方收走：自己飞进去。这边发的、书记用命令追回的：一样被打下来。
    pull({'id': 'q-s3', 'status': 'queued', 'to': 'a', 'from': 'captain', 'source': 'tmux', 'text': '舰长排着的一句'})
    expect(page.locator('.pp-plane[data-phase="queued"]')).to_have_count(1)
    PAGES['a'].append({'id': 'taken-2', 'role': 'user', 'type': 'text', 'text': '舰长排着的一句'})
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    expect(page.locator('.pp-bling')).to_have_count(1, timeout=12 * 1000)
    expect(planes).to_have_count(0, timeout=4000)
    page.locator('.mrow[data-key="a"]').click()
    box.fill('这句等书记来追回')
    page.locator('#memberSend').click()
    mine = last_say()
    result(mine, 'queued', '观测员甲')
    expect(page.locator('.pp-plane[data-phase="queued"]')).to_have_count(1)
    pull({'id': mine['id'], 'status': 'recalled', 'from': 'secretary'})
    expect(page.locator('.pp-missile.is-sam')).to_have_count(1, timeout=4000)
    expect(planes).to_have_count(0, timeout=5000)

    # ---- 输入框浮在桌面上：飞机画在罩着它的那层透明小窗里；落的时候亮出成员条，交给原生飞进那位成员的头像 ----
    page.evaluate("""() => {
        FleetModules.composerOnDesktop = () => true;
        FleetModules.dockPopup = kind => (window['pop_' + kind] = window.open('', '_blank'));
        const home = window.pop_home = window.open('', '_blank');
        home.document.body.appendChild(home.document.adoptNode(document.getElementById('memberComposer')));
        FleetModules.find = id => document.getElementById(id) || home.document.getElementById(id);      // 页面照样找得到挪走的那块
        window.deskSay = text => {
            const input = pop_home.document.getElementById('memberInput');
            input.value = text;
            input.dispatchEvent(new Event('input', {bubbles: true}));
            pop_home.document.getElementById('memberSend').click();
        };
        window.deskPlanes = () => window.pop_planes ? [...pop_planes.document.querySelectorAll('.pp-plane')].map(e => [e.dataset.phase, e.dataset.grab]) : null;
    }""")
    page.evaluate("deskSay('浮着发、要拽回来的一句')")
    held = last_say()
    assert held['text'] == '浮着发、要拽回来的一句' and held['to'] == 'a', held
    page.wait_for_function("deskPlanes() && deskPlanes().length === 1")
    expect(planes).to_have_count(0)                                       # 主窗口里不画
    result(held, 'queued', '观测员甲')
    page.wait_for_function("JSON.stringify(deskPlanes()) === JSON.stringify([['queued', 'yes']])")
    page.wait_for_function("(() => { const e = pop_planes.document.querySelector('.pp-plane'); return !!e && e.classList.contains('is-parked') && !e.getAnimations().some(a => a.playState === 'running'); })()")
    # 那层小窗平时不接鼠标：原生拿鼠标位置来问，凑到飞机边上才说「接」
    assert page.evaluate("posted.filter(m => m.command === 'dockRail' && 'planes' in m).at(-1).planes") is True
    assert page.evaluate("""() => {
        const m = new DOMMatrix(pop_planes.getComputedStyle(pop_planes.document.querySelector('.pp-plane')).transform);
        return [pop_planes.__planeNear(m.e + 6, m.f - 6), pop_planes.__planeNear(m.e + 160, m.f + 160)];
    }""") == [True, False]
    page.evaluate("""() => {            // 在那层小窗里把飞机拽到中间（输入框的位置）松手
        const el = pop_planes.document.querySelector('.pp-plane'), r = el.getBoundingClientRect();
        const at = (type, x, y) => el.dispatchEvent(new pop_planes.PointerEvent(type, {bubbles: true, pointerId: 9, button: 0, clientX: x, clientY: y}));
        at('pointerdown', r.x, r.y);
        at('pointermove', pop_planes.innerWidth / 2, pop_planes.innerHeight / 2);
        at('pointerup', pop_planes.innerWidth / 2, pop_planes.innerHeight / 2);
    }""")
    page.wait_for_function("id => posted.some(m => m.type === 'recallQueued' && m.id === id)", arg=held['id'])
    page.evaluate("id => FleetClient.recallResult({id, status: 'recalled', text: '浮着发、要拽回来的一句'})", held['id'])
    page.wait_for_function("pop_home.document.getElementById('memberInput').value === '浮着发、要拽回来的一句'")
    page.wait_for_function("deskPlanes().length === 0")
    page.wait_for_function("posted.filter(m => m.command === 'dockRail' && 'planes' in m).at(-1).planes === false")    # 飞机都走了：那层小窗收起

    page.evaluate("deskSay('浮着发、直接送到的一句')")
    gone = last_say()
    page.wait_for_function("deskPlanes().length === 1")
    result(gone, 'delivered')
    page.wait_for_function("id => posted.some(m => m.type === 'planeLand' && m.id === id)", arg=gone['id'])
    asked = page.evaluate("id => posted.find(m => m.type === 'planeLand' && m.id === id)", gone['id'])
    assert asked['view'] == 'composer' and asked['key'] == 'a' and asked['chip']['width'] > 0, asked      # 成员条亮出来了，带着头像的位置
    assert page.evaluate("posted.filter(m => m.command === 'dockRail' && m.membersVisible).length") > 0
    pose = page.evaluate("id => FleetClient.planeLeave(id)", gone['id'])
    assert pose['view'] == 'composer' and pose['width'] == page.evaluate("pop_planes.innerWidth"), pose
    page.wait_for_function("deskPlanes().length === 0")

    # ---- 主窗口藏着不往主窗口飞：浮窗模式下脚本发话在桌面层起飞，落到停靠成员栏头像（折叠组回落舰长） ----
    page.evaluate("FleetLive.setCovered({covered: true})")
    # 把舰长这一组合起，停靠成员条里只露出舰长，不单独露观测员甲
    page.evaluate("FleetClient.dockAction({action: 'toggleGroup', key: 'captain'})")
    page.wait_for_function("pop_members && !pop_members.document.querySelector('.mrow[data-key=\"a\"]')")
    pull({'id': 'q-desk-1', 'status': 'queued', 'to': 'a', 'from': 'secretary', 'source': 'tmux', 'text': '浮窗下脚本发给折叠组舰员'})
    page.wait_for_function("JSON.stringify(deskPlanes()) === JSON.stringify([['queued', 'no']])")
    expect(planes).to_have_count(0)                                       # 主窗口藏着，绝不往主窗口飞
    pull({'id': 'q-desk-1', 'status': 'delivered', 'to': 'a', 'from': 'secretary', 'source': 'tmux'})
    page.wait_for_function("posted.some(m => m.type === 'planeLand' && m.id === 'q-desk-1')")
    desk_land = page.evaluate("posted.find(m => m.type === 'planeLand' && m.id === 'q-desk-1')")
    assert desk_land['view'] == 'composer' and desk_land['key'] == 'a' and desk_land['chip']['width'] > 0, desk_land
    cap_chip = page.evaluate("""() => {
        const av = pop_members.document.querySelector('.mrow[data-key="captain"] .av-wrap').getBoundingClientRect();
        return { x: av.left, y: av.top };
    }""")
    assert abs(desk_land['chip']['x'] - cap_chip['x']) < 2 and abs(desk_land['chip']['y'] - cap_chip['y']) < 2, (desk_land, cap_chip)
    pose_guest = page.evaluate("FleetClient.planeLeave('q-desk-1')")
    assert pose_guest and pose_guest['view'] == 'composer', pose_guest
    page.wait_for_function("deskPlanes().length === 0")

    # ---- 停靠成员栏关着时：不乱飞，落到浮窗输入框中心 ----
    page.evaluate("FleetClient.accessoryVisibility({members: false})")
    before_lands = page.evaluate("posted.filter(m => m.type === 'planeLand').length")
    page.evaluate("deskSay('成员栏关着回落输入框')")
    fallback_msg = last_say()
    page.wait_for_function("deskPlanes().length === 1")
    result(fallback_msg, 'delivered')
    page.wait_for_function("pop_planes.document.querySelectorAll('.pp-bling').length === 1", timeout=5000)
    bling_pos = page.evaluate("""() => {
        const el = pop_planes.document.querySelector('.pp-bling');
        const box = pop_planes.document.querySelector('.pp-float-box').getBoundingClientRect();
        return { x: parseFloat(el.style.left), y: parseFloat(el.style.top), box: { left: box.left, right: box.right, top: box.top, bottom: box.bottom } };
    }""")
    assert bling_pos['box']['left'] <= bling_pos['x'] <= bling_pos['box']['right'], bling_pos
    assert bling_pos['box']['top'] <= bling_pos['y'] <= bling_pos['box']['bottom'], bling_pos
    assert page.evaluate("posted.filter(m => m.type === 'planeLand').length") == before_lands
    page.wait_for_function("deskPlanes().length === 0")
    page.evaluate("FleetClient.accessoryVisibility({members: true})")

    # ---- 贴边收起且主窗口藏着：两边都不飞 ----
    page.evaluate("FleetClient.dockAction({action: 'planeSurface', mode: 'tucked'})")
    pull({'id': 'q-tuck-1', 'status': 'queued', 'to': 'captain', 'from': 'secretary', 'source': 'tmux', 'text': '贴边不飞'})
    page.wait_for_timeout(200)
    expect(planes).to_have_count(0)
    assert page.evaluate("deskPlanes().length") == 0
    page.evaluate("FleetClient.dockAction({action: 'planeSurface', mode: 'composer'})")

    # ---- 输入框起飞点对齐真实发送钮 + 圆图标模式切换 + 收回主窗口释放飞机小窗 ----
    page.evaluate("deskSay('对齐发送钮的一句')")
    aligned_msg = last_say()
    page.wait_for_function("deskPlanes().length === 1")
    gun_check = page.evaluate("""() => {
        const btn = pop_home.document.getElementById('memberSend').getBoundingClientRect();
        const gun = pop_planes.document.querySelector('.pp-float-gun').getBoundingClientRect();
        return {
            btnX: btn.left + btn.width / 2 + 64,
            btnY: btn.top + btn.height / 2 + 64,
            gunX: gun.left + gun.width / 2,
            gunY: gun.top + gun.height / 2,
        };
    }""")
    assert abs(gun_check['gunX'] - gun_check['btnX']) < 3 and abs(gun_check['gunY'] - gun_check['btnY']) < 3, gun_check
    page.evaluate("FleetClient.dockAction({action: 'planeSurface', mode: 'orb'})")
    assert page.evaluate("pop_planes.document.documentElement.classList.contains('is-orb')") is True
    result(aligned_msg, 'delivered')
    page.wait_for_function("id => posted.some(m => m.type === 'planeLand' && m.id === id)", arg=aligned_msg['id'])
    orb_land = page.evaluate("id => posted.find(m => m.type === 'planeLand' && m.id === id)", aligned_msg['id'])
    assert orb_land['view'] == 'composer' and 'chip' not in orb_land, orb_land
    page.evaluate("id => FleetClient.planeLeave(id)", aligned_msg['id'])
    page.wait_for_function("deskPlanes().length === 0")
    page.evaluate("""() => {
        FleetModules.composerOnDesktop = () => false;
        FleetClient.dockDetached(false);
    }""")
    assert page.evaluate("pop_planes.closed") is True

    # ---- 主窗口藏着且无浮窗：脚本发话不往主窗口飞 ----
    pull({'id': 'q-hidden-main', 'status': 'queued', 'to': 'captain', 'from': 'secretary', 'source': 'tmux', 'text': '主窗口藏着不飞'})
    page.wait_for_timeout(200)
    expect(planes).to_have_count(0)

    assert not errors, errors
    context.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--screenshots', type=Path)
    parser.add_argument('--browser', choices=['chromium', 'webkit'], default='chromium')
    args = parser.parse_args()
    with sync_playwright() as runner:
        browser = getattr(runner, args.browser).launch(headless=True)
        for theme in ('light', 'dark'):
            PAGES['a'][:] = PAGES['a'][:1]
            SENDS.clear()
            ASKED.clear()
            GIVEN[0] = 0
            run(browser, args.screenshots, theme)
        browser.close()
    print('PAPER PLANE CLIENT BROWSER PASS')
