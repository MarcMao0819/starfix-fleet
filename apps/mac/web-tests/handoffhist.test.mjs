import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import test from 'node:test';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import {
  appendMessages, configureTranscript, disposeTranscript, renderTranscript, syncPending,
} from '../Sources/FleetApp/Resources/web/chat.js';

const require = createRequire(import.meta.url);
const { createSession } = require('../Sources/FleetApp/Resources/web/member-chat.js');
const MemberLive = require('../Sources/FleetApp/Resources/web/live-pull.js');

class Node {
  constructor(document, tag) {
    this.ownerDocument = document;
    this.tag = tag;
    this.children = [];
    this.attributes = {};
    this.dataset = {};
    this.events = {};
    this.hidden = false;
    this.scrollTop = 0;
    this.clientHeight = 70;
    this.classList = { add: name => { this.className = name; } };
  }

  append(...children) { this.children.push(...children); }
  prepend(node) { this.children.unshift(...node.children); }
  replaceChildren(...children) { this.children = children; }
  get lastElementChild() { return this.children.at(-1); }
  set textContent(text) { this.children = [text]; }
  get textContent() { return this.children.map(child => (typeof child === 'string' ? child : child.textContent)).join(''); }
  get scrollHeight() { return this.all(node => node.tag === 'article').length * 48; }
  setAttribute(key, value) { this.attributes[key] = value; }
  replaceWith(node) { this.replacement = node; }
  addEventListener(event, handler) { this.events[event] = handler; }
  all(predicate) {
    const found = predicate(this) ? [this] : [];
    for (const child of this.children) {
      if (child instanceof Node) found.push(...child.all(predicate));
    }
    return found;
  }
  class(name) { return this.all(node => node.className?.split(' ').includes(name))[0]; }
}

function fixture() {
  const document = {
    createElement: tag => new Node(document, tag),
    createDocumentFragment: () => new Node(document, 'fragment'),
    defaultView: null,
  };
  const el = document.createElement('section');
  Object.defineProperty(el, 'scrollTop', {
    get: () => el.top || 0,
    set: value => { el.top = Math.max(0, Math.min(value, el.scrollHeight - el.clientHeight)); },
  });
  return { el };
}

const msg = (id, text, role = 'assistant', extra = {}) => ({ id, type: 'text', role, text, ...extra });
const segment = (id, at = '1999-01-01T15:35:00.000001+08:00', text = '从这里起是新的一段对话') => ({
  id, type: 'notice', kind: 'segment', text, at,
});
const missing = (id = 'history-missing-1', at = '1999-01-01T14:10:00.000001+08:00', text = '更早的记录找不到了') => ({
  id, type: 'notice', kind: 'history-missing', text, at,
});

test('accept() appends a normal segment switch instead of resetting to initial', () => {
  const session = createSession();
  const opened = session.open('crew-a', '舰员甲');
  session.accept({
    messages: [
      msg('a1', '第一句', 'user'),
      msg('a2', 'Do you want to proceed?', 'assistant'),
    ],
    after: 'h1.segA.f.0002',
    before: 'h1.segA.b.0001',
  }, opened.generation, true);
  assert.equal(session.snapshot().banner, true);

  const switched = session.accept({
    switched: true,
    messages: [
      segment('segment-ab', '1999-01-01T15:35:00.000001+08:00'),
      msg('b1', '新会话第一条', 'user'),
      msg('b2', '已接手继续', 'assistant'),
    ],
    after: 'h1.segB.f.0002',
    before: 'h1.segB.b.0001',
  }, opened.generation, false);

  assert.equal(switched.ignored, false);
  assert.equal(switched.reset, false);
  assert.equal(switched.initial, false);
  assert.equal(switched.messages.length, 3);
  assert.equal(session.snapshot().after, 'h1.segB.f.0002');
  assert.equal(session.snapshot().hasMessages, true);
  assert.equal(session.snapshot().rawReason, '');
  assert.equal(session.snapshot().banner, false);

  // Segment switch with only the divider notice still appends and clears stale keypress banner.
  session.accept({ messages: [msg('b3', 'Do you want to proceed?', 'assistant')], after: 'h1.segB.f.0003' }, opened.generation, false);
  assert.equal(session.snapshot().banner, true);
  const onlyNotice = session.accept({
    switched: true,
    messages: [segment('segment-bc', '1999-01-01T16:10:00.000001+08:00')],
    after: 'h1.segC.f.0000',
  }, opened.generation, false);
  assert.equal(onlyNotice.reset, false);
  assert.equal(onlyNotice.initial, false);
  assert.equal(session.snapshot().after, 'h1.segC.f.0000');
  assert.equal(session.snapshot().banner, false);
});

