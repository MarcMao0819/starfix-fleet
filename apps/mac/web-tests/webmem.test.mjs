import assert from 'node:assert/strict';
import test from 'node:test';
import { readFile } from 'node:fs/promises';
import { runInNewContext } from 'node:vm';
import * as chatMod from '../Sources/FleetApp/Resources/web/chat.js';
import liveMod from '../Sources/FleetApp/Resources/web/live-pull.js';
import fleetMod from '../Sources/FleetApp/Resources/web/fleet.js';
import usageMod from '../Sources/FleetApp/Resources/web/usage.js';
import memberChat from '../Sources/FleetApp/Resources/web/member-chat.js';
import motionMod from '../Sources/FleetApp/Resources/web/motion.js';
import secretaryMod from '../Sources/FleetApp/Resources/web/secretary.js';

function makeTrackedTarget() {
  const listeners = new Map();
  let added = 0, removed = 0;
  return {
    listeners,
    get activeCount() { let n = 0; for (const set of listeners.values()) n += set.size; return n; },
    get added() { return added; },
    get removed() { return removed; },
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, new Set());
      if (!listeners.get(type).has(fn)) { listeners.get(type).add(fn); added++; }
    },
    removeEventListener(type, fn) { if (listeners.get(type)?.delete(fn)) removed++; },
  };
}

class MiniNode {
  constructor(document, tag, ns = null) {
    Object.assign(this, {
      ownerDocument: document, tag, tagName: String(tag || '').toUpperCase(), ns,
      children: [], attributes: new Map(), dataset: {}, hidden: false, scrollTop: 0,
      clientHeight: 120, clientWidth: 200, scrollWidth: 100, className: '',
      parentElement: null, parentNode: null, isConnected: true,
      replaceChildrenCalls: 0, setAttrCalls: [], events: {},
      style: { setProperty(k, v) { this[k] = v; }, removeProperty(k) { delete this[k]; } },
    });
    const parts = () => new Set((this.className || '').split(/\s+/).filter(Boolean));
    this.classList = {
      add: (...names) => { const s = parts(); for (const n of names) if (n) s.add(n); this.className = [...s].join(' '); },
      remove: (...names) => { const s = parts(); for (const n of names) s.delete(n); this.className = [...s].join(' '); },
      toggle: (name, on) => { const s = parts(); if (on === undefined ? !s.has(name) : Boolean(on)) s.add(name); else s.delete(name); this.className = [...s].join(' '); },
      contains: (name) => (this.className || '').split(/\s+/).includes(name),
    };
  }
  get childNodes() { return this.children; }
  get firstChild() { return this.children[0] || null; }
  get lastElementChild() { return this.children.at(-1) || null; }
  get nextSibling() {
    if (!this.parentElement) return null;
    const i = this.parentElement.children.indexOf(this);
    return i >= 0 ? (this.parentElement.children[i + 1] || null) : null;
  }
  appendChild(child) {
    if (child && typeof child === 'object') {
      if (child.parentElement) child.remove();
      child.parentElement = child.parentNode = this;
      if (this.ownerDocument && child instanceof MiniNode && child.ownerDocument !== this.ownerDocument) {
        const adopt = (n, doc) => { n.ownerDocument = doc; for (const c of n.children) if (c instanceof MiniNode) adopt(c, doc); };
        adopt(child, this.ownerDocument);
      }
    }
    this.children.push(child);
    return child;
  }
  append(...nodes) {
    for (const n of nodes) {
      if (n && n.tag === 'fragment') for (const c of [...n.children]) this.appendChild(c);
      else this.appendChild(n);
    }
  }
  prepend(node) {
    const items = node && node.tag === 'fragment' ? [...node.children] : [node];
    for (const item of items) if (item && typeof item === 'object') item.parentElement = item.parentNode = this;
    this.children.unshift(...items);
  }
  insertBefore(child, ref) {
    if (child && typeof child === 'object') {
      if (child.parentElement) child.remove();
      child.parentElement = child.parentNode = this;
      if (this.ownerDocument && child instanceof MiniNode && child.ownerDocument !== this.ownerDocument) {
        const adopt = (n, doc) => { n.ownerDocument = doc; for (const c of n.children) if (c instanceof MiniNode) adopt(c, doc); };
        adopt(child, this.ownerDocument);
      }
    }
    const idx = ref ? this.children.indexOf(ref) : -1;
    if (idx < 0) this.children.push(child); else this.children.splice(idx, 0, child);
    return child;
  }
  remove() {
    if (!this.parentElement) return;
    const idx = this.parentElement.children.indexOf(this);
    if (idx >= 0) this.parentElement.children.splice(idx, 1);
    this.parentElement = this.parentNode = null;
  }
  replaceChildren(...nodes) {
    this.replaceChildrenCalls++;
    for (const old of this.children) if (old && typeof old === 'object') old.parentElement = old.parentNode = null;
    this.children = [];
    for (const n of nodes) this.appendChild(n);
  }
  set textContent(v) { this.children = [String(v)]; }
  get textContent() { return this.children.map((c) => (typeof c === 'string' ? c : c.textContent)).join(''); }
  get scrollHeight() { return this.all((n) => n.tag === 'article').length * 48; }
  setAttribute(k, v) { this.setAttrCalls.push([k, String(v)]); if (k === 'class') this.className = String(v); this.attributes.set(k, String(v)); }
  getAttribute(k) { return k === 'class' ? this.className : (this.attributes.has(k) ? this.attributes.get(k) : null); }
  hasAttribute(k) { return this.attributes.has(k); }
  removeAttribute(k) { this.attributes.delete(k); }
  addEventListener(type, fn) { this.events[type] = fn; }
  all(pred) {
    const out = pred(this) ? [this] : [];
    for (const c of this.children) if (c instanceof MiniNode) out.push(...c.all(pred));
    return out;
  }
  querySelector(sel) {
    const clean = sel.replace(/^:scope\s*>\s*/, '');
    return clean.startsWith('.')
      ? (this.all((n) => n !== this && n.classList.contains(clean.slice(1)))[0] || null)
      : (this.all((n) => n !== this && n.tag === clean)[0] || null);
  }
  querySelectorAll(sel) {
    const clean = sel.replace(/^:scope\s*>\s*/, '');
    return clean.startsWith('.')
      ? this.all((n) => n !== this && n.classList.contains(clean.slice(1)))
      : this.all((n) => n !== this && n.tag === clean);
  }
}

