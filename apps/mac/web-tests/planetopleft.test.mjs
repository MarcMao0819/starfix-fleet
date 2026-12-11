import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import test from 'node:test';
import { runInNewContext } from 'node:vm';

import memberChat from '../Sources/FleetApp/Resources/web/member-chat.js';
import paperPlane from '../Sources/FleetApp/Resources/web/paper-plane.js';

// 成员行在左栏合着的格子里时头像量出来是 {0,0,0,0}，纸飞机拿它当圈心就钉死在窗口左上角。
// 这里两头都测：主窗口对接层（paper-plane-client.js）不许把藏起来的元素交给画面；画面层（paper-plane.js）自己也要兜底。

const WEB = new URL('../Sources/FleetApp/Resources/web/', import.meta.url);
const source = await readFile(new URL('paper-plane-client.js', WEB), 'utf8');
const area = (el) => { const r = el.getBoundingClientRect(); return r.width * r.height; };

// ---------- 假网页，够 paper-plane-client.js 用 ----------
// hidden = display:none（没框、offsetHeight 0、量出来 {0,0,0,0}）；宽 0 的元素有框、offsetHeight 照旧，老版 shown() 把它当看得见。
function makeEl(doc, rect) {
  const classes = new Set();
  const listeners = new Map();
  const node = {
    tagName: 'DIV', ownerDocument: doc, isConnected: true, hidden: false,
    dataset: {}, style: { cssText: '' }, className: '', children: [],
    _rect: rect || { left: 10, top: 10, width: 40, height: 28 },
    classList: {
      add: (...xs) => xs.forEach((x) => classes.add(x)),
      remove: (...xs) => xs.forEach((x) => classes.delete(x)),
      toggle(x, on) {
        if (on === undefined) { if (classes.has(x)) classes.delete(x); else classes.add(x); }
        else if (on) classes.add(x); else classes.delete(x);
      },
      contains: (x) => classes.has(x),
    },
    addEventListener(type, fn) { if (!listeners.has(type)) listeners.set(type, new Set()); listeners.get(type).add(fn); },
    removeEventListener(type, fn) { listeners.get(type)?.delete(fn); },
    get offsetHeight() { return node.hidden ? 0 : node._rect.height; },
    getBoundingClientRect() {
      if (node.hidden) return { left: 0, top: 0, width: 0, height: 0, right: 0, bottom: 0 };
      const { left, top, width, height } = node._rect;
      return { left, top, width, height, right: left + width, bottom: top + height };
    },
    getClientRects() { return node.hidden ? [] : [node.getBoundingClientRect()]; },
    querySelector(sel) {
      if (sel === '.av-wrap') return node._avatar || null;
      if (sel === '.send-btn') return node._sendBtn || null;
      return null;
    },
    closest(sel) {
      if (sel === '.composer') return node._composer || null;
      if (sel === '.cap-cell') return node._cell || null;
      return null;
    },
  };
  return node;
}

function makeCell(doc, lead, parent) {
  const cell = makeEl(doc, { left: 0, top: 0, width: 180, height: 300 });
  cell._lead = lead;
  cell._parent = parent || null;
  cell.querySelector = (sel) => (sel === '.mrow' ? cell._lead : null);
  cell.parentElement = { closest: (sel) => (sel === '.cap-cell' ? cell._parent : null) };
  return cell;
}