test('accept() preserves full reset for ambiguous switched pages without a segment notice', () => {
  const session = createSession();
  const opened = session.open('crew-a', '舰员甲');
  session.accept({ messages: [msg('a1', '旧消息')], after: 'h1.segA.f.0001' }, opened.generation, true);

  const ambiguous = session.accept({
    switched: true,
    messages: [],
    after: null,
    reason: '找到多份可能的 Codex 聊天记录',
  }, opened.generation, false);

  assert.equal(ambiguous.ignored, false);
  assert.equal(ambiguous.reset, true);
  assert.equal(ambiguous.initial, true);
  assert.equal(session.snapshot().after, '');
  assert.equal(session.snapshot().hasMessages, false);
  assert.equal(session.snapshot().rawReason, '找到多份可能的 Codex 聊天记录');
});

test('segment notices format Asia/Singapore HH:MM, localize, skip time-sep, and deduplicate by stable id', () => {
  const { el } = fixture();
  renderTranscript(el, [
    msg('a1', '旧消息', 'assistant', { time: '1999-01-01T07:30:00Z' }),
    segment('segment-ab', '1999-01-01T15:35:00.000001+08:00'),
    segment('segment-ab', '1999-01-01T15:35:00.000001+08:00'),
    msg('b1', '新消息', 'assistant', { time: '1999-01-01T07:36:00Z' }),
    segment('segment-midnight', '1999-01-01T16:05:00.000001Z'),
    segment('segment-notime', null),
  ], 'zh');

  const notices = el.all(node => node.className?.split(' ').includes('chat-notice-segment'));
  assert.equal(notices.length, 3);
  assert.equal(notices[0].class('chat-notice-text').textContent, '从这里起是新的一段对话');
  assert.equal(notices[0].class('chat-notice-time').textContent, '15:35');
  assert.equal(notices[1].class('chat-notice-time').textContent, '00:05');
  assert.equal(notices[2].class('chat-notice-time'), undefined);

  // Notices with fractional-second `at` do not create redundant time dividers directly above themselves.
  const rows = el.class('chat-items').children;
  for (let i = 1; i < rows.length; i++) {
    if (rows[i].className?.includes('chat-notice')) {
      assert.notEqual(rows[i - 1].className, 'chat-time-sep');
    }
  }

  // Switching to English updates rendered segment notices too.
  appendMessages(el, [], 'en');
  assert.equal(notices[0].class('chat-notice-text').textContent, 'A new conversation starts here');
  assert.equal(notices[0].class('chat-notice-time').textContent, '15:35');

  // Legacy notice without kind stays compatible.
  const legacy = fixture();
  renderTranscript(legacy.el, [{ id: 'old-n', type: 'notice', role: 'assistant', text: '从这里起是新的一段对话' }], 'en');
  assert.equal(legacy.el.class('chat-notice').textContent, 'A new conversation starts here');
});

