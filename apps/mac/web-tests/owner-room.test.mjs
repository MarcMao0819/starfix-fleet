import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import {readFileSync} from 'node:fs';
import {fileURLToPath} from 'node:url';
import {runInNewContext} from 'node:vm';
import test from 'node:test';

test('owner rooms exercise the shipped member page and frozen board wire in both languages', () => {
  const script = fileURLToPath(new URL('./owner-room-browser.py', import.meta.url));
  execFileSync('python3', [script], {timeout:90000, stdio:'pipe'});
});

test('the room clock floors minutes and uses a valid timestamp only', () => {
  const source = readFileSync(new URL('../Sources/FleetApp/Resources/web/owner-room.js', import.meta.url), 'utf8');
  const window = {FleetPeerChat:{panel:{}}};
  runInNewContext(source, {window});
  const since = '1999-01-02T11:00:00+08:00';
  const start = Date.parse(since);
  const {waitingMinutes} = window.FleetOwnerRoom;
  assert.equal(waitingMinutes(since, start - 1), 0);
  assert.equal(waitingMinutes(since, start + 59_999), 0);
  assert.equal(waitingMinutes(since, start + 599_999), 9);
  assert.equal(waitingMinutes(since, start + 600_000), 10);
  assert.equal(waitingMinutes(null, start), null);
  assert.equal(waitingMinutes('bad', start), null);
});

test('queued and written room rows are reread every third poll', () => {
  const source = readFileSync(new URL('../Sources/FleetApp/Resources/web/owner-room.js', import.meta.url), 'utf8');
  const window = {FleetPeerChat:{panel:{}}};
  runInNewContext(source, {window});
  const {revisitSince} = window.FleetOwnerRoom;
  const written = {rev: 8, delivery: {state: 'delivered', stage: 'written', evidence: 'transcript'}};
  const queued = {rev: 4, delivery: {state: 'queued', stage: 'queued', queue: 'cli'}};
  const settled = {rev: 6, delivery: {state: 'delivered', stage: 'delivered', evidence: 'transcript'}};
  const old = {rev: 9, delivery: {state: 'pending-local'}};
  const screen = {rev: 3, delivery: {state: 'unconfirmed', stage: 'unconfirmed', evidence: 'screen'}};
  assert.equal(revisitSince(10, 1, [written, queued]), 10);
  assert.equal(revisitSince(10, 2, [written, queued]), 10);
  assert.equal(revisitSince(10, 3, [written]), 7);
  assert.equal(revisitSince(10, 3, [queued]), 3);
  assert.equal(revisitSince(10, 3, [settled]), 10);
  assert.equal(revisitSince(10, 3, [old, written]), 7);
  assert.equal(revisitSince(10, 6, [screen]), 2);
  assert.equal(revisitSince(10, 3, [{rev: 5, delivery: {state: 'delivered', stage: 'unconfirmed'}}]), 10);
  assert.equal(revisitSince(10, 3, [{rev: 2, delivery: {state: 'unconfirmed'}}]), 1);
});

test('floating composer external sends validate room state and route delivery results back to external caller', () => {
  const source = readFileSync(new URL('../Sources/FleetApp/Resources/web/owner-room.js', import.meta.url), 'utf8');
  const sentMessages = [];
  const externalEvents = [];
  const makeNode = (tag = 'div', cls = '') => ({
    tag,
    className: cls,
    hidden: false,
    dataset: {},
    style: {},
    children: [],
    classList: { toggle() {} },
    setAttribute() {},
    addEventListener() {},
    appendChild(child) { this.children.push(child); return child; },
    insertBefore(child) { this.children.push(child); return child; },
    replaceChildren(...nodes) { this.children = [...nodes]; },
    remove() {},
    after() {},
  });
  const doc = { ownerDocument: null, hidden: false, addEventListener() {}, removeEventListener() {} };
  doc.ownerDocument = doc;
  const host = {
    ownerDocument: doc,
    querySelector: () => makeNode('div', 'who'),
  };
  const window = {
    localStorage: { getItem: () => null, setItem() {} },
    webkit: { messageHandlers: { fleet: {} } },
    MemberChat: {
      accepted: (s) => s === 'delivered' || s === 'queued',
      deliveryNote: (s) => s || 'failed',
    },
    Fleet: {
      state: { lang: 'zh', boardUrl: 'board-fixture' },
      tr: (k) => k,
      postNative(payload) { sentMessages.push(payload); return true; },
    },
    FleetPeerChat: {
      panel: {
        add: (parent, tag, cls) => { const n = makeNode(tag, cls); parent.appendChild(n); return n; },
        element: (_doc, tag, cls) => makeNode(tag, cls),
        button: (parent, cls, label, onclick) => { const b = makeNode('button', cls); b.textContent = label; b.onclick = onclick; parent.appendChild(b); return b; },
        buildPanel: (_pane, _submit, opts) => {
          const who = makeNode('div', 'who');
          const extra = opts.decorate(makeNode('header'), who);
          return {
            ...extra,
            title: makeNode('span'),
            box: { value: '', placeholder: '', addEventListener() {}, setAttribute() {}, focus() {} },
            send: makeNode('button'),
            jump: makeNode('button'),
            hint: makeNode('p'),
            result: makeNode('p'),
            items: makeNode('div'),
            log: { scrollTop: 0, scrollHeight: 100 },
          };
        },
        drawBubble: () => ({ body: makeNode('div'), foot: makeNode('span') }),
        putRow: (items, entries, id, row, order) => {
          let entry = entries.get(id);
          if (!entry) {
            const node = makeNode('article');
            node.dataset.seq = String(order);
            items.appendChild(node);
            entry = { node, row };
            entries.set(id, entry);
          } else {
            entry.row = row;
            entry.node.dataset.seq = String(order);
          }
          return entry;
        },
        atBottom: () => true,
        restoreDraft(map, key, text) { map.set(key, text); },
        read: async () => ({
          ok: true,
          json: async () => ({ member_key: 'lead-1', member_name: '总舰长', enabled: true, rev: 1, waiting_since: null, rows: [] }),
        }),
      },
    },
  };
  let seq = 0;
  runInNewContext(source, { window, URLSearchParams, AbortController, TextEncoder, setTimeout, clearTimeout, setInterval: () => 1, clearInterval() {}, queueMicrotask });
  const room = window.FleetOwnerRoom.connect({
    home: host,
    mount() {},
    change() {},
    requestID: () => `ext-${++seq}`,
    paintDelivery() {},
    nextVisible: () => true,
    onExternalResult: (...args) => externalEvents.push(args),
  });
  const member = { key: 'lead-1', name: '总舰长', capabilities: ['owner_room'] };
  try {
    assert.equal(room.prefersRoom(member), true);
    assert.equal(room.sync(member, host), true);
    assert.equal(room.sendExternal('   ').ok, false);
    assert.equal(room.sendExternal('收件人已经切换', 'lead-2').ok, false);
    assert.equal(sentMessages.length, 0);
    const okRes = room.sendExternal('你好舰长');
    assert.equal(okRes.ok, true);
    assert.equal(sentMessages.at(-1).room, true);
    assert.equal(sentMessages.at(-1).to, 'lead-1');
    assert.equal(room.receipt(okRes.id, 'delivered'), true);
    assert.deepEqual(externalEvents.at(-1), ['lead-1', 'delivered', '你好舰长', '', false, okRes.id]);

    const failRes = room.sendExternal('断线重试文本');
    assert.equal(room.receipt(failRes.id, 'owner-room-disabled'), true);
    assert.equal(externalEvents.at(-1)[0], 'lead-1');
    assert.equal(externalEvents.at(-1)[2], '断线重试文本');
    assert.equal(externalEvents.at(-1)[4], true);
    assert.equal(externalEvents.at(-1)[5], failRes.id);
  } finally {
    room.sync(null);
  }
});

