"""用无头浏览器检查纸飞机和模块小窗的计算样式。

四种场景各跑一遍固定种子的伪随机状态序列（mulberry32）。
失败信息包含种子和步骤。

  停着的纸飞机只有保管中（holding）时淡入；排队的（queued）飞机停下时立即可见。
模块小窗菜单打开时允许内容越过窗口边缘。
移动按钮只在模块小窗的移动模式下显示。
拼接的小窗在共用边上保持直角。

小窗的样子照 module-layout.js 开小窗时摆的（html.module-document、body.client-page.module-pop[data-module][data-joined]、
body 下一颗 .module-slot、--piece-radius），在主窗页面上临时摆出来量，量完还原。不开「减少动态效果」。
"""
import argparse
import runpy
from pathlib import Path

from playwright.sync_api import sync_playwright

assets = runpy.run_path(str(Path(__file__).with_name('drafts-browser.py')))
ORIGIN = assets['ORIGIN']
STEPS = 400
RNG = """const mulberry32 = seed => { let state = seed >>> 0; return () => {
  state = (state + 0x6D2B79F5) >>> 0; let value = state;
  value = Math.imul(value ^ (value >>> 15), value | 1); value ^= value + Math.imul(value ^ (value >>> 7), value | 61);
  return ((value ^ (value >>> 14)) >>> 0) / 4294967296; }; };
const CORNER_NAMES = ['左上角', '右上角', '右下角', '左下角'];"""

PLANES = """
const random = mulberry32(seed);
const phases = ['holding', 'queued', 'delivered', 'failed', 'shot', 'recalled', 'recalling', 'pending'];
const host = document.createElement('div');
document.body.append(host);
try {
  for (let step = 0; step < steps; step += 1) {
    const phase = phases[Math.floor(random() * phases.length)];
    const plane = document.createElement('div');
    plane.className = 'pp-plane is-parked';
    plane.dataset.phase = phase;
    plane.innerHTML = '<div class="pp-body"><div class="pp-glyph">\\u2708</div></div>';
    host.append(plane);
    const style = getComputedStyle(plane);
    const want = phase === 'holding' ? 'pp-fade' : 'none';
    if (style.animationName !== want)
      return `种子 ${seed} 第 ${step} 步：停着的「${phase}」飞机 animation-name 该是 ${want}，实际是 ${style.animationName}`;
    if (phase !== 'holding' && style.opacity !== '1')
      return `种子 ${seed} 第 ${step} 步：停着的「${phase}」飞机不等动画就该看得见，opacity 实际是 ${style.opacity}`;
    plane.remove();
  }
} finally { host.remove(); }
return null;
"""

MENUS = """
const random = mulberry32(seed);
const body = document.body;
const more = document.getElementById('terminalMore');
const menu = document.getElementById('reportMenu');
if (!more || !menu) return '页面上找不到 #terminalMore／#reportMenu';
const slot = document.createElement('div');
slot.className = 'module-slot';
const wasMore = more.open, wasMenuHidden = menu.hidden, hadRadius = body.style.getPropertyValue('--piece-radius');
let problem = null;
body.classList.add('module-pop');
body.style.setProperty('--piece-radius', '14px');
body.append(slot);
try {
  for (let step = 0; step < steps; step += 1) {
    more.open = random() < 0.5;
    menu.hidden = random() < 0.5;
    const open = more.open || !menu.hidden;
    const where = `种子 ${seed} 第 ${step} 步（\\u22ef 菜单${more.open ? '开' : '关'}、日报菜单${menu.hidden ? '藏' : '露'}）`;
    const wantOverflow = open ? 'visible' : 'hidden';
    const bodyStyle = getComputedStyle(body);
    if (bodyStyle.overflowX !== wantOverflow || bodyStyle.overflowY !== wantOverflow)
      throw { problem: `${where}：小窗的 overflow 该是 ${wantOverflow}，实际是 ${bodyStyle.overflowX} ${bodyStyle.overflowY}` };
    const clipPath = getComputedStyle(slot).clipPath;
    if ((clipPath !== 'none') === open)
      throw { problem: `${where}：.module-slot 的 clip-path 该${open ? '放开' : '裁切'}，实际是 ${clipPath}` };
  }
} catch (error) { if (error && error.problem) problem = error.problem; else throw error; } finally {
  more.open = wasMore; menu.hidden = wasMenuHidden; body.classList.remove('module-pop'); slot.remove();
  if (hadRadius) body.style.setProperty('--piece-radius', hadRadius); else body.style.removeProperty('--piece-radius');
}
return problem;
"""

MOVE = """
const random = mulberry32(seed);
const body = document.body, root = document.documentElement;
const move = document.createElement('button');
move.type = 'button'; move.className = 'btn desktop-move'; move.dataset.accessory = 'move'; move.textContent = '移动';
const wasModule = root.classList.contains('module-document'), wasPop = body.classList.contains('module-pop'), hadModule = body.dataset.module;
let problem = null;
body.append(move);
try {
  for (let step = 0; step < steps; step += 1) {
    const inPop = random() < 0.6, pressed = random() < 0.5, hiddenAttr = random() < 0.15;
    root.classList.toggle('module-document', inPop);
    body.classList.toggle('module-pop', inPop);
    if (inPop) body.dataset.module = 'composer'; else delete body.dataset.module;
    if (pressed) move.setAttribute('aria-pressed', 'true'); else move.removeAttribute('aria-pressed');
    move.hidden = hiddenAttr;
    const want = inPop && pressed && !hiddenAttr;
    const display = getComputedStyle(move).display;
    if ((display === 'none') === want)
      throw { problem: `种子 ${seed} 第 ${step} 步（${inPop ? '输入框小窗' : '主窗'}、移动模式${pressed ? '开' : '关'}${hiddenAttr ? '、带 hidden' : ''}）：`
        + `「移动」按钮该${want ? '显示' : '不显示'}，display 实际是 ${display}` };
  }
} catch (error) { if (error && error.problem) problem = error.problem; else throw error; } finally {
  root.classList.toggle('module-document', wasModule); body.classList.toggle('module-pop', wasPop);
  if (hadModule === undefined) delete body.dataset.module; else body.dataset.module = hadModule;
  move.remove();
}
return problem;
"""

