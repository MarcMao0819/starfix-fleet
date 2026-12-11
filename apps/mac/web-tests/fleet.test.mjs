import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';

import { diffBoards, planPlayback, memberView, memberGroups, memberColumnItems, clientHeading, usageStaled, USAGE_STALE_MS, usageUrlFor, Fleet } from '../Sources/FleetApp/Resources/web/fleet.js';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const demoPath = path.join(__dirname, 'fixtures', 'demo-board.json');
const demoBoard = JSON.parse(fs.readFileSync(demoPath, 'utf8'));

function clone(obj) {
  return JSON.parse(JSON.stringify(obj));
}

test('diffBoards: prev 为 null 时返回空数组（首次不补播）', () => {
  assert.deepEqual(diffBoards(null, demoBoard), []);
});

test('diffBoards: 舰员甲交通过回执时产出一条 receipt，from 为舰员甲', () => {
  const next = clone(demoBoard);
  const jia = next.crew.find((p) => p.role === '舰员甲');
  assert.ok(jia);
  jia.status = '已交回执待验收';
  jia.conclusion = 'PASS';
  next.exchanges.unshift({
    id: 'receipt:T-A2',
    at: (next.exchanges[0]?.at || 1000) + 60,
    direction: 'in',
    kind: 'receipt',
    who: '舰员甲',
    ref: 'T-A2',
    title: jia.task_title,
    conclusion: 'PASS',
    detail: '',
    path: 'receipts/T-A2.md',
    preview: 'PASS 已补超期例子',
    file_missing: false,
  });

  const events = diffBoards(demoBoard, next);
  const receipts = events.filter((e) => e.kind === 'receipt');
  assert.equal(receipts.length, 1);
  assert.equal(receipts[0].from, '舰员甲');
  assert.equal(receipts[0].to, '舰长');
  assert.equal(receipts[0].ref, 'T-A2');
});

test('diffBoards: 未答问题有了 answer 时产出一条 answer，from 为负责人', () => {
  const next = clone(demoBoard);
  const qa = next.questions.find((q) => q.qid === 'Q-A');
  assert.ok(qa);
  qa.answer = 'A';
  qa.unanswered = false;

  const events = diffBoards(demoBoard, next);
  const answers = events.filter((e) => e.kind === 'answer');
  assert.equal(answers.length, 1);
  assert.equal(answers[0].from, '负责人');
  assert.equal(answers[0].to, '舰长');
  assert.equal(answers[0].ref, 'Q-A');
});

test('diffBoards: chat 多一条时产出一条 chat', () => {
  const next = clone(demoBoard);
  next.chat.push({
    ts: '<日期> 11:20:00',
    from: '舰长',
    to: '负责人',
    text: 'T-A2 回执已验收通过。',
  });

  const events = diffBoards(demoBoard, next);
  const chats = events.filter((e) => e.kind === 'chat');
  assert.equal(chats.length, 1);
  assert.equal(chats[0].from, '舰长');
  assert.equal(chats[0].to, '负责人');
  assert.equal(chats[0].text, 'T-A2 回执已验收通过。');
});

test('planPlayback: 超过 5 件跳到最新状态，5 件及以内原样播放', () => {
  const five = Array.from({ length: 5 }, (_, i) => ({
    kind: 'chat',
    from: '舰长',
    to: '负责人',
    ref: String(i),
    label: '对话',
    text: `第 ${i + 1} 条`,
  }));
  const res5 = planPlayback(five);
  assert.equal(res5.jump, false);
  assert.equal(res5.play.length, 5);

  const six = [...five, { kind: 'chat', from: '负责人', to: '舰长', ref: '5', label: '对话', text: '第 6 条' }];
  const res6 = planPlayback(six);
  assert.equal(res6.jump, true);
  assert.deepEqual(res6.play, []);
});