// 左栏：大舰长 cap 一格（合着），里面舰员 crew-a、没写 captain 的 crew-c、副舰长 dep；dep 自己一格（套在 cap 格子里，也合着），里面舰员 crew-b。书记 sec 单独一行。
async function clientHarness() {
  const mainDoc = { hidden: false, documentElement: { style: {} }, _sends: {}, querySelector(sel) { return this._sends[sel] || null; } };
  const rows = {}, avs = {};
  const make = (key, rect) => {
    const row = makeEl(mainDoc, rect || { left: 0, top: 80, width: 180, height: 32 });
    row.dataset.key = key;
    row._avatar = makeEl(mainDoc, { left: 8, top: 84, width: 22, height: 22 });
    rows[key] = row; avs[key] = row._avatar;
    return row;
  };
  make('cap', { left: 0, top: 60, width: 180, height: 32 });
  make('crew-a'); make('crew-c'); make('dep'); make('crew-b'); make('sec', { left: 0, top: 10, width: 180, height: 32 });
  const cellA = makeCell(mainDoc, rows.cap);
  const cellB = makeCell(mainDoc, rows.dep, cellA);
  for (const key of ['cap', 'crew-a', 'crew-c', 'dep']) rows[key]._cell = cellA;
  rows['crew-b']._cell = cellB;
  for (const key of ['crew-a', 'crew-c', 'dep', 'crew-b']) { rows[key].hidden = true; avs[key].hidden = true; }
  const rail = makeEl(mainDoc, { left: 0, top: 0, width: 180, height: 600 });
  const members = {
    cap: { key: 'cap', captain: '' }, 'crew-a': { key: 'crew-a', captain: 'cap' },
    dep: { key: 'dep', captain: 'cap' }, 'crew-b': { key: 'crew-b', captain: 'dep' }, 'crew-c': { key: 'crew-c', captain: '' },
    sec: { key: 'sec', captain: '' },
  };
  const reveals = [], releases = [], launches = [], shots = [];
  // 桌面浮窗关着，connect() 只建主窗口这一个引擎；记下来好取它身上的钩子（target 等）。
  let mainEngine = null;
  const engine = (opts) => {
    mainEngine = {
      opts,
      launch(id, info) { launches.push({ id, info }); return true; },
      status() {}, observe() {}, refresh() {}, setCovered() {}, clear() {}, has: () => false, recalling: () => false,
      near: () => false, stats: () => ({ planes: 0 }), leave: () => null,
      shootDown(id, info) { shots.push({ id, info }); },
    };
    return mainEngine;
  };
  const win = {
    document: mainDoc,
    MemberChat: memberChat,
    requestAnimationFrame: (fn) => { fn(); return 1; },
    MutationObserver: class { observe() {} disconnect() {} },
    PaperPlane: { create: engine, recallRule: () => ({ ok: true, reason: '' }) },
    FleetModules: { composerOnDesktop: () => false },
  };
  runInNewContext(source, { window: win, setTimeout, clearTimeout });
  const client = win.PlaneClient.connect({
    features: () => ({ sendPlanes: true, planeDuels: true }),
    reduced: () => false, label: (s) => s,
    member: (key) => members[key],
    row: (key) => rows[key] || null,
    reveal: (row) => { reveals.push(row); return () => releases.push(row); },
    post: () => true, recalled() {}, name: (key) => key, cursor: () => '', secretary: () => 'sec',
    rail,
  });
  const memberSend = makeEl(mainDoc, { left: 700, top: 620, width: 28, height: 28 });
  const saySend = makeEl(mainDoc, { left: 700, top: 620, width: 28, height: 28 });
  mainDoc._sends['#memberComposer .send-btn'] = memberSend;
  mainDoc._sends['#sayComposer .send-btn'] = saySend;
  return { client, main: mainEngine, mainDoc, rows, avs, rail, members, reveals, releases, launches, shots, memberSend, saySend };
}

