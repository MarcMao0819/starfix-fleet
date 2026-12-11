import assert from 'node:assert/strict';
import test from 'node:test';

import { reconcile, syncAvatar } from '../Sources/FleetApp/Resources/web/fleet.js';

// 最小的假 DOM：只实现 reconcile / syncAvatar 真正用到的那几样。
class El {
  constructor(name) {
    this.name = name;
    this.cls = '';
    this.style = {};
    this.attrs = {};
    this.children = [];
    this.parentNode = null;
    this.textContent = '';
  }
  setAttribute(k, v) { this.attrs[k] = v; if (k === 'class') this.cls = v; }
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
  querySelector(sel) {
    const want = sel.replace(/^\./, '');
    for (const child of this.children) {
      if (child.cls.split(' ').includes(want)) return child;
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

function rowOf(item) {
  const row = new El('div');
  row.item = item.id;
  return row;
}

test('reconcile: 钥匙没变就留在原地，不重画；内容变了只就地更新', () => {
  const parent = new El('div');
  const first = reconcile(parent, [{ id: 'a' }, { id: 'b' }], (i) => i.id, rowOf, (row, item) => { row.item = item.id; });
  assert.equal(first, parent);
  const [a, b] = parent.children;
  reconcile(parent, [{ id: 'a', text: '新' }, { id: 'b' }], (i) => i.id, rowOf, (row, item) => { row.item = item.id; row.text = item.text; });
  assert.equal(parent.children[0], a);
  assert.equal(parent.children[1], b);
  assert.equal(a.text, '新');
  assert.equal(a.__fleetKey, 'a');
});

test('reconcile: 新的插到对的位置，没了的删掉，换顺序也不重画', () => {
  const parent = new El('div');
  const items = (ids) => ids.map((id) => ({ id }));
  reconcile(parent, items(['a', 'b', 'c']), (i) => i.id, rowOf, (row, item) => { row.item = item.id; });
  const [a, b, c] = parent.children;
  reconcile(parent, items(['c', 'x', 'a']), (i) => i.id, rowOf, (row, item) => { row.item = item.id; });
  assert.deepEqual(parent.children.map((n) => n.item), ['c', 'x', 'a']);
  assert.equal(parent.children[0], c);
  assert.equal(parent.children[2], a);
  assert.equal(b.parentNode, null);
  assert.equal(a.parentNode, parent);
});

test('syncAvatar: 不重画，只换类名、改水位、换字；没水位就把环摘掉', () => {
  const doc = { createElementNS: (_ns, tag) => new El(tag) };
  const svg = new El('svg');
  svg.ownerDocument = doc;
  svg.__fleetR = 14;
  const g = new El('g');
  g.cls = 'av idle';
  const spin = new El('circle');
  spin.cls = 'spin';
  const body = new El('circle');
  body.cls = 'body';
  const mono = new El('text');
  mono.cls = 'mono';
  g.appendChild(spin); g.appendChild(body); g.appendChild(mono);
  svg.appendChild(g);

  syncAvatar(svg, { state: 'working', mono: '甲', isOwner: false, hasWatermark: true, watermark: 70 }, 'zh');
  assert.equal(g.cls, 'av working');
  const track = g.children.find((n) => n.cls === 'track');
  const arc = g.children.find((n) => n.cls.startsWith('arc'));
  assert.ok(track && arc, '有水位就该把环补上');
  assert.equal(arc.cls, 'arc mid');
  const circumference = 2 * Math.PI * 19;
  assert.equal(arc.style.strokeDasharray, `${(circumference * 70) / 100} ${circumference}`);
  // 环画在转圈线的前面，层次和一开始画的一样。
  assert.ok(g.children.indexOf(track) < g.children.indexOf(spin));
  assert.ok(g.children.indexOf(arc) < g.children.indexOf(spin));

  const arcRef = arc;
  syncAvatar(svg, { state: 'blocked', name: '舰员甲', mono: '甲', isOwner: false, hasWatermark: true, watermark: 90 }, 'en');
  assert.equal(g.cls, 'av blocked');
  assert.equal(arcRef.cls, 'arc high');
  assert.equal(arcRef.style.strokeDasharray, `${(circumference * 90) / 100} ${circumference}`);
  assert.equal(mono.textContent, 'A');

  syncAvatar(svg, { state: 'done', mono: '甲', isOwner: false, hasWatermark: false, watermark: null }, 'zh');
  assert.equal(g.querySelector('.track'), null);
  assert.equal(g.querySelector('.arc'), null);
  assert.equal(g.querySelector('.spin'), spin);
  assert.equal(mono.textContent, '甲');
  assert.equal(syncAvatar(null, {}, 'zh'), undefined);
});

test('reconcile: 上一回留下的没钥匙的「空状态」提示会被清掉，不会留在列表末尾', () => {
  // 成员从没有变成有、聊天从「没有往来记录」变成有第一条，走的都是这条路。
  const parent = new El('div');
  const hint = new El('div');
  hint.cls = 'log-empty';
  parent.appendChild(hint);
  reconcile(parent, [{ id: 'a' }, { id: 'b' }], (i) => i.id, rowOf, (row, item) => { row.item = item.id; });
  assert.deepEqual(parent.children.map((n) => n.item), ['a', 'b']);
  assert.equal(hint.parentNode, null);
});

test('overview renders separate timestamp rows at exact five minutes and local midnight for one sender', async () => {
  const { readFileSync } = await import('node:fs');
  const { runInNewContext } = await import('node:vm');
  const { Fleet } = await import('../Sources/FleetApp/Resources/web/fleet.js');
  const { default: M } = await import('../Sources/FleetApp/Resources/web/motion.js');
  const html = readFileSync(new URL('../Sources/FleetApp/Resources/web/client.html', import.meta.url), 'utf8');
  const body = html.slice(html.indexOf('  function renderChat('), html.indexOf('  function showNewPill('));
  const start = new Date(2024, 6, 8, 23, 54, 59).getTime();
  const ns = String(BigInt(start + 300000) * 1000000n);
  const board = { chat: [0, new Date(start).toISOString(), ns, (start + 301000) / 1000]
    .map((ts, i) => ({ id: String(i), ts, text: String(i) })) };
  const chatLog = new El('log');
  const context = {
    F: { ...Fleet, state: { board, pendingDeliveries: [] } }, M, chatLog, lastTimelineCount: 0,
    queueActions: { bindTimeline() {} }, MAX_TIMELINE_ITEMS: 200, isNearBottom: () => true,
    setHidden() {}, newPill: {}, document: { createElement: tag => new El(tag) },
    createGroup: g => Object.assign(new El('group'), { textContent: g.items.map(i => i.text).join(',') }),
    updateGroup() {},
  };
  runInNewContext(body + "\nrenderChat([], 'en');", context);
  assert.deepEqual(chatLog.children.map(n => n.className === 'log-time-sep' ? n.textContent.slice(-5) : n.textContent),
    ['0', '23:54', '1', '23:59', '2', '00:00', '3']);
  const exchanges = Fleet.buildTimeline({ exchanges: [
    { id: 'iso', at: new Date(start).toISOString() }, { id: 'ns', at: ns },
  ] }, 'en');
  assert.deepEqual(exchanges.map(x => x.at), [start / 1000, start / 1000 + 300]);
});
