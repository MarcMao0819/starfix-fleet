import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import test from 'node:test';
import { runInNewContext } from 'node:vm';

import memberChat from '../Sources/FleetApp/Resources/web/member-chat.js';

const WEB = new URL('../Sources/FleetApp/Resources/web/', import.meta.url);

function makeElement(doc, tag = 'div', attrs = {}) {
  const listeners = new Map();
  const children = [];
  const classSet = new Set();
  const el = {
    tagName: tag.toUpperCase(),
    ownerDocument: doc,
    isConnected: true,
    hidden: false,
    offsetHeight: 28,
    dataset: { ...(attrs.dataset || {}) },
    style: { cssText: '' },
    className: '',
    classList: {
      add(...xs) { xs.forEach((x) => classSet.add(x)); },
      remove(...xs) { xs.forEach((x) => classSet.delete(x)); },
      toggle(x, on) { if (on === undefined) { if (classSet.has(x)) classSet.delete(x); else classSet.add(x); } else if (on) classSet.add(x); else classSet.delete(x); },
      contains(x) { return classSet.has(x); },
    },
    children,
    _rect: attrs.rect || { left: 10, top: 10, width: 40, height: 28, right: 50, bottom: 38 },
    getBoundingClientRect() { return { ...this._rect }; },
    getClientRects() { return this.hidden || this._rect.width <= 0 ? [] : [this._rect]; },
    appendChild(child) { children.push(child); return child; },
    replaceChildren(...nodes) { children.length = 0; children.push(...nodes); },
    querySelector(sel) {
      if (attrs.query) {
        const hit = attrs.query(sel);
        if (hit !== undefined) return hit;
      }
      if (sel === '.av-wrap') return this._avatar || null;
      if (sel === '.send-btn') return this._sendBtn || null;
      return children.find((c) => sel.startsWith('.') && c.className.split(/\s+/).includes(sel.slice(1))) || null;
    },
    querySelectorAll(sel) {
      if (sel === '.mrow') return this._rows || [];
      return [];
    },
    closest(sel) {
      if (sel === '.composer') return this._composer || null;
      if (sel === '.cap-cell') return this._capCell || null;
      return null;
    },
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, new Set());
      listeners.get(type).add(fn);
    },
    removeEventListener(type, fn) { listeners.get(type)?.delete(fn); },
  };
  return el;
}

