import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import { Doc } from './fake-dom.mjs';

import { memberView, railLine, Fleet } from '../Sources/FleetApp/Resources/web/fleet.js';

const demoBoard = JSON.parse(fs.readFileSync(new URL('fixtures/demo-board.json', import.meta.url), 'utf8'));
const clone = (obj) => JSON.parse(JSON.stringify(obj));

// 一张没有任务、没有待定题的空看板，只留成员的忙闲。
function quietBoard(live) {
  return {
    crew: [], questions: [], exchanges: [], chat: [],
    captain: { role: '舰长', awaiting_ids: [], pending_questions: 0 },
    members: Object.entries(live).map(([key, value]) => ({ key, live: value })),
  };
}

const roster = [
  { key: 'clerk', name: '书记', role: 'secretary' },
  { key: 'lead', name: '主舰长', role: 'captain', main: true },
  { key: 'prod', name: '生产舰长', role: 'captain' },
  { key: 'busy', name: '在忙的人', role: 'crew', captain: 'lead', vendor: 'Codex' },
  { key: 'calm', name: '闲着的人', role: 'crew', captain: 'lead', vendor: 'Claude' },
  { key: 'dark', name: '看不出的人', role: 'crew', captain: 'prod', vendor: 'agy' },
];

test('没有任务可说时看进程：干活写施工中，闲着写闲着，判不出写看不出忙闲，不拿待开工来填', () => {
  const board = quietBoard({ clerk: 'idle', lead: 'idle', prod: null, busy: 'busy', calm: 'idle', dark: null });
  const nodes = memberView(board, roster);
  const status = (key) => nodes.find((node) => node.key === key).status;
  assert.equal(status('busy'), '施工中');
  assert.equal(status('calm'), '闲着');
  assert.equal(status('dark'), '看不出忙闲');
  assert.equal(status('clerk'), '闲着');
  assert.equal(status('lead'), '施工中', '名下有人在干活，舰长这一格算施工中');
  assert.equal(status('prod'), '看不出忙闲');
  assert.equal(nodes.some((node) => node.status === '待开工'), false);
  // 这两种都不是「有事」，圈和颜色照空闲画。
  assert.equal(nodes.find((node) => node.key === 'calm').state, 'idle');
  assert.equal(nodes.find((node) => node.key === 'dark').state, 'idle');
});

test('会话不在了写成已退出，不跟看不出忙闲混在一起', () => {
  const board = quietBoard({ clerk: 'idle', lead: 'idle', prod: null, busy: 'busy', calm: 'exited', dark: null });
  const nodes = memberView(board, roster);
  const status = (key) => nodes.find((node) => node.key === key).status;
  assert.equal(status('calm'), '已退出');
  assert.equal(status('dark'), '看不出忙闲');
  assert.equal(Fleet.tr('已退出', 'en'), 'Exited');
});

test('认不出的成员靠屏幕猜，不写成施工中，也不把舰长带成施工中', () => {
  const board = quietBoard({ lead: 'idle', busy: 'busy' });
  board.members.find((item) => item.key === 'busy').live_basis = 'screen';
  const nodes = memberView(board, roster);
  const guessed = nodes.find((node) => node.key === 'busy');
  assert.equal(guessed.status, '靠屏幕猜的，像在干活');
  assert.equal(guessed.state, 'idle');
  assert.equal(nodes.find((node) => node.key === 'lead').status, '闲着');
  assert.equal(Fleet.tr('靠屏幕猜的，像在干活', 'en'), 'Guessed from the screen, looks busy');
  assert.equal(Fleet.tr('靠屏幕猜的，像闲着', 'en'), 'Guessed from the screen, looks idle');
});

test('等你确认单独写出来，不写成在干活或闲着', () => {
  const board = quietBoard({ calm: 'waiting' });
  const nodes = memberView(board, roster);
  const calm = nodes.find((node) => node.key === 'calm');
  assert.equal(calm.status, '等你确认');
  assert.equal(calm.state, 'idle');
  assert.equal(Fleet.tr('等你确认', 'en'), 'Needs confirm');
});

test('老看板不带忙闲（没有 members）：登记过的会话写看不出忙闲', () => {
  const board = quietBoard({});
  delete board.members;
  const nodes = memberView(board, roster);
  assert.equal(nodes.find((node) => node.key === 'calm').status, '看不出忙闲');
  assert.equal(nodes.find((node) => node.key === 'lead').status, '看不出忙闲');
});