test('chat.js disposeTranscript disconnects ResizeObserver and clears active ticker', () => {
  assert.equal(typeof chatMod.disposeTranscript, 'function', 'disposeTranscript must be exported');
  let roActive = 0;
  let intervalsActive = 0;
  let nextTimer = 1;
  class FakeRO {
    constructor() { this.connected = false; }
    observe() { if (!this.connected) { this.connected = true; roActive++; } }
    disconnect() { if (this.connected) { this.connected = false; roActive--; } }
  }
  const win = {
    ResizeObserver: FakeRO,
    navigator: { clipboard: { writeText: async () => {} } },
    setInterval() { intervalsActive++; return nextTimer++; },
    clearInterval() { intervalsActive = Math.max(0, intervalsActive - 1); },
  };
  const doc = {
    defaultView: win,
    createElement: (tag) => new MiniNode(doc, tag),
    createDocumentFragment: () => new MiniNode(doc, 'fragment'),
  };
  const el = doc.createElement('div');
  chatMod.renderTranscript(el, [{ id: 'm1', type: 'text', role: 'assistant', text: 'hello' }], 'zh');
  chatMod.setTranscriptActivity(el, { member: 'a', working: true, activity: { working: true, verb: '思考中' } }, 'zh');
  assert.equal(roActive, 1);
  assert.equal(intervalsActive, 1);

  chatMod.disposeTranscript(el);
  assert.equal(roActive, 0, 'ResizeObserver must be disconnected on disposeTranscript');
  assert.equal(intervalsActive, 0, 'activity ticker interval must be cleared on disposeTranscript');
  assert.equal(el.children.length, 0, 'disposed transcript container must release child DOM');
});

test('chat.js caps transcript DOM and internal entries past MAX_ENTRIES while preserving before cursor', async () => {
  assert.equal(typeof chatMod.MAX_ENTRIES, 'number', 'MAX_ENTRIES must be exported');
  const cap = chatMod.MAX_ENTRIES;
  assert.ok(cap >= 100 && cap <= 300, `expected reasonable cap, got ${cap}`);

  const doc = {
    defaultView: { navigator: { clipboard: { writeText: async () => {} } } },
    createElement: (tag) => new MiniNode(doc, tag),
    createDocumentFragment: () => new MiniNode(doc, 'fragment'),
  };
  const el = doc.createElement('div');
  const loadedCursors = [];
  chatMod.configureTranscript(el, {
    before: 'older-0',
    loadBefore: async (cursor) => {
      loadedCursors.push(cursor);
      return { messages: [{ id: 'hist-1', type: 'text', role: 'assistant', text: 'earlier' }], before: null };
    },
    dialogueOnly: false,
  }, 'zh');

  const batch = [];
  for (let i = 0; i < cap + 80; i++) {
    batch.push({ id: `msg-${i}`, type: 'text', role: 'assistant', text: `line ${i}` });
  }
  chatMod.appendMessages(el, batch, 'zh');

  const items = el.querySelector('.chat-items');
  assert.ok(items.children.length <= cap, `DOM items (${items.children.length}) must be capped at ${cap}`);
  assert.equal(items.children.at(-1).dataset.messageId, `msg-${cap + 79}`);
  const oldestKept = items.children[0].dataset.messageId;
  assert.equal(oldestKept, `msg-80`);

  // Scrolling to top first shows the trimmed rows again, then asks with the backend cursor.
  el.scrollTop = 0;
  el.events.scroll();
  await new Promise((r) => setTimeout(r, 10));
  assert.deepEqual(loadedCursors, []);
  assert.equal(items.children[0].dataset.messageId, 'msg-0');
  el.scrollTop = 0;
  el.events.scroll();
  await new Promise((r) => setTimeout(r, 10));
  assert.deepEqual(loadedCursors, ['older-0']);
});