async function createPlaneHarness({ onDesktop = false, memberBarEnabled = true, dockActive = '', stableChip, chipByKey = () => null } = {}) {
  const source = await readFile(new URL('paper-plane-client.js', WEB), 'utf8');
  const mainDoc = { hidden: false, documentElement: { style: {} } };
  const mainLaunches = [];
  const mainStatuses = [];
  const mainShots = [];
  const mainEvents = [];
  const deskLaunches = [];
  const deskStatuses = [];
  const deskShots = [];
  const deskEvents = [];
  const posted = [];
  const released = [];
  const opened = [];
  let desktop = onDesktop;
  let fleetIndex = 0;
  let deskInstance = null;
  let mainInstance = null;
  let currentPopup = null;
  let dockLandCalls = [];
  let popupListeners = new Map();

  function makePopup(width = 608, height = 242) {
    popupListeners = new Map();
    const doc = {
      documentElement: makeElement(null, 'html'),
      head: makeElement(null, 'head'),
      body: makeElement(null, 'body'),
      createElement(tag) { return makeElement(doc, tag); },
    };
    doc.documentElement.ownerDocument = doc;
    doc.head.ownerDocument = doc;
    doc.body.ownerDocument = doc;
    const popup = {
      closed: false,
      innerWidth: width,
      innerHeight: height,
      document: doc,
      close() { this.closed = true; },
      addEventListener(type, fn) {
        if (!popupListeners.has(type)) popupListeners.set(type, new Set());
        popupListeners.get(type).add(fn);
      },
      removeEventListener(type, fn) { popupListeners.get(type)?.delete(fn); },
      dispatchResize(w, h) {
        this.innerWidth = w;
        this.innerHeight = h;
        for (const fn of popupListeners.get('resize') || []) fn();
      },
    };
    currentPopup = popup;
    return popup;
  }

  function makePlaneEngine(opts, isDesk) {
    const launches = isDesk ? deskLaunches : mainLaunches;
    const statuses = isDesk ? deskStatuses : mainStatuses;
    const shots = isDesk ? deskShots : mainShots;
    const events = isDesk ? deskEvents : mainEvents;
    const live = new Map();
    let covered = false;
    const engine = {
      opts,
      get covered() { return covered; },
      launch(id, info) {
        live.set(id, { id, to: info.to, text: info.text, guest: Boolean(info.guest), status: 'sending', info });
        launches.push({ id, info });
        return true;
      },
      status(id, value) {
        const plane = live.get(id);
        if (!plane) return;
        plane.status = value;
        statuses.push({ id, value });
      },
      observe() {},
      shootDown(id, info) {
        if (!live.has(id)) return;
        shots.push({ id, info });
        live.delete(id);
      },
      leave(id) {
        if (!live.has(id)) return null;
        live.delete(id);
        return { x: 100, y: 80, a: 0, s: 1 };
      },
      refresh() { events.push('refresh'); },
      setCovered(flag) { covered = Boolean(flag); events.push(['covered', covered]); },
      clear() { live.clear(); events.push('clear'); },
      has: (id) => live.has(id),
      recalling: id => live.get(id)?.phase === "recalling",
      near: () => false,
      stats: () => ({ planes: live.size }),
      getPlane: (id) => live.get(id),
    };
    if (isDesk) deskInstance = engine; else mainInstance = engine;
    return engine;
  }

  const rows = new Map();
  for (const key of ['sec', 'cap', 'crew-a', 'crew-b']) {
    const row = makeElement(mainDoc, 'div', { dataset: { key }, rect: { left: 10, top: 80, width: 180, height: 32 } });
    row._avatar = makeElement(mainDoc, 'div', { rect: { left: 16, top: 84, width: 22, height: 22 } });
    rows.set(key, row);
  }

  const win = {
    document: mainDoc,
    MemberChat: memberChat,
    requestAnimationFrame: (fn) => { fn(); return 1; },
    MutationObserver: class { observe() {} disconnect() {} },
    PaperPlane: {
      create(opts) {
        const isDesk = fleetIndex > 0;
        fleetIndex += 1;
        return makePlaneEngine(opts, isDesk);
      },
      recallRule: () => ({ ok: true, reason: '' }),
    },
    FleetModules: {
      composerOnDesktop: () => desktop,
      dockPopup: () => makePopup(),
      dockMessage(msg) { posted.push({ command: 'dockRail', ...msg }); },
      releaseDockPopup(p) { released.push(p); },
    },
  };

  runInNewContext(source, { window: win, setTimeout, clearTimeout });
  const client = win.PlaneClient.connect({
    features: () => ({ sendPlanes: true, planeDuels: true }),
    reduced: () => false,
    label: (s) => s,
    member: (k) => ({ key: k, vendor: 'Claude', backend: 'tmux' }),
    row: (k) => rows.get(k) || null,
    reveal: () => () => {},
    post: (msg) => { posted.push(msg); return true; },
    recalled(_id, value, back) { back?.(value); },
    name: (k) => ({ 'crew-a': '舰员甲' })[k] || k,
    openChat: (key) => opened.push(key),
    dockLand: (key) => {
      dockLandCalls.push(key);
      return desktop && memberBarEnabled && (!dockActive || dockActive === 'members' || dockActive === 'questions');
    },
    chip: (key) => chipByKey(key),
    stableChip: stableChip || (async key => chipByKey(key)),
    cursor: () => '',
    secretary: () => 'sec',
  });

  return {
    client,
    mainDoc,
    posted,
    released,
    opened,
    mainLaunches,
    mainStatuses,
    mainShots,
    mainEvents,
    deskLaunches,
    deskStatuses,
    deskShots,
    deskEvents,
    dockLandCalls,
    get mainInstance() { return mainInstance; },
    get deskInstance() { return deskInstance; },
    get popup() { return currentPopup; },
    setDesktop(v) { desktop = v; },
    setMemberBarEnabled(v) { memberBarEnabled = v; },
    setDockActive(v) { dockActive = v; },
  };
}