// ---------- 假页面，够 paper-plane.js 自己跑：时间由 tick 推，有限动画下一个微任务结束，绕飞不结束 ----------
function makePage() {
  let clock = 0, seq = 0;
  const timers = new Map();
  const doc = { hidden: false, addEventListener() {}, removeEventListener() {} };
  const win = {
    innerWidth: 1200, innerHeight: 800,
    performance: { now: () => clock },
    setTimeout(fn, ms) { seq += 1; timers.set(seq, { fn, at: clock + (ms || 0) }); return seq; },
    clearTimeout(id) { timers.delete(id); },
    matchMedia: (query) => ({ matches: false, media: query, addEventListener() {}, removeEventListener() {} }),
    getComputedStyle: () => ({ borderTopLeftRadius: '12px' }),
    ResizeObserver: class { observe() {} disconnect() {} },
    addEventListener() {}, removeEventListener() {},
  };
  doc.defaultView = win;
  const zero = { left: 0, top: 0, width: 0, height: 0, right: 0, bottom: 0 };
  function makeEl(tag, rect) {
    const classes = new Set();
    const listeners = new Map();
    const transforms = [], anims = [];
    const node = {
      tagName: String(tag).toUpperCase(), ownerDocument: doc, parentNode: null, children: [],
      dataset: {}, hidden: false, anims, transforms,
      style: { setProperty() {} },
      _rect: rect || { left: 0, top: 0, width: 0, height: 0 },
      get className() { return [...classes].join(' '); },
      set className(value) { classes.clear(); String(value).split(/\s+/).filter(Boolean).forEach((name) => classes.add(name)); },
      classList: {
        add: (...names) => names.forEach((name) => classes.add(name)),
        remove: (...names) => names.forEach((name) => classes.delete(name)),
        contains: (name) => classes.has(name),
      },
      get isConnected() { for (let n = this; n; n = n.parentNode) if (n === doc.body) return true; return false; },
      get offsetWidth() { return this.hidden ? 0 : this._rect.width; },
      get offsetHeight() { return this.hidden ? 0 : this._rect.height; },
      getBoundingClientRect() {
        if (this.hidden) return { ...zero };
        const { left, top, width, height } = this._rect;
        return { left, top, width, height, right: left + width, bottom: top + height };
      },
      appendChild(child) { child.parentNode = this; this.children.push(child); return child; },
      append(...nodes) { nodes.forEach((node) => this.appendChild(node)); },
      replaceChildren(...nodes) {
        for (const child of this.children) child.parentNode = null;
        this.children = [];
        nodes.forEach((node) => this.appendChild(node));
      },
      remove() {
        if (!this.parentNode) return;
        this.parentNode.children = this.parentNode.children.filter((child) => child !== this);
        this.parentNode = null;
      },
      setAttribute(name, value) { if (name === 'class') this.className = value; else this[name] = String(value); },
      addEventListener(type, fn) { if (!listeners.has(type)) listeners.set(type, new Set()); listeners.get(type).add(fn); },
      removeEventListener(type, fn) { listeners.get(type)?.delete(fn); },
      animate(keys, options) {
        anims.push(keys);
        const anim = {
          playState: 'running',
          effect: { getComputedTiming: () => ({ progress: 0 }) },
          cancel() { this.playState = 'idle'; if (this.oncancel) this.oncancel(); },
          finish() { this.playState = 'finished'; if (this.onfinish) this.onfinish(); },
        };
        if (!options || options.iterations !== Infinity) queueMicrotask(() => { if (anim.playState === 'running') anim.finish(); });
        return anim;
      },
      setPointerCapture() {},
    };
    Object.defineProperty(node.style, 'transform', {
      set(value) { transforms.push(String(value)); },
      get() { return transforms.at(-1) || ''; },
    });
    return node;
  }
  doc.body = makeEl('body');
  doc.createElement = (tag, rect) => makeEl(tag, rect);
  doc.createElementNS = (_ns, tag) => makeEl(tag);
  const tick = (ms) => {
    clock += ms;
    for (const [id, timer] of [...timers].sort((a, b) => a[1].at - b[1].at)) {
      if (timer.at <= clock && timers.has(id)) { timers.delete(id); timer.fn(); }
    }
  };
  const flush = () => new Promise((resolve) => setImmediate(resolve));
  const layer = () => doc.body.children.find((child) => child.classList.contains('pp-layer')) || null;
  const byClass = (name) => (layer() ? layer().children.find((child) => child.classList.contains(name)) || null : null);
  const plane = (id) => (layer() ? layer().children.find((child) => child.dataset.id === id) || null : null);
  // 这架飞机去过哪些点：每一次写 transform、每一段动画的每一帧。
  const visited = (el) => [...el.transforms, ...el.anims.flat().map((key) => key.transform)].flatMap((text) => {
    const m = /^translate\(([-\d.]+)px, ([-\d.]+)px\)/.exec(text || '');
    return m ? [{ x: Number(m[1]), y: Number(m[2]) }] : [];
  });
  // 第一段动画（起飞）的第一帧。
  const firstFrame = (el) => {
    const m = /^translate\(([-\d.]+)px, ([-\d.]+)px\)/.exec(el.anims[0]?.[0]?.transform || '');
    return m ? { x: Number(m[1]), y: Number(m[2]) } : null;
  };
  const atOrigin = (el) => visited(el).filter((p) => Math.hypot(p.x, p.y) < 40);
  return { doc, win, tick, flush, layer, plane, byClass, visited, firstFrame, atOrigin };
}