test('chat.js trims detached detail entries in dialogueOnly mode so hidden tools/thinking cannot grow unbounded', () => {
  const cap = chatMod.MAX_ENTRIES;
  const doc = {
    defaultView: { navigator: { clipboard: { writeText: async () => {} } } },
    createElement: (tag) => new MiniNode(doc, tag),
    createDocumentFragment: () => new MiniNode(doc, 'fragment'),
  };
  const el = doc.createElement('div');
  chatMod.configureTranscript(el, { dialogueOnly: true }, 'zh');
  const batch = [];
  for (let i = 0; i < cap + 100; i++) {
    batch.push({ id: `th-${i}`, type: 'thinking', role: 'assistant', text: `think ${i}` });
    batch.push({ id: `tx-${i}`, type: 'text', role: 'assistant', text: `reply ${i}` });
  }
  chatMod.appendMessages(el, batch, 'zh');
  // Switching back to full mode reveals all retained entries; total must be capped!
  chatMod.configureTranscript(el, { dialogueOnly: false }, 'zh');
  const items = el.querySelector('.chat-items');
  assert.ok(items.children.length <= cap, `entries after dialogueOnly->full (${items.children.length}) must be capped at ${cap}`);
});

test('live-pull.js store.retain prunes removed roster members from slots', () => {
  const store = liveMod.createStore(() => 1000);
  store.absorb('a', { messages: [{ id: '1', type: 'text', text: 'hi' }], after: '1' }, '');
  store.absorb('b', { messages: [{ id: '2', type: 'text', text: 'yo' }], after: '2' }, '');
  store.absorb('c', { messages: [{ id: '3', type: 'text', text: 'ok' }], after: '3' }, '');
  assert.equal(typeof store.retain, 'function', 'store.retain must exist');
  store.retain(['a', 'c']);
  assert.ok(store.asPage('a') !== null);
  assert.equal(store.asPage('b'), null, 'removed member slot must be evicted');
  assert.ok(store.asPage('c') !== null);
});

test('fleet.js repeated identical member renders do not reset SVG href or rebuild labels/names', () => {
  const doc = {
    createElement: (tag) => new MiniNode(doc, tag),
    createElementNS: (ns, tag) => new MiniNode(doc, tag, ns),
    createTextNode: (t) => String(t),
  };
  globalThis.document = doc;
  globalThis.window = { matchMedia: () => ({ matches: false }) };
  const host = doc.createElement('div');
  const board = {
    members: [
      { key: 'cap', name: '主舰长', role: 'captain', main: true, vendor: 'claude', live: 'busy' },
      { key: 'c1', name: '舰员甲', role: 'crew', captain: 'cap', vendor: 'claude', live: 'idle' },
    ],
  };
  const nodes1 = fleetMod.memberView(board, board.members);
  fleetMod.Fleet.renderMemberGroups(doc, host, nodes1, 'zh', board.members, 'cap', {});

  const mnNodes = host.all((n) => n.classList.contains('mn'));
  const labels = host.all((n) => n.classList.contains('lv-label'));
  const icons = host.all((n) => n.classList.contains('provider-icon'));
  assert.ok(mnNodes.length >= 2);
  assert.ok(labels.length >= 1);
  assert.ok(icons.length >= 2);
  const baseMn = mnNodes.map((n) => n.replaceChildrenCalls);
  const baseLabel = labels.map((n) => n.replaceChildrenCalls);
  const baseHref = icons.map((n) => n.setAttrCalls.filter(([k]) => k === 'href').length);

  for (let i = 0; i < 10; i++) {
    const freshNodes = fleetMod.memberView(board, board.members);
    fleetMod.Fleet.renderMemberGroups(doc, host, freshNodes, 'zh', board.members, 'cap', {});
  }

  assert.deepEqual(mnNodes.map((n) => n.replaceChildrenCalls), baseMn, '.mn should not call replaceChildren when unchanged');
  assert.deepEqual(labels.map((n) => n.replaceChildrenCalls), baseLabel, '.lv-label should not call replaceChildren when unchanged');
  assert.deepEqual(
    icons.map((n) => n.setAttrCalls.filter(([k]) => k === 'href').length),
    baseHref,
    'SVG <image> href must not be re-set when identical',
  );
});

test('the rendered sidebar marks all hierarchy steps and removes them when a legacy roster replaces it', () => {
  const doc = {
    createElement: tag => new MiniNode(doc, tag),
    createElementNS: (ns, tag) => new MiniNode(doc, tag, ns),
    createTextNode: String,
  };
  globalThis.document = doc;
  globalThis.window = { matchMedia: () => ({ matches: false }) };
  const host = doc.createElement('div');
  const member = (key, role, captain) => ({key, role, name:key, captain, main:key === 'cap'});
  const old = [member('cap','captain'), member('direct','crew','cap')];
  const render = members => {
    const nodes = fleetMod.memberView({}, members);
    fleetMod.Fleet.renderMemberGroups(doc, host, nodes, 'zh', members, 'dep', {});
    return Object.fromEntries(host.querySelectorAll('.mrow').filter(r => r.dataset.key)
      .map(r => [r.dataset.key, r.dataset.depth]));
  };
  const legacy = {cap:undefined, direct:undefined};
  assert.deepEqual(render(old), legacy);
  assert.deepEqual(render([...old, member('dep','deputy','cap'), member('crew','crew','dep')]),
    {cap:'0', direct:'1', dep:'1', crew:'2'});
  assert.deepEqual(render(old), legacy);
});