test('真有一张还没开工的任务书才写待开工；任务文件里的卡住、等验收、施工中照旧优先', () => {
  const board = quietBoard({ lead: 'idle', busy: 'idle', calm: null });
  board.crew = [
    { role: '在忙的人', task_id: 'T-1', status: '待开工' },
    { role: '闲着的人', task_id: 'T-2', status: '卡住' },
    { role: '只在任务里的人', task_id: 'T-3', status: '待开工' },
  ];
  const nodes = memberView(board, roster);
  const byName = (name) => nodes.find((node) => node.name === name);
  assert.equal(byName('在忙的人').status, '待开工');
  assert.equal(byName('闲着的人').status, '卡住');
  assert.equal(byName('只在任务里的人').status, '待开工', '没登记会话的人判不了忙闲，照任务状态写');
  assert.equal(nodes.find((node) => node.key === 'lead').status, '待开工', '名下有没开工的任务书，舰长这一格写待开工');
  board.crew[0].status = '施工中';
  assert.equal(memberView(board, roster).find((node) => node.name === '在忙的人').status, '施工中');
});

test('只有一位舰长的老清单：没事时也按舰长自己的忙闲写', () => {
  const members = [{ key: 'captain', name: '舰长' }, { key: 'crew-a', name: '舰员甲' }];
  const idle = memberView(quietBoard({ captain: 'idle', 'crew-a': 'idle' }), members);
  assert.equal(idle.find((node) => node.id === 'captain').status, '闲着');
  const unknown = memberView(quietBoard({ captain: null, 'crew-a': null }), members);
  assert.equal(unknown.find((node) => node.id === 'captain').status, '看不出忙闲');
  // 样例看板有待定题、有任务：照旧。
  assert.equal(memberView(clone(demoBoard), members).find((node) => node.id === 'captain').status, '等负责人定');
});

test('左栏第二行写短写全：状态用短说法，舰长带几个人、舰员用哪家工具跟在后面', () => {
  assert.deepEqual(railLine({ status: '施工中', lead: true }, 'zh', 3), { status: '施工中', extra: '3 个舰员' });
  assert.deepEqual(railLine({ status: '闲着', lead: true }, 'zh', 0), { status: '闲着', extra: '' });
  assert.deepEqual(railLine({ status: '等负责人定', lead: true }, 'zh', 6), { status: '等你定', extra: '6 个舰员' });
  assert.deepEqual(railLine({ status: '已交回执待验收', vendor: 'opencode' }, 'zh'), { status: '等验收', extra: 'opencode' });
  assert.deepEqual(railLine({ status: '看不出忙闲', vendor: 'agy' }, 'zh'), { status: '看不出忙闲', extra: 'agy' });
  assert.deepEqual(railLine({ status: '卡住' }, 'zh'), { status: '卡住', extra: '' });
  // 舰长那一行不写工具名，负责人那一行也不写。
  assert.equal(railLine({ status: '闲着', lead: true, vendor: 'Claude' }, 'zh').extra, '');
  assert.equal(railLine({ status: '没有待定问题', isOwner: true, vendor: '拍板的人' }, 'zh').extra, '');
  for (const line of [railLine({ status: '等负责人定', lead: true }, 'zh', 12), railLine({ status: '已交回执待验收', lead: true }, 'zh', 12)]) {
    assert.ok(`${line.status} · ${line.extra}`.length <= 12, '最长的一行也就十来个字');
  }
});

test('新加的几句状态有英文，切回中文还是原句', () => {
  assert.deepEqual(railLine({ status: '闲着', lead: true }, 'en', 2), { status: 'Idle', extra: '2 crew' });
  assert.equal(railLine({ status: '已交回执待验收' }, 'en').status, 'To accept');
  assert.equal(railLine({ status: '等负责人定' }, 'en').status, 'Decide');
  assert.equal(Fleet.tr('看不出忙闲', 'en'), 'Can’t tell if busy');
  assert.equal(Fleet.tr('看不出忙闲', 'zh'), '看不出忙闲');
  assert.equal(Fleet.tr('闲着', 'zh'), '闲着');
});

test('成员栏与浮框提示显示实际厂商，发送仍能读取 Codex', () => {
  const labels = ['GLM 5.4', 'MiniMax M2.5', 'Codex'];
  const seats = ['GLM', 'MiniMax', 'Codex'];
  const members = labels.map((label, i) => ({
    key: String(i), name: '成员' + i, vendor: 'Codex', display_vendor: label, quota_seat: seats[i],
  }));
  const nodes = memberView(quietBoard({}), members).filter(node => node.key);
  assert.deepEqual(nodes.map(node => railLine(node, 'zh').extra), labels);
  assert.deepEqual(nodes.map(node => node.quotaSeat), seats);
  assert.deepEqual(nodes.map(node => Fleet.providerFace(node.displayVendor)), [{mark:'G'}, {mark:'M'}, {icon:'codex.png'}]);
  assert.deepEqual(Fleet.providerFace('agy'), {icon:'agy.png'});
  for (const node of nodes) {
    assert.ok(Fleet.dockLabel(node, 'zh').includes(node.displayVendor));
    assert.equal(node.vendor, 'Codex');
  }
});

