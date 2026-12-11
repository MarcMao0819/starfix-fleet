"""Headless check that the merged top bar never stacks its pieces on top of each other.

Widths 2600, 1800, 1354, 1120 and 900, in Chinese and English, on the conversation
page and the chat room page. Fixture A has eight quota meters and an alert.
Fixture B has only a rate spark and the long fleet-status sentence. Fixture C
has two meters and no alert. A second pass opens each narrow width as the
first viewport and never resizes: short-name fixture D, then fixture A.
"""
import argparse
import runpy
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

assets = runpy.run_path(str(Path(__file__).with_name('drafts-browser.py')))
ORIGIN = assets['ORIGIN']
WIDTHS = (2600, 1800, 1354, 1120, 900)
SHOTS = {1354, 1120, 900}
ROSTER = [
    {'key': 'secretary', 'role': 'secretary', 'name': '值班书记'},
    {'key': 'captain', 'role': 'captain', 'main': True, 'name': 'Starfix舰长', 'backend': 'tmux',
     'state': 'working', 'status': '施工中', 'capabilities': ['owner_room']},
]
USAGE = {
    'quota': [
        {'name': 'Claude', 'week': 60, 'short': 40, 'reset': '12-08 09:00'},
        {'name': 'Claude 2', 'week': 60, 'short': 55, 'reset': '12-07 14:00'},
        {'name': 'Codex', 'week': 90, 'short': 20, 'reset': '12-06 08:00'},
        {'name': 'GLM', 'week': 8, 'short': 8, 'reset': '12-09 00:00'},
        {'name': 'MiniMax', 'week': None, 'short': 12, 'reset': '12-09 00:00'},
        {'name': 'opencode', 'week': 8, 'short': 8, 'reset': '12-10 00:00'},
        {'name': 'Cursor', 'week': 36, 'short': 36, 'reset': '12-11 00:00'},
        {'name': 'agy', 'week': 85, 'short': 70, 'reset': '12-12 00:00'},
    ],
    'tokens': {'total': {'all': 1200000}, 'per_min': 7314000, 'spark': [2, 4, 6, 5, 8, 7, 9], 'live': []},
    'quota_alerts': {
        'enabled': True, 'thresholds': {'short': [80, 90, 95], 'week': [85, 95]},
        'active': [
            {'account': 'Codex', 'window': 'week', 'level': 90, 'pct': 90, 'reset': '08:00', 'members': ['captain']},
            {'account': 'agy', 'window': 'week', 'level': 80, 'pct': 85, 'reset': '00:00', 'members': ['captain']},
        ],
        'push': {'mode': 'yield', 'heartbeat_age': 12, 'last_push': None, 'note': ''},
    },
}
ROSTER_B = [
    {'key': 'secretary', 'role': 'secretary', 'name': '值班书记', 'live': 'idle'},
    {'key': 'captain', 'role': 'captain', 'main': True, 'name': '冒烟舰长观测记录员甲乙丙丁', 'backend': 'tmux',
     'capabilities': ['owner_room']},
]
USAGE_B = {
    'quota': [],
    'tokens': {'total': {'all': 0}, 'per_min': 0, 'spark': [1, 2, 1, 2], 'live': []},
}
USAGE_C = {
    'quota': [
        {'name': 'Claude', 'week': 60, 'short': 40, 'reset': '12-08 09:00'},
        {'name': 'Codex', 'week': 20, 'short': 10, 'reset': '12-06 08:00'},
    ],
    'tokens': {'total': {'all': 1000}, 'per_min': 1200, 'spark': [1, 3, 2, 4], 'live': []},
}
CASES = (
    ('A', ROSTER, USAGE),
    ('B', ROSTER_B, USAGE_B),
    ('C', ROSTER, USAGE_C),
)
ROSTER_D = [
    {'key': 'secretary', 'role': 'secretary', 'name': '值班书记', 'live': 'idle'},
    {'key': 'captain', 'role': 'captain', 'main': True, 'name': '冒烟舰长', 'backend': 'tmux',
     'capabilities': ['owner_room']},
]
FIXED = (
    ('D', ROSTER_D, USAGE_B, (900, 1120, 1354)),
    ('A-fixed', ROSTER, USAGE, (900, 1354)),
)