test('middle history-missing keeps paging while before is non-null, and stops once before is null', async () => {
  for (const [lang, expected] of [
    ['zh', '更早的记录找不到了'],
    ['en', 'Earlier history could not be found'],
  ]) {
    const { el } = fixture();
    const asked = [];
    configureTranscript(el, {
      before: 'h1.segA.b.0001',
      loadBefore: async (cursor) => {
        asked.push(cursor);
        if (cursor === 'h1.segA.b.0001') {
          return {
            messages: [
              missing('history-missing-mid', '1999-01-01T14:10:00.000001+08:00'),
              missing('history-missing-mid', '1999-01-01T14:10:00.000001+08:00'),
            ],
            before: 'h1.seg0.b.0002',
          };
        }
        if (cursor === 'h1.seg0.b.0002') {
          return {
            messages: [
              msg('s0-1', '更早一段的一条消息', 'user'),
              msg('s0-2', '更早一段的回复', 'assistant'),
            ],
            before: 'h1.seg0.b.0001',
          };
        }
        return {
          messages: [missing('history-missing-end', '1999-01-01T12:00:00.000001+08:00')],
          before: null,
        };
      },
    }, lang);
    renderTranscript(el, [
      msg('a1', '旧消息一'),
      msg('a2', '旧消息二'),
      msg('a3', '旧消息三'),
    ], lang);

    // 1st scroll: middle segment missing -> shows muted notice, but keeps paging because before is non-null.
    el.scrollTop = 0;
    el.events.scroll();
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual(asked, ['h1.segA.b.0001']);
    let missingNodes = el.all(node => node.className?.split(' ').includes('chat-notice-missing'));
    assert.equal(missingNodes.length, 1);
    assert.equal(missingNodes[0].textContent, expected);

    // 2nd scroll: loads the earlier surviving segment above the missing gap.
    el.scrollTop = 0;
    el.events.scroll();
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual(asked, ['h1.segA.b.0001', 'h1.seg0.b.0002']);
    assert.deepEqual(
      el.all(node => node.tag === 'article').map(node => node.dataset.messageId),
      ['s0-1', 's0-2', 'history-missing-mid', 'a1', 'a2', 'a3'],
    );

    // 3rd scroll: reaches end of history with before:null.
    el.scrollTop = 0;
    el.events.scroll();
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual(asked, ['h1.segA.b.0001', 'h1.seg0.b.0002', 'h1.seg0.b.0001']);
    missingNodes = el.all(node => node.className?.split(' ').includes('chat-notice-missing'));
    assert.equal(missingNodes.length, 2);
    assert.equal(missingNodes[0].textContent, expected);

    // Further scrolling to top does not issue another before request.
    el.scrollTop = 0;
    el.events.scroll();
    el.events.wheel({ deltaY: -120 });
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual(asked, ['h1.segA.b.0001', 'h1.seg0.b.0002', 'h1.seg0.b.0001']);
  }
});

test('earlier() prepends cross-segment page in older -> segment -> newer order and deduplicates by notice id', async () => {
  const { el } = fixture();
  const asked = [];
  configureTranscript(el, {
    before: 'h1.segB.b.0002',
    loadBefore: async (cursor) => {
      asked.push(cursor);
      if (cursor === 'h1.segB.b.0002') {
        return {
          before: 'h1.segA.b.0002',
          messages: [
            msg('a2', '旧二'),
            msg('a3', '旧三'),
            segment('segment-ab', '1999-01-01T15:35:00.000001+08:00'),
            msg('b1', '较新消息一'),
          ],
        };
      }
      return {
        before: null,
        messages: [
          msg('a1', '旧一'),
          segment('segment-ab', '1999-01-01T15:35:00.000001+08:00'),
        ],
      };
    },
  }, 'zh');
  renderTranscript(el, [msg('b2', '较新消息二'), msg('b3', '较新消息三')], 'zh');

  el.scrollTop = 0;
  el.events.scroll();
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(asked, ['h1.segB.b.0002']);
  assert.deepEqual(
    el.all(node => node.tag === 'article').map(node => node.dataset.messageId),
    ['a2', 'a3', 'segment-ab', 'b1', 'b2', 'b3'],
  );

  el.scrollTop = 0;
  el.events.scroll();
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(asked, ['h1.segB.b.0002', 'h1.segA.b.0002']);
  const segs = el.all(node => node.className?.split(' ').includes('chat-notice-segment'));
  assert.equal(segs.length, 1);
  assert.deepEqual(
    el.all(node => node.tag === 'article').map(node => node.dataset.messageId),
    ['a1', 'a2', 'a3', 'segment-ab', 'b1', 'b2', 'b3'],
  );
});

