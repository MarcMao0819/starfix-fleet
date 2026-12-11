import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

import { Fleet as F } from '../Sources/FleetApp/Resources/web/fleet.js';
import memberChat from '../Sources/FleetApp/Resources/web/member-chat.js';
import core from '../Sources/FleetApp/Resources/web/paper-plane-core.js';
import paperPlane from '../Sources/FleetApp/Resources/web/paper-plane.js';

// 核对本地待投状态的中英文显示文字。
// 两种时长 × 中英：气泡标记（delivery-tag）的文字、纸飞机牌上的字、悬停说明。

const { deliveryNote } = memberChat;
const { describe } = core;
const { create } = paperPlane;

const SHORT = { zh: '对方正忙，等它空下来自动送', en: 'Recipient is busy; will send when free' };
const WAITED = { zh: '对方正忙，已等 3 分钟', en: 'Recipient is busy; waited 3 min' };
const HOVER = {
  zh: '这句话还在你这台电脑上排着，没打进对方窗口；对方一空下来会自动送，也可以撤回',
  en: 'Still queued on this computer. It has not reached their window yet; it will be sent automatically when they are free, or you can withdraw it.',
};
const TEXT = '先核一下今晚的观测窗口';

// 气泡标记是 client.html 里的 paintDeliveryNote 画的。照仓里别的测法，把这段函数源码切出来放进 vm 跑真的那份。
const CLIENT = fs.readFileSync(new URL('../Sources/FleetApp/Resources/web/client.html', import.meta.url), 'utf8');
const PAINT = CLIENT.slice(CLIENT.indexOf('function deliveryBadgeText('), CLIENT.indexOf('function refreshQueueNotes('));
function paintTag(node, status, lang) {
  const item = { deliveryStatus: status };
  vm.runInNewContext(`${PAINT}; paintDeliveryNote(node, status, 'pc-send', lang, item);`, {
    node, item, status, lang, F, window: { MemberChat: memberChat }, document: { createElement: () => ({ addEventListener() {} }) },
    queueActions: { state: () => '' }, retryActions: { used: () => false },
    draftRoster: null, memberOnRoster: () => false, readOnlyReason: () => '', memberNote: null,
  });
  return node;
}
const blankTag = () => ({ dataset: {}, textContent: '', title: '' });