function rig(page, extra = {}) {
  const anchor = page.doc.createElement('div', { left: 400, top: 600, width: 400, height: 60 });
  const sendBtn = page.doc.createElement('button', { left: 760, top: 620, width: 28, height: 28 });
  const input = page.doc.createElement('textarea', { left: 404, top: 604, width: 392, height: 52 });
  page.doc.body.append(anchor, sendBtn, input);
  const log = { landed: [], failed: [] };
  const planes = paperPlane.create({
    document: page.doc,
    settings: () => ({ planes: true, missiles: true }),
    reduced: () => false,
    random: () => 0,
    name: (key) => key,
    onLanded: (plane) => log.landed.push(plane.id),
    onFailed: (plane) => log.failed.push(plane.id),
    ...extra,
  });
  return { planes, anchor, sendBtn, input, log };
}

// =====================================================================
// 一、主窗口左栏的落点 target(key)
// =====================================================================

test('左栏：成员行在合着的格子里（display:none）→ 落点退回看得见的舰长头像，不是 {0,0,0,0}', async () => {
  const h = await clientHarness();
  const target = h.main.opts.target('crew-a');
  assert.ok(target && target.el, '合着的格子里的成员也得有落点');
  assert.ok(area(target.el) > 0, `落点得有面积：藏起来的头像量出来是 ${JSON.stringify(target.el.getBoundingClientRect())}，飞机会钉到窗口左上角`);
  assert.equal(target.el, h.avs.cap, '落点退回所在格子的舰长头像');
});

test('左栏：成员头像零宽但有框（老版 shown() 当它看得见）→ 同样退回舰长头像', async () => {
  const h = await clientHarness();
  h.avs['crew-a'].hidden = false;
  h.avs['crew-a']._rect = { left: 8, top: 84, width: 0, height: 22 };
  const target = h.main.opts.target('crew-a');
  assert.ok(target && area(target.el) > 0, `零尺寸的头像不能当落点：${JSON.stringify(target.el?.getBoundingClientRect())}`);
  assert.equal(target.el, h.avs.cap);
});

test('左栏：舰员套在合着的副舰长格子里 → 沿 captain 往上退回看得见的大舰长头像', async () => {
  const h = await clientHarness();
  const target = h.main.opts.target('crew-b');
  assert.ok(target && target.el === h.avs.cap, `要沿 captain 退到 cap 的头像，拿到的是 ${target && target.el === h.avs['crew-b'] ? '藏起来的 crew-b 头像' : '别的'}`);
  assert.ok(area(target.el) > 0);
});

test('左栏：名册里没写 captain 的舰员 → 退回所在格子领头那一行的头像', async () => {
  const h = await clientHarness();
  const target = h.main.opts.target('crew-c');
  assert.ok(target && target.el === h.avs.cap, '没写 captain 就看格子领头那一行');
});

test('左栏：舰长那一行也藏起来 → 退回看得见的发送钮；全藏 → null；左栏本身藏起来也走发送钮', async () => {
  const h = await clientHarness();
  h.rows.cap.hidden = true; h.avs.cap.hidden = true;
  let target = h.main.opts.target('crew-a');
  assert.ok(target && target.el === h.memberSend, '舰长也看不见就退回主窗口输入框发送钮');
  h.mainDoc._sends = {};
  assert.equal(h.main.opts.target('crew-a'), null, '什么都不看得见就不飞，给 null');
  h.rows.cap.hidden = false; h.avs.cap.hidden = false;
  h.mainDoc._sends['#memberComposer .send-btn'] = h.memberSend;
  h.rail.hidden = true;
  assert.equal(h.main.opts.target('crew-a').el, h.memberSend, '左栏整个藏起来：照旧退回发送钮');
});

test('左栏：成员行看得见 → 照旧落它自己的头像；退落的落点照样拉开它那一格、落地后合回去', async () => {
  const h = await clientHarness();
  assert.equal(h.main.opts.target('sec').el, h.avs.sec, '看得见的成员照旧落自己的头像');
  const target = h.main.opts.target('crew-a');
  assert.equal(target.el, h.avs.cap);
  target.reveal();
  assert.deepEqual(h.reveals, [h.rows['crew-a']], '拉开的是收话人自己那一格（拿它原来那一行去拉）');
  target.release();
  assert.deepEqual(h.releases, [h.rows['crew-a']]);
  assert.equal(h.main.opts.target('nobody')?.el, h.memberSend, '名册里没有的人照旧退回发送钮（既有行为）');
});