JOINED = """
const random = mulberry32(seed);
const body = document.body;
const pulse = document.getElementById('pulse');
if (!pulse) return '页面上找不到 #pulse';
const sides = ['top', 'right', 'bottom', 'left'];
const corners = el => { const style = getComputedStyle(el); return [style.borderTopLeftRadius, style.borderTopRightRadius,
  style.borderBottomRightRadius, style.borderBottomLeftRadius]; };
const buttons = [0, 1, 2].map(index => { const button = document.createElement('button'); button.type = 'button'; button.textContent = `成员${index}`; return button; });
const slot = document.createElement('div');
slot.className = 'module-slot';
const hadJoined = body.getAttribute('data-joined'), wasPop = body.classList.contains('module-pop'), hadRadius = body.style.getPropertyValue('--piece-radius');
const notes = [];
let problem = null;
body.classList.add('module-pop');
body.style.setProperty('--piece-radius', '14px');
pulse.append(...buttons);
body.append(slot);
try {
  body.setAttribute('data-joined', '');
  const baseButtons = buttons.map(corners), baseSlot = corners(slot);
  if (baseButtons.some(base => base[0] === '0px')) throw { problem: '量之前的检查没过：状态条的按钮平时左上角就是直角，这条性质量不出东西' };
  if (baseSlot.every(radius => radius === '0px')) notes.push('.module-slot 平时四个角都是直角，拼接的直角只在状态条按钮上量');
  for (let step = 0; step < steps; step += 1) {
    const tokens = sides.filter(() => random() < 0.4);
    if (random() < 0.15) { body.removeAttribute('data-joined'); tokens.length = 0; } else body.setAttribute('data-joined', tokens.join(' '));
    const has = side => tokens.includes(side);
    const where = `种子 ${seed} 第 ${step} 步（拼在${tokens.length ? tokens.join('、') : '哪边都不拼'}）`;
    buttons.forEach((button, index) => {
      const first = index === 0, last = index === buttons.length - 1;
      const square = [has('top') || (first && has('left')), has('top') || (last && has('right')),
                      has('bottom') || (last && has('right')), has('bottom') || (first && has('left'))];
      corners(button).forEach((radius, corner) => {
        if (square[corner] ? radius !== '0px' : radius !== baseButtons[index][corner])
          throw { problem: `${where}：状态条第 ${index + 1} 颗按钮的${CORNER_NAMES[corner]}该${square[corner] ? '是直角' : `照旧 ${baseButtons[index][corner]}`}，实际是 ${radius}` };
      });
    });
    const slotSquare = [has('top') || has('left'), has('top') || has('right'), has('bottom') || has('right'), has('bottom') || has('left')];
    corners(slot).forEach((radius, corner) => {
      const measurable = slotSquare[corner] || baseSlot[corner] !== '0px';
      if (measurable && (slotSquare[corner] ? radius !== '0px' : radius !== baseSlot[corner]))
        throw { problem: `${where}：.module-slot 的${CORNER_NAMES[corner]}该${slotSquare[corner] ? '是直角' : `照旧 ${baseSlot[corner]}`}，实际是 ${radius}` };
    });
  }
} catch (error) { if (error && error.problem) problem = error.problem; else throw error; } finally {
  if (hadJoined === null) body.removeAttribute('data-joined'); else body.setAttribute('data-joined', hadJoined);
  body.classList.toggle('module-pop', wasPop); buttons.forEach(button => button.remove()); slot.remove();
  if (hadRadius) body.style.setProperty('--piece-radius', hadRadius); else body.style.removeProperty('--piece-radius');
}
return { problem, notes };
"""

CHECKS = [
    ('停着的纸飞机', PLANES, 41001),
    ('小窗下拉开着不裁切', MENUS, 41002),
    ('「移动」只在移动模式显示', MOVE, 41003),
    ('拼接小窗的直角', JOINED, 41004),
]


def run(browser):
    context = browser.new_context(viewport={'width': 1280, 'height': 800})
    context.route('**/*', assets['fixture'])
    context.add_init_script("""window.posted = [];
        window.webkit = {messageHandlers: {fleet: {postMessage(data) { posted.push(data); }}}};""")
    errors = []
    context.on('page', lambda opened: opened.on('pageerror', lambda error: errors.append(str(error))))
    page = context.new_page()
    page.on('pageerror', lambda error: errors.append(str(error)))
    page.goto(ORIGIN + '/client.html')
    for title, code, seed in CHECKS:
        result = page.evaluate(f'([seed, steps]) => {{ {RNG} {code} }}', [seed, STEPS])
        problem = result['problem'] if isinstance(result, dict) else result
        assert problem is None, f'{title}：{problem}'
        if isinstance(result, dict):
            for note in result['notes']:
                print(f'NOTE {title}：{note}')
        print(f'OK {title}（{STEPS} 步，种子 {seed}）')
    assert not errors, errors
    context.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--browser', choices=['chromium', 'webkit'], default='chromium')
    args = parser.parse_args()
    with sync_playwright() as runner:
        browser = getattr(runner, args.browser).launch(headless=True)
        run(browser)
        browser.close()
    print('CSS FIXES BROWSER PASS')