// 假网页，只够 paper-plane.js 画一架排队飞机、出一张悬停牌（和 paper-plane-tip.test.mjs 同一套做法）。
function makePage() {
  let clock = 0;
  const timers = new Map();
  const doc = { hidden: false, addEventListener() {}, removeEventListener() {} };
  const win = {
    innerWidth: 1200, innerHeight: 800,
    performance: { now: () => clock },
    setTimeout(fn, ms) { const id = timers.size + 1; timers.set(id, { fn, at: clock + (ms || 0) }); return id; },
    clearTimeout(id) { timers.delete(id); },
    matchMedia: (query) => ({ matches: false, media: query, addEventListener() {}, removeEventListener() {} }),
    getComputedStyle: () => ({ borderTopLeftRadius: '12px' }),
    ResizeObserver: class { observe() {} disconnect() {} },
    addEventListener() {}, removeEventListener() {},
  };
  doc.defaultView = win;
  function makeEl(tag, rect) {
    const listeners = new Map();
    const classes = new Set();
    return {
      tagName: String(tag).toUpperCase(), ownerDocument: doc, parentNode: null, children: [], dataset: {},
      style: { setProperty() {} }, hidden: false, _text: '',
      _rect: rect || { left: 0, top: 0, width: 0, height: 0 },
      get className() { return [...classes].join(' '); },
      set className(value) { classes.clear(); String(value).split(/\s+/).filter(Boolean).forEach((name) => classes.add(name)); },
      classList: {
        add: (...names) => names.forEach((name) => classes.add(name)),
        remove: (...names) => names.forEach((name) => classes.delete(name)),
        contains: (name) => classes.has(name),
        toggle(name, on) { const to = on === undefined ? !classes.has(name) : Boolean(on); if (to) classes.add(name); else classes.delete(name); return to; },
      },
      get isConnected() { for (let n = this; n; n = n.parentNode) if (n === doc.body) return true; return false; },
      get textContent() { return this._text + this.children.map((child) => child.textContent).join(''); },
      set textContent(value) { this.replaceChildren(); this._text = String(value); },
      get offsetWidth() { return classes.has('pp-tip') ? 200 : this._rect.width; },
      get offsetHeight() { return classes.has('pp-tip') ? 72 : this._rect.height; },
      getBoundingClientRect() {
        const left = parseFloat(this.style.left) || this._rect.left, top = parseFloat(this.style.top) || this._rect.top;
        return { left, top, width: this.offsetWidth, height: this.offsetHeight, right: left + this.offsetWidth, bottom: top + this.offsetHeight };
      },
      appendChild(child) { child.parentNode = this; this.children.push(child); return child; },
      append(...nodes) { nodes.forEach((node) => this.appendChild(node)); },
      replaceChildren(...nodes) {
        for (const child of this.children) child.parentNode = null;
        this.children = []; this._text = '';
        nodes.forEach((node) => this.appendChild(node));
      },
      remove() { if (!this.parentNode) return; this.parentNode.children = this.parentNode.children.filter((child) => child !== this); this.parentNode = null; },
      setAttribute(name, value) { if (name === 'class') this.className = value; else this[name] = String(value); },
      addEventListener(type, fn) { if (!listeners.has(type)) listeners.set(type, new Set()); listeners.get(type).add(fn); },
      removeEventListener(type, fn) { listeners.get(type)?.delete(fn); },
      fire(type, init = {}) {
        const event = { type, button: 0, pointerId: 1, clientX: 0, clientY: 0, preventDefault() {}, stopPropagation() {}, ...init };
        for (const fn of [...(listeners.get(type) || [])]) fn(event);
      },
      animate(_keys, options) {
        const anim = { playState: 'running', effect: { getComputedTiming: () => ({ progress: 0 }) },
          cancel() { this.playState = 'idle'; }, finish() { this.playState = 'finished'; if (this.onfinish) this.onfinish(); } };
        if (!options || options.iterations !== Infinity) queueMicrotask(() => { if (anim.playState === 'running') anim.finish(); });
        return anim;
      },
      setPointerCapture() {},
    };
  }
  doc.body = makeEl('body');
  doc.createElement = (tag, rect) => makeEl(tag, rect);
  doc.createElementNS = (_ns, tag) => makeEl(tag);
  const flush = () => new Promise((resolve) => setImmediate(resolve));
  const tip = () => (doc.body.children.find((child) => child.classList.contains('pp-layer')) || { children: [] })
    .children.find((child) => child.classList.contains('pp-tip')) || null;
  return { doc, win, flush, tip };
}