test('浮窗模式下目标取停靠成员栏头像（含折叠组回落舰长、溢出回落 +N、题目面板打开不挡成员栏、无成员栏回落输入框）', async () => {
  // 1. 停靠成员栏可见时，浮窗里脚本发给 crew-a 的飞机也走浮窗层，落点优先取停靠成员栏头像 chip
  const chips = {
    cap: { x: 140, y: 12, width: 22, height: 22, viewportWidth: 480 },
    'crew-a': { x: 280, y: 12, width: 22, height: 22, viewportWidth: 480 },
  };
  const h = await createPlaneHarness({
    onDesktop: true,
    chipByKey: (k) => chips[k] || null,
  });
  h.client.setCovered(true);
  h.client.feed({
    after: '1',
    events: [{ id: 'g-1', from: 'sec', to: 'crew-a', source: 'send3', status: 'queued', text: '脚本发给舰员甲' }],
  });
  assert.equal(h.mainLaunches.length, 0, '主窗口藏着且用户在桌面浮窗，脚本飞机不能发进主窗口');
  assert.equal(h.deskLaunches.length, 1, '脚本飞机应起飞在桌面浮窗层');
  assert.equal(h.deskLaunches[0].info.to, 'crew-a');
  assert.equal(h.deskLaunches[0].info.from.ownerDocument, h.popup.document, '起飞点必须在浮窗文档内，不能借主窗口 DOM');

  // 送达时 handoff 应请求停靠成员栏头像 chip
  const handoffPromise = h.deskInstance.opts.handoff(h.deskInstance.getPlane('g-1'));
  await new Promise(resolve => setImmediate(resolve));
  const landMsg = h.posted.filter((m) => m.type === 'planeLand').at(-1);
  assert.ok(landMsg, '送达前应发 planeLand 给原生');
  assert.equal(landMsg.view, 'composer');
  assert.equal(landMsg.key, 'crew-a');
  assert.deepEqual(landMsg.chip, chips['crew-a'], '浮窗模式下目标应取停靠成员栏头像坐标');
  h.client.stay('g-1');
  assert.equal(await handoffPromise, false);

  // 2. 成员栏关闭时：handoff 返回 false，但浮窗引擎仍提供输入框作为次优可见落点（不往窗口外 -40 乱飞）
  h.setMemberBarEnabled(false);
  const fallbackHandoff = h.deskInstance.opts.handoff(h.deskInstance.getPlane('g-1'));
  assert.equal(fallbackHandoff, false);
  const fallbackTarget = h.deskInstance.opts.target?.('crew-a', h.deskInstance.getPlane('g-1'));
  assert.ok(fallbackTarget && fallbackTarget.el && fallbackTarget.el.ownerDocument === h.popup.document,
    '停靠成员栏不可见时，次优落点应为浮窗输入框内的目标元素');

  // 3. 题目面板打开时 dock-rail.land() 不应拒绝持久停靠成员栏
  const dockSource = await readFile(new URL('dock-rail.js', WEB), 'utf8');
  const qDoc = {
    body: {
      dataset: {},
      offsetHeight: 160,
      replaceChildren() {},
      append() {},
      addEventListener() {},
      removeEventListener() {},
      querySelector: () => null,
    },
    createElement: () => ({ className: '', style: {}, append() {}, scrollHeight: 160, getBoundingClientRect: () => ({ height: 160 }) }),
  };
  const qPopup = {
    closed: false,
    document: qDoc,
    addEventListener() {},
    removeEventListener() {},
    close() { this.closed = true; },
  };
  const dockWin = {
    ResizeObserver: class { observe() {} disconnect() {} },
    MemberChat: memberChat,
    FleetModules: {
      composerOnDesktop: () => true,
      dockPopup: () => qPopup,
      releaseDockPopup() {},
      dockMessage() {},
    },
  };
  runInNewContext(dockSource, { window: dockWin, setTimeout, clearTimeout, ResizeObserver: dockWin.ResizeObserver });
  const dock = dockWin.DockRail.connect({
    floating: () => true,
    post() {},
    label: (s) => s,
    name: (k) => k,
    page: () => null,
    bubbleGroup: () => null,
    select() {},
    typingReply: () => false,
    roster: () => [],
    paintRoster() {},
    quotas: () => [],
    questions: () => [[{ id: 'q1' }]],
    renderQuestions() {},
  });
  dock.mount();
  dock.show('questions');
  assert.equal(dock.mode, 'questions');
  assert.equal(dock.land('crew-a'), true, '题目面板打开时停靠成员栏仍在，dock.land 应返回 true');
  dock.unmount();

  // 4. sidebar-members.spot(): 折叠组内成员回落舰长头像，溢出成员回落 +N
  const sidebarSource = await readFile(new URL('sidebar-members.js', WEB), 'utf8');
  const barDoc = {
    documentElement: { lang: 'zh' },
    body: null,
    createElement(tag) {
      const node = makeElement(barDoc, tag);
      node.setAttribute = () => {};
      node.removeAttribute = () => {};
      node.toggleAttribute = () => {};
      node.append = (...xs) => node.children.push(...xs);
      node.replaceChildren = (...xs) => { node.children.length = 0; node.children.push(...xs); };
      return node;
    },
    importNode(src) {
      const clone = makeElement(barDoc, 'div', { dataset: { ...src.dataset }, rect: { ...src._rect } });
      clone._avatar = makeElement(barDoc, 'div', { rect: { ...src._avatar._rect } });
      clone.setAttribute = () => {};
      clone.removeAttribute = () => {};
      clone.toggleAttribute = () => {};
      return clone;
    },
  };
  barDoc.body = makeElement(barDoc, 'body');
  barDoc.body.replaceChildren = (...xs) => { barDoc.body.children.length = 0; barDoc.body.children.push(...xs); };
  const barPopup = {
    closed: false,
    innerWidth: 480,
    document: barDoc,
    addEventListener() {},
    removeEventListener() {},
    close() { this.closed = true; },
  };
  const sWin = {
    ResizeObserver: class { observe() {} disconnect() {} },
    FleetModules: { releaseDockPopup() {} },
  };
  runInNewContext(sidebarSource, { window: sWin, ResizeObserver: sWin.ResizeObserver, setTimeout, clearTimeout });
  // Setup querySelector/querySelectorAll on barDoc for mirror paint & spot
  let listNode, moreNode;
  barDoc.body.querySelector = (sel) => {
    if (sel === '.dock-header') return barDoc.body.children[0];
    if (sel === '.dock-groups') { listNode = barDoc.body.children[1]; return listNode; }
    if (sel === '.dock-more') { moreNode = barDoc.body.children[2]; return moreNode; }
    return null;
  };
  barDoc.querySelector = (sel) => (sel === '.dock-more' ? moreNode : null);
  barDoc.querySelectorAll = (sel) => {
    if (sel !== '.mrow' || !listNode) return [];
    const out = [];
    for (const g of listNode.children) out.push(...g.children);
    return out;
  };

  const origCap = makeElement(barDoc, 'div', { dataset: { key: 'cap' }, rect: { left: 10, top: 6, width: 120, height: 32, right: 130, bottom: 38 } });
  origCap._avatar = makeElement(barDoc, 'div', { rect: { left: 18, top: 11, width: 22, height: 22, right: 40, bottom: 33 } });
  const origCap2 = makeElement(barDoc, 'div', { dataset: { key: 'cap-2' }, rect: { left: 500, top: 6, width: 120, height: 32, right: 620, bottom: 38 } });
  origCap2._avatar = makeElement(barDoc, 'div', { rect: { left: 508, top: 11, width: 22, height: 22, right: 530, bottom: 33 } });
  const sourceRail = {
    ownerDocument: { documentElement: { lang: 'zh' }, querySelector: () => null },
    querySelectorAll: () => [origCap, origCap2],
  };

  const mir = sWin.SidebarMembers.mirror({
    popup: () => barPopup,
    pick() {},
    toggle() {},
    menu() {},
  });
  // Simulate overflow: list width 200, scrollWidth 620, cap-2 past bounds.right
  const rowsSnap = [
    { key: 'cap', group: 'cap', lead: true, visible: true, open: false, name: '主舰长', state: 'idle', label: '主舰长', vendor: 'Claude' },
    { key: 'crew-a', group: 'cap', lead: false, visible: false, open: false, name: '舰员甲', state: 'idle', label: '舰员甲', vendor: 'Claude' },
    { key: 'cap-2', group: 'cap-2', lead: true, visible: true, open: false, name: '副舰长', state: 'idle', label: '副舰长', vendor: 'Claude' },
    { key: 'crew-c', group: 'cap-2', lead: false, visible: false, open: false, name: '舰员丙', state: 'idle', label: '舰员丙', vendor: 'Claude' },
  ];
  mir.paint(sourceRail, rowsSnap, 'top', null);
  // Configure overflow bounds on list & more button and re-paint with new feedback so fit() marks cap-2 overflow
  listNode.clientWidth = 200;
  listNode.scrollWidth = 620;
  listNode._rect = { left: 0, top: 0, width: 200, height: 44, right: 200, bottom: 44 };
  listNode.querySelectorAll = barDoc.querySelectorAll;
  moreNode._rect = { left: 204, top: 8, width: 34, height: 28, right: 238, bottom: 36 };
  mir.paint(sourceRail, rowsSnap, 'top', { key: 'cap-2', feedback: '已送到' });

  const crewSpot = mir.spot('crew-a');
  assert.ok(crewSpot && crewSpot.x === 18 && crewSpot.y === 11,
    `折叠组内成员 crew-a 应回落到舰长 cap 头像 (18,11)，实际=${JSON.stringify(crewSpot)}`);
  const overflowSpot = mir.spot('cap-2');
  assert.ok(overflowSpot && overflowSpot.x === 204 && overflowSpot.width === 34,
    `溢出到 +N 的成员 cap-2 应回落到 .dock-more 位置 (204,8)，实际=${JSON.stringify(overflowSpot)}`);
  const overflowCrewSpot = mir.spot('crew-c');
  assert.ok(overflowCrewSpot && overflowCrewSpot.x === 204 && overflowCrewSpot.width === 34,
    `舰长也溢出到 +N 的组内成员 crew-c 应回落到 .dock-more，实际=${JSON.stringify(overflowCrewSpot)}`);

  for (const rail of ['left', 'right']) {
    const frames = [];
    barPopup.requestAnimationFrame = callback => frames.push(callback);
    barPopup.innerWidth = 180;
    barPopup.innerHeight = 664;
    listNode.clientHeight = 664;
    listNode.scrollHeight = 664;
    mir.paint(sourceRail, rowsSnap, rail, null);
    const measured = mir.stableSpot('cap-2', () => [0, 0, 180, 100]);
    frames.shift()(); // paint's second fit at the original column height
    frames.shift()(); // first measurement, before the native resize reaches WebKit
    barPopup.innerHeight = listNode.clientHeight = 100;
    listNode._rect.bottom = 100;
    barDoc.querySelectorAll('.mrow')[1]._rect.bottom = 160;
    moreNode._rect = { left: 12, top: 68, width: 148, height: 28 };
    frames.shift()(); // now cap-2 folds into +N
    frames.shift()(); // second identical post-resize measurement
    const final = await measured;
    const error = Math.hypot(final.x + final.width / 2 - 86, final.y + final.height / 2 - 82);
    assert.ok(error <= 1, `${rail} overflow center error=${error}px`);
  }

});