test('owner room streams member replies smoothly with typing indicator, adaptive poll cadence, and clean finalization', async () => {
  const source = readFileSync(new URL('../Sources/FleetApp/Resources/web/owner-room.js', import.meta.url), 'utf8');
  const timers = [];
  const rafQueue = [];
  let pageQueue = [];
  const makeNode = (tag = 'div', cls = '') => {
    const classes = new Set(String(cls || '').split(/\s+/).filter(Boolean));
    return {
      tag,
      className: cls,
      hidden: false,
      textContent: '',
      dataset: {},
      style: {},
      children: [],
      ownerDocument: null,
      classList: {
        toggle(name, force) {
          const on = force === undefined ? !classes.has(name) : Boolean(force);
          if (on) classes.add(name); else classes.delete(name);
          return on;
        },
        contains: name => classes.has(name),
      },
      setAttribute() {},
      addEventListener() {},
      appendChild(child) { this.children.push(child); return child; },
      insertBefore(child) { this.children.push(child); return child; },
      replaceChildren(...nodes) { this.children = [...nodes]; },
      remove() { this._removed = true; },
      after(sibling) { this._after = sibling; },
    };
  };
  const doc = { ownerDocument: null, hidden: false, addEventListener() {}, removeEventListener() {} };
  doc.ownerDocument = doc;
  const host = { ownerDocument: doc, querySelector: () => makeNode('div', 'who') };
  let waitingNode, itemsNode;
  const bubbleBodies = new Map();
  const window = {
    localStorage: { getItem: () => null, setItem() {} },
    matchMedia: () => ({ matches: false }),
    requestAnimationFrame: fn => { rafQueue.push(fn); return rafQueue.length; },
    cancelAnimationFrame() {},
    MemberChat: { accepted: () => true, deliveryNote: s => s },
    Fleet: { state: { lang: 'zh', boardUrl: 'board-stream' }, tr: k => k, postNative: () => true },
    FleetPeerChat: {
      panel: {
        add: (parent, tag, cls) => { const n = makeNode(tag, cls); n.ownerDocument = doc; parent.appendChild(n); return n; },
        element: (_doc, tag, cls) => { const n = makeNode(tag, cls); n.ownerDocument = doc; return n; },
        button: (parent, cls, label, onclick) => { const b = makeNode('button', cls); b.textContent = label; b.onclick = onclick; parent.appendChild(b); return b; },
        buildPanel: (_pane, _submit, opts) => {
          const who = makeNode('div', 'who');
          const extra = opts.decorate(makeNode('header'), who);
          waitingNode = extra.waiting;
          itemsNode = makeNode('div');
          return {
            ...extra,
            title: makeNode('span'),
            box: { value: '', placeholder: '', addEventListener() {}, setAttribute() {}, focus() {} },
            send: makeNode('button'),
            jump: makeNode('button'),
            hint: makeNode('p'),
            result: makeNode('p'),
            items: itemsNode,
            log: { scrollTop: 0, scrollHeight: 200 },
          };
        },
        drawBubble: (node, opts) => {
          let body = bubbleBodies.get(node);
          if (!body) { body = makeNode('div', 'chat-bubble'); body.ownerDocument = doc; bubbleBodies.set(node, body); }
          node.dataset.seq = String(opts.order);
          body.textContent = opts.text;
          return { body, foot: makeNode('span') };
        },
        putRow: (items, entries, id, row, order) => {
          let entry = entries.get(id);
          if (!entry) {
            const node = makeNode('article');
            node.dataset.seq = String(order);
            items.appendChild(node);
            entry = { node, row };
            entries.set(id, entry);
          } else {
            entry.row = row;
          }
          return entry;
        },
        atBottom: () => true,
        restoreDraft() {},
        read: async () => ({
          ok: true,
          json: async () => pageQueue.shift(),
        }),
      },
    },
  };
  const setTimeoutSpy = (fn, ms) => { timers.push({ fn, ms }); return timers.length; };
  runInNewContext(source, {
    window, URLSearchParams, AbortController, TextEncoder, Date,
    setTimeout: setTimeoutSpy, clearTimeout() {}, setInterval: () => 1, clearInterval() {}, queueMicrotask,
  });
  const room = window.FleetOwnerRoom.connect({
    home: host, mount() {}, change() {}, requestID: () => 'req-1',
    paintDelivery() {}, nextVisible: () => true,
  });

  // 1) Initial load with existing owner message -> idle poll cadence.
  pageQueue.push({
    member_key: 'lead-1', member_name: '总舰长', enabled: true, rev: 10, waiting_since: null,
    rows: [{ id: 'say-1', rev: 10, at: '1999-01-02T10:00:00+08:00', from: 'owner', text: '进度如何', delivery: { state: 'delivered' } }],
  });
  room.sync({ key: 'lead-1', name: '总舰长', capabilities: ['owner_room'] }, host);
  await new Promise(r => setTimeout(r, 0));
  assert.equal(timers.at(-1).ms, 2000);

  // 2) Member starts streaming -> typing indicator + 260ms fast poll + smooth RAF reveal.
  pageQueue.push({
    member_key: 'lead-1', member_name: '总舰长', enabled: true, rev: 20, waiting_since: null,
    rows: [{ id: 'room-1', rev: 20, at: '1999-01-02T10:00:05+08:00', from: 'member', from_key: 'lead-1', text: '第一段已经整理好了', streaming: true, files: [] }],
  });
  await timers.at(-1).fn();
  assert.equal(timers.at(-1).ms, 260);
  assert.equal(waitingNode.hidden, false);
  assert.equal(waitingNode.classList.contains('is-streaming'), true);
  assert.equal(waitingNode.textContent, '总舰长 正在输入…');
  const streamNode = itemsNode.children[1];
  assert.equal(streamNode.classList.contains('is-streaming'), true);
  assert.equal(streamNode.dataset.streaming, 'true');
  const body = bubbleBodies.get(streamNode);
  assert.ok(rafQueue.length > 0, 'streaming delta should animate via rAF');
  while (rafQueue.length) rafQueue.shift()();
  assert.equal(body.textContent, '第一段已经整理好了');

  // 3) Final update settles text immediately, clears streaming state, preserves started_rev order, returns to 2000ms poll.
  pageQueue.push({
    member_key: 'lead-1', member_name: '总舰长', enabled: true, rev: 35, waiting_since: null,
    rows: [{ id: 'room-1', rev: 35, started_rev: 20, at: '1999-01-02T10:00:08+08:00', from: 'member', from_key: 'lead-1', text: '第一段已经整理好了，全部完成。', streaming: false, files: [] }],
  });
  await timers.at(-1).fn();
  assert.equal(timers.at(-1).ms, 2000);
  assert.equal(streamNode.classList.contains('is-streaming'), false);
  assert.equal(streamNode.dataset.streaming, undefined);
  assert.equal(streamNode.dataset.seq, '20');
  assert.equal(body.textContent, '第一段已经整理好了，全部完成。');
  assert.equal(waitingNode.classList.contains('is-streaming'), false);
  assert.equal(waitingNode.hidden, true);

  // 4) Unchanged text stays streaming at 46s. At 90s the caret and typing hint stop, with no local interrupt mark.
  //    A board interrupted snapshot adds the mark. New text resumes streaming.
  const realNow = Date.now;
  let fakeNow = realNow();
  Date.now = () => fakeNow;
  const memberPage = (rev, rows) => ({
    member_key: 'lead-1', member_name: '总舰长', enabled: true, rev, waiting_since: null, rows,
  });
  const liveAfter = node => (node && !node._removed ? node : null);
  try {
    pageQueue.push(memberPage(50, [{
      id: 'room-2', rev: 50, at: '1999-01-02T10:01:00+08:00', from: 'member', from_key: 'lead-1',
      text: '半截消息', streaming: true, files: [],
    }]));
    await timers.at(-1).fn();
    const staleNode = itemsNode.children[2];
    const staleBody = bubbleBodies.get(staleNode);
    assert.equal(staleNode.classList.contains('is-streaming'), true);
    assert.equal(timers.at(-1).ms, 260);

    fakeNow += 46000;
    pageQueue.push(memberPage(50, []));
    await timers.at(-1).fn();
    assert.equal(staleNode.classList.contains('is-streaming'), true);
    assert.equal(staleNode.classList.contains('is-interrupted'), false);
    assert.equal(timers.at(-1).ms, 260);

    fakeNow += 45000;
    pageQueue.push(memberPage(51, []));
    await timers.at(-1).fn();
    assert.equal(staleBody.textContent, '半截消息');
    assert.equal(staleNode.classList.contains('is-streaming'), false);
    assert.equal(staleNode.dataset.streaming, undefined);
    assert.equal(staleNode.classList.contains('is-interrupted'), false);
    assert.equal(liveAfter(staleBody._after), null);
    assert.equal(waitingNode.classList.contains('is-streaming'), false);
    assert.equal(waitingNode.hidden, true);
    assert.equal(timers.at(-1).ms, 2000);

    pageQueue.push(memberPage(52, [{
      id: 'room-2', rev: 52, at: '1999-01-02T10:01:00+08:00', from: 'member', from_key: 'lead-1',
      text: '半截消息', streaming: false, interrupted: true, files: [],
    }]));
    await timers.at(-1).fn();
    assert.equal(staleBody.textContent, '半截消息');
    assert.equal(staleNode.classList.contains('is-streaming'), false);
    assert.equal(staleNode.classList.contains('is-interrupted'), true);
    assert.equal(liveAfter(staleBody._after)?.textContent, '没说完（中断）');

    pageQueue.push(memberPage(53, [{
      id: 'room-2', rev: 53, at: '1999-01-02T10:02:00+08:00', from: 'member', from_key: 'lead-1',
      text: '半截消息又续上了', streaming: true, files: [],
    }]));
    await timers.at(-1).fn();
    assert.equal(staleNode.classList.contains('is-streaming'), true);
    assert.equal(staleNode.dataset.streaming, 'true');
    assert.equal(staleNode.classList.contains('is-interrupted'), false);
    assert.equal(waitingNode.classList.contains('is-streaming'), true);
    assert.equal(waitingNode.hidden, false);
    assert.equal(timers.at(-1).ms, 260);
  } finally {
    Date.now = realNow;
  }
});

