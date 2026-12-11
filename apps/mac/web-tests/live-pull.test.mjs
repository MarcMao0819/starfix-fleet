import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import { createRequire } from 'node:module';
import { renderTranscript } from '../Sources/FleetApp/Resources/web/chat.js';

const require = createRequire(import.meta.url);
const { createSession } = require('../Sources/FleetApp/Resources/web/member-chat.js');
const {
  BATCH, KEEP, RECENT, batchUrl, createPuller, createStore, paceMs,
} = require('../Sources/FleetApp/Resources/web/live-pull.js');

const board = 'http://127.0.0.1:8793/api/board';
const message = (id, text) => ({ id, type: 'text', role: 'assistant', text });

class Node {
  constructor(tag) {
    this.tag = tag;
    this.children = [];
    this.attributes = {};
    this.dataset = {};
    this.hidden = false;
    this.className = '';
    this.scrollTop = 0;
    this.clientHeight = 70;
    this.classList = { add: () => {} };
  }

  append(...children) { this.children.push(...children); }
  prepend(node) { this.children.unshift(...node.children); }
  replaceChildren(...children) { this.children = children; }
  get lastElementChild() { return this.children.at(-1); }
  set textContent(text) { this.children = [text]; }
  get textContent() { return this.children.map((child) => (typeof child === 'string' ? child : child.textContent)).join(''); }
  get scrollHeight() { return 400; }
  setAttribute(key, value) { this.attributes[key] = value; }
  addEventListener() {}
}

function box() {
  const document = {
    createElement: (tag) => new Node(tag),
    createDocumentFragment: () => new Node('fragment'),
    defaultView: null,
  };
  const el = document.createElement('section');
  el.ownerDocument = document;
  const fill = (node) => {
    node.ownerDocument = document;
    return node;
  };
  const orig = document.createElement;
  document.createElement = (tag) => fill(orig(tag));
  return el;
}

function texts(el) {
  return el.textContent;
}

test('a batch identifies a visible conversation only when that member is requested', () => {
  const batch = [{ member: 'a' }];
  assert.equal(new URL(batchUrl(board, batch, 'a')).searchParams.get('viewing'), 'a');
  assert.equal(new URL(batchUrl(board, batch, null)).searchParams.has('viewing'), false);
  assert.equal(new URL(batchUrl(board, batch, 'b')).searchParams.has('viewing'), false);
});

test('opening a member paints the transcript already pulled in the background', () => {
  const store = createStore(() => 5_000);
  store.absorb('crew-a', {
    messages: [message('m1', '后台已经拉到的一句')],
    after: 'cursor-a',
    before: 'older-a',
    reason: '',
  }, '');
  const session = createSession();
  const painted = store.openFromCache(session, 'crew-a', '舰员甲');
  assert.equal(painted.result.initial, true);
  assert.equal(painted.result.messages[0].text, '后台已经拉到的一句');
  const el = box();
  renderTranscript(el, painted.result.messages);
  assert.match(texts(el), /后台已经拉到的一句/);
  assert.equal(session.pollUrl(board).includes('after=cursor-a'), true);
});

test('switching members keeps each transcript once and in order', () => {
  let now = 10_000;
  const store = createStore(() => now);
  store.absorb('crew-a', {
    messages: [message('a1', '甲一'), message('a2', '甲二')],
    after: 'ca',
    before: 'ba',
  }, '');
  store.absorb('crew-b', {
    messages: [message('b1', '乙一')],
    after: 'cb',
    before: 'bb',
  }, '');
  const session = createSession();

  const show = (key, name) => {
    const painted = store.openFromCache(session, key, name);
    const el = box();
    renderTranscript(el, painted.page.messages);
    return texts(el);
  };

  assert.match(show('crew-a', '甲'), /甲一/);
  assert.match(show('crew-b', '乙'), /乙一/);
  assert.doesNotMatch(show('crew-b', '乙'), /甲一/);
  now += 1000;
  store.absorb('crew-a', { messages: [message('a2', '甲二'), message('a3', '甲三')], after: 'ca3' }, 'ca');
  const back = show('crew-a', '甲');
  assert.equal(back.includes('甲一') && back.indexOf('甲一') < back.indexOf('甲二'), true);
  assert.equal(back.indexOf('甲二') < back.indexOf('甲三'), true);
  assert.equal(back.split('甲二').length - 1, 1);
  assert.equal(back.split('甲一').length - 1, 1);
  const again = store.asPage('crew-a').messages.map((item) => item.text);
  assert.deepEqual(again, ['甲一', '甲二', '甲三']);
});