for (const lang of ['zh', 'en']) {
  const label = (zh) => F.tr(zh, lang);
  // 两种时长：刚排上（不满 1 分钟）、排了 3 分钟（满 1 分钟那种）。
  for (const [waited, ms] of [[false, 30000], [true, 180000]]) {
    const when = waited ? '满 3 分钟' : '不满 1 分钟';

    test(`${lang} · ${when}：气泡标记写「${SHORT[lang]}」，纸飞机写「${(waited ? WAITED : SHORT)[lang]}」，悬停说明齐`, async () => {
      // 气泡标记（member-chat 的 deliveryNote → client.html 画到 .delivery-tag 上）：这个标记不带时间，两种时长同一句。
      assert.equal(deliveryNote('pending-local'), SHORT.zh);
      assert.equal(label(deliveryNote('pending-local')), SHORT[lang]);
      // 老词不许再出现
      assert.notEqual(deliveryNote('pending-local'), '本地待投');
      // 气泡标记的悬停（client.html paintDeliveryNote 给 pending-local 设的 title）：中英都对
      const tag = paintTag(blankTag(), 'pending-local', lang);
      assert.equal(tag.textContent, SHORT[lang]);
      assert.equal(tag.dataset.deliveryStatus, 'pending-local');
      assert.equal(tag.title, HOVER[lang]);
      // 同一个标记从「对方正忙」走到「已送达」：字换了，悬停也要跟着撤掉，不留旧话
      paintTag(tag, 'delivered', lang);
      assert.equal(tag.textContent, label('已送达'));
      assert.equal(tag.title, '', '别的状态不设 title');

      // 纸飞机牌的头一行（paper-plane-core.describe）：刚排上 / 已等 3 分钟
      const base = 1000;
      const plane = { id: 'pc', status: 'queued-local', queuedAt: base, sender: '', to: 'crew-a', text: TEXT };
      const from = label('负责人');   // 英文里「负责人」写作 Owner（tr 的老规矩）
      const head = describe(plane, { name: (key) => key, label, now: base + ms }).head;
      assert.equal(head, `${from} → crew-a · ${(waited ? WAITED : SHORT)[lang]}`);

      // 悬停纸飞机出的牌：脚注就是这句说明（走同一个词条，中英都对）
      let now = base;
      const page = makePage();
      const anchor = page.doc.createElement('div', { left: 400, top: 600, width: 400, height: 60 });
      const sendBtn = page.doc.createElement('button', { left: 760, top: 620, width: 28, height: 28 });
      const input = page.doc.createElement('textarea', { left: 404, top: 604, width: 392, height: 52 });
      page.doc.body.append(anchor, sendBtn, input);
      const planes = create({
        document: page.doc, settings: () => ({ planes: true, missiles: false }), reduced: () => false, random: () => 0,
        name: (key) => key, label, now: () => now,
        recallable: () => ({ ok: true, reason: '' }),
        recall: () => Promise.resolve({ status: 'recalled', text: TEXT }),
      });
      assert.equal(planes.launch('pc', { anchor, from: sendBtn, home: input, to: 'crew-a', text: TEXT, cursor: '' }), true);
      planes.status('pc', 'queued');
      await page.flush();
      await page.flush();
      planes.settleDelivery('pc', 'crew-a', 'queued-local');
      now = base + ms;
      const el = page.doc.body.children.find((child) => child.classList.contains('pp-layer')).children.find((child) => child.dataset.id === 'pc');
      assert.equal(el.dataset.phase, 'queued');
      el.fire('pointerenter');
      const card = page.tip();
      assert.ok(card && !card.hidden, '有悬停牌');
      const [cardHead, , foot] = card.children;
      assert.equal(cardHead.textContent, `${from} → crew-a · ${(waited ? WAITED : SHORT)[lang]}`);
      assert.equal(foot.children[0].textContent, HOVER[lang]);
      assert.equal(foot.children[1].textContent, label('撤回'));
    });
  }
}

test('词条挨着「本地待投」原位放，英文同义，老英文不再出现', () => {
  assert.equal(F.tr(SHORT.zh, 'en'), SHORT.en);
  assert.equal(F.tr('对方正忙，已等 {n} 分钟', 'en'), 'Recipient is busy; waited {n} min');
  assert.equal(F.tr(HOVER.zh, 'en'), HOVER.en);
  for (const old of ['本地待投', '本地待投 {n} 分钟']) assert.equal(F.tr(old, 'en'), old, `${old} 的英文词条已去掉，只剩原文`);
});

test('气泡标记只给 pending-local 设悬停；别的投递状态照旧没有 title', () => {
  for (const lang of ['zh', 'en']) {
    for (const status of ['sending', 'queued', 'queued-wait', 'queue-failed', 'recalled', 'untracked', 'busy']) {
      const tag = paintTag(blankTag(), status, lang);
      assert.equal(tag.dataset.deliveryStatus, status);
      assert.equal(tag.title, '', `${lang} ${status} 不设 title`);
      assert.ok(tag.textContent, `${lang} ${status} 照常有字`);
    }
  }
});

