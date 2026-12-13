import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {execFileSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';
import test from 'node:test';
import {runInNewContext} from 'node:vm';

// The renderer uses standard DOM nodes and assigns textContent. Keep this
// unit harness dependency-free. matters-browser.py drives the full client.
class Node {
  constructor(tag) {
    this.tag = tag;
    this.dataset = {};
    this.children = [];
    this.textContent = '';
  }
  get firstChild() { return this.children[0]; }
  append(...children) { this.children.push(...children); }
  setAttribute(key, value) { this[key] = value; }
  all() { return [this, ...this.children.flatMap(child => child.all())]; }
}

const script = readFileSync(new URL('../Sources/FleetApp/Resources/web/matters.js',import.meta.url),'utf8');
const host = {window:{}, document:{documentElement:{lang:"zh"},createElement:tag=>new Node(tag)}};
runInNewContext(script,host);
const api = host.window.FleetMatters;
const ask = {id:'lead/stock',who:'库存舰长',title:'先核哪一批？',options:['第一批','第二批']};

function card(answer) {
  const events = [];
  const root = api.question({...ask,answer}, {
    name:k=>({lead:'库存舰长',sec:'书记'})[k],
    answer:(q,text,retry)=>events.push([q.id,text,retry]),
  });
  const nodes = root.all();
  const buttons = nodes.filter(n=>n.tag==='button');
  return {events,nodes,buttons,button:name=>buttons.find(b=>b.textContent===name)};
}

test('选项和自写答案都交给同一提问人', () => {
  const view = card(null);
  view.button('第一批').onclick();
  const input = view.nodes.find(n=>n.tag==='input');
  input.value = '  等两批一起  ';
  view.button('发送答案').onclick();
  assert.deepEqual(view.events,[[ask.id,'第一批',false],[ask.id,'等两批一起',false]]);
});

test('收到两份成功回执后重画卡片，只展示答案和收件人', () => {
  const state = {text:'第一批',at:'09:12',targets:{lead:'delivered',sec:'delivered'}};
  for (const restored of [state,JSON.parse(JSON.stringify(state))]) {
    const view = card(restored);
    assert.equal(view.buttons.length,0);
    assert.ok(view.nodes.some(n => n.textContent === '已答：第一批 · 09:12'));
    assert.deepEqual(view.nodes.filter(n => n.dataset.status === 'delivered').map(n => n.textContent),
      ['已送到 · 库存舰长', '已送到 · 书记']);
    assert.deepEqual(view.events,[]);
  }
});

test('逐收件人保留不同结果，重送沿用原答案', () => {
  const view = card({text:'等下午',targets:{lead:'unconfirmed',sec:'delivered'}});
  assert.match(view.nodes.find(n=>n.dataset.status==='unconfirmed').textContent,/送达未确认 · 库存舰长/);
  assert.equal(view.button('第二批'),undefined);
  view.button('重送').onclick();
  assert.deepEqual(view.events,[[ask.id,'等下午',true]]);
});

test('投递中不能在同一张卡上再次发出', () => {
  const view = card({text:'第一批',targets:{lead:'sending',sec:'delivered'}});
  assert.equal(view.button('重送'),undefined);
  assert.equal(view.button('第一批'),undefined);
});

test('已排队的答复显示排队回执并停止重送', () => {
  const view = card({text:'第一批',targets:{lead:'queued',sec:'delivered'}});
  assert.match(view.nodes.find(n=>n.dataset.status==='queued').textContent,/已排队 · 库存舰长/);
  assert.equal(view.button('重送'),undefined);
});

test('书记文件写入和写失败分别显示，写成的答复重开后也不提示重送', () => {
  const state = {text:'第一批', targets:{lead:'queued','@secretary-file':'filed'}};
  const reopened = card(JSON.parse(JSON.stringify(state)));
  assert.equal(reopened.nodes.find(n => n.dataset.status === 'queued').textContent, '已排队 · 库存舰长');
  assert.equal(reopened.nodes.find(n => n.dataset.status === 'filed').textContent, '已记书记文件');
  assert.equal(reopened.button('重送'),undefined);
  state.targets['@secretary-file'] = 'failed';
  const failed = card(state);
  assert.match(failed.nodes.find(n=>n.dataset.status==='failed').textContent,/书记文件写入失败/);
  assert.ok(failed.nodes.find(n => n.dataset.status === 'failed').children.includes(failed.button('重送')));
});

test('终端题带「看终端」和「不用答了」；收起只交给本机处理，不碰终端', () => {
  const asked = {qid:'terminal-0123456789abcdef0123456789abcdef',asker_key:'crew-x',who:'舰员甲',question:'走哪条路？',options:['甲','乙']};
  const events = [];
  const card = api.terminal(asked, {openTerminal:q=>events.push(['open',q.qid]), dismiss:q=>events.push(['dismiss',q.qid])});
  const nodes = card.all();
  const button = name => nodes.find(n=>n.tag==='button' && n.textContent===name);
  assert.equal(card.dataset.question, asked.qid);
  assert.ok(nodes.some(n => n.textContent === '舰员甲 · 终端里问的'));
  assert.ok(nodes.some(n => n.textContent === '甲 / 乙'));
  button('看终端').onclick();
  button('不用答了').onclick();
  assert.deepEqual(events,[['open',asked.qid],['dismiss',asked.qid]]);
  assert.equal(button('第一批'),undefined);
});

test('只有留用旧摘录的事项带再核标记，旧记录缺少时间时如实提示', () => {
  const group = {id:'work', name:'库房', items:[{title:'复点库存', priority:true}]};
  const badges = () => api.line(group).all().filter(n => n.className === 'matter-review-pending');
  assert.equal(badges().length, 0);
  Object.assign(group.items[0], {reviewPending:true, releasedAt:'T09:42:00'});
  const [badge] = badges();
  assert.equal(badge.textContent, '有更新，待书记核');
  assert.equal(badge.title, '显示的是 09:42 放行时的内容');
  group.items[0].releasedAt = '';
  assert.match(badges()[0].title, /旧记录未记时刻/);
});

test('事项题支持「不用答了」，关掉后展示「负责人关掉了」且失败态也可关闭', () => {
  const events = [];
  const openCard = api.question(ask, {
    name: k => ({lead:'库存舰长',sec:'书记'})[k],
    answer: () => {},
    dismissMatter: q => events.push(['dismiss', q.id]),
  });
  const openButtons = openCard.all().filter(n => n.tag === 'button');
  openButtons.find(b => b.textContent === '不用答了').onclick();
  assert.deepEqual(events, [['dismiss', ask.id]]);

  const failedCard = api.question({...ask, answer: {text: '第一批', targets: {lead: 'failed'}}}, {
    name: k => ({lead:'库存舰长'})[k],
    answer: () => {},
    dismissMatter: q => events.push(['dismiss-failed', q.id]),
  });
  failedCard.all().find(n => n.tag === 'button' && n.textContent === '不用答了').onclick();
  assert.deepEqual(events[1], ['dismiss-failed', ask.id]);

  const closedCard = api.question({...ask, answer: {text: '负责人关掉了', at: '09:15', targets: {}, dismissed: true}}, {
    name: k => k,
    answer: () => {},
    dismissMatter: () => {},
  });
  assert.ok(closedCard.all().some(n => n.textContent === '负责人关掉了 · 09:15'));
  assert.equal(closedCard.all().some(n => n.textContent.includes('已答：')), false);
});

test('各线只突出非零的等人、卡住和过期数，保留在跟总数和只读摘要', () => {
  const group = {id:'layout', name:'界面体验', active:5, waiting:2, blocked:0, overdue:1, items:[]};
  const summary = data => api.line(data).all().filter(n => n.tag === 'small').map(n => n.textContent);
  assert.deepEqual(summary(group), ['在跟 5', '等人 2', '过期 1']);
  assert.deepEqual(summary({...group, waiting:0, blocked:1, overdue:0}), ['在跟 5', '卡住 1']);
  assert.deepEqual(summary({...group, active:0, waiting:0, overdue:0}), ['在跟 0']);
  const limited = {...group, summaryOnly:true, items:[{priority:true, title:'仅供核对'}]};
  assert.deepEqual(summary(limited), summary(group));
  assert.equal(api.line(limited).tag, 'div');
  assert.equal(api.line(limited).all().some(n => n.textContent === '仅供核对'), false);
});

test('事项标题、状态和期限在长下一步之前，过期按快照判定，不把已结的旧日期标红', () => {
  const next = '等值班组发来截图，再逐个确认。'.repeat(12);
  const group = {id:'layout', name:'界面体验', items:[
    {title:'排版', role:'验收组', status:'等人', due:'05-17', overdue:true, priority:true, next},
    {title:'归档', status:'已结', due:'05-16', overdue:false},
    {title:'等截图', status:'卡住', priority:true},
  ]};
  const items = api.line(group).all().filter(n => n.className === 'matter-item');
  assert.deepEqual(items.map(n => n.firstChild.textContent), ['排版', '等截图', '归档']);
  const facts = items[0].children[1];
  assert.deepEqual(facts.children.map(n => n.textContent), ['验收组', '等人', '05-17 过期']);
  assert.equal(facts.children[2].className, 'matter-due is-overdue');
  assert.deepEqual(items[0].children[2].children.map(n => n.textContent), ['下一步', next]);
  assert.equal(items[1].children[1].firstChild.className, 'matter-status is-blocked');
  assert.equal(items[1].children.length, 2);
  assert.equal(items[2].children[1].children[1].className, 'matter-due');
  assert.equal(items[2].children[1].children[1].textContent, '05-16 到期');
});

test('深浅色主窗口里的长清单、待定题操作和下一步，窄窗刷新保留草稿且不横向溢出', () => {
  const script = fileURLToPath(new URL('./fleet-matters-browser.py', import.meta.url));
  execFileSync('python3', [script], {timeout:90000, stdio:'inherit'});
});