test('working members are polled sooner than idle ones, and a covered window waits longer', () => {
  assert.equal(paceMs('open', false), 1000);
  assert.equal(paceMs('working', false), 4000);
  assert.equal(paceMs('idle', false), 18000);
  assert.ok(paceMs('open', true) > paceMs('open', false));
  assert.ok(paceMs('working', true) > paceMs('working', false));
  assert.ok(paceMs('idle', true) > paceMs('idle', false));
  assert.ok(paceMs('idle', false) >= 15000 && paceMs('idle', false) <= 20000);
  assert.ok(paceMs('working', false) >= 3000 && paceMs('working', false) <= 8000);

  let now = 50_000;
  const store = createStore(() => now);
  const members = [
    { key: 'busy', working: true },
    { key: 'idle', working: false },
    { key: 'open', working: false },
  ];
  store.absorb('busy', { messages: [], after: 'b0' }, '');
  store.absorb('idle', { messages: [], after: 'i0' }, '');
  store.absorb('open', { messages: [], after: 'o0' }, '');
  now += 1000;
  assert.deepEqual(store.selectDue(members, 'open', false).map((item) => item.member), ['open']);
  now += 3000;
  assert.deepEqual(store.selectDue(members, 'open', false).map((item) => item.member), ['open', 'busy']);
  assert.deepEqual(store.selectDue(members, 'open', true).map((item) => item.member), []);
  const visibleWait = store.nextDelay(members, 'open', false);
  const coveredWait = store.nextDelay(members, 'open', true);
  assert.equal(visibleWait, 0);
  assert.ok(coveredWait > visibleWait);
  now += 20000;
  assert.deepEqual(store.selectDue(members, '', true).map((item) => item.member), ['busy']);
  now += 30000;
  assert.deepEqual(store.selectDue(members, '', true).map((item) => item.member).sort(), ['busy', 'idle', 'open']);
  const fresh = createStore(() => 100_000);
  const everyone = Array.from({ length: BATCH + 5 }, (_, index) => ({ key: `m${index}`, working: false }));
  assert.equal(fresh.selectDue(everyone, '', false).length, BATCH);
});