// 「没核到送达」行点「不要了」，看板回 409 带真实状态 deferred／submitting 时，
// chat.js 的 paintUntracked 也要说「对方正忙…」，不能再露「本地待投」（英文没有这条词条，会原样露中文）。
// 照上面 client.html 的测法，把 chat.js 里这段源码切出来放进 vm 跑真的那份。
const CHAT = fs.readFileSync(new URL('../Sources/FleetApp/Resources/web/chat.js', import.meta.url), 'utf8');
const UNTRACKED = [
  CHAT.slice(CHAT.indexOf('function element(document,'), CHAT.indexOf('// Mask verified ranges')),
  CHAT.slice(CHAT.indexOf('const dismissalStates = new Map();'), CHAT.indexOf('/** 还在排队的话标成')),
].join('\n');
const CJK = /[　-〿぀-ヿ㐀-鿿가-힯＀-￯]/;

class FakeNode {
  constructor(doc, tag) { Object.assign(this, { ownerDocument: doc, tag, children: [], dataset: {}, attributes: {}, events: {} }); }
  append(...nodes) { this.children.push(...nodes); }
  replaceChildren(...nodes) { this.children = nodes; }
  set textContent(text) { this.children = [String(text)]; }
  get textContent() { return this.children.map((child) => (typeof child === 'string' ? child : child.textContent)).join(''); }
  setAttribute(name, value) { this.attributes[name] = value; }
  addEventListener(type, fn) { this.events[type] = fn; }
  all() { return [this, ...this.children.flatMap((child) => (typeof child === 'string' ? [] : child.all()))]; }
}

async function dismissWithConflict(status, lang) {
  const doc = { createElement: (tag) => new FakeNode(doc, tag) };
  const tag = new FakeNode(doc, 'span');
  const window = {
    Fleet: { tr: F.tr, state: { boardUrl: 'http://localhost/api/board' }, refreshBoard() {} },
    MemberChat: memberChat,
    FleetModules: { all: () => [tag] },
    webkit: { messageHandlers: { boardRequest: { postMessage() {} } } },
    BoardRequest: { fetch: async () => ({ status: 409, json: async () => ({ error: 'not_untracked', status }) }) },
  };
  const item = { deliveryId: 'sample-c', recipientKey: 'pilot', text: TEXT, deliveryStatus: 'untracked' };
  vm.runInNewContext(`${UNTRACKED}; paintUntracked(tag, item, lang);`, { tag, item, lang, window, URL });
  const dismiss = tag.all().find((node) => node.tag === 'button' && node.textContent === F.tr('不要了', lang));
  assert.ok(dismiss, `${lang} 行里有「不要了」`);
  dismiss.events.click({ stopPropagation() {} });
  await new Promise((resolve) => setImmediate(resolve));
  return { tag, text: tag.all().find((node) => node.attributes.role === 'status')?.textContent || '' };
}

for (const lang of ['zh', 'en']) {
  for (const status of ['deferred', 'submitting']) {
    test(`${lang} · 没核到送达行点「不要了」回 409 ${status}：写「${SHORT[lang]}」，不露「本地待投」`, async () => {
      const { tag, text } = await dismissWithConflict(status, lang);
      assert.equal(tag.dataset.deliveryStatus, status);
      assert.ok(text.startsWith(F.tr('投递状态已变化：', lang)), text);
      assert.ok(text.includes(SHORT[lang]), text);
      assert.ok(!text.includes('本地待投'), text);
      if (lang === 'en') assert.doesNotMatch(text, CJK);
    });
  }
}

test('全仓锁：apps/mac/Sources 下网页（.js／.html）和 Swift 源码都不再有「本地待投」', () => {
  const root = new URL('../Sources/', import.meta.url);
  const hits = [];
  for (const rel of fs.readdirSync(root, { recursive: true })) {
    if (!/\.(js|html|swift)$/.test(rel)) continue;
    fs.readFileSync(new URL(rel, root), 'utf8').split('\n')
      .forEach((line, i) => { if (line.includes('本地待投')) hits.push(`${rel}:${i + 1}`); });
  }
  assert.deepEqual(hits, []);
});