test('the English sidebar names the main captain Captain and leaves only roster names in Chinese', () => {
  const doc = {
    createElement: tag => new MiniNode(doc, tag),
    createElementNS: (ns, tag) => new MiniNode(doc, tag, ns),
    createTextNode: String,
  };
  globalThis.document = doc;
  globalThis.window = { matchMedia: () => ({ matches: false }) };
  const savedSeats = globalThis.ClaudeSeats;
  globalThis.ClaudeSeats = { member: row => (row?.key === 'cap' ? { seat: 'unverified' } : null), seatName: () => '待核实' };
  // 名册：书记、主舰长（登记名「主舰长」，memberView 规范成「舰长」）、一个用应用默认名的舰员、
  // 一个真人名的舰员。夹具真名按 SECRETARYEN 口径不译。
  const board = { members: [
    { key: 'clerk', role: 'secretary', name: '值班书记', vendor: 'agy', live: 'busy' },
    { key: 'cap', role: 'captain', main: true, name: '主舰长', vendor: 'Claude', live: 'busy' },
    { key: 'a', role: 'crew', captain: 'cap', name: '舰员甲', vendor: 'agy', live: 'idle' },
    { key: 'b', role: 'crew', captain: 'cap', name: '记录员乙', vendor: 'cursor-agent' },
  ] };
  const paint = lang => {
    const host = doc.createElement('div');
    fleetMod.Fleet.renderMemberGroups(doc, host, fleetMod.memberView(board, board.members), lang, board.members, 'cap', {});
    return host;
  };
  const pieces = (node, out = []) => {
    for (const child of node.children) {
      if (typeof child === 'string') { if (child.trim()) out.push(child); } else pieces(child, out);
    }
    return out;
  };
  const mnOf = (host, key) => host.querySelectorAll('.mrow').find(row => row.dataset.key === key).querySelector('.mn');
  try {
    const en = paint('en');
    assert.deepEqual(pieces(mnOf(en, 'cap')), ['Captain', 'Lead', 'Unverified'],
      'the main captain row shows Captain, then the Lead tag and the seat label as separate spans');
    assert.ok(en.querySelectorAll('.mrow').find(row => row.dataset.key === 'cap').title.startsWith('Captain · '),
      'the hover line starts with the same display name');
    assert.deepEqual(pieces(mnOf(en, 'a')), ['Crew A'], 'app default names go through the existing entries');
    assert.deepEqual(pieces(mnOf(en, 'b')), ['记录员乙'], 'roster names are never translated');
    const shown = ['.mn', '.ms', '.tag', '.rail-seat', '.lv-label', '.cap-none']
      .flatMap(sel => en.querySelectorAll(sel).flatMap(el => pieces(el)));
    const allowed = new Set(['值班书记', '记录员乙']);
    assert.deepEqual(shown.filter(text => /[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]/.test(text) && !allowed.has(text)), [],
      'no Chinese is left in the English sidebar apart from roster names');
    const zh = paint('zh');
    assert.deepEqual(pieces(mnOf(zh, 'cap')), ['舰长', '主', '待核实'], 'the Chinese sidebar keeps 舰长 as before');
    assert.equal(fleetMod.Fleet.tr('舰长', 'en'), 'captain', 'the sentence form of the entry stays lowercase');
  } finally {
    if (savedSeats === undefined) delete globalThis.ClaudeSeats; else globalThis.ClaudeSeats = savedSeats;
  }
});

test('usage.js renderCluster reuses quota meters and token host without teardown across identical/updated polls', () => {
  const doc = {
    createElement: (tag) => new MiniNode(doc, tag),
    createElementNS: (ns, tag) => new MiniNode(doc, tag, ns),
  };
  const cluster = doc.createElement('div');
  const tokenHost = doc.createElement('div');
  const quotaHost = doc.createElement('div');
  const data1 = {
    tokens: { per_min: 1200, spark: [10, 20, 30] },
    quota: [
      { name: 'Claude', week: 42, short: 15, reset: '12-01' },
      { name: 'Codex', week: 25, short: 10, reset: '12-02' },
    ],
  };

  usageMod.renderCluster(cluster, data1, 'zh', tokenHost, quotaHost);
  const firstMeters = quotaHost.all((n) => n.classList.contains('uc-meter'));
  assert.equal(firstMeters.length, 2);
  // Simulate module-layout.js attaching a .quota-provider-icon <img> inside the meter
  const badge = doc.createElement('img');
  badge.className = 'quota-provider-icon';
  firstMeters[0].prepend(badge);

  const tokenRC = tokenHost.replaceChildrenCalls;
  const quotaRC = quotaHost.replaceChildrenCalls;

  // Identical poll should perform zero replaceChildren calls
  usageMod.renderCluster(cluster, structuredClone(data1), 'zh', tokenHost, quotaHost);
  assert.equal(tokenHost.replaceChildrenCalls, tokenRC, 'identical token poll must not rebuild tokenHost');
  assert.equal(quotaHost.replaceChildrenCalls, quotaRC, 'identical quota poll must not rebuild quotaHost');
  assert.equal(quotaHost.all((n) => n.classList.contains('quota-provider-icon'))[0], badge);

  // Changed percentage with same providers should update in-place without destroying meters or <img>
  const data2 = structuredClone(data1);
  data2.quota[0].week = 55;
  usageMod.renderCluster(cluster, data2, 'zh', tokenHost, quotaHost);
  assert.equal(quotaHost.replaceChildrenCalls, quotaRC, 'value-only quota update must update in place');
  assert.equal(quotaHost.all((n) => n.classList.contains('uc-meter'))[0], firstMeters[0]);
  assert.equal(quotaHost.all((n) => n.classList.contains('quota-provider-icon'))[0], badge);
  assert.match(firstMeters[0].textContent, /55%/);
});

