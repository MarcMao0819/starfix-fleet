import assert from 'node:assert/strict';
import test from 'node:test';

import { memberGroups, memberView, railTiers, Fleet } from '../Sources/FleetApp/Resources/web/fleet.js';
import {
  answerKey, answerText, readHistory, receiptStore, resolveAnswer, armAsk, askButton, normalize, openAsks, ownerHint, renderBody, reportUrl, sayPayload, secretaryKey, viewModel,
} from '../Sources/FleetApp/Resources/web/report.js';

const day = new Date(2026, 10, 26);
const iso = `${day.getFullYear()}-${String(day.getMonth() + 1).padStart(2, '0')}-${String(day.getDate()).padStart(2, '0')}`;
const earlierDay = new Date(day.getTime());
earlierDay.setDate(day.getDate() - 1);
const earlier = `${earlierDay.getFullYear()}-${String(earlierDay.getMonth() + 1).padStart(2, '0')}-${String(earlierDay.getDate()).padStart(2, '0')}`;

function sample() {
  return {
    available: true,
    date: iso,
    at: Math.floor(day.getTime() / 1000),
    summary: '今天做成 1 件。',
    asks: [{ id: 'q1', question: '明天换版吗？', from: '生产舰长问', options: ['照原计划', '推到下午'] }],
    done: [{ member: 'helm', who: '主舰长', what: '换上了新包', note: '已交回执' }],
    flying: [{ member: 'gone', who: '外来的人', what: '还在写', state: 'working', note: '施工中' }],
    tomorrow: ['先看日报'],
    earlier: [earlier],
  };
}

test('左栏先书记后舰长，舰员仍归在原来的那一格', () => {
  const members = [
    { key: 'qa', name: '测试舰长', role: 'captain' },
    { key: 'clerk', name: '书记', role: 'secretary' },
    { key: 'helm', name: '主舰长', role: 'captain', main: true },
    { key: 'aide', name: '舰员甲', role: 'crew', captain: 'clerk' },
    { key: 'hand', name: '舰员乙', role: 'crew', captain: 'helm' },
  ];
  const groups = memberGroups(memberView({ questions: [], crew: [] }, members));
  const tiers = railTiers(groups.cells);
  assert.deepEqual(tiers.secretaries.map((cell) => cell.lead.key), ['clerk']);
  assert.deepEqual(tiers.secretaries[0].crew.map((node) => node.key), ['aide']);
  assert.deepEqual(tiers.captains.map((cell) => cell.lead.key), ['helm', 'qa']);
  assert.deepEqual(tiers.captains[0].crew.map((node) => node.key), ['hand']);
  assert.equal(groups.owner.id, 'owner');
});

test('没有书记时舰长仍单独一层，归属不变', () => {
  const members = [
    { key: 'helm', name: '主舰长', role: 'captain', main: true },
    { key: 'hand', name: '舰员甲', role: 'crew', captain: 'helm' },
  ];
  const tiers = railTiers(memberGroups(memberView({ questions: [], crew: [] }, members)).cells);
  assert.equal(tiers.secretaries.length, 0);
  assert.deepEqual(tiers.captains[0].crew.map((node) => node.key), ['hand']);
});

test('日报地址跟看板同一个服务', () => {
  const board = 'http://board.example/api/board';
  assert.equal(reportUrl(board), 'http://board.example/api/report');
  assert.equal(reportUrl(board, iso), `http://board.example/api/report?date=${iso}`);
  assert.equal(reportUrl('/board.json'), '');
  assert.equal(reportUrl(''), '');
});

test('有日报、没有日报、接口出错都收成同一种形状', () => {
  const ready = viewModel(sample(), 'zh');
  assert.equal(ready.available, true);
  assert.equal(ready.asks[0].id, 'q1');
  assert.equal(ready.flying[0].state, 'working');
  assert.equal(ready.done[0].who, '主舰长');
  assert.ok(ready.dayText);
  const none = normalize({ available: false, earlier: [earlier] });
  assert.equal(none.available, false);
  assert.deepEqual(none.earlier, [earlier]);
  assert.deepEqual(normalize(null), { available: false, earlier: [] });
  assert.deepEqual(normalize(undefined), { available: false, earlier: [] });
  assert.equal(normalize('nope').available, false);
  const messy = normalize({ available: true, asks: [{ question: '', options: [1] }, { question: '只剩这一题' }] });
  assert.equal(messy.asks.length, 1);
  assert.equal(messy.asks[0].id, 'ask-2');
});

