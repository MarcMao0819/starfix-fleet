// Desktop member views expose status, terminal, and matters controls.
// 检查状态渲染及页面接线。
//   ① member-transcripts.js 真跑（固定种子）：桌面成员视图里位置、只读状态、等按键提示、空态里的「看终端」，
//      要了才显示、文字照给、下一次没要就收起；侧栏那份的显示／隐藏只跟 visible 走。
//   ② client.html 的接线（源码钉，client.html 的内联脚本在 node 里起不来）：模板里有这几个节点、paintMember 把这几样交给
//      show()、手上的事在桌面视图也画一份、三个「看终端」接同一个处理函数。
import assert from 'node:assert/strict';
import test from 'node:test';
import { runInNewContext } from 'node:vm';

import { rng } from './seed-random.mjs';
import { braces, webSource } from './source-read.mjs';

const CASES = Number(process.env.DESKTOP_VIEW_CASES || 300);
const FIRST_SEED = 100000;   // 失败时打印种子以便复现
const IDS = ['memberTranscript', 'memberName', 'memberState', 'desktopMemberMeta', 'desktopMemberLocation', 'desktopReadOnlyStatus',
  'desktopKeyWait', 'desktopKeyWaitText', 'desktopKeyWaitTerminal', 'memberEmpty', 'memberReason', 'desktopEmptyTerminal'];

function rig() {
  const window = { MemberLive: { KEEP: 10 }, MemberChat: { reasonText: () => '' } };
  runInNewContext(webSource('member-transcripts.js'), { window });
  const doc = {};
  const nodes = Object.fromEntries(IDS.map(id => [id, { ownerDocument: doc, hidden: false, textContent: '', dataset: {} }]));
  const home = { ownerDocument: doc, hidden: false, id: 'memberTranscript' };
  const renderer = { configureTranscript() {}, appendMessages() {}, syncPending() {}, disposeTranscript() {}, viewingHistory: () => false,
    recordCount: () => 0, pauseTranscript() {}, setTranscriptActivity() {} };
  // setText／setHidden 照 client.html 的那两行（空值就是空文字、隐藏看布尔），产品在 create() 里是外面传进来的。
  const transcripts = window.MemberTranscripts.create({
    main: home, chat: () => renderer, lang: () => 'zh', page: () => null, covered: () => false,
    setText: (el, value) => { if (el) el.textContent = value == null ? '' : String(value); },
    setHidden: (el, hide) => { if (el) el.hidden = Boolean(hide); },
  });
  transcripts.desktop({ querySelector: selector => nodes[selector.slice(1)] || null });
  return { transcripts, nodes, home };
}

// Only display status controls when requested and use the same copy as the sidebar.
function check(nodes, home, state, seed) {
  const where = `种子 ${seed}`;
  const shows = (id, text) => {
    assert.equal(nodes[id].hidden, !text, `${where}：#${id} ${text ? '该显示，却收着' : '没收起'}`);
    if (text) assert.equal(nodes[id].textContent, text, `${where}：#${id} 的文字`);
  };
  assert.equal(nodes.memberName.textContent, state.name, `${where}：名字`);   // 名字只换文字，不藏
  assert.equal(nodes.memberState.hidden, !state.state, `${where}：状态牌`);
  if (state.state) assert.equal(nodes.memberState.textContent, state.status, `${where}：状态牌的文字`);
  assert.equal(nodes.memberEmpty.hidden, !state.reason, `${where}：空态`);
  if (state.reason) assert.equal(nodes.memberReason.textContent, state.reason, `${where}：空态的文字`);
  shows('desktopMemberLocation', state.location);
  shows('desktopReadOnlyStatus', state.readOnly);
  assert.equal(nodes.desktopKeyWait.hidden, !state.keyWait, `${where}：等按键提示`);
  if (state.keyWait) {
    assert.equal(nodes.desktopKeyWaitText.textContent, state.keyWaitText, `${where}：等按键提示的文字`);
    assert.equal(nodes.desktopKeyWaitTerminal.textContent, state.terminalLabel, `${where}：等按键提示里「看终端」的文字`);
  }
  assert.equal(nodes.desktopEmptyTerminal.hidden, !state.showEmptyTerminal, `${where}：空态里的「看终端」`);
  if (state.showEmptyTerminal) assert.equal(nodes.desktopEmptyTerminal.textContent, state.terminalLabel, `${where}：空态里「看终端」的文字`);
  assert.equal(nodes.memberTranscript.hidden, !state.visible, `${where}：桌面视图的对话记录`);
  assert.equal(home.hidden, !state.visible, `${where}：侧栏的对话记录`);
}

function draw(random) {
  const words = ['在终端里', '只读：这份记录只能看', '它在终端里等你按键', '对方输入框里有字', '没有会话'];
  const line = () => (random.chance(0.35) ? '' : random.pick(words));
  return {
    visible: random.chance(0.8),
    name: random.chance(0.1) ? '' : random.pick(['甲', '乙', '书记', '甲']),
    state: random.chance(0.5) ? random.pick(['idle', 'working', 'waiting']) : '',
    status: random.pick(['在跑', '等人', '空闲']),
    reason: line(),
    location: line(),
    readOnly: line(),
    keyWait: random.chance(0.4),
    keyWaitText: random.pick(words),
    terminalLabel: random.pick(['看终端', 'Terminal']),
    showEmptyTerminal: random.chance(0.4),
  };
}

