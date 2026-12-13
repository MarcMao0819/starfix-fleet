import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { readFileSync } from 'node:fs';
import test, { after } from 'node:test';
import { fileURLToPath } from 'node:url';
import { runInNewContext } from 'node:vm';
import * as chat from '../Sources/FleetApp/Resources/web/chat.js';

const require = createRequire(import.meta.url);

// owner-room.js keeps re-arming its poll with setTimeout once connected. Track the
// harness timers and clear them when the file is done so `node --test` can exit.
const harnessTimers = new Set();
const harnessSetTimeout = (fn, ms, ...args) => {
  const timer = setTimeout((...a) => { harnessTimers.delete(timer); fn(...a); }, ms, ...args);
  harnessTimers.add(timer);
  return timer;
};
const harnessClearTimeout = (timer) => { harnessTimers.delete(timer); clearTimeout(timer); };
after(() => { for (const timer of harnessTimers) clearTimeout(timer); harnessTimers.clear(); });

const { appendMessages, renderTranscript, syncPending } = chat;

const HEADED = '【负责人·聊天室】\n只回复收到\n回话（正文走标准输入；附本地文件加 --file <绝对路径>，可多个）：/bin/reply --re say-float';

class Node {
  constructor(document, tag) {
    this.ownerDocument = document;
    this.tag = tag;
    this.children = [];
    this.dataset = {};
    this.hidden = false;
    this.events = {};
    this.classList = { add: (name) => { this.className = name; } };
  }

  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this.children = children; }
  set textContent(text) { this.children = [text]; }
  get textContent() {
    return this.children.map((child) => (typeof child === 'string' ? child : child.textContent)).join('');
  }
  get scrollHeight() { return 0; }
  setAttribute() {}
  addEventListener(event, handler) { this.events[event] = handler; }
  all(predicate) {
    const found = predicate(this) ? [this] : [];
    for (const child of this.children) if (child instanceof Node) found.push(...child.all(predicate));
    return found;
  }
}

function transcript() {
  const document = {
    createElement: (tag) => new Node(document, tag),
    createDocumentFragment: () => new Node(document, 'fragment'),
  };
  const el = document.createElement('section');
  el.scrollTop = 0;
  el.clientHeight = 70;
  return el;
}

function buttons(el, label) {
  return el.all((node) => node.tag === 'button' && node.textContent === label);
}

function armResend() {
  const direct = [];
  const roomRetries = [];
  const memberChat = require('../Sources/FleetApp/Resources/web/member-chat.js');
  globalThis.window = {
    Fleet: {
      tr: (text) => text,
      state: {
        boardUrl: 'http://127.0.0.1:9/api/board',
        lang: 'zh',
        members: [{ key: 'lead-1', backend: 'tmux' }],
      },
    },
    FleetModules: { all: () => [] },
    webkit: { messageHandlers: { fleet: { postMessage: () => true } } },
    MemberChat: {
      canResendUntracked: () => true,
      deliveryNote: memberChat.deliveryNote,
      resendUntracked(item) {
        memberChat.dispatchResend(item, {
          retryRoom: (row) => roomRetries.push(row),
          sendDirect: (row) => direct.push({ type: 'say', to: row.recipientKey, text: row.originalText, plainText: row.originalText }),
        });
      },
    },
  };
  return { direct, roomRetries };
}