test('dock-rail.js removes popup listeners, disconnects observers, and releases popups on close/unmount', async () => {
  const source = await readFile(new URL('../Sources/FleetApp/Resources/web/dock-rail.js', import.meta.url), 'utf8');
  let roActive = 0;
  class FakeRO {
    constructor() { this.on = false; }
    observe() { if (!this.on) { this.on = true; roActive++; } }
    disconnect() { if (this.on) { this.on = false; roActive--; } }
  }
  const released = [];
  const createdPopups = [];
  function makePopup() {
    const winTarget = makeTrackedTarget();
    const bodyTarget = makeTrackedTarget();
    const body = {
      dataset: {}, style: {}, offsetHeight: 80, children: [],
      replaceChildren() { this.children = []; },
      append(...a) { this.children.push(...a); },
      querySelector() { return null; },
      addEventListener: bodyTarget.addEventListener,
      removeEventListener: bodyTarget.removeEventListener,
      _target: bodyTarget,
    };
    const popup = {
      closed: false,
      document: {
        body,
        createElement() { return { className: '', style: {}, textContent: '', dataset: {}, classList: { add() {} }, append() {}, addEventListener() {}, remove() {} }; },
      },
      getComputedStyle: () => ({ rowGap: '0' }),
      addEventListener: winTarget.addEventListener,
      removeEventListener: winTarget.removeEventListener,
      close() { this.closed = true; },
      _target: winTarget,
    };
    createdPopups.push(popup);
    return popup;
  }
  const win = {
    FleetModules: {
      composerOnDesktop: () => true,
      dockMessage() {},
      dockPopup: () => makePopup(),
      releaseDockPopup: (p) => released.push(p),
      composerWidth: () => 520,
    },
    MemberChat: memberChat,
  };
  runInNewContext(source, { window: win, ResizeObserver: FakeRO, setTimeout, clearTimeout });
  let msgs = [];
  const dock = win.DockRail.connect({
    page: () => ({ messages: msgs }),
    roster: () => [],
    quotas: () => [{ name: 'Claude', week: 50 }],
    questions: () => [{ id: 'q1' }],
    renderQuestions() {},
    label: (s) => s,
    replyGroup: () => ({ classList: { add() {} }, dataset: {}, style: {}, offsetWidth: 100, offsetHeight: 30, setAttribute() {}, remove() {} }),
  });
  dock.sent('s1', 'a', 'hi');
  dock.result('s1', 'delivered');
  msgs = [{ id: '1', role: 'user', type: 'text', text: 'hi' }, { id: '2', role: 'assistant', type: 'text', text: 'reply' }];
  dock.observe('a', true);
  dock.show('questions');
  assert.ok(createdPopups.length >= 2, 'expected bubble + detail popups');
  assert.ok(roActive >= 2);

  dock.unmount();
  assert.equal(roActive, 0, 'all ResizeObservers must disconnect on unmount');
  for (const p of createdPopups) {
    assert.equal(p._target.activeCount, 0, 'popup window listeners must be removed on unmount');
    assert.equal(p.document.body._target.activeCount, 0, 'popup body listeners must be removed on unmount');
    assert.ok(released.includes(p), 'releaseDockPopup must be called for closed popups');
  }
});

test('sidebar-members.js removes resize listener, disconnects observer, and releases popup on close', async () => {
  const source = await readFile(new URL('../Sources/FleetApp/Resources/web/sidebar-members.js', import.meta.url), 'utf8');
  let roActive = 0;
  class FakeRO {
    constructor() { this.on = false; }
    observe() { if (!this.on) { this.on = true; roActive++; } }
    disconnect() { if (this.on) { this.on = false; roActive--; } }
  }
  const winTarget = makeTrackedTarget();
  const released = [];
  const doc = {
    documentElement: { lang: 'zh' },
    createElement(tag) { return new MiniNode(doc, tag); },
    importNode(n) { return n; },
    body: null,
  };
  doc.body = new MiniNode(doc, 'body');
  const popup = {
    closed: false,
    document: doc,
    addEventListener: winTarget.addEventListener,
    removeEventListener: winTarget.removeEventListener,
    close() { this.closed = true; },
  };
  const win = {
    FleetModules: { releaseDockPopup: (p) => released.push(p) },
  };
  runInNewContext(source, { window: win, ResizeObserver: FakeRO });
  const mirror = win.SidebarMembers.mirror({ popup: () => popup, menu() {}, pick() {}, toggle() {} });
  const sourceHost = new MiniNode({ documentElement: { lang: 'zh' }, querySelector: () => null }, 'div');
  mirror.paint(sourceHost, [], 'top', null);
  assert.equal(roActive, 1);
  assert.equal(winTarget.activeCount, 1);

  mirror.close();
  assert.equal(roActive, 0, 'sidebar mirror ResizeObserver must disconnect');
  assert.equal(winTarget.activeCount, 0, 'sidebar mirror resize listener must be removed');
  assert.deepEqual(released, [popup], 'sidebar mirror must call releaseDockPopup');
});

