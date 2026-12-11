import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { runInNewContext } from 'node:vm';
import attach from '../Sources/FleetApp/Resources/web/attach.js';
import drafts from '../Sources/FleetApp/Resources/web/drafts.js';
import memberChat from '../Sources/FleetApp/Resources/web/member-chat.js';
import report from '../Sources/FleetApp/Resources/web/report.js';
import secretary from '../Sources/FleetApp/Resources/web/secretary.js';

const client = readFileSync(new URL('../Sources/FleetApp/Resources/web/client.html', import.meta.url), 'utf8');
const fleet = readFileSync(new URL('../Sources/FleetApp/Resources/web/fleet.js', import.meta.url), 'utf8');
const transcripts = readFileSync(new URL('../Sources/FleetApp/Resources/web/member-transcripts.js', import.meta.url), 'utf8');
const dockSource = readFileSync(new URL('../Sources/FleetApp/Resources/web/dock-rail.js', import.meta.url), 'utf8');
const [, inline] = client.match(/<script>\s*([\s\S]+?)<\/script>/);

const seats = {
  member(_row, member) {
    return member && member.seat ? { seat: member.seat, reported: true } : null;
  },
  seatName(seat) { return seat === 'pro' ? '2 号' : '主号'; },
};

function mount(members, lang = 'zh') {
  const messages = [];
  const elements = new Map();
  const document = {
    addEventListener() {},
    getElementById(id) {
      if (!elements.has(id)) elements.set(id, { ...this.createElement(), id });
      return elements.get(id);
    },
    createElement() {
      const handlers = new Map();
      return {
        ownerDocument: document,
        children: [], childNodes: [], dataset: {}, attributes: {},
        style: { getPropertyValue() { return ''; }, setProperty(k, v) { this[k] = v; } },
        textContent: '', value: '', hidden: false, open: false, disabled: false, className: '',
        classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } },
        addEventListener(type, fn) {
          const list = handlers.get(type) || [];
          list.push(fn);
          handlers.set(type, list);
        },
        fire(type, event) {
          for (const fn of handlers.get(type) || []) {
            fn(event);
            if (event && event.immediateStopped) break;
          }
        },
        append(...children) { this.children.push(...children); this.childNodes.push(...children); },
        appendChild(child) { this.append(child); },
        replaceChildren(...children) { this.children = children; this.childNodes = [...children]; },
        replaceWith() {},
        setAttribute(name, value) { this.attributes[name] = value; },
        getAttribute(name) { return this.attributes[name] ?? null; },
        closest() { return this; },
        querySelector() { return null; },
        querySelectorAll() { return []; },
        setSelectionRange() {},
        focus() {},
      };
    },
    createTextNode(textContent) { return { textContent }; },
  };
  const storage = { getItem: () => null, setItem() {}, removeItem() {} };
  const window = {
    localStorage: storage,
    webkit: { messageHandlers: { fleet: { postMessage(payload) { messages.push(structuredClone(payload)); } } } },
    FleetReport: report,
    MemberChat: memberChat,
    FleetDrafts: drafts,
    PlaneClient: { connect: () => ({ sent() {}, result() {}, observe() {}, recallResult() {}, refresh() {}, setCovered() {}, feed() {}, withFeed: url => url, leave() {}, stay() {} }) },
    MemberLive: { createStore: () => ({ openFromCache: (s, k, n) => ({ opened: s.open(k, n), page: null, result: { ignored: true } }), slot: () => ({ pending: [] }) }) },
    FleetAttach: { compose: attach.compose, createTray: () => ({ show() {}, ready: () => [], saving: () => false }) },
    Secretary: secretary,
  };
  const sandbox = {
    window, document, localStorage: storage, ClaudeSeats: seats, setTimeout, clearTimeout,
    CSS: globalThis.CSS || { escape: value => String(value) },
  };
  runInNewContext(dockSource, { window, setTimeout, clearTimeout });
  runInNewContext(transcripts, { window });
  runInNewContext(fleet, { window, ClaudeSeats: seats });
  Object.assign(window.Fleet.state, { members, lang });
  const beforeStartup = inline.slice(0, inline.indexOf('  livePull = window.MemberLive.createPuller('));
  runInNewContext(`${beforeStartup}
    renderAll = function () {};
    window.__mention = { resetPins() { sayMentionPins = []; sayMentionPrev = sayInput.value || ''; } };
  })();`, sandbox);
  window.Fleet.state.onUpdate = null;
  const element = (id) => document.getElementById(id);
  function prepare(text, caret = text.length) {
    const input = element('sayInput');
    input.value = text;
    input.selectionStart = caret;
    input.selectionEnd = caret;
    window.__mention.resetPins();
    input.fire('input', {});
    return input;
  }
  function send() {
    const before = messages.length;
    element('sendBtn').fire('click', {});
    return messages.slice(before);
  }
  const bar = () => element('sayMentionBar');
  const chips = () => (bar().children || []).filter(node => node.className === 'mention-chip');
  const warns = () => (bar().children || []).filter(node => node.className === 'mention-warn');
  const menuKeys = () => (element('sayMentionMenu').children || []).map(node => node.dataset.key);
  return { element, messages, window, prepare, send, bar, chips, warns, menuKeys };
}