test('memberView: 合并成员、状态转人话、无水位不报错', () => {
  const boardNoMark = clone(demoBoard);
  boardNoMark.crew[0].watermark = null;
  const members = [
    { key: 'captain', name: '舰长', vendor: 'Claude' },
    { key: 'crew-a', name: '舰员甲', vendor: 'Codex' },
    { key: 'crew-b', name: '舰员乙', vendor: 'opencode' },
    { key: 'crew-c', name: '舰员丙', vendor: 'Cursor' },
  ];
  const nodes = memberView(boardNoMark, members);
  const owner = nodes.find((n) => n.id === 'owner');
  const cap = nodes.find((n) => n.id === 'captain');
  const jia = nodes.find((n) => n.name === '舰员甲');
  const yi = nodes.find((n) => n.name === '舰员乙');
  const bing = nodes.find((n) => n.name === '舰员丙');

  assert.ok(owner && cap && jia && yi && bing);
  assert.equal(cap.status, '等负责人定');
  assert.equal(jia.status, '施工中');
  assert.equal(jia.watermark, null);
  assert.equal(jia.hasWatermark, false);
  assert.equal(yi.status, '已交回执待验收');
  assert.equal(bing.status, '卡住');
});

test('clientHeading: 英文用清单里的名字或 Captain，冒号半角加空格', () => {
  const waiting = { name: '舰长', rosterName: '舰长', status: '等负责人定' };
  assert.equal(clientHeading(waiting, 'en'), 'Captain: Waiting on the Owner');
  assert.equal(clientHeading(waiting, 'zh'), '舰长：等负责人定');
  assert.equal(clientHeading({ name: '舰长', rosterName: 'Captain', status: '施工中' }, 'en'), 'Captain: In progress');
  assert.equal(clientHeading({ name: '舰长', rosterName: 'Helm', status: '施工中' }, 'en'), 'Helm: In progress');
});

test('usageStaled: 三次取数（15 秒）没换过才算旧，刚好 15 秒不算；还没取到过不算', () => {
  assert.equal(USAGE_STALE_MS, 15000);
  assert.equal(usageStaled(0, 1e12), false);
  assert.equal(usageStaled(1000, 16000), false);
  assert.equal(usageStaled(1000, 16001), true);
  assert.equal(usageStaled(1000, 16001 + 15000), true);
});

test('中英文：这一版新加的「有新消息」有英文，切回中文还是原句', () => {
  assert.equal(Fleet.tr('有新消息', 'en'), 'New message');
  assert.equal(Fleet.tr('有新消息', 'zh'), '有新消息');
  assert.equal(Fleet.tr('不用答了', 'en'), 'Dismiss');
  assert.equal(Fleet.tr('Starfix', 'en'), 'Starfix');
  assert.equal(Fleet.tr('Starfix', 'zh'), 'Starfix');
  assert.equal(Fleet.tr('移动', 'en'), 'Move');
  assert.equal(Fleet.tr('退出移动', 'en'), 'Done moving');
  assert.match(
    Fleet.tr('请打开 iTerm，再到「系统设置 → 隐私与安全性 → 自动化」允许 Starfix 控制 iTerm。如果弹出授权询问，请点允许。', 'en'),
    /allow Starfix to control iTerm/,
  );
});

test('usageUrlFor: 只有客户端取额度；抽屉和灵动岛不取；页面指定了地址就用指定的', () => {
  const boardUrl = 'http://board.example/api/board';
  assert.equal(usageUrlFor(boardUrl, 'client'), 'http://board.example/api/usage');
  assert.equal(usageUrlFor(boardUrl, 'client', 'http://usage.example/data'), 'http://usage.example/data');
  assert.equal(usageUrlFor(boardUrl, 'drawer'), '');
  assert.equal(usageUrlFor(boardUrl, 'island'), '');
  assert.equal(usageUrlFor(boardUrl, 'island', 'http://usage.example/data'), '', '岛上指定了也不取');
  // 看板不是 /api/board 结尾（比如直接给了个 json 文件），猜不出口就不取。
  assert.equal(usageUrlFor('/board.json', 'client'), '');
  assert.equal(usageUrlFor('', 'client'), '');
  // 还没说自己是哪一页（null）的按老规矩猜，别把预览页弄坏。
  assert.equal(usageUrlFor(boardUrl, null), 'http://board.example/api/usage');
});