// =====================================================================
// 二、起飞源头：别人发话的 from 头像、绕着谁飞、输入框起飞
// =====================================================================

test('起飞源头：折叠组里的成员发话 → 起飞点退回看得见的上级头像，不拿藏起来的头像', async () => {
  const h = await clientHarness();
  h.client.feed({ after: '1', events: [{ id: 'g1', from: 'crew-a', to: 'sec', source: 'send3', status: 'queued', text: '脚本发的' }] });
  const info = h.launches[0]?.info;
  assert.ok(info, '要起飞');
  assert.ok(info.from && area(info.from) > 0, `起飞点得有面积：${info?.from && JSON.stringify(info.from.getBoundingClientRect())}`);
  assert.equal(info.from, h.avs.cap, '退回看得见的舰长头像');
  assert.notEqual(info.from, h.avs['crew-a']);
});

test('起飞源头：发话人头像零宽但有框（老版 shown() 当它看得见）→ 不拿它当起飞点', async () => {
  const h = await clientHarness();
  h.avs['crew-a'].hidden = false;
  h.avs['crew-a']._rect = { left: 8, top: 84, width: 0, height: 22 };
  h.client.feed({ after: '1', events: [{ id: 'g1', from: 'crew-a', to: 'sec', source: 'send3', status: 'queued', text: '脚本发的' }] });
  const info = h.launches[0]?.info;
  assert.ok(info && info.from && area(info.from) > 0, `起飞点不能是零尺寸头像：${info?.from && JSON.stringify(info.from.getBoundingClientRect())}`);
});

test('起飞源头：套在合着的副舰长格子里的舰员发话 → 沿 captain 退到看得见的大舰长头像', async () => {
  const h = await clientHarness();
  h.client.feed({ after: '1', events: [{ id: 'g1', from: 'crew-b', to: 'sec', source: 'send3', status: 'queued', text: '脚本发的' }] });
  assert.equal(h.launches[0].info.from, h.avs.cap);
});

test('起飞源头：收话人在合着的格子里 → 绕着看得见的那一行飞；套在合着的副格子里的也要起飞', async () => {
  const h = await clientHarness();
  h.client.feed({ after: '1', events: [{ id: 'g1', from: 'sec', to: 'crew-a', source: 'send3', status: 'queued', text: '脚本发的' }] });
  const first = h.launches[0]?.info;
  assert.ok(first && area(first.anchor) > 0, `圈心得有面积：${first && JSON.stringify(first.anchor.getBoundingClientRect())}`);
  assert.equal(first.anchor, h.rows.cap, '绕着舰长那一行飞');
  h.client.feed({ after: '2', events: [{ id: 'g2', from: 'sec', to: 'crew-b', source: 'send3', status: 'queued', text: '再发一句' }] });
  const second = h.launches[1]?.info;
  assert.ok(second, '套在合着的副格子里的舰员也要能起飞');
  assert.ok(area(second.anchor) > 0, `圈心得有面积：${JSON.stringify(second.anchor.getBoundingClientRect())}`);
});

test('起飞源头：主窗口输入框藏起来 → 不起飞，不把 {0,0,0,0} 当圈心；发送钮藏起来 → 不拿它当起飞点', async () => {
  const h = await clientHarness();
  const composer = makeEl(h.mainDoc, { left: 300, top: 600, width: 500, height: 60 });
  const sendBtn = makeEl(h.mainDoc, { left: 760, top: 620, width: 28, height: 28 });
  composer._sendBtn = sendBtn;
  const input = makeEl(h.mainDoc);
  input._composer = composer;
  composer.hidden = true;
  h.client.sent('s1', 'sec', '自己发的', input, () => {});
  assert.equal(h.launches.length, 0, `输入框藏起来就不该起飞，却起飞了 ${h.launches.length} 架，圈心量出来 ${JSON.stringify(h.launches[0]?.info.anchor.getBoundingClientRect())}`);
  composer.hidden = false; sendBtn.hidden = true;
  h.client.sent('s2', 'sec', '自己发的', input, () => {});
  assert.equal(h.launches.length, 1, '输入框看得见就起飞');
  assert.equal(h.launches[0].info.anchor, composer);
  assert.ok(!h.launches[0].info.from || area(h.launches[0].info.from) > 0, '发送钮藏起来就不拿它当起飞点');
});