test('one render failure keeps that cursor and still paints everyone else', async () => {
  let now = 120_000;
  const store = createStore(() => now);
  const rendered = [];
  const logged = [];
  const asked = [];
  const original = console.error;
  console.error = (...args) => { logged.push(args); };
  let fail = true;
  const puller = createPuller({
    store,
    ask: (url) => {
      const body = JSON.parse(new URL(url).searchParams.get('batch'));
      asked.push(body.map((row) => ({ member: row.member, after: row.after || '' })));
      const members = {};
      for (const row of body) {
        members[row.member] = {
          messages: [message(`${row.member}-1`, `${row.member}的一句`)],
          after: `${row.member}-cursor`,
        };
      }
      return Promise.resolve({ members });
    },
    roster: () => [
      { key: 'ok-a', working: false },
      { key: 'bad', working: false },
      { key: 'ok-b', working: false },
    ],
    openKey: () => '',
    covered: () => false,
    batchUrl: (items) => batchUrl(board, items),
    onApplied(entries) {
      for (const entry of entries) {
        if (entry.key === 'bad' && fail) throw new Error('渲染失败');
        rendered.push(entry.key);
      }
    },
  });
  try {
    puller.start();
    await new Promise((resolve) => setTimeout(resolve, 50));
    assert.deepEqual(rendered, ['ok-a', 'ok-b']);
    assert.equal(store.slot('ok-a').after, 'ok-a-cursor');
    assert.equal(store.slot('ok-b').after, 'ok-b-cursor');
    assert.equal(store.slot('bad').after, '');
    assert.equal(store.asPage('ok-a').messages[0].text, 'ok-a的一句');
    assert.equal(store.asPage('ok-b').messages[0].text, 'ok-b的一句');
    assert.ok(logged.some((args) => args.some((item) => String(item && item.message ? item.message : item).includes('渲染失败'))));

    fail = false;
    now += 20_000;
    puller.kick();
    await new Promise((resolve) => setTimeout(resolve, 50));
    const again = asked.at(-1);
    const bad = again.find((row) => row.member === 'bad');
    assert.equal(bad.after, '');
    assert.ok(rendered.includes('bad'));
    assert.equal(store.slot('bad').after, 'bad-cursor');
    assert.equal(store.asPage('bad').messages[0].text, 'bad的一句');
  } finally {
    puller.stop();
    console.error = original;
  }
});

test('one background request carries every due member', async () => {
  let now = 80_000;
  const store = createStore(() => now);
  const asked = [];
  const puller = createPuller({
    store,
    ask: (url) => {
      asked.push(url);
      return Promise.resolve({
        members: {
          busy: { messages: [message('n1', '新的一句')], after: 'n1' },
          calm: { messages: [message('c1', '闲着的记录')], after: 'c1' },
        },
      });
    },
    roster: () => [{ key: 'busy', working: true }, { key: 'calm', working: false }],
    openKey: () => '',
    covered: () => false,
    batchUrl: (items) => batchUrl(board, items),
  });
  puller.start();
  await new Promise((resolve) => setTimeout(resolve, 40));
  puller.stop();
  assert.equal(asked.length, 1);
  const url = new URL(asked[0]);
  const body = JSON.parse(url.searchParams.get('batch'));
  assert.deepEqual(body.map((item) => item.member), ['busy', 'calm']);
  assert.equal(body[0].limit, RECENT);
  assert.equal(url.pathname, '/api/transcripts');
  assert.deepEqual(store.asPage('calm').messages.map((item) => item.text), ['闲着的记录']);
  assert.ok(store.asPage('busy').messages.length <= KEEP);
});

test('a taken queue still becomes delivered while no member page is open', async () => {
  const root = new URL('../Sources/FleetApp/Resources/web/', import.meta.url);
  const client = fs.readFileSync(new URL('client.html', root), 'utf8');
  const ask = client.slice(client.indexOf('ask: (url) => askTranscript'), client.indexOf('roster: liveRoster'));
  assert.match(ask, /plane\.feed\(payload\?\.sends\)/);
  assert.match(ask, /memberSession\.taken\(sent\.id\)/);
  assert.doesNotMatch(ask, /openKey|mode === 'member'/);

  const session = createSession();
  session.open('busy', '忙的');
  session.compose('排队这句话', 'send-a');
  assert.equal(session.result('send-a', 'queued').note, '已排队，对方这一步做完就看到');
  session.board();
  assert.equal(session.snapshot().showChat, false);

  const asked = [];
  const puller = createPuller({
    store: createStore(() => 90_000),
    ask: () => {
      asked.push('pull');
      const payload = {
        members: {
          busy: { messages: [], after: 'b1' },
          calm: { messages: [], after: 'c1' },
        },
        sends: { after: '3', events: [{ id: 'send-a', status: 'delivered', to: 'busy' }] },
      };
      for (const sent of payload.sends?.events || []) {
        if (sent.status !== 'delivered') continue;
        session.taken(sent.id);
      }
      return Promise.resolve(payload);
    },
    roster: () => [{ key: 'busy', working: true }, { key: 'calm', working: false }],
    openKey: () => '',
    covered: () => false,
    batchUrl: (items) => batchUrl(board, items),
  });
  puller.start();
  await new Promise((resolve) => setTimeout(resolve, 40));
  puller.stop();
  assert.equal(asked.length, 1);
  assert.equal(session.open('busy', '忙的').note, '已送达');
});