test('owner room jumps to latest on re-entry and supports clickable session flag navigation', async () => {
  const source = readFileSync(new URL('../Sources/FleetApp/Resources/web/owner-room.js', import.meta.url), 'utf8');
  const rafQueue = [];
  let pageQueue = [];
  const listeners = new WeakMap();
  const makeNode = (tag = 'div', cls = '') => {
    const classes = new Set(String(cls || '').split(/\s+/).filter(Boolean));
    const node = {
      tag,
      className: cls,
      hidden: false,
      textContent: '',
      dataset: {},
      style: {},
      children: [],
      offsetTop: 0,
      offsetHeight: 32,
      clientHeight: 300,
      ownerDocument: null,
      classList: {
        toggle(name, force) {
          const on = force === undefined ? !classes.has(name) : Boolean(force);
          if (on) classes.add(name); else classes.delete(name);
          return on;
        },
        contains: name => classes.has(name),
      },
      setAttribute() {},
      addEventListener(type, fn) {
        if (!listeners.has(node)) listeners.set(node, {});
        (listeners.get(node)[type] ||= []).push(fn);
      },
      dispatch(type, ev = {}) {
        for (const fn of (listeners.get(node)?.[type] || [])) fn(ev);
      },
      appendChild(child) { this.children.push(child); child.parentNode = this; return child; },
      insertBefore(child) { this.children.push(child); child.parentNode = this; return child; },
      replaceChildren(...nodes) { this.children = [...nodes]; for (const n of nodes) n.parentNode = this; },
      remove() {},
      after() {},
      closest(sel) {
        if (sel === '[data-flag-idx]' && this.dataset?.flagIdx !== undefined) return this;
        return null;
      },
    };
    return node;
  };
  const doc = { ownerDocument: null, hidden: false, addEventListener() {}, removeEventListener() {} };
  doc.ownerDocument = doc;
  const host = { ownerDocument: doc, querySelector: () => makeNode('div', 'who') };
  let paneNode, logNode, itemsNode, jumpNode;
  const window = {
    localStorage: { getItem: () => null, setItem() {} },
    matchMedia: () => ({ matches: true }),
    requestAnimationFrame: fn => { rafQueue.push(fn); return rafQueue.length; },
    cancelAnimationFrame() {},
    MemberChat: { accepted: () => true, deliveryNote: s => s },
    Fleet: { state: { lang: 'zh', boardUrl: 'board-flag' }, tr: k => k, postNative: () => true },
    FleetPeerChat: {
      panel: {
        add: (parent, tag, cls, text) => {
          const n = makeNode(tag, cls);
          n.ownerDocument = doc;
          if (text !== undefined) n.textContent = text;
          parent.appendChild(n);
          return n;
        },
        element: (_doc, tag, cls) => { const n = makeNode(tag, cls); n.ownerDocument = doc; return n; },
        button: (parent, cls, label, onclick) => {
          const b = makeNode('button', cls);
          b.textContent = label;
          b.onclick = onclick;
          parent.appendChild(b);
          return b;
        },
        buildPanel: (pane, _submit, opts) => {
          paneNode = pane;
          const who = makeNode('div', 'who');
          const extra = opts.decorate(makeNode('header'), who);
          itemsNode = makeNode('div', 'chat-items');
          jumpNode = makeNode('button', 'chat-jump');
          jumpNode.hidden = true;
          logNode = makeNode('div', 'chat-transcript');
          logNode.scrollTop = 0;
          logNode.scrollHeight = 1200;
          logNode.clientHeight = 300;
          logNode.scrollTo = ({ top }) => { logNode.scrollTop = top; };
          return {
            ...extra,
            title: makeNode('span'),
            box: { value: '', placeholder: '', addEventListener() {}, setAttribute() {}, focus() {} },
            send: makeNode('button'),
            jump: jumpNode,
            hint: makeNode('p'),
            result: makeNode('p'),
            items: itemsNode,
            log: logNode,
          };
        },
        drawBubble: (node, opts) => {
          node.dataset.seq = String(opts.order);
          return { body: makeNode('div', 'chat-bubble'), foot: makeNode('span') };
        },
        putRow: (items, entries, id, row, order) => {
          let entry = entries.get(id);
          if (!entry) {
            const node = makeNode('article', 'peer-chat-message');
            node.dataset.seq = String(order);
            node.offsetTop = (items.children.length + 1) * 200;
            items.appendChild(node);
            entry = { node, row };
            entries.set(id, entry);
          } else {
            entry.row = row;
          }
          return entry;
        },
        atBottom: log => log.scrollHeight - log.scrollTop - log.clientHeight < 12,
        restoreDraft() {},
        read: async () => ({
          ok: true,
          json: async () => pageQueue.shift(),
        }),
      },
    },
  };
  runInNewContext(source, {
    window, URLSearchParams, AbortController, TextEncoder,
    setTimeout: () => 1, clearTimeout() {}, setInterval: () => 1, clearInterval() {}, queueMicrotask,
  });
  const room = window.FleetOwnerRoom.connect({
    home: host, mount() {}, change() {}, requestID: () => 'req-1',
    paintDelivery() {}, nextVisible: () => true,
  });
  const memberA = { key: 'lead-a', name: '甲舰长', capabilities: ['owner_room'] };
  const memberB = { key: 'lead-b', name: '乙舰长', capabilities: ['owner_room'] };

  pageQueue.push({
    member_key: 'lead-a', member_name: '甲舰长', enabled: true, rev: 3, waiting_since: null,
    rows: [
      { id: 'o-1', rev: 1, at: '1999-01-02T10:00:00+08:00', from: 'owner', text: '先看第一项' },
      { id: 'm-1', rev: 2, at: '1999-01-02T10:01:00+08:00', from: 'member', from_key: 'lead-a', text: '第一项已完成。' },
      { id: 'm-2', rev: 3, at: '1999-01-02T10:02:00+08:00', from: 'member', from_key: 'lead-a', text: '第二项也已收口。' },
    ],
  });
  room.sync(memberA, host);
  await new Promise(r => setTimeout(r, 0));
  while (rafQueue.length) rafQueue.shift()();
  assert.equal(logNode.scrollTop, 1200);

  // Locate native flag rail inside #ownerRoomPane and click tick #1 -> jumps to reply m-1.
  const flagAnchor = paneNode.children.find(n => n.className === 'chat-flag-anchor');
  assert.ok(flagAnchor && flagAnchor.hidden === false);
  const flagRail = flagAnchor.children[0];
  const flagTicks = flagRail.children[0];
  assert.equal(flagTicks.children.length, 2, 'only member replies should be indexed in session flag');
  const firstTick = flagTicks.children[0];
  flagRail.dispatch('click', { target: firstTick });
  assert.ok(logNode.scrollTop < 1200, 'clicking session flag tick should scroll to the selected reply');
  assert.equal(itemsNode.children[1].classList.contains('chat-flag-flash'), true);

  // Switch away to member B, then switch back to member A -> must snap straight to latest message.
  pageQueue.push({ member_key: 'lead-b', member_name: '乙舰长', enabled: true, rev: 1, waiting_since: null, rows: [] });
  room.sync(memberB, host);
  await new Promise(r => setTimeout(r, 0));

  logNode.scrollHeight = 1600;
  pageQueue.push({
    member_key: 'lead-a', member_name: '甲舰长', enabled: true, rev: 4, waiting_since: null,
    rows: [{ id: 'm-3', rev: 4, at: '1999-01-02T10:03:00+08:00', from: 'member', from_key: 'lead-a', text: '最新一条回复。' }],
  });
  room.sync(memberA, host);
  assert.equal(logNode.scrollTop, 1600, 're-entering room should immediately jump to latest');
  await new Promise(r => setTimeout(r, 0));
  while (rafQueue.length) rafQueue.shift()();
  assert.equal(logNode.scrollTop, 1600, 're-entry poll merge should stay pinned at latest');
  assert.equal(jumpNode.hidden, true);
});