// =====================================================================
// 三、画面层自己兜底：脱 DOM / {0,0,0,0} 的锚点
// =====================================================================

test('画面层：圈心是 {0,0,0,0} 或脱了 DOM → 不画飞机、不抛异常；以后照常送达、调 onLanded、清干净', async () => {
  for (const make of [
    (page) => page.doc.createElement('div'),                                                   // 脱 DOM
    (page) => { const el = page.doc.createElement('div', { left: 0, top: 0, width: 0, height: 0 }); page.doc.body.append(el); return el; },  // 零尺寸
    (page) => { const el = page.doc.createElement('div', { left: 400, top: 600, width: 400, height: 60 }); page.doc.body.append(el); el.hidden = true; return el; },  // display:none
  ]) {
    const page = makePage();
    const r = rig(page);
    const dead = make(page);
    assert.equal(r.planes.launch('p1', { anchor: dead, from: r.sendBtn, home: r.input, to: 'crew-a', text: '一句话', cursor: '' }), true, '不许抛异常');
    r.planes.status('p1', 'queued');
    await page.flush(); await page.flush();
    assert.equal(page.plane('p1'), null, `圈心量出来是 ${JSON.stringify(dead.getBoundingClientRect())}：不许画出来钉在 (0,0)`);
    assert.deepEqual([r.planes.stats().shown, r.planes.stats().planes], [0, 1], '没画，但名册里还记着这架');
    await r.planes.land('p1');
    assert.deepEqual(r.log.landed, ['p1'], '跳过飞行的也要调 onLanded');
    assert.equal(r.planes.has('p1'), false, '落地后从名册收走');
    page.tick(0); await page.flush();
    assert.deepEqual([r.planes.stats().planes, r.planes.stats().shown, r.planes.stats().layer, r.planes.stats().timers], [0, 0, false, 0], '清干净：没图层、没计时器');
  }
});

test('画面层：圈心先是看得见的，飞着飞着折成 {0,0,0,0}（refresh 重算）→ 飞机留在原处，不跳到 (0,0)', async () => {
  const page = makePage();
  const r = rig(page);
  r.planes.launch('p1', { anchor: r.anchor, from: r.sendBtn, home: r.input, to: 'crew-a', text: '一句话', cursor: '' });
  r.planes.status('p1', 'queued');
  await page.flush(); await page.flush();
  const el = page.plane('p1');
  assert.ok(el, '画出来了');
  assert.equal(page.atOrigin(el).length, 0, '看得见的圈心：飞机不该路过 (0,0)');
  const before = el.style.transform;
  r.anchor.hidden = true;
  r.planes.refresh();
  assert.equal(el.style.transform, before, `圈心折起来以后重算航线，飞机被挪到了 ${el.style.transform}`);
  assert.equal(page.atOrigin(el).length, 0, '圈心折起来以后飞机也不许钉到 (0,0)');
});

test('画面层：起飞点（发送钮）藏起来 → 从输入框本身起飞，不从 (0,0) 出发', async () => {
  const page = makePage();
  const r = rig(page);
  r.sendBtn.hidden = true;
  r.planes.launch('p1', { anchor: r.anchor, from: r.sendBtn, home: r.input, to: 'crew-a', text: '一句话', cursor: '' });
  await page.flush(); await page.flush();
  const el = page.plane('p1');
  assert.ok(el, '画出来了');
  assert.equal(page.atOrigin(el).length, 0, `起飞动画经过了 ${JSON.stringify(page.atOrigin(el)[0])}`);
  const first = page.firstFrame(el);
  assert.ok(Math.abs(first.x - 600) < 2 && Math.abs(first.y - 630) < 2, `从输入框中心 (600,630) 起飞，实际第一帧 ${JSON.stringify(first)}`);
});