test('主窗口藏着不往主窗口飞（无浮窗时不飞；有浮窗时飞桌面；贴边收起时两边都不飞）', async () => {
  // 1. 主窗口全收着、但窗口藏了（covered=true），无桌面浮窗：脚本发话不往主窗口飞
  const h1 = await createPlaneHarness({ onDesktop: false });
  h1.client.setCovered(true);
  h1.client.feed({
    after: '1',
    events: [
      { id: 'h-1', from: 'sec', to: 'crew-a', source: 'send3', status: 'queued', text: '藏着时不该飞' },
      { id: 'h-2', from: 'sec', to: 'cap', source: 'send3', status: 'delivered', text: '藏着送达也不该飞' },
    ],
  });
  assert.equal(h1.mainLaunches.length, 0, '主窗口藏着且无浮窗，不许往主窗口起飞');

  // 主窗口露出来之后，照旧在主窗口飞
  h1.client.setCovered(false);
  h1.client.feed({
    after: '2',
    events: [{ id: 'v-1', from: 'sec', to: 'crew-a', source: 'send3', status: 'queued', text: '主窗口在前台照旧飞' }],
  });
  assert.equal(h1.mainLaunches.length, 1, '主窗口可见且无浮窗时，照旧在主窗口飞');

  // 2. 桌面浮窗贴边收起（tucked）且主窗口藏着：两边都不飞
  const h2 = await createPlaneHarness({ onDesktop: true });
  h2.client.setCovered(true);
  assert.equal(typeof h2.client.setDeskMode, 'function', 'PlaneClient 应提供 setDeskMode 同步贴边/圆图标状态');
  h2.client.setDeskMode('tucked');
  h2.client.feed({
    after: '1',
    events: [{ id: 't-1', from: 'sec', to: 'cap', source: 'send3', status: 'queued', text: '贴边收起时不飞' }],
  });
  assert.equal(h2.mainLaunches.length, 0, '贴边收起且主窗口藏着：不往主窗口飞');
  assert.equal(h2.deskLaunches.length, 0, '贴边收起：不往屏幕外浮窗层飞');

  // 3. 桌面浮窗展开、主窗口未藏但焦点在桌面浮窗：飞浮窗；焦点切回主窗口：飞主窗口
  h2.client.setCovered(false, false);
  h2.client.setDeskMode('composer');
  h2.client.feed({
    after: '2',
    events: [{ id: 'd-1', from: 'sec', to: 'cap', source: 'send3', status: 'queued', text: '桌面浮窗优先' }],
  });
  assert.equal(h2.deskLaunches.length, 1, '桌面浮窗在前台时应飞到桌面浮窗');
  assert.equal(h2.mainLaunches.length, 0);

  h2.client.setCovered(false, true);
  h2.client.feed({
    after: '3',
    events: [{ id: 'm-1', from: 'sec', to: 'cap', source: 'send3', status: 'queued', text: '主窗口聚焦时飞主窗口' }],
  });
  assert.equal(h2.mainLaunches.length, 1, '主窗口在前台聚焦时应照旧飞主窗口');
});