test('清单没写厂商时按命令显示对应图标', () => {
  const face = (member, board = quietBoard({})) => {
    const node = memberView(board, [member]).find((item) => item.key === member.key);
    return Fleet.providerFace(node.displayVendor);
  };
  assert.deepEqual(face({ key: 'a', name: '甲', role: 'crew', vendor: null, display_vendor: null, cmd: 'agy' }), { icon: 'agy.png' });
  assert.deepEqual(face({ key: 'b', name: '乙', role: 'crew', cmd: '/usr/local/bin/claude' }), { icon: 'claude.png' });
  assert.deepEqual(face({ key: 'c', name: '丙', role: 'crew', cmd: 'cursor-agent' }), { icon: 'cursor.svg' });
  assert.deepEqual(face({ key: 'd', name: '丁', role: 'crew', cmd: 'echo ready', original_cmd: 'opencode' }), { icon: 'opencode.svg' });
  assert.deepEqual(face({ key: 'e', name: '戊', role: 'crew', vendor: 'Codex', display_vendor: 'Codex', cmd: 'agy' }), { icon: 'codex.png' });
  assert.deepEqual(face({ key: 'f', name: '己', role: 'crew', cmd: 'echo codex' }), {});
  assert.deepEqual(face({ key: 'g', name: '庚', role: 'crew', cmd: 'env -u NO_COLOR exec /bin/agy' }), { icon: 'agy.png' });
  const fromBoard = face(
    { key: 'h', name: '辛', role: 'crew', vendor: '', display_vendor: '' },
    { crew: [], questions: [], exchanges: [], chat: [], captain: {}, members: [{ key: 'h', cmd: 'agy' }] },
  );
  assert.deepEqual(fromBoard, { icon: 'agy.png' });
  assert.deepEqual(face({ key: 'v', name: '测试', role: 'crew', vendor: 'agy', display_vendor: 'agy' }), { icon: 'agy.png' });
});

test('agy 图标用预渲染的透明 PNG，网页里不再引用 agy.svg', () => {
  const web = new URL('../Sources/FleetApp/Resources/web/', import.meta.url);
  const png = fs.readFileSync(new URL('quota-icons/agy.png', web));
  assert.equal(png.subarray(1, 4).toString(), 'PNG');
  assert.equal(png.readUInt32BE(16), 256, '宽 256');
  assert.equal(png.readUInt32BE(20), 256, '高 256');
  assert.equal(fs.existsSync(new URL('quota-icons/agy.svg', web)), false, 'SVG 不再进包');
  for (const file of ['fleet.js', 'module-layout.js', 'usage.js']) {
    assert.equal(fs.readFileSync(new URL(file, web), 'utf8').includes('agy.svg'), false, file + ' 不该再引用 agy.svg');
  }
  assert.deepEqual(Fleet.providerFace('agy'), { icon: 'agy.png' });
});