function roomHarness(source, {reduce = false, now, hangReads = false, onRead} = {}) {
  const pending = new Map();
  const parked = [];
  const frames = new Map();
  const intervals = new Map();
  const rafQueue = [];
  const paints = [];
  const pageQueue = [];
  let seq = 0;
  let reduceMotion = reduce;
  const makeNode = (tag = 'div', cls = '') => {
    const classes = new Set(String(cls || '').split(/\s+/).filter(Boolean));
    return {
      tag, className: cls, hidden: false, textContent: '', dataset: {}, style: {}, children: [], ownerDocument: null,
      classList: {
        toggle(name, force) {
          const on = force === undefined ? !classes.has(name) : Boolean(force);
          if (on) classes.add(name); else classes.delete(name);
          return on;
        },
        contains: name => classes.has(name),
      },
      setAttribute() {}, addEventListener() {},
      appendChild(child) { this.children.push(child); return child; },
      insertBefore(child) { this.children.push(child); return child; },
      replaceChildren(...nodes) { this.children = [...nodes]; },
      remove() { this._removed = true; },
      after(sibling) { this._after = sibling; },
    };
  };
  const doc = {ownerDocument: null, hidden: false, addEventListener() {}, removeEventListener() {}};
  doc.ownerDocument = doc;
  const host = {ownerDocument: doc, querySelector: () => makeNode('div', 'who')};
  let waitingNode, itemsNode;
  const bubbleBodies = new Map();
  const window = {
    localStorage: {getItem: () => null, setItem() {}},
    matchMedia: () => ({matches: reduceMotion}),
    requestAnimationFrame: fn => { const id = ++seq; frames.set(id, fn); rafQueue.push(fn); return id; },
    cancelAnimationFrame: id => { frames.delete(id); },
    MemberChat: {accepted: () => true, deliveryNote: s => s},
    Fleet: {state: {lang: 'zh', boardUrl: 'board-stream'}, tr: k => k, postNative: () => true},
    FleetPeerChat: {
      panel: {
        add: (parent, tag, cls) => { const n = makeNode(tag, cls); n.ownerDocument = doc; parent.appendChild(n); return n; },
        element: (_doc, tag, cls) => { const n = makeNode(tag, cls); n.ownerDocument = doc; return n; },
        button: (parent, cls, label, onclick) => { const b = makeNode('button', cls); b.textContent = label; b.onclick = onclick; parent.appendChild(b); return b; },
        buildPanel: (_pane, _submit, opts) => {
          const extra = opts.decorate(makeNode('header'), makeNode('div', 'who'));
          waitingNode = extra.waiting;
          itemsNode = makeNode('div');
          return {...extra, title: makeNode('span'),
            box: {value: '', placeholder: '', addEventListener() {}, setAttribute() {}, focus() {}},
            send: makeNode('button'), jump: makeNode('button'), hint: makeNode('p'), result: makeNode('p'),
            items: itemsNode, log: {scrollTop: 0, scrollHeight: 200}};
        },
        drawBubble: (node, opts) => {
          let body = bubbleBodies.get(node);
          if (!body) { body = makeNode('div', 'chat-bubble'); body.ownerDocument = doc; bubbleBodies.set(node, body); }
          node.dataset.seq = String(opts.order);
          body.textContent = opts.text;
          return {body, foot: makeNode('span')};
        },
        putRow: (items, entries, id, row, order) => {
          let entry = entries.get(id);
          if (!entry) {
            const node = makeNode('article');
            node.dataset.seq = String(order);
            items.appendChild(node);
            entry = {node, row};
            entries.set(id, entry);
          } else entry.row = row;
          return entry;
        },
        atBottom: () => true,
        restoreDraft() {},
        read: (_board, _ns, path) => hangReads
          ? new Promise(resolve => parked.push(resolve))
          : Promise.resolve({ok: true, json: async () => (onRead ? onRead(path) : pageQueue.shift())}),
      },
    },
  };
  const setTimeoutSpy = (fn, ms) => { const id = ++seq; pending.set(id, {fn, ms}); return id; };
  runInNewContext(source, {
    window, URLSearchParams, AbortController, TextEncoder, Date,
    setTimeout: setTimeoutSpy, clearTimeout: id => pending.delete(id),
    setInterval: () => { const id = ++seq; intervals.set(id, true); return id; },
    clearInterval: id => intervals.delete(id),
    queueMicrotask,
  });
  let shown = true;
  const room = window.FleetOwnerRoom.connect({
    home: host, mount() {}, change() {}, requestID: () => 'req-1',
    paintDelivery: (...args) => paints.push(args), nextVisible: () => shown, now,
  });
  const member = {key: 'lead-1', name: '总舰长', capabilities: ['owner_room']};
  const page = (rev, rows) => ({
    member_key: 'lead-1', member_name: '总舰长', enabled: true, rev, waiting_since: null, rows,
  });
  return {
    room, member, host, page, paints, pageQueue, pending, frames, intervals, rafQueue,
    waitingNode: () => waitingNode, itemsNode: () => itemsNode, bubbleBodies, window,
    setShown: value => { shown = value; },
    setReduce: value => { reduceMotion = value; },
    releaseReads() {
      while (parked.length) parked.shift()({ok: false, json: async () => ({})});
    },
  };
}