test('输入框挪动后飞机小窗跟着对齐（起飞点跟随真实发送钮、尺寸变化重算航线、收回到主窗口释放旧层）', async () => {
  const h = await createPlaneHarness({ onDesktop: true });
  h.client.setCovered(true);
  h.client.setDeskMode('composer');

  // 模拟浮窗输入框里的真实发送钮（下面有模型设置条，发送钮离底边约 54px 而非写死的 20px）
  const compDoc = {};
  const sendBtn = makeElement(compDoc, 'button', { rect: { left: 432, top: 44, width: 28, height: 28 } });
  const composerEl = makeElement(compDoc, 'div', { rect: { left: 0, top: 0, width: 480, height: 114 } });
  composerEl._sendBtn = sendBtn;
  const inputEl = makeElement(compDoc, 'textarea', {});
  inputEl._composer = composerEl;

  h.client.sent('s-1', 'cap', '第一句', inputEl, () => {});
  assert.equal(h.deskLaunches.length, 1);
  const gun = h.deskLaunches[0].info.from;
  // 真实发送钮中心 = (432+14, 44+14) = (446, 58)，加上 PlaneOverlay.margin(64) = (510, 122)
  assert.equal(gun.style.left, '510px', '起飞点 X 应对齐真实发送钮中心 + 64px 边距');
  assert.equal(gun.style.top, '122px', '起飞点 Y 应对齐真实发送钮中心 + 64px 边距');

  // 输入框挪动/缩放/收成圆图标导致小窗 resize：浮窗飞机层应立刻 refresh 重算航线
  const beforeRefresh = h.deskEvents.filter((e) => e === 'refresh').length;
  h.popup.dispatchResize(176, 176);
  const afterRefresh = h.deskEvents.filter((e) => e === 'refresh').length;
  assert.ok(afterRefresh > beforeRefresh, '飞机小窗尺寸变化后应触发 refresh 对齐航线');

  // 切到圆图标模式：标记 is-orb，handoff 走圆图标（不带 chip）
  h.client.setDeskMode('orb');
  assert.equal(h.popup.document.documentElement.classList.contains('is-orb'), true, '圆图标模式应在文档根节点打上 is-orb');
  const orbHandoff = h.deskInstance.opts.handoff(h.deskInstance.getPlane('s-1'));
  const orbLand = h.posted.filter((m) => m.type === 'planeLand').at(-1);
  assert.equal(orbLand.view, 'composer');
  assert.equal('chip' in orbLand, false, '圆图标模式下直接落圆图标，不查成员条 chip');
  h.client.stay('s-1');
  await orbHandoff;

  // 输入框收回主窗口（dockDetached(false)）：立刻关闭并释放旧飞机小窗，避免切回极简时拿到断联的旧层
  assert.equal(typeof h.client.dockDetached, 'function', 'PlaneClient 应提供 dockDetached 清理浮窗层');
  const firstPopup = h.popup;
  h.setDesktop(false);
  h.client.dockDetached(false);
  assert.equal(firstPopup.closed, true, '输入框收回主窗口后必须关闭旧飞机小窗');
  assert.deepEqual(h.released, [firstPopup], '必须通知 releaseDockPopup 释放旧小窗');
});