test('queued pending status only attaches to the current segment and never to old bubbles above the divider', async () => {
  const { el } = fixture();
  configureTranscript(el, {
    before: 'h1.segA.b.0001',
    loadBefore: async () => ({
      before: null,
      messages: [msg('a0', '继续处理', 'user')],
    }),
  }, 'zh');
  renderTranscript(el, [
    msg('a1', '继续处理', 'user', { queued: true }),
    msg('a2', '旧回复', 'assistant'),
  ], 'zh');

  // Switch to segment B: old queued tag above the divider must be cleared.
  appendMessages(el, [
    segment('segment-ab', '1999-01-01T15:35:00.000001+08:00'),
    msg('b1', '新会话已开始', 'assistant'),
  ], 'zh');

  const oldUser = el.all(node => node.dataset?.messageId === 'a1')[0];
  assert.equal(oldUser.all(node => node.className === 'chat-queued').length, 0);

  // Sync a queued message with identical text in the new segment.
  syncPending(el, [{ id: 'pend-b', text: '继续处理', status: 'queued' }], 'zh');
  assert.equal(oldUser.all(node => node.className === 'chat-queued').length, 0);
  const newPending = el.all(node => node.dataset?.messageId === 'pend-b')[0];
  assert.ok(newPending, 'current segment should create its own pending bubble');
  assert.equal(newPending.all(node => node.className === 'chat-queued').length, 1);

  // Scrolling up into older history with the same user text must not drop the current segment's placeholder.
  el.scrollTop = 0;
  el.events.scroll();
  await new Promise(resolve => setImmediate(resolve));
  const stillThere = el.all(node => node.dataset?.messageId === 'pend-b')[0];
  assert.ok(stillThere, 'older history must not remove current segment pending placeholder');
  assert.equal(stillThere.all(node => node.className === 'chat-queued').length, 1);
});

// Message ids as each reader hands them out. Claude, Codex and agy use their native position; OpenCode
// prefixes the segment token. None of them is a before cursor the board will accept.
const VENDOR_IDS = {
  claude: n => `${'c'.repeat(24)}:${n}:0`,
  codex: n => `${'d'.repeat(24)}:${n}:-1`,
  agy: n => `${'e'.repeat(24)}:${n}:0`,
  opencode: n => `${'f'.repeat(32)}.${'f'.repeat(24)}:${n}:0`,
};
const ocId = VENDOR_IDS.opencode;
const tick = () => new Promise(resolve => setImmediate(resolve));
const articleIds = el => el.all(node => node.tag === 'article').map(node => node.dataset.messageId);
const scrollUp = async (el) => {
  el.scrollTop = 0;
  el.events.scroll();
  await tick();
};
const boardOnly = (asked, cursor = 'h1.segA.b.0001') => async (before) => {
  asked.push(before);
  if (before !== cursor) throw new Error('400 游标格式无效');
  return { before: null, messages: [msg('a0', '更早的旧消息')] };
};

test('trimming past 240 rows keeps the backend before cursor and brings the trimmed rows back first', async () => {
  for (const [vendor, id] of Object.entries(VENDOR_IDS)) {
    const { el } = fixture();
    const asked = [];
    configureTranscript(el, { before: 'h1.segA.b.0001', loadBefore: boardOnly(asked) }, 'zh');
    renderTranscript(el, [msg('a1', '旧一', 'user'), msg('a2', '旧二'), msg('a3', '旧三')], 'zh');
    const newer = Array.from({ length: 245 }, (_, i) => msg(id(i + 1), `new row ${i + 1}`));
    appendMessages(el, [segment('segment-ab'), ...newer.slice(0, 80)], 'zh');
    appendMessages(el, newer.slice(80, 160), 'zh');
    appendMessages(el, newer.slice(160), 'zh');
    assert.equal(el.all(node => node.tag === 'article').length, 240, vendor);
    assert.equal(articleIds(el)[0], id(6), vendor);

    await scrollUp(el);
    assert.deepEqual(asked, [], `${vendor}: trimmed rows come back without a request built from a message id`);
    assert.deepEqual(articleIds(el).slice(0, 6), ['a1', 'a2', 'a3', 'segment-ab', id(1), id(2)], vendor);

    await scrollUp(el);
    assert.deepEqual(asked, ['h1.segA.b.0001'], vendor);
    assert.deepEqual(articleIds(el), ['a0', 'a1', 'a2', 'a3', 'segment-ab', ...newer.map(row => row.id)], vendor);
    assert.equal(el.class('chat-history').hidden, true, vendor);

    await scrollUp(el);
    assert.deepEqual(asked, ['h1.segA.b.0001'], vendor);
  }
});