function crew(key, name, extra = {}) {
  return { key, role: 'crew', captain: 'cap', name, ...extra };
}

const captain = { key: 'cap', role: 'captain', main: true, name: '总舰长' };
const roster = [
  captain,
  crew('a', '甲'),
  crew('c', '乙'),
  crew('d', '丙'),
  crew('e', '船长'),
  crew('f', '大副'),
  crew('g', '甲乙'),
];

function assertPlain(message, plain) {
  assert.deepEqual(Object.keys(message).sort(), ['id', 'plainText', 'text', 'type']);
  assert.equal(message.type, 'say');
  assert.equal(message.plainText, plain);
  assert.equal(message.text, plain.trim());
  assert.equal(Object.hasOwn(message, 'to'), false);
  assert.equal(Object.hasOwn(message, 'room'), false);
}

function assertRouted(sent, keys, plain) {
  assert.deepEqual(sent.map(message => message.to), keys);
  for (const message of sent) {
    assert.deepEqual(Object.keys(message).sort(), ['id', 'plainText', 'text', 'to', 'type']);
    assert.equal(message.type, 'say');
    assert.equal(message.plainText, plain);
    assert.equal(message.text, plain.trim());
    assert.equal(Object.hasOwn(message, 'room'), false);
  }
}

function keyEvent(key) {
  return {
    key,
    preventDefault() {},
    stopImmediatePropagation() { this.immediateStopped = true; },
  };
}