test('排队飞机看得出是谁的：两套飞机层都拿得到翻名字、切聊天的钩子；脚本发的话带发话人，自己发的不带', async () => {
  const h = await createPlaneHarness({ onDesktop: true });
  h.client.setCovered(true);
  h.client.setDeskMode('composer');
  h.client.feed({
    after: '1',
    events: [{ id: 'g-1', from: 'sec', to: 'crew-a', source: 'send3', status: 'queued', text: '脚本发给舰员甲' }],
  });
  assert.equal(h.deskLaunches.length, 1, '主窗口藏着、人在桌面浮窗：脚本飞机起飞在浮窗层');
  assert.equal(h.deskLaunches[0].info.sender, 'sec', '脚本发的话要带发话人，提示牌才写得出是谁发的');

  // 两套层共用一份钩子：名字翻得出来，名册里没有的就照键写；点一下报的是收话人
  for (const engine of [h.mainInstance, h.deskInstance]) {
    assert.equal(typeof engine.opts.openChat, 'function');
    assert.equal(engine.opts.name('crew-a'), '舰员甲');
    assert.equal(engine.opts.name('sec'), 'sec');
    engine.opts.openChat({ id: 'g-1', to: 'crew-a' });
    engine.opts.openChat({ id: 'g-0', to: '' });
  }
  assert.deepEqual(h.opened, ['crew-a', 'crew-a'], '没有收话人的不报');

  // 自己从浮窗输入框发的：不带发话人（牌上写「负责人」）
  const inputEl = makeElement({}, 'textarea', {});
  h.client.sent('s-1', 'crew-a', '浮窗里自己发的', inputEl, () => {});
  assert.equal(h.deskLaunches.at(-1).info.sender, '');
  assert.equal(h.deskLaunches.at(-1).info.to, 'crew-a');

  // 自己从主窗口输入框发的：主窗口露出来、人在主窗口时照旧在主窗口飞，也不带发话人
  h.client.setCovered(false, true);
  const composer = makeElement(h.mainDoc, 'div', { rect: { left: 300, top: 600, width: 500, height: 60 } });
  composer._sendBtn = makeElement(h.mainDoc, 'button', { rect: { left: 760, top: 620, width: 28, height: 28 } });
  const mainInput = makeElement(h.mainDoc, 'textarea', {});
  mainInput._composer = composer;
  h.client.sent('s-2', 'crew-a', '主窗口里自己发的', mainInput, () => {});
  assert.equal(h.mainLaunches.length, 1, '人在主窗口：自己发的在主窗口飞');
  assert.equal(h.mainLaunches[0].info.sender, '');
  assert.equal(h.mainLaunches[0].info.from, composer._sendBtn, '起飞点还是发送钮（PLANETARGET 定的不动）');
});