test('paper-plane-client.js closes floating overlay popup when composer returns from desktop', async () => {
  const source = await readFile(new URL('../Sources/FleetApp/Resources/web/paper-plane-client.js', import.meta.url), 'utf8');
  let onDesktop = true;
  const released = [];
  const doc = {
    documentElement: { style: {} },
    head: { appendChild() {} },
    body: { style: { cssText: '' }, replaceChildren() {} },
    createElement() { return { style: { cssText: '' }, className: '' }; },
  };
  const popup = { closed: false, document: doc, close() { this.closed = true; } };
  const win = {
    document: {},
    MemberChat: memberChat,
    PaperPlane: {
      create() {
        return {
          launch: () => true, status() {}, observe() {}, shootDown() {}, leave: () => null,
          refresh() {}, setCovered() {}, clear() {}, has: () => false, near: () => false, stats: () => ({ planes: 0 }),
        };
      },
      recallRule: () => ({ ok: true }),
    },
    FleetModules: {
      composerOnDesktop: () => onDesktop,
      dockPopup: () => popup,
      dockMessage() {},
      releaseDockPopup: (p) => released.push(p),
    },
  };
  runInNewContext(source, { window: win, setTimeout, clearTimeout });
  const client = win.PlaneClient.connect({
    features: () => ({ sendPlanes: true }), reduced: () => false, label: (s) => s,
    member: () => ({}), row: () => null, reveal: () => () => {}, post: () => true,
    recalled() {}, dockLand: () => false, chip: () => null, cursor: () => '', secretary: () => '',
  });
  client.refresh();
  assert.equal(popup.closed, false);

  onDesktop = false;
  client.refresh();
  assert.equal(popup.closed, true, 'floating plane popup must be closed when composer leaves desktop');
  assert.deepEqual(released, [popup], 'floating plane popup must call releaseDockPopup');
  assert.equal('__planeNear' in popup, false, '__planeNear closure must be deleted');
});