test('画面层：失败掉头飞回的文本框藏起来 → 飞回输入框，不往 (0,0) 飞', async () => {
  const page = makePage();
  const r = rig(page);
  const home = page.doc.createElement('textarea', { left: 404, top: 604, width: 392, height: 52 });
  page.doc.body.append(home);
  home.hidden = true;
  r.planes.launch('p1', { anchor: r.anchor, from: r.sendBtn, home, to: 'crew-a', text: '一句话', cursor: '' });
  r.planes.status('p1', 'queued');
  await page.flush(); await page.flush();
  const el = page.plane('p1');
  r.planes.status('p1', 'failed');
  await page.flush(); await page.flush();
  assert.equal(page.atOrigin(el).length, 0, `掉头飞回经过了 ${JSON.stringify(page.atOrigin(el)[0])}`);
  const last = page.visited(el).at(-1);
  assert.ok(Math.abs(last.x - 600) < 2 && Math.abs(last.y - 630) < 2, `文本框藏起来就飞回输入框中心 (600,630)，实际 ${JSON.stringify(last)}`);
  assert.deepEqual(r.log.failed, ['p1']);
  assert.equal(r.planes.has('p1'), false);
});

test('画面层：送达落点藏起来 → 不乱飞、照样收掉、调 onLanded', async () => {
  const page = makePage();
  const hiddenTarget = page.doc.createElement('div', { left: 100, top: 100, width: 22, height: 22 });
  page.doc.body.append(hiddenTarget); hiddenTarget.hidden = true;
  const landing = rig(page, { target: () => ({ el: hiddenTarget }) });
  landing.planes.launch('p2', { anchor: landing.anchor, from: landing.sendBtn, home: landing.input, to: 'crew-a', text: '另一句', cursor: '' });
  landing.planes.status('p2', 'queued');
  await page.flush(); await page.flush();
  const el2 = page.plane('p2');
  await landing.planes.land('p2');
  assert.equal(page.atOrigin(el2).length, 0, `落点藏起来了还飞经过了 ${JSON.stringify(page.atOrigin(el2)[0])}`);
  assert.deepEqual(landing.log.landed, ['p2']);
  assert.equal(landing.planes.has('p2'), false);
});

test('画面层：防空导弹的发起点藏起来 → 从屏幕边上发，不从 (0,0) 发', async () => {
  const page = makePage();
  const r = rig(page);
  const from = page.doc.createElement('div', { left: 8, top: 84, width: 22, height: 22 });
  page.doc.body.append(from); from.hidden = true;
  r.planes.launch('p1', { anchor: r.anchor, from: r.sendBtn, home: r.input, to: 'crew-a', text: '一句话', cursor: '' });
  r.planes.status('p1', 'queued');
  await page.flush(); await page.flush();
  const shot = r.planes.shootDown('p1', { from });
  await page.flush(); await page.flush();
  await shot;
  const missile = page.byClass('pp-missile');
  const origin = missile ? page.atOrigin(missile) : [];
  assert.equal(origin.length, 0, `导弹从 ${JSON.stringify(origin[0])} 发出`);
  assert.equal(r.planes.has('p1'), false, '打下来以后收走');
});

test('画面层：圈心、起飞点都看得见 → 照旧起飞、绕飞、落到看得见的落点（不退化）', async () => {
  const page = makePage();
  const target = page.doc.createElement('div', { left: 100, top: 100, width: 22, height: 22 });
  page.doc.body.append(target);
  const r = rig(page, { target: () => ({ el: target }) });
  r.planes.launch('p1', { anchor: r.anchor, from: r.sendBtn, home: r.input, to: 'crew-a', text: '一句话', cursor: '' });
  r.planes.status('p1', 'queued');
  await page.flush(); await page.flush();
  const el = page.plane('p1');
  assert.ok(el && el.classList.contains('pp-plane'), '画出来了');
  assert.equal(page.atOrigin(el).length, 0);
  assert.equal(r.planes.stats().shown, 1);
  await r.planes.land('p1');
  const last = page.visited(el).at(-1);
  assert.ok(Math.abs(last.x - 111) < 2 && Math.abs(last.y - 111) < 2, `最后飞到落点中心 (111,111)，实际 ${JSON.stringify(last)}`);
  assert.deepEqual(r.log.landed, ['p1']);
  assert.equal(page.plane('p1'), null, '落地后收走');
});