test('memberView: 多个舰长各是一格的头，舰员记下归哪位舰长', () => {
  const members = [
    { key: 'captain', name: '主舰长', role: 'captain', main: true },
    { key: 'prod', name: '生产舰长', role: 'captain' },
    { key: 'crew-a', name: '舰员甲', role: 'crew', captain: 'captain' },
    { key: 'crew-b', name: '舰员乙', role: 'crew', captain: 'prod' },
    { key: 'crew-c', name: '舰员丙', role: 'crew' },
    { key: 'crew-d', name: '舰员丁', role: 'crew', captain: 'gone' },
  ];
  const nodes = memberView(clone(demoBoard), members);
  const by = (key) => nodes.find((n) => n.key === key);
  assert.equal(nodes.filter((n) => n.isCaptain).length, 1, '只有主舰长算「那位舰长」');
  assert.deepEqual(nodes.filter((n) => n.lead).map((n) => n.key), ['captain', 'prod']);
  assert.equal(by('crew-a').captainKey, 'captain');
  assert.equal(by('crew-b').captainKey, 'prod');
  assert.equal(by('crew-c').captainKey, 'captain', '没写归谁算主舰长的');
  assert.equal(by('crew-d').captainKey, 'captain', '写的舰长不在清单里也算主舰长的');
  assert.equal(nodes.find((n) => n.isOwner).lead, false);
});

test('memberGroups: 负责人单独一行，每位舰长一格，舰员的事算在这一格头上', () => {
  const members = [
    { key: 'captain', name: '主舰长', role: 'captain', main: true },
    { key: 'prod', name: '生产舰长', role: 'captain' },
    { key: 'qa', name: '测试舰长', role: 'captain' },
    { key: 'crew-a', name: '舰员甲', role: 'crew', captain: 'captain' },
    { key: 'crew-b', name: '舰员乙', role: 'crew', captain: 'prod' },
    { key: 'crew-c', name: '舰员丙', role: 'crew', captain: 'prod' },
  ];
  const board = clone(demoBoard);
  board.questions = [];
  board.captain = { ...(board.captain || {}), pending_questions: 0, awaiting_ids: [] };
  const groups = memberGroups(memberView(board, members));
  assert.equal(groups.owner.id, 'owner');
  assert.deepEqual(groups.cells.map((c) => c.lead.key), ['captain', 'prod', 'qa']);
  assert.deepEqual(groups.cells[0].crew.map((n) => n.key), ['crew-a']);
  assert.deepEqual(groups.cells[1].crew.map((n) => n.key), ['crew-b', 'crew-c']);
  assert.deepEqual(groups.cells[2].crew, []);
  // 样例看板里舰员丙卡住：算在他舰长（生产舰长）那一格头上
  assert.equal(groups.cells[1].crew.find((n) => n.key === 'crew-c').state, 'blocked');
  assert.equal(groups.cells[1].need, 'blocked');
  assert.equal(groups.cells[0].need, '');
  assert.equal(groups.cells[2].need, '');
});

test('memberGroups: 老清单没写角色，全队还是主舰长一格', () => {
  const members = [
    { key: 'captain', name: '舰长' }, { key: 'crew-a', name: '舰员甲' }, { key: 'crew-b', name: '舰员乙' },
  ];
  const groups = memberGroups(memberView(clone(demoBoard), members));
  assert.equal(groups.cells.length, 1);
  assert.equal(groups.cells[0].lead.id, 'captain');
  assert.ok(groups.cells[0].crew.some((n) => n.key === 'crew-a'));
  assert.equal(groups.cells[0].need, 'asking', '样例看板有待定题，算在主舰长这一格');
});

