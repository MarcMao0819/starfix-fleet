import assert from 'node:assert/strict';
import test from 'node:test';

import rail from '../Sources/FleetApp/Resources/web/rail-width.js';

function storageOf(initial) {
  const data = new Map(Object.entries(initial || {}));
  return {
    data,
    getItem: (key) => (data.has(key) ? data.get(key) : null),
    setItem: (key, value) => { data.set(key, String(value)); },
  };
}

function elementOf(width) {
  const listeners = new Map();
  const classes = new Set();
  return {
    attrs: {},
    vars: {},
    classes,
    style: { setProperty(name, value) { this.owner.vars[name] = value; }, owner: null },
    classList: { add: (name) => classes.add(name), remove: (name) => classes.delete(name) },
    setAttribute(name, value) { this.attrs[name] = value; },
    addEventListener(type, fn) { listeners.set(type, fn); },
    getBoundingClientRect: () => ({ width }),
    fire(type, event) {
      const fn = listeners.get(type);
      if (fn) fn({ preventDefault() {}, button: 0, pointerId: 1, ...event });
    },
  };
}

function mount(shellWidth, stored) {
  const shell = elementOf(shellWidth);
  shell.style.owner = shell;
  const handle = elementOf(0);
  handle.style.owner = handle;
  const storage = storageOf(stored);
  const control = rail.attach({ shell, handle, storage });
  return { shell, handle, storage, control };
}

test('左栏宽度有上下限，窗口窄的时候给右边聊天区留够地方', () => {
  assert.equal(rail.DEFAULT, 288);
  assert.equal(rail.clamp(100), rail.MIN);
  assert.equal(rail.clamp(9999), rail.MAX);
  assert.equal(rail.clamp(300), 300);
  assert.equal(rail.clamp(400, 720), 720 - rail.KEEP_CHAT);
  assert.equal(rail.clamp(400, 500), rail.MIN, '窗口再窄也不小于下限');
  assert.equal(rail.clamp('乱写'), rail.DEFAULT);
  assert.equal(rail.clamp(310.6), 311);
});

test('宽度记在本机：读不到、读坏了用默认，写不进去也不报错', () => {
  assert.equal(rail.load(storageOf()), rail.DEFAULT);
  assert.equal(rail.load(storageOf({ [rail.KEY]: '340' })), 340);
  assert.equal(rail.load(storageOf({ [rail.KEY]: '9000' })), rail.MAX);
  assert.equal(rail.load(storageOf({ [rail.KEY]: 'abc' })), rail.DEFAULT);
  assert.equal(rail.load(null), rail.DEFAULT);
  assert.equal(rail.load({ getItem() { throw new Error('denied'); } }), rail.DEFAULT);
  const storage = storageOf();
  rail.save(storage, 333);
  assert.equal(storage.data.get(rail.KEY), '333');
  assert.doesNotThrow(() => rail.save({ setItem() { throw new Error('full'); } }, 300));
});

test('打开时用上回记下的宽度，写到外壳的 --rail-w 上', () => {
  const { shell, handle } = mount(1120, { [rail.KEY]: '360' });
  assert.equal(shell.vars['--rail-w'], '360px');
  assert.equal(handle.attrs['aria-valuenow'], '360');
  assert.equal(handle.attrs['aria-valuemin'], String(rail.MIN));
  assert.equal(handle.attrs['aria-valuemax'], String(rail.MAX));
  assert.equal(mount(1120).shell.vars['--rail-w'], `${rail.DEFAULT}px`);
});

test('拖分隔线：跟着鼠标走，松手才记下；没按下的时候动鼠标不算', () => {
  const { shell, handle, storage, control } = mount(1120);
  handle.fire('pointermove', { clientX: 500 });
  assert.equal(control.width(), rail.DEFAULT);
  handle.fire('pointerdown', { clientX: 288 });
  assert.ok(shell.classes.has('is-resizing'));
  handle.fire('pointermove', { clientX: 348 });
  assert.equal(shell.vars['--rail-w'], '348px');
  assert.equal(storage.data.has(rail.KEY), false, '还没松手，不记');
  handle.fire('pointermove', { clientX: 2000 });
  assert.equal(control.width(), rail.MAX);
  handle.fire('pointermove', { clientX: 0 });
  assert.equal(control.width(), rail.MIN);
  handle.fire('pointermove', { clientX: 318 });
  handle.fire('pointerup', { clientX: 318 });
  assert.equal(shell.classes.has('is-resizing'), false);
  assert.equal(storage.data.get(rail.KEY), '318');
  handle.fire('pointermove', { clientX: 400 });
  assert.equal(control.width(), 318, '松手以后不再跟');
});

test('窄窗里拖不过头：右边至少留出聊天区', () => {
  const { handle, control } = mount(760);
  handle.fire('pointerdown', { clientX: 288 });
  handle.fire('pointermove', { clientX: 600 });
  assert.equal(control.width(), 760 - rail.KEEP_CHAT);
});

test('右键不拖；双击回到默认宽度；键盘左右键一次挪一小步', () => {
  const { handle, storage, control } = mount(1120, { [rail.KEY]: '400' });
  handle.fire('pointerdown', { clientX: 400, button: 2 });
  handle.fire('pointermove', { clientX: 300 });
  assert.equal(control.width(), 400);
  handle.fire('keydown', { key: 'ArrowRight' });
  assert.equal(control.width(), 400 + rail.STEP);
  handle.fire('keydown', { key: 'ArrowLeft' });
  handle.fire('keydown', { key: 'ArrowLeft' });
  assert.equal(control.width(), 400 - rail.STEP);
  assert.equal(storage.data.get(rail.KEY), String(400 - rail.STEP));
  handle.fire('keydown', { key: 'Home' });
  assert.equal(control.width(), rail.MIN);
  handle.fire('keydown', { key: 'End' });
  assert.equal(control.width(), rail.MAX);
  handle.fire('keydown', { key: 'a' });
  assert.equal(control.width(), rail.MAX);
  handle.fire('dblclick', {});
  assert.equal(control.width(), rail.DEFAULT);
  assert.equal(storage.data.get(rail.KEY), String(rail.DEFAULT));
});

test('页面上没有分隔线就什么都不做', () => {
  assert.equal(rail.attach({ shell: null, handle: null }), null);
});