test('module-layout.js cleans up popup listeners/observers, dockDocuments, and pauses #shell MutationObserver when not editing', async () => {
  const source = await readFile(new URL('../Sources/FleetApp/Resources/web/module-layout.js', import.meta.url), 'utf8');
  let activeRO = 0;
  let activeMO = 0;
  const observedMO = new Map();
  class FakeRO {
    constructor() { this.on = false; }
    observe() { if (!this.on) { this.on = true; activeRO++; } }
    disconnect() { if (this.on) { this.on = false; activeRO--; } }
  }
  class FakeMO {
    constructor() { this.on = false; this.targets = []; }
    observe(target) {
      if (!this.on) { this.on = true; activeMO++; }
      this.targets.push(target);
      observedMO.set(target, (observedMO.get(target) || 0) + 1);
    }
    disconnect() {
      if (this.on) {
        this.on = false;
        activeMO--;
        for (const t of this.targets) observedMO.set(t, Math.max(0, (observedMO.get(t) || 1) - 1));
        this.targets = [];
      }
    }
  }

  class LayoutNode extends MiniNode {
    constructor(doc, tag) {
      super(doc, tag);
      this.id = '';
      this.value = '';
      this.readOnly = false;
      this.placeholder = '';
      this.offsetWidth = 200;
      this.offsetHeight = 60;
      this._target = makeTrackedTarget();
    }
    addEventListener(type, fn) { this._target.addEventListener(type, fn); }
    removeEventListener(type, fn) { this._target.removeEventListener(type, fn); }
    getBoundingClientRect() { return { x: 10, y: 10, left: 10, top: 10, width: 200, height: 60 }; }
    getClientRects() { return [{ width: 200, height: 60 }]; }
    closest() { return null; }
    matches() { return false; }
    before(node) {
      if (!this.parentElement) return;
      this.parentElement.insertBefore(node, this);
    }
    after(node) {
      if (!this.parentElement) return;
      const idx = this.parentElement.children.indexOf(this);
      this.parentElement.insertBefore(node, this.parentElement.children[idx + 1] || null);
    }
    replaceWith(node) {
      if (!this.parentElement) return;
      this.parentElement.insertBefore(node, this);
      this.remove();
    }
    animate() { return { cancel() {} }; }
  }

  const mainDoc = {
    baseURI: 'file:///app/client.html',
    styleSheets: [],
    documentElement: null,
    head: null,
    body: null,
    createElement(tag) {
      const n = new LayoutNode(mainDoc, tag);
      if (tag === 'canvas') n.getContext = () => ({ font: '', measureText: () => ({ width: 20 }) });
      return n;
    },
    createElementNS(ns, tag) { return new LayoutNode(mainDoc, tag); },
    createComment(text) { const c = new LayoutNode(mainDoc, '#comment'); c.data = text; return c; },
    getElementById(id) { return mainDoc.body.all((n) => n.id === id)[0] || null; },
    querySelector(sel) {
      if (sel.startsWith('#')) return mainDoc.getElementById(sel.slice(1));
      return mainDoc.body.querySelector(sel);
    },
    querySelectorAll(sel) {
      if (sel.startsWith('[')) return [];
      return mainDoc.body.querySelectorAll(sel);
    },
  };
  mainDoc.documentElement = new LayoutNode(mainDoc, 'html');
  mainDoc.head = new LayoutNode(mainDoc, 'head');
  mainDoc.body = new LayoutNode(mainDoc, 'body');
  const shell = new LayoutNode(mainDoc, 'div'); shell.id = 'shell';
  const composer = new LayoutNode(mainDoc, 'div'); composer.id = 'sayComposer';
  const textarea = new LayoutNode(mainDoc, 'textarea');
  const cright = new LayoutNode(mainDoc, 'div'); cright.className = 'cright';
  const sendBtn = new LayoutNode(mainDoc, 'button'); sendBtn.className = 'send-btn';
  cright.append(sendBtn);
  composer.append(textarea, cright);
  const pulse = new LayoutNode(mainDoc, 'div'); pulse.id = 'pulse';
  shell.append(composer, pulse);
  mainDoc.body.append(shell);

  const openedPopups = [];
  function openPopup() {
    const winTarget = makeTrackedTarget();
    const docTarget = makeTrackedTarget();
    const pdoc = {
      title: '',
      documentElement: null,
      head: null,
      body: null,
      createElement(tag) { return new LayoutNode(pdoc, tag); },
      createElementNS(ns, tag) { return new LayoutNode(pdoc, tag); },
      addEventListener: docTarget.addEventListener,
      removeEventListener: docTarget.removeEventListener,
      getElementById(id) { return pdoc.body.all((n) => n.id === id)[0] || null; },
      querySelector(sel) { return pdoc.body.querySelector(sel); },
      querySelectorAll(sel) { return pdoc.body.querySelectorAll(sel); },
      _target: docTarget,
    };
    pdoc.documentElement = new LayoutNode(pdoc, 'html');
    pdoc.head = new LayoutNode(pdoc, 'head');
    pdoc.body = new LayoutNode(pdoc, 'body');
    const popup = {
      closed: false,
      innerWidth: 400,
      innerHeight: 200,
      document: pdoc,
      getComputedStyle: () => ({ getPropertyValue: () => '', rowGap: '0', paddingTop: '0', paddingBottom: '0', marginTop: '0', marginBottom: '0' }),
      addEventListener: winTarget.addEventListener,
      removeEventListener: winTarget.removeEventListener,
      close() { this.closed = true; },
      _target: winTarget,
    };
    openedPopups.push(popup);
    return popup;
  }

  const win = {
    document: mainDoc,
    innerWidth: 1000,
    innerHeight: 700,
    FleetModuleTokens: { size: { gap: 8, snap: 10, overlap: 12 }, staleOpacity: 0.6, editTintPercent: 10, color: { light: {}, dark: {} }, modules: { composer: { resize: 'x', radius: 12 }, status: { resize: '', radius: 8 } } },
    Fleet: { state: { features: { modules: true, floatingComposer: true }, board: {}, members: [] }, providerFace: () => ({}) },
    FleetClient: { dockDetached() {} },
    matchMedia: () => ({ matches: false, addEventListener() {} }),
    addEventListener() {},
    removeEventListener() {},
    requestAnimationFrame: (fn) => setTimeout(fn, 0),
    cancelAnimationFrame: (id) => clearTimeout(id),
    open: openPopup,
  };
  runInNewContext(source, {
    window: win, document: mainDoc, innerWidth: 1000, innerHeight: 700,
    ResizeObserver: FakeRO, MutationObserver: FakeMO, matchMedia: win.matchMedia,
    requestAnimationFrame: win.requestAnimationFrame, cancelAnimationFrame: win.cancelAnimationFrame,
    setTimeout, clearTimeout, queueMicrotask, localStorage: null, console,
  });

  win.FleetModules.mount();
  // When not editing, #shell must NOT have an active subtree MutationObserver burning records.
  assert.equal(observedMO.get(shell) || 0, 0, '#shell MutationObserver must be disconnected when editing is false');

  // Toggle editing on -> #shell MutationObserver attaches; off -> disconnects again.
  win.FleetModules.setEditing(true);
  assert.equal(observedMO.get(shell) || 0, 1, '#shell MutationObserver should observe while editing is true');
  win.FleetModules.setEditing(false);
  assert.equal(observedMO.get(shell) || 0, 0, '#shell MutationObserver must disconnect when editing ends');

  const baseRO = activeRO;
  const baseMO = activeMO;
  // Detach composer + status to desktop popups
  win.FleetModules.restore({
    composer: { desktop: true, rect: { x: 100, y: 100, width: 400, height: 140 }, layer: 1 },
    status: { desktop: true, rect: { x: 200, y: 20, width: 90, height: 24 }, layer: 2 },
  });
  assert.equal(openedPopups.length, 2);
  assert.ok(activeRO > baseRO, 'detached modules register ResizeObservers');
  assert.ok(activeMO > baseMO, 'detached modules register MutationObservers');

  // Open a usage detail popup anchored to status, then close it
  const detailNode = new LayoutNode(mainDoc, 'div');
  mainDoc.body.append(detailNode);
  win.FleetModules.openUsage(pulse, detailNode);
  assert.equal(openedPopups.length, 3);
  const usagePopup = openedPopups[2];
  assert.ok(usagePopup._target.activeCount > 0);
  win.FleetModules.closeUsage();
  assert.equal(usagePopup._target.activeCount, 0, 'closeUsage must remove keydown listener');

  // Unmount all detached modules via restore({})
  win.FleetModules.restore({});
  assert.equal(activeRO, baseRO, 'ResizeObserver count must return to baseline after unmounting popups');
  assert.equal(activeMO, baseMO, 'MutationObserver count must return to baseline after unmounting popups');
  for (const p of openedPopups) {
    assert.equal(p._target.activeCount, 0, 'detached popup window listeners must be removed on unmount');
    assert.equal(p.document._target.activeCount, 0, 'detached popup document listeners must be removed on unmount');
  }
  assert.equal(typeof win.FleetModules.releaseDockPopup, 'function', 'releaseDockPopup must be exposed');
});