test('浮窗经排队发进聊天室后，对话页不留无抬头占位，也没有重发', () => {
  armResend();
  const el = transcript();
  renderTranscript(el, [{ id: 'turn-1', role: 'user', type: 'text', text: HEADED }], 'zh');
  const delivery = {
    deliveryId: 'say-float', recipientKey: 'lead-1',
    text: '只回复收到', originalText: '只回复收到', deliveryStatus: 'untracked',
  };
  syncPending(el, [
    { id: 'say-float', text: HEADED, status: 'untracked' },
  ], 'zh', [delivery], () => {}, 'lead-1');

  let rows = el.all((node) => node.tag === 'article');
  assert.deepEqual(rows.map((row) => row.dataset.messageId), ['turn-1']);
  assert.equal(rows.filter((row) => row.dataset.placeholder === '1').length, 0);
  assert.equal(buttons(el, '重发').length, 0);
  assert.equal(rows[0].dataset.text, HEADED);

  syncPending(el, [], 'zh', [{ ...delivery, deliveryStatus: 'queued' }], () => {}, 'lead-1');
  rows = el.all((node) => node.tag === 'article');
  assert.deepEqual(rows.map((row) => row.dataset.messageId), ['turn-1']);
  assert.equal(buttons(el, '重发').length, 0);

  const late = transcript();
  renderTranscript(late, [], 'zh');
  syncPending(late, [], 'zh', [{ ...delivery, deliveryStatus: 'queued' }], () => {}, 'lead-1');
  assert.equal(late.all((node) => node.dataset.placeholder === '1').length, 1);
  appendMessages(late, [{ id: 'turn-1', role: 'user', type: 'text', text: HEADED }], 'zh');
  syncPending(late, [], 'zh', [{ ...delivery, deliveryStatus: 'queued' }], () => {}, 'lead-1');
  assert.deepEqual(late.all((node) => node.tag === 'article').map((row) => row.dataset.messageId), ['turn-1']);
  assert.equal(buttons(late, '重发').length, 0);
});

test('对话页直投成员仍是占位，核对同一句后拿掉占位，重发仍直投', () => {
  const { direct, roomRetries } = armResend();
  const el = transcript();
  renderTranscript(el, [], 'zh');
  const item = {
    deliveryId: 'say-direct', recipientKey: 'lead-1',
    text: '直接发给成员', originalText: '直接发给成员', deliveryStatus: 'untracked',
  };
  syncPending(el, [], 'zh', [item], () => {}, 'lead-1');
  const placeholder = el.all((node) => node.dataset.placeholder === '1');
  assert.equal(placeholder.length, 1);
  assert.equal(placeholder[0].dataset.messageId, 'say-direct');
  assert.equal(placeholder[0].dataset.text, '直接发给成员');
  const retry = buttons(el, '重发');
  assert.equal(retry.length, 1);
  retry[0].events.click({ stopPropagation() {} });
  assert.equal(roomRetries.length, 0);
  assert.deepEqual(direct, [{ type: 'say', to: 'lead-1', text: '直接发给成员', plainText: '直接发给成员' }]);

  appendMessages(el, [{ id: 'turn-direct', role: 'user', type: 'text', text: '直接发给成员' }], 'zh');
  syncPending(el, [], 'zh', [{ ...item, deliveryStatus: 'delivered' }], () => {}, 'lead-1');
  assert.equal(el.all((node) => node.dataset.placeholder === '1').length, 0);
  assert.equal(el.all((node) => node.dataset.messageId === 'turn-direct').length, 1);
});

test('带时间的聊天室排队回执仍由投递号识别，只显示对话里的原生回显', () => {
  const el = transcript();
  const rows = () => el.all(node => node.tag === 'article');
  const pending = [{ id: 'say-float', text: HEADED, status: 'queued', at: '1700000000123000000' }];
  syncPending(el, pending, 'zh');
  assert.equal(rows().length, 0);
  appendMessages(el, [{ id: 'turn-room', role: 'user', type: 'text', text: HEADED, time: 1700000000124 }]);
  syncPending(el, pending, 'zh', [
    { deliveryId: 'say-float', text: '只回复收到', deliveryStatus: 'queued', at: pending[0].at },
  ]);
  assert.deepEqual(rows().map(row => row.dataset.messageId), ['turn-room']);
  assert.equal(el.all(node => node.className === 'chat-queued').length, 0);
});

test('人为造的聊天室未核对项点重发走聊天室，不发直投', () => {
  const { direct, roomRetries } = armResend();
  const document = { createElement: (tag) => new Node(document, tag) };
  const tag = document.createElement('span');
  const item = {
    deliveryId: 'say-room', recipientKey: 'lead-1', room: true,
    originalText: '只回复收到', deliveryStatus: 'untracked',
  };
  assert.equal(typeof chat.paintUntracked, 'function');
  chat.paintUntracked(tag, item, 'zh');
  const retry = buttons(tag, '重发');
  assert.equal(retry.length, 1);
  retry[0].events.click({ stopPropagation() {} });
  assert.equal(direct.length, 0);
  assert.equal(roomRetries.length, 1);
  assert.equal(roomRetries[0].room, true);
  assert.equal(roomRetries[0].originalText, '只回复收到');
});