test('the live cache trims past 240 messages without turning a message id into the before cursor', async () => {
  for (const [vendor, id] of Object.entries(VENDOR_IDS)) {
    const store = MemberLive.createStore();
    store.absorb('a', {
      messages: [msg('a1', '旧一', 'user'), msg('a2', '旧二'), msg('a3', '旧三')],
      before: 'h1.segA.b.0001', after: 'h1.segA.f.0003',
    }, '');
    const newer = Array.from({ length: 245 }, (_, i) => msg(id(i + 1), `new row ${i + 1}`));
    store.absorb('a', {
      switched: true, messages: [segment('segment-ab'), ...newer.slice(0, 80)],
      before: 'h1.segB.b.start', after: 'h1.segB.f.0080',
    }, 'h1.segA.f.0003');
    store.absorb('a', { messages: newer.slice(80, 160), after: 'h1.segB.f.0160' }, 'h1.segB.f.0080');
    store.absorb('a', { messages: newer.slice(160), after: 'h1.segB.f.0245' }, 'h1.segB.f.0160');
    const snapshot = store.asPage('a');
    assert.equal(snapshot.messages.length, 240, vendor);
    assert.equal(snapshot.before, 'h1.segA.b.0001', vendor);

    // A view rebuilt from the cache restores what the cache trimmed, then pages on with the backend cursor.
    const { el } = fixture();
    const asked = [];
    configureTranscript(el, { before: snapshot.before, older: snapshot.older, loadBefore: boardOnly(asked) }, 'zh');
    appendMessages(el, snapshot.messages, 'zh');
    await scrollUp(el);
    assert.deepEqual(asked, [], vendor);
    await scrollUp(el);
    assert.deepEqual(asked, ['h1.segA.b.0001'], vendor);
    assert.deepEqual(articleIds(el), ['a0', 'a1', 'a2', 'a3', 'segment-ab', ...newer.map(row => row.id)], vendor);
  }
});

test('past 960 kept trimmed messages the oldest go and paging stops instead of skipping a gap', async () => {
  const rows = Array.from({ length: 240 + 960 + 5 }, (_, i) => msg(ocId(i), `row ${i}`));

  const store = MemberLive.createStore();
  store.absorb('a', { messages: rows.slice(0, 240), before: 'h1.segB.b.0000', after: 'h1.segB.f.0240' }, '');
  let after = 'h1.segB.f.0240';
  for (let at = 240; at < rows.length; at += 80) {
    const next = `h1.segB.f.${at + 80}`;
    store.absorb('a', { messages: rows.slice(at, at + 80), after: next }, after);
    after = next;
  }
  const cached = store.asPage('a');
  assert.equal(cached.messages.length, 240);
  assert.equal(cached.older.length, 960);
  assert.equal(cached.older[0].id, ocId(5));
  assert.equal(cached.before, null);
  // A page read with the old cursor is no longer absorbed once the cache has stopped at its cap.
  store.rememberEarlier('a', { messages: [msg('x', 'x')], before: 'h1.segB.b.x' }, 'h1.segB.b.0000');
  assert.equal(store.asPage('a').older.length, 960);

  const { el } = fixture();
  const asked = [];
  configureTranscript(el, { before: 'h1.segB.b.0000', loadBefore: boardOnly(asked, 'h1.segB.b.0000') }, 'zh');
  for (let at = 0; at < rows.length; at += 80) appendMessages(el, rows.slice(at, at + 80), 'zh');
  assert.equal(articleIds(el).length, 240);
  for (let i = 0; i < 960 / 80 + 2; i++) await scrollUp(el);
  assert.deepEqual(asked, [], 'once the trimmed backlog was cut, no cursor reaches the board');
  assert.equal(articleIds(el)[0], ocId(5));
  assert.equal(articleIds(el).length, 240 + 960);
});