test(`桌面成员视图的状态控件（${CASES} 组固定种子）：要了才显示、文字照给、下一次没要就收起`, () => {
  for (let seed = FIRST_SEED; seed < FIRST_SEED + CASES; seed += 1) {
    const random = rng(seed);
    const { transcripts, nodes, home } = rig();
    for (let round = 0; round < 3; round += 1) {
      const state = draw(random);
      transcripts.show(state.visible, state);
      check(nodes, home, state, seed);
    }
  }
});

test('最小的例子：上一次要了位置和等按键提示，下一次没要就都收起；空态的「看终端」只在要了时出现', () => {
  const { transcripts, nodes, home } = rig();
  transcripts.show(true, { name: '甲', state: '', status: '', reason: '', location: '在终端里', readOnly: '',
    keyWait: true, keyWaitText: '它在终端里等你按键', terminalLabel: '看终端', showEmptyTerminal: false });
  assert.equal(nodes.desktopMemberLocation.hidden, false);
  assert.equal(nodes.desktopMemberLocation.textContent, '在终端里');
  assert.equal(nodes.desktopKeyWait.hidden, false);
  assert.equal(nodes.desktopKeyWaitTerminal.textContent, '看终端');
  assert.equal(nodes.desktopEmptyTerminal.hidden, true);
  transcripts.show(true, { name: '乙', state: 'working', status: '在跑', reason: '没有会话', location: '', readOnly: '只读：这份记录只能看',
    keyWait: false, keyWaitText: '', terminalLabel: '看终端', showEmptyTerminal: true });
  assert.equal(nodes.desktopMemberLocation.hidden, true, '位置没收起');
  assert.equal(nodes.desktopKeyWait.hidden, true, '等按键提示没收起');
  assert.equal(nodes.desktopReadOnlyStatus.hidden, false);
  assert.equal(nodes.memberReason.textContent, '没有会话');
  assert.equal(nodes.desktopEmptyTerminal.hidden, false);
  assert.equal(nodes.desktopEmptyTerminal.textContent, '看终端');
  assert.equal(home.hidden, false);
  transcripts.show(false, { name: '', state: '', status: '', reason: '', location: '', readOnly: '', keyWait: false, keyWaitText: '',
    terminalLabel: '看终端', showEmptyTerminal: false });
  assert.equal(nodes.memberTranscript.hidden, true);
  assert.equal(home.hidden, true);
});

test('client.html 的接线：模板里有这几个节点，paintMember 把这几样交给 show()，手上的事桌面视图也画一份，三个「看终端」接同一个处理函数', () => {
  const html = webSource('client.html');
  const template = /<template id="desktopMemberView">([\s\S]*?)<\/template>/.exec(html)?.[1];
  assert.ok(template, '找不到桌面成员视图的模板');
  for (const id of ['desktopMemberLocation', 'desktopReadOnlyStatus', 'desktopKeyWait', 'desktopKeyWaitText', 'desktopKeyWaitTerminal',
    'desktopEmptyTerminal', 'desktopMemberMatters']) {
    assert.match(template, new RegExp(`id="${id}"`), `桌面成员视图的模板里少了 #${id}`);
  }
  const call = html.indexOf('transcripts.show(');
  assert.ok(call > 0, 'paintMember 没调 transcripts.show');
  const passed = braces(html, html.indexOf('{', call));
  for (const field of ['location', 'readOnly', 'keyWait', 'keyWaitText', 'terminalLabel', 'showEmptyTerminal']) {
    assert.match(passed, new RegExp(`\\b${field}:`), `paintMember 交给 transcripts.show 的参数里少了 ${field}`);
  }
  const mountAt = /setDesktopTranscript\(content\)\s*\{/.exec(html);
  assert.ok(mountAt, '找不到 setDesktopTranscript(content) 的定义');
  const mount = braces(html, mountAt.index + mountAt[0].length - 1);
  assert.match(mount, /desktopMemberMattersEl\s*=\s*content\?\.querySelector\('#desktopMemberMatters'\)\s*\|\|\s*null/);
  const handlers = ['#desktopViewTerminal', '#desktopKeyWaitTerminal', '#desktopEmptyTerminal'].map((id) => {
    const found = new RegExp(`${id}'\\)\\?\\.addEventListener\\('click',\\s*([\\w$]+)`).exec(mount);
    assert.ok(found, `${id} 没接点击`);
    return found[1];
  });
  assert.equal(new Set(handlers).size, 1, `三个「看终端」该接同一个处理函数，现在是 ${handlers.join('／')}`);
  const mattersAt = /function paintMemberMatters\(key\)\s*\{/.exec(html);
  assert.ok(mattersAt, '找不到 paintMemberMatters');
  const matters = braces(html, mattersAt.index + mattersAt[0].length - 1);
  assert.match(matters, /if \(desktopMemberMattersEl\) setHidden\(desktopMemberMattersEl, false\)/, '手上的事没在桌面视图显示');
  assert.match(matters, /desktopMemberMattersEl\.replaceChildren\(d2\)/, '手上的事没画到桌面视图里');
  assert.match(matters, /if \(desktopMemberMattersEl\) setHidden\(desktopMemberMattersEl, true\)/, '没有手上的事时桌面视图那份没收起');
});