function roomHarness() {
  const source = readFileSync(new URL('../Sources/FleetApp/Resources/web/owner-room.js', import.meta.url), 'utf8');
  const painted = [];
  const sent = [];
  const makeNode = () => ({
    dataset: {}, hidden: false, classList: { toggle() {} }, children: [],
    setAttribute() {}, addEventListener() {}, appendChild(child) { this.children.push(child); return child; },
    insertBefore(child) { this.children.push(child); return child; },
    replaceChildren(...nodes) { this.children = [...nodes]; }, remove() {}, after() {},
  });
  const doc = { hidden: false, addEventListener() {}, removeEventListener() {} };
  doc.ownerDocument = doc;
  const host = { ownerDocument: doc, querySelector: () => makeNode() };
  const window = {
    localStorage: { getItem: () => null, setItem() {} },
    webkit: { messageHandlers: { fleet: {} } },
    MemberChat: { accepted: (status) => status === 'delivered' || status === 'queued', deliveryNote: (status) => status || 'failed' },
    Fleet: {
      state: { lang: 'zh', boardUrl: 'board-fixture' },
      tr: (text) => text,
      postNative(payload) { sent.push(payload); return true; },
    },
    FleetPeerChat: {
      panel: {
        add: (parent, tag, cls) => { const node = makeNode(); node.tag = tag; node.className = cls; parent.appendChild(node); return node; },
        element: () => makeNode(),
        button: (parent, cls, label) => { const node = makeNode(); node.className = cls; node.textContent = label; parent.appendChild(node); return node; },
        buildPanel: () => ({
          title: makeNode(), waiting: makeNode(),
          box: { value: '', placeholder: '', addEventListener() {}, setAttribute() {}, focus() {} },
          send: makeNode(), jump: makeNode(), hint: makeNode(), result: makeNode(),
          items: makeNode(), log: { scrollTop: 0, scrollHeight: 100 },
        }),
        drawBubble: () => ({ body: makeNode(), foot: makeNode() }),
        putRow: (items, entries, id, row, order) => {
          let entry = entries.get(id);
          if (!entry) {
            const node = makeNode();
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
        restoreDraft() {},
        read: async () => ({ ok: true, json: async () => ({ member_key: 'lead-1', member_name: '总舰长', enabled: true, rev: 1, waiting_since: null, rows: [] }) }),
      },
    },
  };
  let seq = 0;
  runInNewContext(source, {
    window, URLSearchParams, AbortController, TextEncoder,
    setTimeout: harnessSetTimeout, clearTimeout: harnessClearTimeout, setInterval: () => 1, clearInterval() {}, queueMicrotask,
  });
  const room = window.FleetOwnerRoom.connect({
    home: host, mount() {}, change() {},
    requestID: () => `say-${++seq}`,
    paintDelivery: (_foot, delivery) => painted.push(delivery.deliveryStatus),
    nextVisible: () => true,
    onExternalResult() {},
  });
  const member = { key: 'lead-1', name: '总舰长', capabilities: ['owner_room'] };
  assert.equal(room.sync(member, host), true);
  return { room, painted, sent };
}

test('浮窗发话和聊天室重发都带房间标记，各用自己的投递号', async () => {
  const { room, sent } = roomHarness();
  await new Promise(resolve => setImmediate(resolve));
  const originalText = '请回话';
  const first = room.sendExternal(originalText);
  assert.equal(first.ok, true);
  assert.equal(room.receipt(first.id, 'untracked'), true);
  room.retry({recipientKey: 'lead-1', deliveryId: first.id, originalText, room: true});
  assert.equal(sent.length, 2);
  for (const message of sent) {
    assert.deepEqual({...message}, {type: 'say', id: message.id, to: 'lead-1', text: originalText, room: true});
    assert.match(message.id, /^[A-Za-z0-9._-]{1,80}$/);
  }
  assert.equal(sent[0].id, first.id);
  assert.notEqual(sent[1].id, first.id);
  room.sync(null);
});

test('排队回执到达后，聊天室那条改为已送达', async () => {
  const { room, painted } = roomHarness();
  await new Promise((resolve) => setImmediate(resolve));
  const sent = room.sendExternal('只回复收到');
  assert.equal(sent.ok, true);
  assert.equal(room.receipt(sent.id, 'queued'), true);
  assert.equal(painted.at(-1), 'queued');
  assert.equal(room.receipt(sent.id, 'delivered'), true);
  assert.equal(painted.at(-1), 'delivered');

  const again = room.sendExternal('另一句');
  assert.equal(room.receipt(again.id, 'queued'), true);
  assert.equal(room.observeSession('lead-1', [{
    id: 'turn-2', role: 'user', type: 'text',
    text: HEADED.replace('只回复收到', '另一句').replace('--re say-float', `--re ${again.id}`),
  }]), true);
  assert.equal(painted.at(-1), 'delivered');
});

test('和聊天室同文的直投被撤回或写入失败时，对话页仍留下这一行', () => {
  armResend();
  function paintOne(status) {
    const el = transcript();
    const replay = '【负责人·聊天室】\n好\n回话（正文走标准输入；附本地文件加 --file <绝对路径>，可多个）：/bin/reply --re say-room';
    renderTranscript(el, [{ id: 'turn-room', role: 'user', type: 'text', text: replay }], 'zh');
    const painted = [];
    syncPending(el, [], 'zh', [{
      deliveryId: 'say-direct', recipientKey: 'lead-1',
      text: '好', originalText: '好', deliveryStatus: status, boardStatus: status,
    }], (_tag, item) => painted.push([item.deliveryId, item.deliveryStatus]), 'lead-1');
    const rows = el.all((node) => node.tag === 'article');
    assert.deepEqual(rows.map((row) => row.dataset.messageId), ['turn-room', 'say-direct']);
    assert.deepEqual(painted, [['say-direct', status]]);
  }
  paintOne('recalled');
  paintOne('queue-failed');
});

test('同一句在聊天室再发一遍时，旧回读不把排队中的新气泡标成已送达', async () => {
  const { room, painted } = roomHarness();
  await new Promise((resolve) => setImmediate(resolve));
  const first = room.sendExternal('在吗');
  assert.equal(room.receipt(first.id, 'delivered'), true);
  const second = room.sendExternal('在吗');
  assert.equal(room.receipt(second.id, 'queued'), true);
  assert.equal(painted.at(-1), 'queued');
  const oldReplay = '【负责人·聊天室】\n在吗\n回话（正文走标准输入；附本地文件加 --file <绝对路径>，可多个）：/bin/reply --re ' + first.id;
  assert.equal(room.observeSession('lead-1', [{
    id: 'turn-old', role: 'user', type: 'text', text: oldReplay,
  }]), false);
  assert.equal(painted.at(-1), 'queued');
  assert.equal(room.receipt(second.id, 'recalled'), true);
  assert.equal(painted.at(-1), 'recalled');
});

test('聊天室投递在时间线上带着 room，直投不带', async () => {
  const { Fleet } = await import('../Sources/FleetApp/Resources/web/fleet.js');
  const chat = [
    { from: '负责人', to: '总舰长', text: '只回复收到', deliveryId: 'say-float', recipientKey: 'lead-1', room: true, deliveryStatus: 'queued' },
    { from: '负责人', to: '总舰长', text: '直接发给成员', deliveryId: 'say-direct', recipientKey: 'lead-1', deliveryStatus: 'untracked' },
  ];
  const [roomRow, directRow] = Fleet.buildTimeline({ chat }, 'zh');
  assert.equal(roomRow.room, true);
  assert.equal(roomRow.text, '只回复收到');
  assert.equal(directRow.room, false);
  assert.equal(directRow.deliveryId, 'say-direct');
});

test('client sends a room retry through dispatchResend and keeps direct say off that branch', () => {
  const html = readFileSync(fileURLToPath(new URL('../Sources/FleetApp/Resources/web/client.html', import.meta.url)), 'utf8');
  assert.match(html, /function sendRetry\(item\) \{\s*window\.MemberChat\.dispatchResend\(item/);
  assert.match(html, /retryRoom\(row\) \{ ownerRoom\?\.retry\(row\); \}/);
  const filter = html.slice(html.indexOf('function memberDeliveries'), html.indexOf('const transcripts'));
  assert.match(filter, /!row\.room/);
});