test('a board interrupted member row keeps the partial text and the interrupted mark', async () => {
  const source = readFileSync(new URL('../Sources/FleetApp/Resources/web/owner-room.js', import.meta.url), 'utf8');
  const ui = roomHarness(source);
  const row = {
    id: 'room-9', rev: 4, started_rev: 4, at: '1999-01-02T10:00:00+08:00', from: 'member', from_key: 'lead-1',
    text: '说到一半', streaming: false, interrupted: true, files: [],
  };
  ui.pageQueue.push(ui.page(4, [row]));
  ui.room.sync(ui.member, ui.host);
  await new Promise(r => setTimeout(r, 0));
  const node = ui.itemsNode().children[0];
  const body = ui.bubbleBodies.get(node);
  assert.equal(ui.itemsNode().children.length, 1);
  assert.equal(body.textContent, '说到一半');
  assert.equal(node.classList.contains('is-streaming'), false);
  assert.equal(node.dataset.streaming, undefined);
  assert.equal(node.classList.contains('is-interrupted'), true);
  assert.equal(body._after.textContent, '没说完（中断）');
  assert.equal(ui.waitingNode().classList.contains('is-streaming'), false);
  assert.equal([...ui.pending.values()].at(-1).ms, 2000);
  ui.pageQueue.push(ui.page(5, [{...row, rev: 5}]));
  await [...ui.pending.values()].at(-1).fn();
  assert.equal(ui.itemsNode().children.length, 1);
  assert.equal(node.dataset.seq, '4');
  assert.equal(body.textContent, '说到一半');
  assert.equal(body._after.textContent, '没说完（中断）');
  ui.window.Fleet.state.lang = 'en';
  ui.room.repaintRows();
  assert.equal(body._after.textContent, 'Interrupted');
});