test('左栏状态行的分隔点写进 .mx 文字，且 client.css 保留空格不再用 ::before 画点', () => {
  function makeDoc() {
    const doc = {
      createTextNode(text) {
        return { nodeType: 3, textContent: String(text), parentNode: null, remove() { detach(this); } };
      },
      createElement(tag) { return makeNode(tag); },
      createElementNS(_ns, tag) { return makeNode(tag); },
    };
    function detach(child) {
      if (!child || !child.parentNode) return;
      const list = child.parentNode.children;
      const idx = list.indexOf(child);
      if (idx >= 0) list.splice(idx, 1);
      child.parentNode = null;
    }
    function matchSelector(node, sel) {
      if (!node || node.nodeType === 3) return false;
      if (sel.startsWith('.')) {
        const cls = sel.slice(1);
        return String(node.className || node.attrs.class || '').split(/\s+/).includes(cls);
      }
      return node.tag === sel;
    }
    function makeNode(tag) {
      const el = {
        tag,
        className: '',
        textContent: '',
        dataset: {},
        style: {},
        attrs: {},
        children: [],
        parentNode: null,
        ownerDocument: doc,
        classList: {
          contains(cls) { return String(el.className || '').split(/\s+/).includes(cls); },
        },
        setAttribute(k, v) {
          this.attrs[k] = String(v);
          if (k === 'class') this.className = String(v);
        },
        getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; },
        removeAttribute(k) { delete this.attrs[k]; },
        appendChild(child) {
          detach(child);
          child.parentNode = this;
          this.children.push(child);
          return child;
        },
        insertBefore(child, ref) {
          detach(child);
          child.parentNode = this;
          const idx = ref ? this.children.indexOf(ref) : -1;
          if (idx >= 0) this.children.splice(idx, 0, child);
          else this.children.push(child);
          return child;
        },
        replaceChildren(...kids) {
          for (const child of [...this.children]) detach(child);
          for (const kid of kids) this.appendChild(kid);
        },
        remove() { detach(this); },
        get firstChild() { return this.children[0] || null; },
        get nextSibling() {
          if (!this.parentNode) return null;
          const list = this.parentNode.children;
          const idx = list.indexOf(this);
          return idx >= 0 ? (list[idx + 1] || null) : null;
        },
        querySelector(sel) {
          for (const child of this.children) {
            if (matchSelector(child, sel)) return child;
            if (child.querySelector) {
              const found = child.querySelector(sel);
              if (found) return found;
            }
          }
          return null;
        },
      };
      return el;
    }
    return doc;
  }

  const doc = makeDoc();
  const container = doc.createElement('div');
  const nodes = [
    { id: 'with-status', key: 'with-status', name: '甲', mono: '甲', status: '施工中', displayVendor: 'Codex', vendor: 'Codex', state: 'working' },
    { id: 'no-status', key: 'no-status', name: '乙', mono: '乙', status: '', displayVendor: 'Codex', vendor: 'Codex', state: 'idle' },
  ];
  Fleet.renderMemberRows(doc, container, nodes, 'zh', nodes);
  const [withStatusRow, noStatusRow] = container.children;
  const withStatusMx = withStatusRow.querySelector('.mx');
  const noStatusMx = noStatusRow.querySelector('.mx');
  assert.ok(withStatusMx, '有状态有附加字时应渲染 .mx');
  assert.equal(withStatusMx.textContent, ' · Codex', '有状态时 .mx 文字必须以「 · 」开头');
  assert.ok(noStatusMx, '无状态有附加字时应渲染 .mx');
  assert.equal(noStatusMx.textContent, 'Codex', '没有状态时 .mx 不带分隔点');

  const css = fs.readFileSync(new URL('../Sources/FleetApp/Resources/web/client.css', import.meta.url), 'utf8');
  const mxBlock = css.match(/body\.client-page\s+\.mrow\s+\.ms\s+\.mx\s*\{([^}]*)\}/);
  assert.ok(mxBlock, 'client.css 应定义 body.client-page .mrow .ms .mx');
  assert.match(mxBlock[1], /white-space:\s*pre\b/, '.mx 必须使用 white-space: pre 保留前导空格');
  assert.equal(/\.mx::before\b/.test(css), false, 'client.css 不应再用 .mx::before 画分隔点');
});


test('成员清单只突出开头的方向，保留全名、原键和改名后的同一行', () => {
  const doc = new Doc();
  const box = doc.createElement('div');
  function draw(name) {
    const list = roster.map(m => m.key === 'busy' ? {...m, name} : m);
    Fleet.renderMemberRows(doc, box, memberView(quietBoard({busy:'busy'}), list), 'zh', list);
    return box.children.find(row => row.dataset.key === 'busy');
  }
  const first = draw('UX-清单');
  const marker = first.querySelector('.rail-direction');
  assert.equal(marker.textContent, 'UX-');
  assert.equal(draw('UX-清单').querySelector('.rail-direction'), marker);
  for (const [name, prefix] of [['脚本入码-归档', '脚本入码-'], ['MCP-<索引>', 'MCP-'],
                               ['整理UX-清单', null], ['UX-', null], ['其他-任务', null]]) {
    const row = draw(name);
    assert.equal(row, first);
    assert.equal(row.dataset.name, name);
    assert.equal(row.querySelector('.mn').textContent, name);
    assert.equal(row.querySelector('.rail-direction')?.textContent ?? null, prefix);
  }
});

test('等确认和退出有独立的清单提示，刷新回空闲时清除，保持忙闲统计口径', () => {
  const doc = new Doc();
  const box = doc.createElement('div');
  for (const [live, tone] of [['waiting', 'confirm'], ['exited', 'exited'], ['idle', 'idle'], [null, 'idle']]) {
    for (const lang of ['zh', 'en']) {
      const nodes = memberView(quietBoard({calm:live}), roster);
      const member = nodes.find(n => n.key === 'calm');
      assert.equal(member.state, 'idle');
      Fleet.renderMemberRows(doc, box, nodes, lang, roster);
      const row = box.children.find(r => r.dataset.key === member.key);
      assert.ok(row.classList.contains('idle'));
      assert.equal(row.querySelector('.ms').dataset.state, tone);
      assert.equal(row.querySelector('.ms-st').textContent, Fleet.tr(member.status, lang));
    }
  }
});