for (const rail of ['left', 'right']) {
  test(`full-height ${rail} rail launches planes and missiles at the avatar`, async () => {
    const h = await createPlaneHarness({ onDesktop: true, chipByKey: () =>
      ({ x: 16, y: 54, width: 24, height: 24, viewportWidth: 144 }) });
    h.client.setCovered(true);
    h.client.setDockSide(rail);
    h.client.refresh();
    h.popup.dispatchResize(788, 792);
    const layout = { width: 788, composer: [rail === 'left' ? 244 : 64, 564, 480, 164],
      members: [rail === 'left' ? 64 : 544, 64, 180, 664] };
    h.popup.document.body.children[0]._rect = { left: layout.composer[0], top: 564, width: 480, height: 164 };
    h.client.setPlaneLayout?.(layout);
    h.client.feed({ events: [{ id: 'flight', from: 'sec', to: 'cap', source: 'tmux', status: 'queued' }] });
    function error(anchor) {
      return Math.hypot(parseFloat(anchor.style.left) - (layout.members[0] + 28 * 1.25),
        parseFloat(anchor.style.top) - (64 + 66 * 1.25));
    }
    const launch = error(h.deskLaunches[0].info.from);
    h.client.feed({ events: [{ id: 'flight', from: 'sec', status: 'recalled' }] });
    const missile = error(h.deskShots[0].info.from());
    assert.ok(launch <= 1 && missile <= 1, `launch=${launch} missile=${missile} pt`);
  });
}