test('owner delivery is painted once while member snapshots with the same reply id stream and then settle', async () => {
  const source = readFileSync(new URL('../Sources/FleetApp/Resources/web/owner-room.js', import.meta.url), 'utf8');
  const ui = roomHarness(source);
  const owner = {
    id: 'say-1', rev: 2, at: '1999-01-02T10:00:00+08:00', from: 'owner', text: '在吗',
    delivery: {state: 'queued'},
  };
  const member = (rev, text, streaming) => ({
    id: 'room-1', rev, started_rev: 3, at: '1999-01-02T10:00:01+08:00', from: 'member', from_key: 'lead-1',
    text, streaming, re: 'say-1', files: [],
  });
  ui.pageQueue.push(ui.page(2, [owner]));
  ui.room.sync(ui.member, ui.host);
  await new Promise(r => setTimeout(r, 0));
  for (const [rev, text, streaming] of [[3, '在', true], [4, '在的', true], [5, '在的，说完了', false]]) {
    ui.pageQueue.push(ui.page(rev, [{...owner, rev}, member(rev, text, streaming)]));
    await [...ui.pending.values()].at(-1).fn();
  }
  assert.equal(ui.paints.length, 1);
  assert.equal(ui.paints[0][1].deliveryStatus, 'queued');
  assert.equal(ui.itemsNode().children.filter(node => node.dataset.seq === '3').length, 1);
});