MEASURE = """() => {
  const shown = (el) => {
    if (!el) return false;
    const style = getComputedStyle(el);
    return !el.hidden && style.display !== 'none' && style.visibility !== 'hidden';
  };
  const box = (el) => {
    const r = el.getBoundingClientRect();
    return {x: r.x, y: r.y, w: r.width, h: r.height};
  };
  const bar = document.querySelector('header.commandbar');
  const nodes = [];
  const add = (name, el) => { if (shown(el)) nodes.push({name, ...box(el)}); };
  const pick = [
    ['cmdMemberAvatar', '#cmdMemberAvatar'],
    ['cmdMemberName', '#cmdMemberName'],
    ['cmdMemberState', '#cmdMemberState'],
    ['cmdViewTerminal', '#cmdViewTerminal'],
    ['cmdTerminalWindow', '#cmdTerminalWindow'],
  ];
  for (const [name, sel] of pick) add(name, document.querySelector(sel));
  for (const el of document.querySelectorAll('#cmdMemberTabs .btn')) add(el.textContent, el);
  add('pulse', document.getElementById('pulse'));
  add('usageCluster', document.getElementById('usageCluster'));
  const spark = document.querySelector('#usageCluster .uc-spark-line');
  if (spark) add('spark', spark);
  for (const el of document.querySelector('.command-right').children) {
    if (el.id !== 'usageCluster') add(el.id || el.className, el);
  }
  const inline = document.getElementById('commandMemberInline');
  const name = document.getElementById('cmdMemberName');
  const tabs = [...document.querySelectorAll('#cmdMemberTabs .btn')].map((el) => {
    const r = el.getBoundingClientRect();
    const hit = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
    return {text: el.textContent, ok: Boolean(hit && (hit === el || el.contains(hit))), w: r.width};
  });
  const cluster = document.getElementById('usageCluster');
  const acts = ['cmdViewTerminal', 'cmdTerminalWindow'].flatMap((id) => {
    const el = document.getElementById(id);
    if (!shown(el)) return [];
    const r = el.getBoundingClientRect();
    const hit = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
    return [{id, ok: Boolean(hit && (hit === el || el.contains(hit))), w: r.width}];
  });
  return {
    bar: box(bar),
    nodes,
    nameWidth: name.getBoundingClientRect().width,
    inlineWidth: inline.getBoundingClientRect().width,
    inlineScroll: inline.scrollWidth,
    nameText: name.textContent,
    tabs,
    acts,
    meters: [...cluster.querySelectorAll('.uc-meter')].filter((el) => shown(el) && shown(el.parentElement)).length,
    folded: cluster.classList.contains('is-folded'),
    rateHidden: cluster.classList.contains('is-rate-hidden'),
    sparkHidden: cluster.classList.contains('is-spark-hidden'),
    pulseCollapsed: document.getElementById('pulse').classList.contains('is-collapsed'),
    pulseText: document.getElementById('pulse').textContent,
  };
}"""


def overlaps(a, b):
    return min(a['x'] + a['w'], b['x'] + b['w']) - max(a['x'], b['x']) > 0.5 and \
        min(a['y'] + a['h'], b['y'] + b['h']) - max(a['y'], b['y']) > 0.5


def inside(node, bar):
    return node['x'] >= bar['x'] - 1 and node['y'] >= bar['y'] - 1 and \
        node['x'] + node['w'] <= bar['x'] + bar['w'] + 1 and \
        node['y'] + node['h'] <= bar['y'] + bar['h'] + 1


