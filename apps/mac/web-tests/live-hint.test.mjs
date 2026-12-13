import assert from 'node:assert/strict';
import test from 'node:test';

import { memberView, railLine, Fleet } from '../Sources/FleetApp/Resources/web/fleet.js';
import { Doc } from './fake-dom.mjs';

// 看板成员行上的 live_hint。有提示时状态写原文；左栏第二行写短的。
const HINT_ACCESS = 'Starfix 没有辅助功能权限，Gemini 后台发话用不了';
const HINT_WINDOW = 'Gemini 窗口被隐藏或不在当前桌面';
const EN_ACCESS = "Starfix has no Accessibility permission, so Gemini background sending won't work";
const EN_WINDOW = 'The Gemini window is hidden or not on the current desktop';
const EN_SHORT = "Can't send";

const roster = [
  { key: 'cap', name: '主舰长', role: 'captain', main: true },
  { key: 'dep', name: '副舰长甲', role: 'deputy', captain: 'cap' },
  { key: 'a', name: '舰员甲', role: 'crew', captain: 'cap', vendor: 'agy' },
  { key: 'b', name: '舰员乙', role: 'crew', captain: 'dep', vendor: 'Claude' },
  { key: 'z', name: '散兵', role: 'crew', vendor: 'opencode' },
];

function board(rows, crew = []) {
  return {
    crew, questions: [], exchanges: [], chat: [],
    captain: { role: '舰长', awaiting_ids: [], pending_questions: 0 },
    members: rows,
  };
}

function row(key, live, hint) {
  const item = { key, live };
  if (hint !== undefined) item.live_hint = hint;
  return item;
}

function nodesOf(rows, crew) {
  return memberView(board(rows, crew), roster);
}

function byKey(rows, key, crew) {
  return nodesOf(rows, crew).find((node) => node.key === key);
}

function face(node) {
  return { status: node.status, detail: node.detail, state: node.state, liveHint: node.liveHint };
}

test('舰员 live 为 null、busy、idle 时，有提示都写原文，颜色跟卡住一样', () => {
  const faces = [null, 'busy', 'idle'].map((live) => face(byKey([
    row('cap', 'idle'),
    row('a', live, HINT_ACCESS),
  ], 'a')));
  for (const shown of faces) {
    assert.deepEqual(shown, {
      status: HINT_ACCESS,
      detail: HINT_ACCESS,
      state: 'blocked',
      liveHint: HINT_ACCESS,
    });
  }
  assert.deepEqual(faces[1], faces[0]);
  assert.deepEqual(faces[2], faces[0]);
});

test('有提示时带任务号的详情仍在后面加上任务号', () => {
  const node = byKey([
    row('cap', 'idle'),
    row('a', 'busy', HINT_ACCESS),
  ], 'a', [{ role: '舰员甲', task_id: 'T-9', status: '施工中' }]);
  assert.equal(node.status, HINT_ACCESS);
  assert.equal(node.detail, `${HINT_ACCESS} · T-9`);
  assert.equal(node.state, 'blocked');
  assert.equal(node.liveHint, HINT_ACCESS);
});

test('已退出，以及卡住、等负责人定、已交回执待验收，盖过提示', () => {
  const exited = byKey([row('cap', 'idle'), row('a', 'exited', HINT_ACCESS)], 'a');
  assert.equal(exited.status, '已退出');
  assert.equal(exited.detail, '已退出');
  assert.equal(exited.state, 'idle');
  assert.equal(exited.liveHint, HINT_ACCESS);

  for (const status of ['卡住', '等负责人定', '已交回执待验收']) {
    const node = byKey([
      row('cap', 'idle'),
      row('a', 'busy', HINT_WINDOW),
    ], 'a', [{ role: '舰员甲', task_id: 'T-2', status }]);
    assert.equal(node.status, status);
    assert.equal(node.detail, `${status} · T-2`);
    assert.equal(node.liveHint, HINT_WINDOW);
    assert.equal(node.status.includes('Gemini'), false);
  }
});

test('舰长、副舰长、散兵自己那一行有提示也照显示；舰员的提示不改带队那一行', () => {
  const quiet = [
    row('cap', 'idle'),
    row('dep', 'idle'),
    row('a', 'busy'),
    row('b', 'idle'),
    row('z', null),
  ];
  const plain = nodesOf(quiet);
  const crewHinted = nodesOf(quiet.map((item) => item.key === 'a' ? row('a', 'busy', HINT_ACCESS) : item));
  for (const key of ['cap', 'dep']) {
    assert.deepEqual(face(crewHinted.find((node) => node.key === key)), face(plain.find((node) => node.key === key)));
  }
  assert.equal(plain.find((node) => node.key === 'cap').status, '施工中');

  const self = nodesOf([
    row('cap', null, HINT_ACCESS),
    row('dep', 'idle', HINT_WINDOW),
    row('a', 'idle'),
    row('b', 'idle'),
    row('z', null, `  ${HINT_WINDOW}  `),
  ]);
  assert.deepEqual(face(self.find((node) => node.key === 'cap')), {
    status: HINT_ACCESS, detail: HINT_ACCESS, state: 'blocked', liveHint: HINT_ACCESS,
  });
  assert.deepEqual(face(self.find((node) => node.key === 'dep')), {
    status: HINT_WINDOW, detail: HINT_WINDOW, state: 'blocked', liveHint: HINT_WINDOW,
  });
  const loose = self.find((node) => node.key === 'z');
  assert.equal(loose.captainKey, '');
  assert.deepEqual(face(loose), {
    status: HINT_WINDOW, detail: HINT_WINDOW, state: 'blocked', liveHint: HINT_WINDOW,
  });
});