test('room delivery follows later stages of the same receipt after the native delivery reply', async () => {
  const source = readFileSync(new URL('../Sources/FleetApp/Resources/web/owner-room.js', import.meta.url), 'utf8');
  const owner = {id: 'say-stage', rev: 2, at: '1999-01-02T10:00:00+08:00', from: 'owner', text: '继续'};
  let delivery = {state: 'queued', stage: 'queued', queue: 'deferred', evidence: 'transcript'};
  const ui = roomHarness(source, {
    onRead(path) {
      const since = new URLSearchParams(path.split('?')[1]).get('since');
      return ui.page(2, since === null || Number(since) < owner.rev ? [{...owner, delivery}] : []);
    },
  });
  const fields = () => {
    const item = ui.paints.at(-1)[1];
    return [item.deliveryStatus, item.deliveryStage, item.deliveryEvidence, item.deliveryQueue];
  };
  const revisit = async () => {
    for (let i = 0; i < 3; i += 1) await [...ui.pending.values()].at(-1).fn();
  };
  try {
    ui.room.sync(ui.member, ui.host);
    await new Promise(resolve => setTimeout(resolve, 0));
    const bubble = ui.itemsNode().children[0];
    assert.deepEqual(fields(), ['queued', 'queued', 'transcript', 'deferred']);
    delivery = {...delivery, queue: 'cli'};
    await revisit();
    assert.deepEqual(fields(), ['queued', 'queued', 'transcript', 'cli']);
    assert.equal(ui.room.receipt(owner.id, 'delivered'), true);
    assert.deepEqual(fields(), ['queued', 'queued', 'transcript', 'cli']);
    delivery = {state: 'delivered', stage: 'written', evidence: 'transcript'};
    await revisit();
    assert.deepEqual(fields(), ['delivered', 'written', 'transcript', undefined]);
    delivery = {state: 'unconfirmed', stage: 'unconfirmed', evidence: 'transcript'};
    await revisit();
    assert.deepEqual(fields(), ['unconfirmed', 'unconfirmed', 'transcript', undefined]);
    delivery = {state: 'delivered', stage: 'delivered', evidence: 'transcript'};
    await revisit();
    assert.deepEqual(fields(), ['delivered', 'delivered', 'transcript', undefined]);
    assert.deepEqual(ui.itemsNode().children, [bubble]);
  } finally {
    ui.room.sync(null);
  }
});

test('a reduced-motion frame shows the whole reply and stop drops timers', async () => {
  const source = readFileSync(new URL('../Sources/FleetApp/Resources/web/owner-room.js', import.meta.url), 'utf8');
  const hung = roomHarness(source, {hangReads: true});
  hung.room.sync(hung.member, hung.host);
  assert.equal(hung.pending.size, 1);
  hung.setShown(false);
  hung.room.visibility();
  assert.equal(hung.pending.size, 0);
  assert.equal(hung.intervals.size, 0);
  hung.setShown(true);
  hung.room.visibility();
  assert.equal(hung.pending.size, 1);
  hung.room.sync({key: 'lead-2', name: '副舰长', capabilities: ['owner_room']}, hung.host);
  assert.equal(hung.pending.size, 1);
  hung.releaseReads();

  const ui = roomHarness(source);
  const text = '甲乙丙丁戊己庚辛壬癸甲乙丙丁戊己庚辛';
  ui.pageQueue.push(ui.page(7, [{
    id: 'say-7', rev: 7, at: '1999-01-02T09:00:00+08:00', from: 'owner', text: '开始', delivery: {state: 'delivered'},
  }]));
  ui.room.sync(ui.member, ui.host);
  await new Promise(r => setTimeout(r, 0));
  ui.pageQueue.push(ui.page(8, [{
    id: 'room-8', rev: 8, started_rev: 8, at: '1999-01-02T10:00:00+08:00', from: 'member', from_key: 'lead-1',
    text, streaming: true, files: [],
  }]));
  await [...ui.pending.values()].at(-1).fn();
  const body = ui.bubbleBodies.get(ui.itemsNode().children[1]);
  assert.ok(ui.rafQueue.length > 0);
  ui.setReduce(true);
  let jumped = false;
  while (ui.rafQueue.length) {
    const prior = body.textContent;
    ui.rafQueue.shift()();
    if (body.textContent === prior) continue;
    assert.equal(body.textContent, text);
    jumped = true;
    break;
  }
  assert.equal(jumped, true);
});

test('streaming reveal does not cut a UTF-16 surrogate pair', async () => {
  const source = readFileSync(new URL('../Sources/FleetApp/Resources/web/owner-room.js', import.meta.url), 'utf8');
  const ui = roomHarness(source);
  const text = '进度' + '😀'.repeat(12);
  ui.pageQueue.push(ui.page(5, [{
    id: 'say-6', rev: 5, at: '1999-01-02T09:00:00+08:00', from: 'owner', text: '开始', delivery: {state: 'delivered'},
  }]));
  ui.room.sync(ui.member, ui.host);
  await new Promise(r => setTimeout(r, 0));
  ui.pageQueue.push(ui.page(6, [{
    id: 'room-6', rev: 6, started_rev: 6, at: '1999-01-02T10:00:00+08:00', from: 'member', from_key: 'lead-1',
    text, streaming: true, files: [],
  }]));
  await [...ui.pending.values()].at(-1).fn();
  const body = ui.bubbleBodies.get(ui.itemsNode().children[1]);
  const seen = [];
  while (ui.rafQueue.length) {
    const frame = ui.rafQueue.shift();
    frame();
    seen.push(body.textContent);
    assert.equal(text.startsWith(body.textContent), true);
    const last = body.textContent.charCodeAt(body.textContent.length - 1);
    assert.equal(last >= 0xd800 && last <= 0xdbff, false);
  }
  assert.ok(seen.length > 1);
  assert.equal(body.textContent, text);
});