def run(browser, shots):
    context = browser.new_context(viewport={'width': 1354, 'height': 800}, reduced_motion='reduce')
    context.route('**/*', assets['fixture'])
    context.add_init_script("""window.posted = [];
        window.webkit = {messageHandlers: {fleet: {postMessage(data) { posted.push(data); }}}};""")
    page = context.new_page()
    errors = []
    page.on('pageerror', lambda error: errors.append(str(error)))
    problems = []
    notes = []

    def settle():
        page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")

    for case, roster, usage in CASES:
        page.goto(ORIGIN + '/client.html')
        page.evaluate("""roster => {
            document.getElementById('terminalWindow').hidden = false;
            Fleet.state.boardUrl = location.origin + '/api/board';
            Fleet.setMembers(roster);
            Fleet.receiveBoard({members: roster});
        }""", roster)
        page.evaluate("(usage) => Fleet.receiveUsage(usage)", usage)
        page.locator('.mrow[data-key="captain"]').click()
        expect(page.locator('#commandMemberInline')).to_be_visible()
        expect(page.locator('#cmdMemberTabs .btn')).to_have_count(2)

        for width in WIDTHS:
            page.set_viewport_size({'width': width, 'height': 800})
            for lang in ('zh', 'en'):
                if (page.locator('#langBtn').inner_text() == '中文') != (lang == 'en'):
                    page.locator('#langBtn').click()
                    settle()
                for page_name, label in (('room', '聊天室' if lang == 'zh' else 'Chat Room'),
                                         ('conversation', '对话' if lang == 'zh' else 'Conversation')):
                    pressed = page.locator('#cmdMemberTabs .btn', has_text=label)
                    if pressed.get_attribute('aria-pressed') != 'true':
                        try:
                            pressed.click(timeout=1500)
                        except Exception:
                            page.evaluate("""text => {
                                const el = [...document.querySelectorAll('#cmdMemberTabs .btn')].find(b => b.textContent === text);
                                el.click();
                            }""", label)
                    settle()
                    data = page.evaluate(MEASURE)
                    tag = f'{case} {width} {lang} {page_name}'
                    notes.append(
                        f"{tag} name={data['nameWidth']:.1f} meters={data['meters']} folded={data['folded']} "
                        f"rateHidden={data['rateHidden']} sparkHidden={data['sparkHidden']} "
                        f"pulseCollapsed={data['pulseCollapsed']}")
                    if case == 'B' and width == 2600 and lang == 'zh' and page_name == 'room':
                        marker = '另有'
                        if marker not in data['pulseText']:
                            problems.append(f'{tag} 全队状态不是文字 {data["pulseText"]!r}')
                    if data['nameWidth'] <= 0 or not data['nameText']:
                        problems.append(f'{tag} 成员名宽度 {data["nameWidth"]}')
                    if len(data['tabs']) != 2 or any(not tab['ok'] or tab['w'] <= 0 for tab in data['tabs']):
                        problems.append(f'{tag} 页签点不中 {data["tabs"]}')
                    if page_name == 'conversation':
                        visible = {node['name'] for node in data['nodes']}
                        for needed in ('cmdViewTerminal', 'cmdTerminalWindow'):
                            if needed not in visible:
                                problems.append(f'{tag} 看不见 {needed}')
                        if any(not act['ok'] or act['w'] <= 0 for act in data['acts']):
                            problems.append(f'{tag} 终端按钮点不中 {data["acts"]}')
                    for node in data['nodes']:
                        if not inside(node, data['bar']):
                            problems.append(f'{tag} {node["name"]} 超出顶栏 {node}')
                    for i, left in enumerate(data['nodes']):
                        for right in data['nodes'][i + 1:]:
                            pair = {left['name'], right['name']}
                            if 'spark' in pair and 'usageCluster' in pair:
                                continue
                            if overlaps(left, right):
                                problems.append(
                                    f'{tag} {left["name"]} 压住 {right["name"]} '
                                    f'{left["x"]:.1f},{left["w"]:.1f} / {right["x"]:.1f},{right["w"]:.1f} '
                                    f'inline {data["inlineWidth"]:.1f}/{data["inlineScroll"]:.1f}')
                    if shots and case == 'B' and lang == 'zh' and page_name == 'conversation' and width in SHOTS:
                        shots.mkdir(parents=True, exist_ok=True)
                        page.locator('header.commandbar').screenshot(
                            path=shots / f'b-zh-talk-{width}.png', animations='disabled')

        page.set_viewport_size({'width': 900, 'height': 800})
        settle()
        try:
            page.locator('#usageCluster').click(timeout=1500)
            expect(page.locator('#usagePop')).to_be_visible()
            page.locator('#usageCluster').click(timeout=1500)
            expect(page.locator('#usagePop')).to_be_hidden()
        except Exception as error:
            problems.append(f'{case} 900 点额度簇没有打开详情 ' + str(error).splitlines()[0])

    def click_tab(host, label):
        pressed = host.locator('#cmdMemberTabs .btn', has_text=label)
        if pressed.count() and pressed.get_attribute('aria-pressed') == 'true':
            return
        try:
            pressed.click(timeout=1500)
        except Exception:
            host.evaluate("""text => {
                const el = [...document.querySelectorAll('#cmdMemberTabs .btn')].find(b => b.textContent === text);
                if (el) el.click();
            }""", label)
        host.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")

    def record(data, tag, conversation):
        notes.append(
            f"{tag} name={data['nameWidth']:.1f} meters={data['meters']} folded={data['folded']} "
            f"rateHidden={data['rateHidden']} sparkHidden={data['sparkHidden']} "
            f"pulseCollapsed={data['pulseCollapsed']}")
        if data['nameWidth'] <= 0 or not data['nameText']:
            problems.append(f'{tag} 成员名宽度 {data["nameWidth"]}')
        if len(data['tabs']) != 2 or any(not tab['ok'] or tab['w'] <= 0 for tab in data['tabs']):
            problems.append(f'{tag} 页签点不中 {data["tabs"]}')
        if conversation:
            visible = {node['name'] for node in data['nodes']}
            for needed in ('cmdViewTerminal', 'cmdTerminalWindow'):
                if needed not in visible:
                    problems.append(f'{tag} 看不见 {needed}')
            if any(not act['ok'] or act['w'] <= 0 for act in data['acts']):
                problems.append(f'{tag} 终端按钮点不中 {data["acts"]}')
        for node in data['nodes']:
            if not inside(node, data['bar']):
                problems.append(f'{tag} {node["name"]} 超出顶栏 {node}')
        for i, left in enumerate(data['nodes']):
            for right in data['nodes'][i + 1:]:
                pair = {left['name'], right['name']}
                if 'spark' in pair and 'usageCluster' in pair:
                    continue
                if overlaps(left, right):
                    problems.append(
                        f'{tag} {left["name"]} 压住 {right["name"]} '
                        f'{left["x"]:.1f},{left["w"]:.1f} / {right["x"]:.1f},{right["w"]:.1f} '
                        f'inline {data["inlineWidth"]:.1f}/{data["inlineScroll"]:.1f}')

    for case, roster, usage, widths in FIXED:
        for width in widths:
            fixed = browser.new_context(viewport={'width': width, 'height': 800}, reduced_motion='reduce')
            fixed.route('**/*', assets['fixture'])
            fixed.add_init_script("""window.posted = [];
                window.webkit = {messageHandlers: {fleet: {postMessage(data) { posted.push(data); }}}};""")
            fresh = fixed.new_page()
            fresh.on('pageerror', lambda error: errors.append(str(error)))
            try:
                fresh.goto(ORIGIN + '/client.html')
                fresh.evaluate("""roster => {
                    document.getElementById('terminalWindow').hidden = false;
                    Fleet.state.boardUrl = location.origin + '/api/board';
                    Fleet.setMembers(roster);
                    Fleet.receiveBoard({members: roster});
                }""", roster)
                fresh.evaluate("(usage) => Fleet.receiveUsage(usage)", usage)
                fresh.locator('.mrow[data-key="captain"]').click()
                fresh.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
                click_tab(fresh, '聊天室')
                click_tab(fresh, '对话')
                data = fresh.evaluate(MEASURE)
                record(data, f'{case} {width} zh conversation', True)
                if case == 'D' and '另有' not in data['pulseText']:
                    problems.append(f'{case} {width} 全队状态不是文字 {data["pulseText"]!r}')
                fresh.locator('#langBtn').click()
                fresh.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
                data = fresh.evaluate(MEASURE)
                record(data, f'{case} {width} en conversation', True)
                fresh.locator('.mrow[data-key="secretary"]').click()
                fresh.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
                fresh.locator('.mrow[data-key="captain"]').click()
                fresh.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
                click_tab(fresh, 'Conversation')
                data = fresh.evaluate(MEASURE)
                record(data, f'{case} {width} en back', True)
            finally:
                fixed.close()

    # 视口从一开始就是目标宽度。聊天室页按内容宽度放得下时，全队状态必须展开。
    room_open = """() => {
      const pulse = document.getElementById('pulse');
      const bar = pulse.closest('.commandbar');
      const collapsed = pulse.classList.contains('is-collapsed');
      const tight = pulse.classList.contains('is-tight');
      const shown = (el) => el && !el.hidden && getComputedStyle(el).display !== 'none' && getComputedStyle(el).visibility !== 'hidden';
      const boxes = () => {
        const nodes = [];
        const add = (name, el) => {
          if (!shown(el)) return;
          const r = el.getBoundingClientRect();
          if (r.width <= 0 || r.height <= 0) return;
          nodes.push({name, x: r.x, y: r.y, w: r.width, h: r.height});
        };
        add('pulse', pulse);
        add('name', document.getElementById('cmdMemberName'));
        add('pill', document.getElementById('cmdMemberState'));
        for (const el of document.querySelectorAll('#cmdMemberTabs .btn')) add(el.textContent, el);
        add('usageCluster', document.getElementById('usageCluster'));
        const spark = document.querySelector('#usageCluster .uc-spark-line');
        if (spark) add('spark', spark);
        for (const el of document.querySelector('.command-right').children) {
          if (el.id !== 'usageCluster') add(el.id || el.className, el);
        }
        const br = bar.getBoundingClientRect();
        const inside = (n) => n.x >= br.x - 1 && n.y >= br.y - 1 && n.x + n.w <= br.x + br.width + 1 && n.y + n.h <= br.y + br.height + 1;
        const hit = (a, b) => Math.min(a.x + a.w, b.x + b.w) - Math.max(a.x, b.x) > 0.5
          && Math.min(a.y + a.h, b.y + b.h) - Math.max(a.y, b.y) > 0.5;
        const nodesNow = nodes;
        for (const node of nodesNow) if (!inside(node)) return false;
        for (let i = 0; i < nodesNow.length; i++) {
          for (let j = i + 1; j < nodesNow.length; j++) {
            const pair = new Set([nodesNow[i].name, nodesNow[j].name]);
            if (pair.has('spark') && pair.has('usageCluster')) continue;
            if (hit(nodesNow[i], nodesNow[j])) return false;
          }
        }
        return pulse.getBoundingClientRect().width > 0;
      };
      if (!collapsed) return {collapsed, pw: Math.round(pulse.getBoundingClientRect().width), wouldFit: true};
      pulse.classList.remove('is-collapsed', 'is-tight');
      pulse.style.flexShrink = '0';
      const wouldFit = boxes();
      pulse.style.flexShrink = '';
      pulse.classList.add('is-collapsed');
      if (tight) pulse.classList.add('is-tight');
      return {collapsed, pw: 0, wouldFit};
    }"""

    def assert_room(host, tag):
        data = host.evaluate(MEASURE)
        record(data, tag, False)
        verdict = host.evaluate(room_open)
        notes.append(f"{tag} roomOpen collapsed={verdict['collapsed']} pw={verdict['pw']} wouldFit={verdict['wouldFit']}")
        if verdict['collapsed'] and verdict['wouldFit']:
            problems.append(f"{tag} 放得下却收起")
        if not verdict['collapsed'] and verdict['pw'] <= 0:
            problems.append(f"{tag} 全队状态宽度 {verdict['pw']}")

    for case, roster, usage in (('D', ROSTER_D, USAGE_B), ('B', ROSTER_B, USAGE_B)):
        for width, lang in ((900, 'zh'), (1120, 'en')):
            room = browser.new_context(viewport={'width': width, 'height': 800}, reduced_motion='reduce')
            room.route('**/*', assets['fixture'])
            room.add_init_script("""window.posted = [];
                window.webkit = {messageHandlers: {fleet: {postMessage(data) { posted.push(data); }}}};""")
            room_page = room.new_page()
            room_page.on('pageerror', lambda error: errors.append(str(error)))
            try:
                room_page.goto(ORIGIN + '/client.html')
                room_page.evaluate("""roster => {
                    document.getElementById('terminalWindow').hidden = false;
                    Fleet.state.boardUrl = location.origin + '/api/board';
                    Fleet.setMembers(roster);
                    Fleet.receiveBoard({members: roster});
                }""", roster)
                room_page.evaluate("(usage) => Fleet.receiveUsage(usage)", usage)
                if lang == 'en':
                    room_page.locator('#langBtn').click()
                    room_page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
                room_page.locator('.mrow[data-key="captain"]').click()
                room_page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
                assert_room(room_page, f'{case} {width} {lang} room select')
                room_page.evaluate(
                    "(usage) => Fleet.receiveUsage(usage)",
                    {**usage, 'tokens': {**usage['tokens'], 'per_min': 8, 'spark': [2, 2, 1, 2]}},
                )
                room_page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
                assert_room(room_page, f'{case} {width} {lang} room usage')
                refreshed = [dict(row) for row in roster]
                refreshed[-1]['status'] = '检查中'
                room_page.evaluate("(roster) => Fleet.receiveBoard({members: roster})", refreshed)
                room_page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
                assert_room(room_page, f'{case} {width} {lang} room board')
                talk = '对话' if lang == 'zh' else 'Conversation'
                back = '聊天室' if lang == 'zh' else 'Chat Room'
                click_tab(room_page, talk)
                record(room_page.evaluate(MEASURE), f'{case} {width} {lang} room via-talk', talk == '对话' or lang == 'en')
                click_tab(room_page, back)
                assert_room(room_page, f'{case} {width} {lang} room back')
            finally:
                room.close()

    refresh = browser.new_context(viewport={'width': 2600, 'height': 800}, reduced_motion='reduce')
    refresh.route('**/*', assets['fixture'])
    refresh.add_init_script("""window.posted = [];
        window.webkit = {messageHandlers: {fleet: {postMessage(data) { posted.push(data); }}}};""")
    refresh_page = refresh.new_page()
    refresh_page.on('pageerror', lambda error: errors.append(str(error)))
    try:
        refresh_page.goto(ORIGIN + '/client.html')
        refresh_page.evaluate("""roster => {
            document.getElementById('terminalWindow').hidden = false;
            Fleet.state.boardUrl = location.origin + '/api/board';
            Fleet.setMembers(roster);
            Fleet.receiveBoard({members: roster});
        }""", ROSTER)
        refresh_page.evaluate("(usage) => Fleet.receiveUsage(usage)", USAGE)
        refresh_page.locator('.mrow[data-key="captain"]').click()
        counted = refresh_page.evaluate("""async () => {
            const settle = () => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
            const rate = document.querySelector('#usageCluster .uc-rate strong');
            const pill = document.getElementById('cmdMemberState');
            if (!rate || !pill) return {error: '缺速率或状态胶囊'};
            pill.hidden = false;
            await settle();
            const key = () => window.__topbarWatchKey();
            let last = key();
            let widthChanges = 0;
            const start = window.__topbarFitCount || 0;
            const bump = async (apply) => {
                apply();
                await settle();
                const now = key();
                if (now !== last) widthChanges += 1;
                last = now;
            };
            for (let i = 0; i < 50; i++) await bump(() => { rate.textContent = i % 2 ? '8' : '0'; });
            for (let i = 0; i < 50; i++) await bump(() => { pill.textContent = i % 2 ? '忙着' : '闲着'; });
            return {fits: (window.__topbarFitCount || 0) - start, widthChanges};
        }""")
        notes.append(f"文字刷新 fits={counted['fits']} widthChanges={counted['widthChanges']}")
        if counted.get('error'):
            problems.append('文字刷新 ' + counted['error'])
        elif counted['fits'] > counted['widthChanges']:
            problems.append(f"文字刷新 fitPulse {counted['fits']} 次，宽度只变了 {counted['widthChanges']} 次")
    finally:
        refresh.close()

    assert not errors, errors
    context.close()
    print('\n'.join(notes))
    if problems:
        print('TOPBAR FIT FAIL')
        print('\n'.join(problems))
        raise SystemExit(1)
    print('TOPBAR FIT PASS')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--screenshots', type=Path)
    args = parser.parse_args()
    with sync_playwright() as runner:
        browser = runner.chromium.launch(headless=True)
        try:
            run(browser, args.screenshots)
        finally:
            browser.close()
