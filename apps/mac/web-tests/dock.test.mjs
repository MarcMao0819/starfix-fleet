import assert from 'node:assert/strict';
import test from 'node:test';

import { renderDockItems, dockTip, dockLabel } from '../Sources/FleetApp/Resources/web/fleet.js';

// 最小的假 DOM：只实现 renderDockItems / syncAvatar 真正用到的那几样（标签名和类名两种选择器都要认）。
class El {
  constructor(doc, name) {
    this.ownerDocument = doc;
    this.name = name;
    this.cls = '';
    this.attrs = {};
    this.children = [];
    this.parentNode = null;
    this.textContent = '';
    this.style = {};
    this.dataset = {};
  }
  get className() { return this.cls; }
  set className(v) { this.cls = v; }
  setAttribute(k, v) { this.attrs[k] = String(v); if (k === 'class') this.cls = String(v); }
  getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; }
  appendChild(node) { return this.insertBefore(node, null); }
  insertBefore(node, ref) {
    if (node.parentNode) node.parentNode.children.splice(node.parentNode.children.indexOf(node), 1);
    const at = ref ? this.children.indexOf(ref) : -1;
    if (at < 0) this.children.push(node); else this.children.splice(at, 0, node);
    node.parentNode = this;
    return node;
  }
  remove() {
    if (this.parentNode) this.parentNode.children.splice(this.parentNode.children.indexOf(this), 1);
    this.parentNode = null;
  }
  replaceChildren(...nodes) {
    for (const child of [...this.children]) child.remove();
    for (const node of nodes) this.appendChild(node);
  }
  querySelector(sel) {
    const byClass = sel.startsWith('.');
    for (const child of this.children) {
      if (byClass ? child.cls.split(' ').includes(sel.slice(1)) : child.name === sel) return child;
      const hit = child.querySelector(sel);
      if (hit) return hit;
    }
    return null;
  }
  get firstChild() { return this.children[0] || null; }
  get nextSibling() {
    if (!this.parentNode) return null;
    const list = this.parentNode.children;
    return list[list.indexOf(this) + 1] || null;
  }
}
class Doc {
  createElement(tag) { return new El(this, tag); }
  createElementNS(_ns, tag) { return new El(this, tag); }
}

const captain = {
  id: 'captain', key: 'captain', name: '舰长', mono: '舰',
  status: '等负责人定', state: 'asking', hasWatermark: false, watermark: null,
  hasTerminal: true, isOwner: false, isCaptain: true,
};
const crew = {
  id: 'crew-a', key: 'crew-a', name: '舰员甲', mono: '甲',
  status: '施工中', state: 'working', hasWatermark: true, watermark: 40,
  hasTerminal: true, isOwner: false, isCaptain: false,
};

test('renderDockItems: 一个成员就是一个按钮，里面只有头像圈和圈里的字，没有卡片、没有名字', () => {
  const doc = new Doc();
  const list = doc.createElement('div');
  renderDockItems(doc, list, [captain, crew], 'zh-CN', [{ key: 'captain' }, { key: 'crew-a' }]);
  assert.equal(list.children.length, 2);
  for (const item of list.children) {
    assert.equal(item.name, 'button');
    assert.equal(item.className, 'dock-item');
    assert.equal(item.children.length, 1);
    assert.equal(item.firstChild.name, 'svg');
    // 文字只有圈里那一个字
    const texts = [];
    (function walk(node) {
      if (node.name === 'text') texts.push(node.textContent);
      for (const child of node.children) walk(child);
    })(item);
    assert.deepEqual(texts, [item === list.children[0] ? '舰' : '甲']);
  }
  assert.equal(list.querySelector('.mrow'), null);
  assert.equal(list.querySelector('.dock-item').firstChild.querySelector('.av').getAttribute('class'), 'av asking');
  assert.equal(list.children[1].firstChild.querySelector('.track').name, 'circle');
});

test('renderDockItems: 名字和状态写在读屏用的标签里；钥匙不变就留在原地，只就地改', () => {
  const doc = new Doc();
  const list = doc.createElement('div');
  renderDockItems(doc, list, [captain, crew], 'zh-CN', [{ key: 'captain' }, { key: 'crew-a' }]);
  const [first, second] = list.children;
  assert.equal(first.getAttribute('aria-label'), '舰长，等负责人定');
  assert.equal(first.dataset.key, 'captain');
  assert.equal(first.dataset.name, '舰长');
  assert.equal(second.getAttribute('aria-label'), '舰员甲，施工中');

  // 状态变了：还是同一个按钮，只换标签和圈
  renderDockItems(doc, list, [{ ...captain, status: '施工中', state: 'working' }, crew], 'zh-CN', [{ key: 'captain' }, { key: 'crew-a' }]);
  assert.equal(list.children[0], first);
  assert.equal(list.children[1], second);
  assert.equal(first.getAttribute('aria-label'), '舰长，施工中');
  assert.equal(first.firstChild.querySelector('.av').getAttribute('class'), 'av working');

  // 换了顺序、少了人：留下的还在，没了的删掉
  renderDockItems(doc, list, [crew], 'zh-CN', [{ key: 'crew-a' }]);
  assert.equal(list.children.length, 1);
  assert.equal(list.children[0], second);

  // 英文
  renderDockItems(doc, list, [captain], 'en', [{ key: 'captain' }]);
  assert.equal(list.children[0].getAttribute('aria-label'), 'captain, Waiting on the Owner');
});

test('renderDockItems: 成员清空了，坞里什么都不留（也不放「没有成员」的字）', () => {
  const doc = new Doc();
  const list = doc.createElement('div');
  renderDockItems(doc, list, [captain], 'zh-CN', [{ key: 'captain' }]);
  renderDockItems(doc, list, [], 'zh-CN', []);
  assert.equal(list.children.length, 0);
});

test('dockTip / dockLabel: 名字一行、状态一行；没有状态就只有名字', () => {
  assert.deepEqual(dockTip(captain, 'zh-CN'), { name: '舰长', status: '等负责人定', state: 'asking' });
  assert.deepEqual(dockTip(captain, 'en'), { name: 'captain', status: 'Waiting on the Owner', state: 'asking' });
  assert.deepEqual(dockTip(null, 'zh-CN'), { name: '', status: '', state: 'idle' });
  assert.equal(dockLabel(captain, 'zh-CN'), '舰长，等负责人定');
  assert.equal(dockLabel(captain, 'en'), 'captain, Waiting on the Owner');
  assert.equal(dockLabel({ name: '舰员乙', status: '', state: 'idle' }, 'zh-CN'), '舰员乙');
});