test('缺字段、null、空串、全空白、数字、对象：整张成员视图和不带这个字段时一样', () => {
  const baseRows = [row('cap', 'idle'), row('a', 'busy'), row('b', null), row('z', 'idle')];
  const base = nodesOf(baseRows);
  for (const bad of [null, '', '   ', 123, {}]) {
    const rows = baseRows.map((item) => item.key === 'a' ? row('a', 'busy', bad) : { ...item });
    assert.deepEqual(nodesOf(rows), base);
  }
  const missing = nodesOf(baseRows.map((item) => ({ ...item })));
  assert.deepEqual(missing, base);
  assert.equal(Object.hasOwn(base.find((node) => node.key === 'a'), 'liveHint'), false);
});

test('前后有空格的提示，显示 trim 之后的原文', () => {
  const node = byKey([row('cap', 'idle'), row('a', null, `  ${HINT_ACCESS}  `)], 'a');
  assert.equal(node.status, HINT_ACCESS);
  assert.equal(node.detail, HINT_ACCESS);
  assert.equal(node.liveHint, HINT_ACCESS);
});

test('左栏第二行写发话受阻，悬停能看到全文；没有提示的行没有 title', () => {
  const rows = [row('cap', 'idle'), row('a', null, HINT_ACCESS), row('b', 'idle')];
  const hinted = byKey(rows, 'a');
  const zh = railLine(hinted, 'zh');
  const en = railLine(hinted, 'en');
  assert.equal(zh.status, '发话受阻');
  assert.equal(zh.extra, 'agy');
  assert.equal(zh.title, HINT_ACCESS);
  assert.ok(`${zh.status} · ${zh.extra}`.length <= 12, '最长的一行也就十来个字');
  assert.equal(en.status, EN_SHORT);
  assert.equal(en.title, EN_ACCESS);
  assert.ok(en.status.length <= 12, '英文短句也就十来个字');

  const lead = railLine({ status: HINT_WINDOW, liveHint: HINT_WINDOW, lead: true }, 'zh', 2);
  assert.equal(lead.status, '发话受阻');
  assert.equal(lead.extra, '2 个舰员');
  assert.equal(lead.title, HINT_WINDOW);
  assert.ok(`${lead.status} · ${lead.extra}`.length <= 12);

  const render = (lang) => {
    const doc = new Doc();
    const box = doc.createElement('div');
    Fleet.renderMemberRows(doc, box, nodesOf(rows), lang, roster);
    return box;
  };
  const rowZh = render('zh').children.find((el) => el.dataset.key === 'a');
  const calmZh = render('zh').children.find((el) => el.dataset.key === 'b');
  assert.equal(rowZh.querySelector('.ms').textContent, '发话受阻 · agy');
  assert.equal(rowZh.querySelector('.ms').title, HINT_ACCESS);
  assert.equal(calmZh.querySelector('.ms').title, '');
  assert.equal(calmZh.querySelector('.ms').getAttribute('title'), null);
  const rowEn = render('en').children.find((el) => el.dataset.key === 'a');
  assert.equal(rowEn.querySelector('.ms').textContent, `${EN_SHORT} · agy`);
  assert.equal(rowEn.querySelector('.ms').title, EN_ACCESS);
});

test('英文模式两句提示和发话受阻都有译文，词典里没有的句子照原文', () => {
  assert.equal(Fleet.tr(HINT_ACCESS, 'en'), EN_ACCESS);
  assert.equal(Fleet.tr(HINT_WINDOW, 'en'), EN_WINDOW);
  assert.equal(Fleet.tr('发话受阻', 'en'), EN_SHORT);
  assert.equal(/[\u4e00-\u9fff]/.test(Fleet.tr(HINT_ACCESS, 'en')), false);
  assert.equal(/[\u4e00-\u9fff]/.test(Fleet.tr(HINT_WINDOW, 'en')), false);
  assert.equal(Fleet.tr(HINT_ACCESS, 'zh'), HINT_ACCESS);
  const unknown = '后端以后可能再加的一句';
  assert.equal(Fleet.tr(unknown, 'en'), unknown);
  const node = byKey([row('cap', 'idle'), row('a', 'idle', unknown)], 'a');
  assert.equal(node.status, unknown);
  assert.equal(railLine(node, 'en').status, EN_SHORT);
  assert.equal(railLine(node, 'en').title, unknown);
});