test('memberView: 书记在主舰长前面，其余舰长保持清单顺序', () => {
  const members = [
    { key: 'qa', name: '测试舰长', role: 'captain' },
    { key: 'clerk', name: '书记', role: 'secretary' },
    { key: 'helm', name: '主舰长', role: 'captain', main: true },
    { key: 'prod', name: '生产舰长', role: 'captain' },
    { key: 'aide', name: '舰员甲', role: 'crew', captain: 'clerk' },
  ];
  const nodes = memberView(clone(demoBoard), members);
  const leads = nodes.filter((n) => n.lead);
  assert.deepEqual(leads.map((n) => n.key), ['clerk', 'helm', 'qa', 'prod']);
  assert.equal(leads[0].rank, '书记');
  assert.equal(leads[0].mono, '书');
  assert.equal(leads[1].rank, '舰长');
  assert.equal(leads[1].isCaptain, true);
  assert.equal(leads[2].isCaptain, false);
  assert.equal(nodes.find((n) => n.key === 'aide').captainKey, 'clerk');
  const items = memberColumnItems(memberGroups(nodes));
  const marks = items.map((item) => (item.kind === 'gap' ? 'gap' : (item.cell?.lead.key || item.node?.id)));
  assert.equal(marks.indexOf('gap'), marks.indexOf('clerk') + 1);
  assert.equal(Fleet.tr('书记', 'en'), 'Secretary');
  assert.equal(Fleet.tr('书记', 'zh'), '书记');
  assert.equal(Fleet.tr('手上的事', 'en'), 'Current matters');
  assert.equal(Fleet.shortRailLabel('书记', false, 'zh'), '书记');
  assert.equal(Fleet.shortRailLabel('生产模块舰长', false, 'zh'), '生产');
  assert.equal(Fleet.shortRailLabel('财务中台舰长', false, 'zh'), '财务');
  assert.equal(Fleet.shortRailLabel('Starfix舰长', false, 'en'), 'Star');
  assert.equal(Fleet.shortRailLabel('ERP主舰长', false, 'en'), 'ERP');
  assert.equal(Fleet.shortRailLabel('负责人', true, 'zh'), '你');
  assert.equal(Fleet.shortRailLabel('Owner', true, 'en'), 'You');
});

test('memberView: 没有明确主舰长时，对不上的人不挂到任意舰长', () => {
  const members = [
    { key: 'qa', name: '测试舰长', role: 'captain' },
    { key: 'prod', name: '生产舰长', role: 'captain' },
    { key: 'crew-c', name: '舰员丙', role: 'crew' },
  ];
  const nodes = memberView(clone(demoBoard), members);
  assert.equal(nodes.find((n) => n.name === '舰员丙').captainKey, '');
  assert.equal(nodes.find((n) => n.name === '舰员甲'), undefined);
  assert.equal(nodes.find((n) => n.name === '舰员乙'), undefined);
});

test('memberView: 正在干活显示施工中，卡住和等验收优先', () => {
  const board = clone(demoBoard);
  board.questions = [];
  board.captain = { ...(board.captain || {}), pending_questions: 0, awaiting_ids: [] };
  board.members = [
    { key: 'captain', live: 'busy' },
    { key: 'crew-a', live: 'busy' },
    { key: 'crew-c', live: 'busy' },
    { key: 'crew-d', live: 'busy' },
  ];
  const members = [
    { key: 'captain', name: '舰长', role: 'captain', main: true },
    { key: 'crew-a', name: '舰员甲', role: 'crew', captain: 'captain' },
    { key: 'crew-b', name: '舰员乙', role: 'crew', captain: 'captain' },
    { key: 'crew-c', name: '舰员丙', role: 'crew', captain: 'captain' },
    { key: 'crew-d', name: '舰员丁', role: 'crew', captain: 'captain', live: 'busy' },
  ];
  const nodes = memberView(board, members);
  assert.equal(nodes.find((n) => n.id === 'captain').status, '施工中');
  assert.equal(nodes.find((n) => n.key === 'crew-a').status, '施工中');
  assert.equal(nodes.find((n) => n.key === 'crew-b').status, '已交回执待验收');
  assert.equal(nodes.find((n) => n.key === 'crew-c').status, '卡住');
  assert.equal(nodes.find((n) => n.key === 'crew-d').status, '施工中');
});