test('fleet.js buildTimeline keeps chat/exchange IDs and groupTimeline keys stable when oldest entries roll off', () => {
  const doc = { createElement: (tag) => new MiniNode(doc, tag) };
  const host = doc.createElement('div');
  const exchanges = [
    { kind: 'dispatch', ref: 'T1', who: '舰员甲', at: 1000, title: 'first task' },
    { kind: 'receipt', ref: 'T1', who: '舰员甲', at: 1500, title: 'first receipt' },
  ];
  const chat = [
    { ts: '<日期> 10:01', from: '负责人', to: '舰长', text: 'msg 1' },
    { ts: '<日期> 10:02', from: '舰长', to: '负责人', text: 'msg 2' },
    { ts: '<日期> 10:03', from: '负责人', to: '舰长', text: 'msg 3' },
    { ts: '<日期> 10:04', from: '舰长', to: '负责人', text: 'msg 4' },
    { ts: '<日期> 10:04', from: '舰长', to: '负责人', text: 'msg 4' },
  ];

  const t1 = fleetMod.buildTimeline({ exchanges, chat }, 'zh');
  const g1 = motionMod.groupTimeline(t1, 300);
  let created = 0;
  fleetMod.Fleet.reconcile(host, g1, (g) => g.key, (g) => {
    created++;
    const n = doc.createElement('div');
    n.dataset.key = g.key;
    return n;
  }, () => {});
  assert.equal(created, g1.length);
  const droppedTexts = new Set(['first task', 'msg 1']);
  const survivingBefore = new Set(t1.filter((item) => !droppedTexts.has(item.text)).map((item) => item.id));
  const survivingGroupNodes = new Map(
    g1.filter((g) => !g.items.every((item) => droppedTexts.has(item.text)))
      .map((g) => [g.key, host.children.find((n) => n.dataset.key === g.key)]),
  );

  // Simulate sliding window dropping the oldest exchange and oldest chat message, and appending one new chat line.
  const t2 = fleetMod.buildTimeline({
    exchanges: exchanges.slice(1),
    chat: [...chat.slice(1), { ts: '<日期> 10:05', from: '负责人', to: '舰长', text: 'msg 5' }],
  }, 'zh');
  const g2 = motionMod.groupTimeline(t2, 300);
  created = 0;
  fleetMod.Fleet.reconcile(host, g2, (g) => g.key, (g) => {
    created++;
    const n = doc.createElement('div');
    n.dataset.key = g.key;
    return n;
  }, () => {});

  assert.equal(created, 1, 'dropping oldest entries must only create the 1 newly appended group, not rebuild surviving groups');
  for (const item of t2.slice(0, -1)) {
    assert.ok(survivingBefore.has(item.id), `surviving item id ${item.id} must remain unchanged after front shift`);
  }
  for (const [key, node] of survivingGroupNodes) {
    assert.ok(host.children.includes(node), `surviving group DOM node for ${key} must be reused in place`);
  }
});

test('secretary.js render is a no-op when model.ask is false and parent is already hidden and empty', () => {
  const doc = { createElement: (tag) => new MiniNode(doc, tag) };
  const parent = doc.createElement('div');
  secretaryMod.render(parent, { ask: false, lang: 'zh' });
  assert.equal(parent.hidden, true);
  const rcAfterFirst = parent.replaceChildrenCalls;
  secretaryMod.render(parent, { ask: false, lang: 'zh' });
  assert.equal(parent.replaceChildrenCalls, rcAfterFirst, 'repeated hidden no-ask render must not call replaceChildren');
});