test('等你定点一次只选中，点同一个才生成发给书记的正文', () => {
  const now = 1_700_000_000_000;
  const first = armAsk(null, 'q1', '照原计划', now);
  assert.equal(first.action, 'arm');
  assert.equal(first.state.option, '照原计划');
  const again = armAsk(first.state, 'q1', '照原计划', now + 1000);
  assert.equal(again.action, 'send');
  assert.equal(again.state, null);
  const late = armAsk(first.state, 'q1', '照原计划', now + 4000);
  assert.equal(late.action, 'arm');
  const other = armAsk(first.state, 'q1', '推到下午', now + 1000);
  assert.equal(other.action, 'arm');
  assert.equal(other.state.option, '推到下午');
  const text = answerText(iso, '明天换版吗？', '照原计划');
  assert.equal(text, `【负责人答 日报 ${iso}】明天换版吗？ → 照原计划`);
  const payload = sayPayload('say-1', text, 'clerk');
  assert.deepEqual(payload, { type: 'say', id: 'say-1', text, to: 'clerk' });
  assert.equal(sayPayload('say-1', '  ', 'clerk'), null);
  assert.equal(sayPayload('say-1', text, ''), null);
});

test('没有书记时答复按钮灰掉，有书记才找得到发送目标', () => {
  const members = [
    { key: 'helm', name: '主舰长', role: 'captain', main: true },
    { key: 'clerk', name: '书记', role: 'secretary' },
  ];
  assert.equal(secretaryKey(members), 'clerk');
  assert.equal(secretaryKey([{ key: 'helm', role: 'captain' }]), '');
  assert.equal(secretaryKey(null), '');
  const blocked = askButton(false, false, false, '照原计划');
  assert.equal(blocked.disabled, true);
  assert.equal(blocked.title, '还没认书记');
  const armed = askButton(true, false, true, '照原计划');
  assert.equal(armed.disabled, false);
  assert.equal(armed.tone, 'armed');
  assert.match(armed.label, /再点一次确定$/);
  const sent = askButton(true, true, false, '照原计划');
  assert.equal(sent.disabled, true);
  assert.equal(sent.tone, 'sent');
  const model = viewModel(sample(), 'zh');
  assert.equal(openAsks(model, new Set()), 1);
  assert.equal(openAsks(model, new Set(['q1'])), 0);
  assert.equal(ownerHint(2, 'zh'), '书记日报 · 2 题等你定');
  assert.equal(ownerHint(0, 'en'), 'Secretary report');
  assert.equal(Fleet.tr('书记日报', 'en'), 'Secretary report');
  assert.equal(Fleet.tr('还没认书记', 'en'), 'No secretary yet');
  assert.equal(Fleet.tr('已发给书记', 'zh'), '已发给书记');
  assert.equal(Fleet.tr('回书记一句（发到书记的会话里）', 'en'), 'Reply to the secretary (goes to their chat)');
});

class Mini {
  constructor(tag, doc) {
    this.tag = tag;
    this.ownerDocument = doc;
    this.children = [];
    this.className = '';
    this.text = '';
    this.dataset = {};
    this.title = '';
    this.disabled = false;
    this.type = '';
    this.classList = { add: (name) => { this.className = `${this.className} ${name}`.trim(); } };
  }

  set textContent(value) {
    this.text = String(value);
    this.children = [];
  }

  get textContent() {
    return this.text + this.children.map((child) => child.textContent).join('');
  }

  appendChild(node) {
    this.children.push(node);
    return node;
  }

  replaceChildren() {
    this.text = '';
    this.children = [];
  }

  setAttribute() {}

  addEventListener() {}
}

const doc = {
  createElement: (tag) => new Mini(tag, doc),
  createTextNode: (text) => {
    const node = new Mini('#text', doc);
    node.text = String(text);
    return node;
  },
};

function painted(raw, opts) {
  const root = doc.createElement('div');
  renderBody(root, viewModel(raw, 'zh'), { t: (zh) => zh, lang: 'zh', ...opts });
  return root;
}