test('interrupted bubbles are styled apart from a settled bubble', () => {
  const css = readFileSync(new URL('../Sources/FleetApp/Resources/web/peer-chat.css', import.meta.url), 'utf8');
  assert.match(css, /#ownerRoomPane \.peer-chat-message\.is-interrupted \.chat-bubble \{[^}]*box-shadow/);
  assert.match(css, /\.owner-room-interrupted \{[^}]*var\(--warn\)/);
  assert.doesNotMatch(css, /\.is-interrupted[^{]*\{[^}]*animation:\s*owner-room-caret/);
});

test('locally stale streaming member row rewinds since to fetch board interrupted tag and stops rewinding once marked', async () => {
  const source = readFileSync(new URL('../Sources/FleetApp/Resources/web/owner-room.js', import.meta.url), 'utf8');
  let fakeNow = 1_700_000_000_000;
  const seenSince = [];
  const streamingRow = {
    id: 'room-stale', rev: 20, started_rev: 20, at: '1999-01-02T10:00:00+08:00',
    from: 'member', from_key: 'lead-1', text: '写到第二段进程被杀', streaming: true, files: [],
  };
  const ui = roomHarness(source, {
    now: () => fakeNow,
    onRead(path) {
      const params = new URLSearchParams(path.split('?')[1] || '');
      const sinceRaw = params.get('since');
      seenSince.push(sinceRaw);
      if (sinceRaw === null) {
        return ui.page(20, [streamingRow]);
      }
      if (Number(sinceRaw) < 20 && fakeNow >= 1_700_000_090_000) {
        return ui.page(20, [{...streamingRow, streaming: false, interrupted: true}]);
      }
      return ui.page(20, []);
    },
  });
  try {
    ui.room.sync(ui.member, ui.host);
    await new Promise(r => setTimeout(r, 0));
    const node = ui.itemsNode().children[0];
    const body = ui.bubbleBodies.get(node);
    assert.equal(node.classList.contains('is-streaming'), true);
    assert.equal(node.classList.contains('is-interrupted'), false);

    fakeNow += 91_000;
    for (let i = 0; i < 3; i += 1) {
      await [...ui.pending.values()].at(-1).fn();
    }
    assert.equal(seenSince.includes('19'), true, `expected rewind since=19, got ${JSON.stringify(seenSince)}`);
    assert.equal(node.classList.contains('is-streaming'), false);
    assert.equal(node.classList.contains('is-interrupted'), true);
    assert.equal(body._after?.textContent, '没说完（中断）');

    const afterMark = seenSince.length;
    for (let i = 0; i < 3; i += 1) {
      await [...ui.pending.values()].at(-1).fn();
    }
    assert.deepEqual(seenSince.slice(afterMark), ['20', '20', '20']);
  } finally {
    ui.room.sync(null);
  }
});

test('active streaming member row under 90s does not rewind since', async () => {
  const source = readFileSync(new URL('../Sources/FleetApp/Resources/web/owner-room.js', import.meta.url), 'utf8');
  let fakeNow = 1_700_000_000_000;
  const seenSince = [];
  const streamingRow = {
    id: 'room-live', rev: 20, started_rev: 20, at: '1999-01-02T10:00:00+08:00',
    from: 'member', from_key: 'lead-1', text: '正在正常流式输出', streaming: true, files: [],
  };
  const ui = roomHarness(source, {
    now: () => fakeNow,
    onRead(path) {
      const params = new URLSearchParams(path.split('?')[1] || '');
      const sinceRaw = params.get('since');
      seenSince.push(sinceRaw);
      return sinceRaw === null ? ui.page(20, [streamingRow]) : ui.page(20, []);
    },
  });
  try {
    ui.room.sync(ui.member, ui.host);
    await new Promise(r => setTimeout(r, 0));
    fakeNow += 45_000;
    for (let i = 0; i < 6; i += 1) {
      await [...ui.pending.values()].at(-1).fn();
    }
    assert.deepEqual(seenSince.slice(1), ['20', '20', '20', '20', '20', '20']);
  } finally {
    ui.room.sync(null);
  }
});

test('settled room without streaming rows does not rewind since', async () => {
  const source = readFileSync(new URL('../Sources/FleetApp/Resources/web/owner-room.js', import.meta.url), 'utf8');
  let fakeNow = 1_700_000_000_000;
  const seenSince = [];
  const initialRows = [
    {id: 'say-1', rev: 25, at: '1999-01-02T10:00:00+08:00', from: 'owner', text: '你好', delivery: {state: 'delivered'}},
    {id: 'room-done', rev: 30, started_rev: 30, at: '1999-01-02T10:00:05+08:00', from: 'member', from_key: 'lead-1', text: '已完成', streaming: false, files: []},
  ];
  const ui = roomHarness(source, {
    now: () => fakeNow,
    onRead(path) {
      const params = new URLSearchParams(path.split('?')[1] || '');
      const sinceRaw = params.get('since');
      seenSince.push(sinceRaw);
      return sinceRaw === null ? ui.page(30, initialRows) : ui.page(30, []);
    },
  });
  try {
    ui.room.sync(ui.member, ui.host);
    await new Promise(r => setTimeout(r, 0));
    fakeNow += 120_000;
    for (let i = 0; i < 6; i += 1) {
      await [...ui.pending.values()].at(-1).fn();
    }
    assert.deepEqual(seenSince.slice(1), ['30', '30', '30', '30', '30', '30']);
  } finally {
    ui.room.sync(null);
  }
});