test('a normal switch while the chat is split keeps old bubbles and the old before cursor for the main window', async () => {
  const window = { MemberLive, MemberChat: { reasonText: reason => reason || '' } };
  runInNewContext(readFileSync(new URL('../Sources/FleetApp/Resources/web/member-transcripts.js', import.meta.url), 'utf8'), { window });
  const renderer = {
    configureTranscript, appendMessages, syncPending, disposeTranscript,
    viewingHistory: () => false, recordCount: () => 0, pauseTranscript: () => {}, setTranscriptActivity: () => {},
  };
  const store = MemberLive.createStore();
  const asked = [];
  let covered = false;
  const main = fixture().el;
  main.id = 'memberTranscript';
  const transcripts = window.MemberTranscripts.create({
    main, chat: () => renderer, lang: () => 'zh', page: () => store.asPage('a'), covered: () => covered,
    loadBefore: async (cursor) => { asked.push(cursor); return { before: null, messages: [] }; },
    setText: () => {}, setHidden: (node, hidden) => { if (node) node.hidden = hidden; },
  });
  const first = { messages: [msg('a', '旧气泡', 'user')], before: 'h1.old.b.continue', after: 'h1.old.f.1' };
  store.absorb('a', first, '');
  transcripts.show(true, {});
  transcripts.update(first, true);

  const panelEl = fixture().el;
  const content = { querySelector: selector => (selector === '#memberTranscript' ? panelEl : fixture().el) };
  transcripts.desktop(content);
  covered = true;
  transcripts.visibility();

  const switched = {
    switched: true,
    messages: [segment('segment-ab'), msg('b', '新气泡')],
    before: 'h1.new.b.start', after: 'h1.new.f.1',
  };
  store.absorb('a', switched, 'h1.old.f.1');
  transcripts.update(switched, false);
  assert.deepEqual(articleIds(panelEl), ['a', 'segment-ab', 'b']);
  assert.deepEqual(store.asPage('a').messages.map(row => row.id), ['a', 'segment-ab', 'b']);
  assert.equal(store.asPage('a').before, 'h1.old.b.continue');

  transcripts.desktop(null);
  let home = main;
  while (home.replacement) home = home.replacement;
  assert.notEqual(home, main, 'returning from the split window repaints the main view from the shared cache');
  assert.deepEqual(articleIds(home), ['a', 'segment-ab', 'b']);
  await scrollUp(home);
  assert.deepEqual(asked, ['h1.old.b.continue']);
});

test('a segment switch clears untracked and other delivery marks from old bubbles but keeps their text', () => {
  const { el } = fixture();
  renderTranscript(el, [msg('a-user', '请核对清单', 'user'), msg('a-reply', '好的')], 'zh');
  syncPending(el, [{ id: 'lost-a', text: '请核对清单', status: 'untracked' }], 'zh');
  const old = el.all(node => node.dataset?.messageId === 'a-user')[0];
  assert.equal(old.all(node => node.className === 'chat-untracked').length, 1);

  appendMessages(el, [segment('segment-ab'), msg('b1', '新会话已开始')], 'zh');
  syncPending(el, [], 'zh');
  assert.equal(old.class('chat-bubble').textContent, '请核对清单');
  const marks = ['chat-untracked', 'chat-queued', 'chat-delivered', 'delivery-tag'];
  assert.equal(el.all(node => marks.some(name => node.className?.split(' ').includes(name))).length, 0);
});

test('browser regression covers switched append, earlier paging, middle/end history-missing, cross-segment prepend, id dedup, i18n, and current-segment plane parking', () => {
  const script = fileURLToPath(new URL('./handoffhist-browser.py', import.meta.url));
  execFileSync('python3', [script], { timeout: 60000 });
});
