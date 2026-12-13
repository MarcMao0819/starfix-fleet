// 纸飞机的假网页夹具：paper-plane-tip.test.mjs（提示牌）和 paper-plane-i18n.test.mjs（英文模式）共用。
// 时间由 tick 推着走；有限动画下一个微任务就结束，绕飞那种（iterations: Infinity）不结束。
import assert from 'node:assert/strict';

import paperPlane from '../Sources/FleetApp/Resources/web/paper-plane.js';

const { create } = paperPlane;

// 假的网页，只够 paper-plane.js 用：时间由 tick 推着走；有限动画下一个微任务就结束，绕飞那种（iterations: Infinity）不结束。
// 位置、尺寸由元素自己报：anchor 给了矩形，提示牌按写上去的 left/top 加固定的宽高算。
export function makePage({ width = 1200, height = 800 } = {}) {
  let clock = 0;
  let seq = 0;
  const timers = new Map();
  const doc = { hidden: false, addEventListener() {}, removeEventListener() {} };
  const win = {
    innerWidth: width, innerHeight: height,
    performance: { now: () => clock },
    setTimeout(fn, ms) { seq += 1; timers.set(seq, { fn, at: clock + (ms || 0) }); return seq; },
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
    const number = (value, fallback) => (value == null || Number.isNaN(parseFloat(value)) ? fallback : parseFloat(value));
    return {
      tagName: String(tag).toUpperCase(),
      ownerDocument: doc,
      parentNode: null,
      children: [],
      dataset: {},
      style: { setProperty() {} },
      hidden: false,
      _text: '',
      _rect: rect || { left: 0, top: 0, width: 0, height: 0 },
      get className() { return [...classes].join(' '); },
      set className(value) { classes.clear(); String(value).split(/\s+/).filter(Boolean).forEach((name) => classes.add(name)); },
      classList: {
        add: (...names) => names.forEach((name) => classes.add(name)),
        remove: (...names) => names.forEach((name) => classes.delete(name)),
        contains: (name) => classes.has(name),
        toggle(name, on) {
          const to = on === undefined ? !classes.has(name) : Boolean(on);
          if (to) classes.add(name); else classes.delete(name);
          return to;
        },
      },
      get isConnected() { for (let n = this; n; n = n.parentNode) if (n === doc.body) return true; return false; },
      get textContent() { return this._text + this.children.map((child) => child.textContent).join(''); },
      set textContent(value) { this.replaceChildren(); this._text = String(value); },
      get offsetWidth() { return classes.has('pp-tip') ? 200 : this._rect.width; },
      get offsetHeight() { return classes.has('pp-tip') ? 72 : this._rect.height; },
      getBoundingClientRect() {
        const left = number(this.style.left, this._rect.left), top = number(this.style.top, this._rect.top);
        return { left, top, width: this.offsetWidth, height: this.offsetHeight, right: left + this.offsetWidth, bottom: top + this.offsetHeight };
      },
      appendChild(child) { child.parentNode = this; this.children.push(child); return child; },
      append(...nodes) { nodes.forEach((node) => this.appendChild(node)); },
      replaceChildren(...nodes) {
        for (const child of this.children) child.parentNode = null;
        this.children = [];
        this._text = '';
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
      listeners: (type) => (listeners.get(type) || []).size,
      fire(type, init = {}) {
        const event = { type, button: 0, pointerId: 1, clientX: 0, clientY: 0, preventDefault() {}, stopPropagation() {}, ...init };
        for (const fn of [...(listeners.get(type) || [])]) fn(event);
      },
      animate(_keys, options) {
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
  const plane = (id) => (layer() ? layer().children.find((child) => child.dataset.id === id) : null);
  const tip = () => (layer() ? layer().children.find((child) => child.classList.contains('pp-tip')) : null);
  const spot = (el) => {
    const m = /^translate\(([-\d.]+)px, ([-\d.]+)px\)/.exec(el.style.transform || '');
    return m ? { x: Number(m[1]), y: Number(m[2]) } : null;
  };
  return { doc, win, tick, flush, layer, plane, tip, spot };
}

export const LONG = '先把今晚的观测窗口对一遍，表格第三列的单位改成毫米';
export const NAMES = { 'crew-a': '舰员甲', sec: '值班书记' };
export const TEXT = '负责人 → 舰员甲 · ';

// 一个引擎 + 三个元素：输入框、发送钮、文本框。钩子里记下撤回、点飞机、放回草稿。
export function rig(page, extra = {}) {
  const anchor = page.doc.createElement('div', { left: 400, top: 600, width: 400, height: 60 });
  const sendBtn = page.doc.createElement('button', { left: 760, top: 620, width: 28, height: 28 });
  const input = page.doc.createElement('textarea', { left: 404, top: 604, width: 392, height: 52 });
  page.doc.body.append(anchor, sendBtn, input);
  const log = { recalls: [], recalled: [], opened: [] };
  const rules = {};
  const planes = create({
    document: page.doc,
    settings: () => ({ planes: true, missiles: false }),
    reduced: () => false,
    random: () => 0,
    name: (key) => NAMES[key] || key,
    openChat: (plane) => log.opened.push(plane),
    recallable: (plane) => rules[plane.id] || { ok: true, reason: '' },
    recall: (plane) => { log.recalls.push(plane); return Promise.resolve({ status: 'recalled', text: plane.text }); },
    onRecalled: (plane, text) => log.recalled.push([plane.id, text]),
    ...extra,
  });
  return { planes, anchor, sendBtn, input, log, rules };
}

// 起飞一架排队中的：落位后停住。能不能拽看宿主，默认能。
export async function queued(r, page, id, text = LONG, info = {}, grab = 'yes') {
  assert.equal(r.planes.launch(id, { anchor: r.anchor, from: r.sendBtn, home: r.input, to: 'crew-a', text, cursor: '', ...info }), true);
  r.planes.status(id, 'queued');
  await page.flush();
  await page.flush();
  const el = page.plane(id);
  assert.ok(el, '画出来了');
  assert.equal(el.dataset.phase, 'queued');
  assert.equal(el.dataset.grab, grab);
  assert.equal(r.planes.stats().running, 0, '排队的停住，不绕');
  assert.equal(el.classList.contains('is-parked'), true, '同一个图标停住');
  assert.equal(el.classList.contains('is-pending'), false, '排队本身不闪');
  return el;
}