test('日报页面：有内容、没有日报、接口出错都画得出来', () => {
  const ready = painted(sample(), { hasSecretary: true, nodes: [{ key: 'helm', name: '主舰长' }] });
  assert.match(ready.textContent, /今天做成 1 件/);
  assert.match(ready.textContent, /等你定/);
  assert.match(ready.textContent, /明天换版吗/);
  assert.match(ready.textContent, /今天做成的/);
  assert.match(ready.textContent, /在飞的/);
  assert.match(ready.textContent, /外来的人/);
  assert.match(ready.textContent, /明天先做/);
  const buttons = ready.children[0].children.find((node) => node.className.includes('asks'))
    .children.find((node) => node.className === 'rp-q')
    .children.find((node) => node.className === 'opts').children;
  assert.equal(buttons[0].disabled, false);
  assert.equal(buttons[0].title, '');

  const missing = painted({ available: false, earlier: [] }, { hasSecretary: true });
  assert.match(missing.textContent, /书记还没投日报/);
  assert.equal(missing.children[0].className, 'report-empty');

  const broken = painted(null, { hasSecretary: false });
  assert.match(broken.textContent, /书记还没投日报/);
  const blocked = painted(sample(), { hasSecretary: false }).children[0].children
    .find((node) => node.className.includes('asks')).children
    .find((node) => node.className === 'rp-q').children
    .find((node) => node.className === 'opts').children[0];
  assert.equal(blocked.disabled, true);
  assert.equal(blocked.title, '还没认书记');
});

const replyRow = (time, body, status = null) => ({ ts: iso + ' ' + time, text: body, status });
const deliveredText = answerText(iso, '明天换版吗？', '照原计划');
const secondText = answerText(iso, '明天换版吗？', '推到下午');
const model = viewModel(sample(), 'zh');

test('重开日报从历史取最后一次送到的选项和时间，旧失败和普通重复失败都不覆盖', () => {
  const rows = [
    replyRow('11:17:04', '（没送到，对方正忙）' + deliveredText),
    replyRow('14:46:16', secondText), replyRow('11:53:24', deliveredText),
    replyRow('15:01:00', '（没送到，对方框里有没发出的字）' + deliveredText),
    replyRow('16:00:00', deliveredText.replace(iso, earlier)),
    replyRow('17:00:00', '转述' + deliveredText),
  ];
  const reopened = readHistory(model, rows);
  const state = resolveAnswer(reopened.get('q1'));
  assert.equal(state.delivered.option, '推到下午');
  assert.equal(state.delivered.at, Date.parse(iso + 'T14:46:16'));
  assert.equal(state.attempt, null);
  const card = painted(sample(), { answers: new Map([['q1', state]]) });
  assert.match(card.textContent, /已送到 · 推到下午/);
  assert.match(card.textContent, /14:46:16/);
  assert.match(card.textContent, /改答案/);
  assert.doesNotMatch(card.textContent, /再发一次/);
});

test('日报恢复 Codex 直接送达和 Claude 远端排队的答复', () => {
  for (const [prefix, status] of [['', 'delivered'], ['（已排队，对方这一步做完就看到）', 'queued']]) {
    const row = replyRow('11:17:04', prefix + deliveredText);
    const state = resolveAnswer(readHistory(model, [row]).get('q1'));
    assert.equal(state.delivered.status, status);
    assert.equal(state.attempt, null);
    const card = painted(sample(), { answers: new Map([['q1', state]]) });
    assert.doesNotMatch(card.textContent, /送达未确认|再发一次/);
  }
});

test('仅失败的答复保留原选项，重试成功后重开显示已送到', () => {
  const history = readHistory(model, [replyRow('11:17:04', '（没送到，对方正忙）' + deliveredText)]);
  const failed = resolveAnswer(history.get('q1'));
  assert.equal(failed.delivered, null);
  assert.equal(failed.attempt.option, '照原计划');
  assert.match(painted(sample(), { answers: new Map([['q1', failed]]) }).textContent, /没送到.*再发一次/);
  const success = replyRow('11:53:24', answerText(iso, model.asks[0].question, failed.attempt.option));
  assert.deepEqual(resolveAnswer(readHistory(model, [success]).get('q1')), {
    delivered: { change: false, at: Date.parse(iso + 'T11:53:24'), status: 'delivered', option: '照原计划' }, attempt: null,
  });
});

test('改答案有单独的正文；未送到的修改保留上次成功的答案和本次重试项', () => {
  const change = answerText(iso, model.asks[0].question, '推到下午', true);
  assert.match(change, /^【负责人改答案 日报 /);
  const rows = [replyRow('11:53:24', deliveredText), replyRow('14:46:16', '（没送到，对方正忙）' + change)];
  const failed = resolveAnswer(readHistory(model, rows).get('q1'));
  assert.equal(failed.delivered.option, '照原计划');
  assert.equal(failed.attempt.change, true);
  assert.equal(failed.attempt.option, '推到下午');
  const retry = replyRow('14:48:19', change);
  const success = resolveAnswer(readHistory(model, [...rows, retry]).get('q1'));
  assert.equal(success.attempt, null);
  assert.equal(success.delivered.option, '推到下午');
});