test('memberView: 每位舰长只看自己这一摊', () => {
  const members = [
    { key: 'captain', name: '主舰长', role: 'captain', main: true },
    { key: 'prod', name: '生产舰长', role: 'captain' },
    { key: 'crew-a', name: '舰员甲', role: 'crew', captain: 'captain' },
    { key: 'crew-b', name: '舰员乙', role: 'crew', captain: 'prod' },
    { key: 'crew-c', name: '舰员丙', role: 'crew', captain: 'prod' },
  ];
  const nodes = memberView(clone(demoBoard), members);
  assert.equal(nodes.find((n) => n.key === 'captain').status, '施工中');
  assert.equal(nodes.find((n) => n.key === 'prod').status, '等负责人定');
});

test('terminal questions use their author and options, and clear on the next board', () => {
  const roster = [{ key: 'lead', name: 'Lead', role: 'captain' }, { key: 'crew', name: 'Crew', role: 'crew', captain: 'lead' }];
  const q = { source: 'terminal', asker_key: 'crew', who: 'Crew', question: 'Fruit?', options: ['Pear', 'Apple'], qid: 'sample', unanswered: true };
  const board = { questions: [q], captain: { pending_questions: 0 } };
  assert.equal(memberView(board, roster).find(n => n.key === 'crew').detail, 'Fruit?');
  assert.equal(diffBoards({ questions: [] }, board).find(e => e.kind === 'ask').from, 'Crew');
  assert.deepEqual(Fleet.parseQuestionOptions(q, 'en').options.map(o => o.title), q.options);
  assert.notEqual(memberView({ questions: [] }, roster).find(n => n.key === 'crew').state, 'asking');
});

test('turning off both usage feeds removes their timer and sends no usage request', async (t) => {
  const requests = [];
  t.mock.method(globalThis, 'fetch', async (url) => {
    requests.push(url);
    return {ok: true, json: async () => ({})};
  });
  try {
    Fleet.setFeatures({tokens:false, quota:false});
    Fleet.setBoard('http://127.0.0.1:49000');
    assert.equal(Fleet.state.usageTimer, null);
    assert.equal(requests.filter(url => url.endsWith('/api/usage')).length, 0);
    Fleet.setFeatures({tokens:true, quota:false});
    assert.ok(Fleet.state.usageTimer);
    assert.equal(requests.filter(url => url.endsWith('/api/usage')).length, 1);
    Fleet.setFeatures({tokens:false, quota:false});
    Fleet.receiveUsage({tokens:{per_min:99},quota:[{name:'late'}]});
    assert.equal(Fleet.state.usage, null);
    assert.equal(Fleet.state.usageTimer, null);
    await new Promise(resolve => setImmediate(resolve));
  } finally {
    Fleet.setBoard('');
    Fleet.setFeatures({});
  }
});

test(': failed provider icon in SVG avatar falls back to monogram and stays on sync', () => {
  const makeNode = (tag) => {
    const handlers = new Map();
    const attrs = {};
    const node = {
      tagName: tag,
      parentElement: null,
      children: [],
      textContent: '',
      style: {},
      addEventListener(type, fn) { handlers.set(type, fn); },
      fire(type) { handlers.get(type)?.(); },
      setAttribute(k, v) { attrs[k] = String(v); },
      getAttribute(k) { return Object.prototype.hasOwnProperty.call(attrs, k) ? attrs[k] : null; },
      appendChild(child) {
        child.parentElement = this;
        child.ownerDocument = this.ownerDocument;
        this.children.push(child);
        return child;
      },
      remove() {
        if (!this.parentElement) return;
        this.parentElement.children = this.parentElement.children.filter((c) => c !== this);
        this.parentElement = null;
      },
      querySelector(sel) {
        const cls = sel.startsWith('.') ? sel.slice(1) : '';
        const walk = (root) => {
          for (const c of root.children) {
            if (cls && (c.getAttribute('class') || '').split(/\s+/).includes(cls)) return c;
            const hit = walk(c);
            if (hit) return hit;
          }
          return null;
        };
        return walk(this);
      },
    };
    return node;
  };
  const doc = {
    createElementNS(_ns, tag) {
      const el = makeNode(tag);
      el.ownerDocument = doc;
      return el;
    },
  };
  const node = { name: '舰员丙', mono: '丙', displayVendor: 'Cursor', state: 'idle', isOwner: false, isCaptain: false };
  const svg = Fleet.miniAvatarSvg(doc, node, 14, 'zh');
  const icon = svg.querySelector('.provider-icon');
  assert.ok(icon);
  assert.equal(svg.querySelector('.mono').textContent, '');
  icon.fire('error');
  assert.equal(svg.querySelector('.provider-icon'), null);
  assert.equal(svg.querySelector('.mono').textContent, '丙');
  Fleet.syncAvatar(svg, node, 'zh');
  assert.equal(svg.querySelector('.provider-icon'), null);
  assert.equal(svg.querySelector('.mono').textContent, '丙');
});

