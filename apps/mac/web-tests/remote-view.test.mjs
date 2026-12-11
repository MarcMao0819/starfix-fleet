import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { runInNewContext } from 'node:vm';

const src = readFileSync(new URL('../Sources/FleetApp/Resources/web/remote-view.js', import.meta.url), 'utf8');

class El {
  constructor(doc, tag) {
    this.ownerDocument = doc;
    this.tag = tag;
    this.id = '';
    this.className = '';
    this.textContent = '';
    this.value = '';
    this.hidden = false;
    this.disabled = false;
    this.children = [];
    this.listeners = {};
    this.attributes = {};
  }
  get firstChild() { return this.children[0] || null; }
  append(...items) { this.children.push(...items); }
  prepend(...items) { this.children.unshift(...items); }
  replaceChildren(...items) { this.children = [...items]; }
  insertBefore(node) { this.children.push(node); }
  remove() {}
  setAttribute(k, v) { this.attributes[k] = v; }
  removeAttribute(k) { delete this.attributes[k]; }
  hasAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attributes, k); }
  addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
  dispatch(type, ev = {}) { for (const fn of this.listeners[type] || []) fn(ev); }
  click() { if (!this.disabled) this.dispatch('click', {}); }
  close() { this.dispatch('close', {}); }
  showModal() {}
  querySelector(sel) {
    if (sel === '.rail-foot') return this.foot;
    return null;
  }
}

test('remoteRead locks send while in-flight, preserves newline on Enter, and clears input only after delivery/queue', () => {
  const created = [];
  const doc = {
    body: null,
    rail: null,
    membersCol: null,
    createElement(tag) { const e = new El(doc, tag); created.push(e); return e; },
    querySelector(sel) {
      if (sel === '.rail') return doc.rail;
      if (sel === '#membersCol') return doc.membersCol;
      return null;
    },
  };
  doc.body = doc.createElement('body');
  doc.rail = doc.createElement('aside');
  doc.rail.foot = doc.createElement('div');
  doc.membersCol = doc.createElement('div');

  const sent = [];
  let enterAction = null;
  const win = {
    webkit: { messageHandlers: { fleet: {} } },
    document: doc,
    matchMedia: () => ({ matches: false, addEventListener() {} }),
    crypto: { randomUUID: () => 'req-' + (sent.length + 1) },
    Fleet: {
      state: { lang: 'zh' },
      tr: s => s,
      postNative(msg) { sent.push(msg); return true; },
      bindEnterToSend(_el, fn) { enterAction = fn; },
    },
  };
  runInNewContext(src, { window: win, document: doc, matchMedia: win.matchMedia, crypto: win.crypto });

  win.FleetRemote.list([{ id: 'host-1', address: '远端工位' }]);
  win.FleetRemote.update({
    host: 'host-1',
    data: { members: [{ key: 'm1', name: '远端甲', live: 'idle' }] },
  });
  win.FleetRemote.update({
    host: 'host-1',
    data: { send_status: { code: 'paired' } },
  });
  const mrow = created.find(e => e.className === 'person');
  assert.ok(mrow, 'expected remote member button');
  mrow.click();

  const box = created.find(e => e.id === 'remoteSendBox');
  const res = created.find(e => e.id === 'remoteSendResult');
  const say = created.find(e => e.tag === 'button' && e.textContent === '发话');
  assert.ok(box && res && say);
  assert.equal(enterAction, null, 'remoteSendBox must not bind Enter-to-send');

  box.value = '先跑第一轮';
  box.dispatch('input');
  assert.equal(say.disabled, false);

  say.click();
  assert.equal(say.disabled, true);
  assert.equal(res.textContent, '发送中…');
  say.click();
  const sayMsgs = sent.filter(m => m.type === 'remoteSay');
  assert.equal(sayMsgs.length, 1, 'duplicate click while in-flight must not emit second remoteSay');

  win.FleetRemote.update({
    host: 'host-1',
    data: { send_status: { code: 'sent', result: 'COMPOSER_BUSY_ABORT' } },
  });
  assert.equal(box.value, '先跑第一轮', 'failed/busy send must retain user text');
  assert.equal(say.disabled, false);

  say.click();
  win.FleetRemote.update({
    host: 'host-1',
    data: { send_status: { code: 'sent', result: 'DELIVERED' } },
  });
  assert.equal(box.value, '');
  assert.equal(say.disabled, true);
  assert.equal(res.textContent, '已送到');
});