function mulberry32(seed) {
  let state = seed >>> 0;
  return () => {
    state = (state + 0x6D2B79F5) | 0;
    let t = Math.imul(state ^ (state >>> 15), 1 | state);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

test('chained mentions, spaces, commas and a name inside a sentence all route, and nobody else is added', () => {
  const ui = mount(roster);
  const cases = [
    ['@甲@乙@丙', ['a', 'c', 'd']],
    ['@甲 @乙', ['a', 'c']],
    ['@甲，@乙', ['a', 'c']],
    ['请 @甲 看', ['a']],
    ['@船长@大副', ['e', 'f']],
    ['@甲乙', ['g']],
    ['@甲@甲乙', ['a', 'g']],
  ];
  for (const [text, keys] of cases) {
    ui.prepare(text);
    assert.equal(ui.bar().hidden, false);
    assert.deepEqual(ui.chips().map(chip => chip.dataset.key), keys);
    assert.deepEqual(ui.chips().map(chip => chip.textContent), keys.map(key => {
      const person = roster.find(member => member.key === key);
      return `@${person.name}`;
    }));
    assertRouted(ui.send(), keys, text);
  }
});

test('a sentence without @ and an @ that matches nobody use the same payload, with no recipient and no room', () => {
  const ui = mount(roster);
  for (const text of ['今天好', '  今天好  ', '@没有这个人', '写给 a@乙 的信']) {
    ui.prepare(text);
    assert.equal(ui.bar().hidden, true);
    assert.equal(ui.chips().length, 0);
    const sent = ui.send();
    assert.equal(sent.length, 1);
    assertPlain(sent[0], text);
  }
});

test('picking the second same-name member from the menu routes to that key, including after the caret moves', () => {
  const ui = mount([crew('a', '甲'), crew('b', '甲'), crew('c', '乙')]);
  const input = ui.prepare('@');
  assert.deepEqual(ui.menuKeys(), ['a', 'b', 'c']);
  ui.element('sayMentionMenu').children[1].fire('mousedown', { preventDefault() {} });
  assert.equal(input.value, '@甲 ');
  assert.equal(ui.chips()[0].textContent, '@甲 · b');
  assert.equal(ui.chips()[0].dataset.key, 'b');
  input.value = `请${input.value}`;
  input.selectionStart = input.value.length;
  input.fire('input', {});
  input.value = `${input.value}看`;
  input.selectionStart = input.value.length;
  input.fire('input', {});
  assert.deepEqual(ui.chips().map(chip => chip.dataset.key), ['b']);
  assertRouted(ui.send(), ['b'], '请@甲 看');

  const typed = ui.prepare('@');
  typed.fire('keydown', keyEvent('ArrowDown'));
  typed.fire('keydown', keyEvent('Enter'));
  assert.equal(ui.chips()[0].dataset.key, 'b');
  assertRouted(ui.send(), ['b'], '@甲 ');
});

test('a hand-typed duplicate name is not sent and the bar tells the sender to pick from the menu', () => {
  const ui = mount([crew('a', '甲'), crew('b', '甲'), crew('c', '乙')], 'zh');
  ui.prepare('@甲');
  assert.equal(ui.element('sendBtn').disabled, true);
  assert.equal(ui.bar().hidden, false);
  assert.equal(ui.chips().length, 0);
  assert.equal(ui.warns()[0].textContent, '甲 有重名，请从 @ 选单里点选');
  assert.equal(ui.send().length, 0);
  assert.equal(ui.element('sayNote').textContent, '甲 有重名，请从 @ 选单里点选');
  assert.equal(ui.messages.length, 0);

  ui.prepare('@甲 @乙');
  assert.equal(ui.send().length, 0);
  assert.match(ui.element('sayNote').textContent, /甲 有重名，请从 @ 选单里点选/);
});

test('two seated members who share a display name are marked with the seat, and the payload still uses the picked key', () => {
  const ui = mount([
    crew('a', '甲', { seat: 'main' }),
    crew('b', '甲', { seat: 'pro' }),
  ]);
  ui.prepare('@');
  assert.equal(ui.element('sayMentionMenu').children[1].dataset.key, 'b');
  ui.element('sayMentionMenu').children[1].fire('mousedown', { preventDefault() {} });
  assert.equal(ui.chips()[0].textContent, '@甲 · 2 号');
  assert.equal(ui.chips()[0].dataset.key, 'b');
  assertRouted(ui.send(), ['b'], '@甲 ');
});

test('english duplicate warning is translated and still blocks the send', () => {
  const ui = mount([crew('a', '甲'), crew('b', '甲')], 'en');
  ui.prepare('@甲');
  assert.equal(ui.element('sendBtn').disabled, true);
  assert.match(ui.warns()[0].textContent, /matches more than one member/);
  assert.equal(ui.send().length, 0);
});

test('fixed-seed mention text only routes the named members, in the order they were written', () => {
  const people = [crew('a', '甲'), crew('c', '乙'), crew('d', '丙'), crew('e', '丁')];
  const ui = mount([captain, ...people]);
  const rand = mulberry32(0x12051205);
  const seps = ['', ' ', '，', ' 看 '];
  for (let round = 0; round < 24; round += 1) {
    const count = 1 + Math.floor(rand() * people.length);
    const picked = [];
    const pool = people.slice();
    while (picked.length < count) picked.push(pool.splice(Math.floor(rand() * pool.length), 1)[0]);
    const sep = seps[Math.floor(rand() * seps.length)];
    let text = picked.map(person => `@${person.name}`).join(sep);
    if (rand() < 0.5) text = `请 ${text} 看`;
    ui.prepare(text);
    const keys = picked.map(person => person.key);
    assert.deepEqual(ui.chips().map(chip => chip.dataset.key), keys);
    const sent = ui.send();
    assertRouted(sent, keys, text);
    assert.equal(sent.some(message => message.to === 'cap'), false);
  }
});

test('fixed-seed hand-typed duplicates never send and always show the duplicate warning', () => {
  const ui = mount([crew('a', '甲'), crew('b', '甲'), crew('c', '乙'), crew('d', '丙')]);
  const rand = mulberry32(0x12051206);
  const tails = ['', ' 你好', '，看一下'];
  for (let round = 0; round < 12; round += 1) {
    const text = `@甲${tails[Math.floor(rand() * tails.length)]}`;
    ui.prepare(text);
    assert.equal(ui.element('sendBtn').disabled, true);
    assert.equal(ui.warns().map(node => node.textContent).join(' '), '甲 有重名，请从 @ 选单里点选');
    assert.equal(ui.chips().length, 0);
    assert.equal(ui.send().length, 0);
  }
});