test('重开后以真实回调校正老日志未注明的失败，跨日报和舰队隔离', () => {
  const items = new Map();
  const storage = () => ({ setItem: (k, v) => items.set(k, v), getItem: k => items.get(k) });
  const key = answerKey(model, model.asks[0]);
  const at = Date.parse(iso + 'T11:17:04');
  const entry = { id: 'test-1', at, status: 'sending', change: false, option: '照原计划' };
  const book = receiptStore(storage);
  book.put(key, entry);
  assert.equal(receiptStore(storage).get(key)[0].status, 'unconfirmed');
  book.put(key, { ...entry, status: 'failed', finished: at + 1500 });
  const history = readHistory(model, [replyRow('11:17:05', deliveredText)]).get('q1');
  const reopened = receiptStore(storage);
  const restored = resolveAnswer(history, reopened.get(key));
  assert.equal(restored.delivered, null);
  assert.equal(restored.attempt.status, 'failed');
  assert.deepEqual(reopened.get(answerKey({ ...model, date: earlier }, model.asks[0])), []);
  assert.deepEqual(reopened.get(answerKey({ ...model, scope: 'other' }, model.asks[0])), []);
  assert.equal(resolveAnswer([...history, { ...entry, at: at + 2000, status: 'delivered' }], reopened.get(key)).attempt, null);
});

test('本机未送到的记录只校正自己的日志行，同时段另一次已送到仍生效', () => {
  const history = readHistory(model, [
    replyRow('11:53:24', deliveredText), replyRow('11:53:24', secondText),
  ]).get('q1');
  const at = Date.parse(iso + 'T11:53:24');
  const receipt = { id: 'one', at, finished: at + 800, option: '照原计划', status: 'failed', change: false };
  const result = resolveAnswer(history, [receipt]);
  assert.equal(result.delivered.option, '推到下午');
  assert.equal(result.attempt, null);
});

test('日报答题排队后即时及刷新均显示已排队，中英文都没有重发按钮', () => {
  const items = new Map();
  const storage = () => ({ setItem: (k, v) => items.set(k, v), getItem: k => items.get(k) });
  const book = receiptStore(storage);
  const key = answerKey(model, model.asks[0]);
  const at = Date.parse(iso + 'T11:17:04');
  book.put(key, { id: 'answer', at, finished: at + 1500, change: false, option: '照原计划', status: 'queued' });

  const note = '已排队，对方这一步做完就看到';
  const history = readHistory(model, [replyRow('11:17:05', '（' + note + '）' + deliveredText)]).get('q1');
  for (const state of [resolveAnswer([], book.get(key)), resolveAnswer(history, receiptStore(storage).get(key)), resolveAnswer(history)]) {
    assert.equal(state.delivered.status, 'queued');
    assert.equal(state.attempt, null);
    for (const lang of ['zh', 'en']) {
      const card = painted(sample(), { answers: new Map([['q1', state]]), lang, t: zh => Fleet.tr(zh, lang) });
      assert.ok(card.textContent.includes(lang === 'zh' ? note : 'Queued. They will see this after their current step.'));
      assert.doesNotMatch(card.textContent, /再发一次|没送到|Send again|Not delivered/);
    }
  }
});

test('日报先到、统一事项未到时保留题面，等提问人就绪再答', () => {
  const page = painted(sample(), {hasSecretary:true, awaitingMatterQuestions:true});
  assert.match(page.textContent, /明天换版吗/);
  assert.match(page.textContent, /等待读取题目和提问人/);
  const asks = page.children[0].children.find(n => n.className.includes('asks'));
  assert.ok(asks.children.filter(n => n.className === 'rp-q')
    .every(card => !card.children.some(n => n.className === 'opts')));
});

test('答题选项按钮不写死高度：长选项撑高、短选项仍是原高', async () => {
  const { readFile } = await import('node:fs/promises');
  const css = await readFile(new URL('../Sources/FleetApp/Resources/web/client-panels.css', import.meta.url), 'utf8');
  const rule = css.match(/body\.client-page \.rp-q \.opts button\s*\{[^}]*\}/)?.[0] || '';
  assert.match(rule, /min-height:\s*28px/, '短选项保持原高');
  assert.doesNotMatch(rule, /(?:^|[\s;])height:\s*[^;]+;/, '写死高度会把折成两行的选项切掉');
  assert.match(rule, /text-align:\s*start/, '多行时左对齐');
});