test('the client opens from the background store instead of waiting for a fresh pull', () => {
  const root = new URL('../Sources/FleetApp/Resources/web/', import.meta.url);
  const client = fs.readFileSync(new URL('client.html', root), 'utf8');
  assert.match(client, /live-pull\.js/);
  assert.match(client, /openFromCache/);
  assert.match(client, /\/api\/transcripts|batchUrl/);
  assert.doesNotMatch(client, /pullMember\(/);
  assert.doesNotMatch(client, /setInterval\(\(\) => \{[\s\S]*pullMember/);
});

test('two history readers can only extend the current cached range at its first cursor', () => {
  const store = createStore();
  const rows = Array.from({length: KEEP + 1}, (_, i) => message(String(i), String(i)));
  store.absorb('a', {messages: rows.slice(0, KEEP), before: '0', after: 'tail'}, '');
  store.absorb('a', {messages: rows.slice(-1), after: 'next'}, 'tail');
  assert.equal(store.asPage('a').before, '0');
  assert.deepEqual(store.asPage('a').older.map(m => m.id), ['0']);
  store.rememberEarlier('a', {messages: [message('old', 'Earlier')], before: null}, '0');
  const cached = store.asPage('a');
  assert.equal(cached.messages.length, KEEP);
  assert.equal(cached.messages[0].id, '1');
  assert.equal(cached.before, null);
  assert.deepEqual(cached.older.map(m => m.id), ['old', '0']);
});

test('a fresh snapshot of the same assistant reply replaces the cached text in place', () => {
  const store = createStore();
  store.absorb('a', {messages: [message('1', 'draft'), message('2', 'later')], after: 'x'}, '');
  store.absorb('a', {messages: [message('1', 'final')], after: 'y'}, 'x');
  assert.deepEqual(store.asPage('a').messages.map(m => m.text), ['final', 'later']);
});

test('empty replies, missing members, script failure and timeout all leave the loading state', async () => {
  for (const [ask, reason] of [
    [() => ({members: {a: {messages: []}}}), /尚无/],
    [() => ({members: {}}), /未返回/],
    [() => { throw Error('bad'); }, /读取失败/],
    [() => { throw Error('timeout'); }, /超时/],
  ]) {
    const store = createStore();
    const session = createSession();
    const {generation} = session.open('a', 'A');
    const puller = createPuller({
      store, ask, roster: () => [{key: 'a'}], batchUrl: () => board,
      onApplied: entries => entries.forEach(({page}) => session.accept(page, generation, true)),
    });
    puller.start();
    try {
      await new Promise(resolve => setTimeout(resolve, 30));
      assert.match(session.snapshot().rawReason, reason);
      assert.match(store.asPage('a').reason, reason);
    } finally { puller.stop(); }
  }
});

test('an ambiguous replacement clears the cached dialogue and cursor in both views', () => {
  const store = createStore();
  store.absorb('a', {messages: [message('id', 'old')], after: 'tail'}, '');
  const session = createSession();
  const {opened} = store.openFromCache(session, 'a', 'A');
  const page = {messages: [], switched: true, after: null, reason: '找到多份可能的 Codex 聊天记录'};
  store.absorb('a', page, 'tail');
  session.accept(page, opened.generation, false);
  assert.deepEqual(store.asPage('a').messages, []);
  assert.equal(store.asPage('a').after, '');
  assert.equal(session.snapshot().after, '');
  assert.equal(session.snapshot().rawReason, page.reason);
});