test('排队写入失败保留原文和重发目标；同一个投递号可以结算成送达', () => {
  const message = { from: '负责人', to: '书记', recipientKey: 'scribe', deliveryId: 'say-1' };
  const timeline = (text, deliveryStatus) => Fleet.buildTimeline({chat: [{ ...message, text, deliveryStatus }]}, 'zh')[0];
  const failed = timeline('（没送到，排队失败）原文');
  assert.equal(failed.deliveryStatus, 'queue-failed');
  assert.equal(failed.text, '原文');
  assert.equal(failed.recipientKey, 'scribe');
  const waiting = timeline('（已排队，对方这一步做完就看到）原文');
  assert.equal(waiting.deliveryStatus, 'pending-local');
  assert.equal(timeline('（已排队，对方这一步做完就看到）原文', 'delivered').deliveryStatus, 'delivered');
});

test('a delivered message keeps receipt-like words typed by the owner', () => {
  for (const text of ['（已送达）这是原文', '（已进对方排队）这是原文']) {
    const message = { from: '负责人', deliveryId: 'literal', recipientKey: 'pilot', text };
    const timeline = row => Fleet.buildTimeline({ chat: [row] }, 'zh')[0];
    assert.equal(timeline(message).deliveryStatus, undefined);
    const settled = timeline({ ...message, deliveryStatus: 'delivered' });
    assert.equal(settled.deliveryStatus, 'delivered');
    assert.equal(settled.originalText, text);
    assert.equal(settled.text, text);
  }
});

test('formatTimeShort reuses cached Intl formatters and preserves first terminal question per member', () => {
  assert.equal(Fleet.formatTimeShort(0, 'zh'), '');
  assert.equal(Fleet.formatTimeShort(NaN, 'en'), '');
  const sampleEpoch = 1_700_000_120;
  assert.match(Fleet.formatTimeShort(sampleEpoch, 'zh'), /^\d{2}:\d{2}$/);
  assert.equal(Fleet.formatTimeShort(sampleEpoch, 'zh'), Fleet.formatTimeShort(sampleEpoch, 'en'));
  const roster = [
    { key: 'cap', name: '主舰长', role: 'captain', main: true },
    { key: 'dep', name: '副舰长甲', role: 'deputy', captain: 'cap' },
    { key: 'crew', name: '舰员甲', role: 'crew', captain: 'dep' },
  ];
  const board = {
    members: [{ key: 'cap', live: 'idle' }, { key: 'dep', live: 'busy' }, { key: 'crew', live: 'waiting' }],
    questions: [
      { source: 'terminal', asker_key: 'crew', question: '第一问？', qid: 'q1', unanswered: true },
      { source: 'terminal', asker_key: 'crew', question: '第二问？', qid: 'q2', unanswered: true },
    ],
  };
  const nodes = memberView(board, roster);
  assert.equal(nodes.find((n) => n.key === 'crew').detail, '第一问？');
  assert.equal(nodes.find((n) => n.key === 'dep').status, '等负责人定');
  assert.equal(nodes.find((n) => n.key === 'cap').status, '等负责人定');
});

test('attachment still-saving prompt translates to English', () => {
  assert.equal(Fleet.tr('图片还在存，存好再发', 'en'), 'Still saving the image — send once it finishes');
  assert.equal(Fleet.tr('图片还在存，存好再发', 'zh'), '图片还在存，存好再发');
});