test('landing waits for native placement and the post-resize overflow button', async () => {
  let finish;
  const old = { x: 8, y: 180, width: 22, height: 22, viewportWidth: 180 };
  const more = { x: 50, y: 80, width: 42, height: 26, viewportWidth: 180 };
  const h = await createPlaneHarness({ onDesktop: true, chipByKey: () => old,
    stableChip: () => new Promise(resolve => { finish = resolve; }) });
  h.client.setCovered(true);
  h.client.feed({ events: [{ id: 'flight', from: 'sec', to: 'cap', source: 'tmux', status: 'queued' }] });
  h.client.setPlaneLayout({ width: 608, composer: [64, 64, 480, 114], members: [0, 0, 180, 664] });
  const result = h.deskInstance.opts.handoff(h.deskInstance.getPlane('flight'));
  assert.ok(!h.posted.some(m => m.type === 'planeLand'), 'sent the pre-fit avatar');
  assert.equal(finish, undefined, 'measured before the native placement acknowledgement');
  assert.equal(h.posted.at(-1).planeMeasure, 'flight');
  h.client.placementReady('flight');
  finish(more);
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(h.posted.at(-1).chip, more);
  h.client.stay('flight');
  await result;
});

test('a local return flight keeps its draft destination when its journal receipt arrives', async () => {
  const h = await createPlaneHarness({ onDesktop: true });
  let draft = '';
  h.client.sent('local', 'cap', 'draft', makeElement({}, 'textarea'), text => { draft = text; });
  const engine = h.deskInstance, plane = engine.getPlane('local');
  plane.phase = 'recalling';
  const reply = engine.opts.recall(plane);
  h.client.recallResult({ id: 'local', status: 'recalled' });
  await reply;
  h.client.feed({ events: [{ id: 'local', from: 'sec', status: 'recalled' }] });
  engine.opts.onRecalled(plane, 'draft');
  assert.equal(draft, 'draft');
  assert.equal(h.deskShots.length, 0);
});
