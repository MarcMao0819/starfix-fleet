import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';

import { memberView } from '../Sources/FleetApp/Resources/web/fleet.js';
import {
  HOVER_DWELL_MS, drawerInitial, drawerReduce, drawerDots,
  BUMP_MS, LEAVE_DWELL_MS, OPEN_SPRING_MS,
  BUMP_GROW_PX, bumpMinWidth,
  islandInitial, islandReduce, focusMember, pendingQuestions, islandNotices, noticeText,
  islandAnchor, notchProgress, notchViewX,
} from '../Sources/FleetApp/Resources/web/panels.js';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const demoBoard = JSON.parse(fs.readFileSync(path.join(__dirname, 'fixtures', 'demo-board.json'), 'utf8'));
const members = [
  { key: 'captain', name: '舰长', vendor: 'Claude' },
  { key: 'crew-a', name: '舰员甲', vendor: 'Codex' },
  { key: 'crew-b', name: '舰员乙', vendor: 'opencode' },
  { key: 'crew-c', name: '舰员丙', vendor: 'Cursor' },
];

test('drawerInitial: 没记忆时贴右边、展开；记忆的左边和缩回照用', () => {
  assert.deepEqual(drawerInitial(), { collapsed: false, side: 'right' });
  assert.deepEqual(drawerInitial({ side: 'left', collapsed: true }), { collapsed: true, side: 'left' });
  assert.deepEqual(drawerInitial({ side: 'top' }), { collapsed: false, side: 'right' });
});

test('drawerReduce: 点拉手来回开合', () => {
  let s = drawerInitial();
  s = drawerReduce(s, { type: 'tabClick' });
  assert.equal(s.collapsed, true);
  s = drawerReduce(s, { type: 'tabClick' });
  assert.equal(s.collapsed, false);
});

test('drawerReduce: 鼠标停够 0.5 秒只会拉出来，不会把开着的收回去', () => {
  assert.equal(HOVER_DWELL_MS, 500);
  const shut = { collapsed: true, side: 'left' };
  assert.deepEqual(drawerReduce(shut, { type: 'hoverDwell' }), { collapsed: false, side: 'left' });
  const open = { collapsed: false, side: 'right' };
  assert.equal(drawerReduce(open, { type: 'hoverDwell' }), open);
});

test('drawerReduce: 换边不改开合，未知事件原样返回', () => {
  const s = { collapsed: true, side: 'right' };
  assert.deepEqual(drawerReduce(s, { type: 'side', side: 'left' }), { collapsed: true, side: 'left' });
  assert.equal(drawerReduce(s, { type: 'nope' }), s);
  assert.deepEqual(drawerReduce(s, { type: 'init', side: 'left', collapsed: false }), { collapsed: false, side: 'left' });
});

test('drawerDots: 一个成员一个点，颜色跟状态，卡住和等负责人定的闪', () => {
  const nodes = memberView(demoBoard, members);
  const dots = drawerDots(nodes);
  assert.equal(dots.length, nodes.length);
  const byId = new Map(dots.map((d) => [d.id, d]));
  assert.deepEqual(byId.get('owner'), { id: 'owner', state: 'asking', blink: true });
  assert.deepEqual(byId.get('captain'), { id: 'captain', state: 'asking', blink: true });
  assert.deepEqual(byId.get('crew-a'), { id: 'crew-a', state: 'working', blink: false });
  assert.deepEqual(byId.get('crew-b'), { id: 'crew-b', state: 'waiting', blink: false });
  assert.deepEqual(byId.get('crew-c'), { id: 'crew-c', state: 'blocked', blink: true });
});

test('drawerDots: 没有状态的按空闲算、不闪；空输入不报错', () => {
  assert.deepEqual(drawerDots([{ id: 'x' }]), [{ id: 'x', state: 'idle', blink: false }]);
  assert.deepEqual(drawerDots(null), []);
});

test('island: 收着、弹一下、展开三种状态来回切', () => {
  assert.equal(BUMP_MS, 4000);
  assert.equal(LEAVE_DWELL_MS, 1000);
  assert.equal(OPEN_SPRING_MS, 350);
  let s = islandInitial();
  assert.equal(s.phase, 'rest');
  s = islandReduce(s, { type: 'notice', notice: { kind: 'ask', who: '舰长', what: 'Q-A', ref: 'Q-A' } });
  assert.equal(s.phase, 'bump');
  assert.equal(noticeText(s.notice), '舰长 · 问题 Q-A');
  s = islandReduce(s, { type: 'noticeDone' });
  assert.equal(s.phase, 'rest');
  s = islandReduce(s, { type: 'pointerEnter' });
  assert.equal(s.phase, 'open');
  s = islandReduce(s, { type: 'pointerLeave' });
  assert.equal(s.phase, 'rest');
  s = islandReduce(s, { type: 'click' });
  assert.equal(s.phase, 'open');
});

test('island: 两步确认中途鼠标离开不缩回', () => {
  let s = islandReduce(islandInitial(), { type: 'click' });
  s = islandReduce(s, { type: 'choose' });
  assert.equal(s.confirming, true);
  const stayed = islandReduce(s, { type: 'pointerLeave' });
  assert.equal(stayed, s);
  assert.equal(stayed.phase, 'open');
  s = islandReduce(stayed, { type: 'back' });
  assert.equal(s.confirming, false);
  assert.equal(islandReduce(s, { type: 'pointerLeave' }).phase, 'rest');
});

test('island: 展开时新事不把卡片收成一条，换题会退出确认', () => {
  let s = islandReduce(islandInitial(), { type: 'pointerEnter' });
  s = islandReduce(s, { type: 'choose' });
  const stayed = islandReduce(s, { type: 'notice', notice: { kind: 'blocked', who: '舰员丙', what: '卡住', ref: '舰员丙' } });
  assert.equal(stayed.phase, 'open');
  assert.equal(stayed.confirming, true);
  const switched = islandReduce(stayed, { type: 'select', qid: 'Q-B' });
  assert.equal(switched.qid, 'Q-B');
  assert.equal(switched.confirming, false);
  assert.equal(switched.phase, 'open');
});

test('island: 答完亮勾的这一下不缩回，演完再收；没题了就收回成一条', () => {
  let s = islandReduce(islandInitial(), { type: 'click' });
  s = islandReduce(s, { type: 'choose' });
  s = islandReduce(s, { type: 'answered' });
  assert.equal(s.answered, true);
  assert.equal(s.confirming, false);
  assert.equal(islandReduce(s, { type: 'pointerLeave' }), s, '亮勾时鼠标离开不动');
  assert.equal(islandReduce(s, { type: 'collapse' }), s, '亮勾时也不让收');
  s = islandReduce(s, { type: 'answeredDone' });
  assert.equal(s.answered, false);
  assert.equal(s.phase, 'open');
  assert.equal(islandReduce(s, { type: 'collapse' }).phase, 'rest');
  // 没经过 answered 就来的 answeredDone、已经收着再收，都是原样。
  assert.equal(islandReduce(islandInitial(), { type: 'answeredDone' }).answered, false);
  assert.equal(islandReduce(islandInitial(), { type: 'collapse' }).phase, 'rest');
  // 再展开时把亮勾清掉；弹一下也不带着它。
  const done = islandReduce(s, { type: 'pointerEnter' });
  assert.equal(done.answered, false);
  // 展开着的时候来了新事，不把亮勾这张卡收成一条。
  const alerted = islandReduce({ ...s, answered: true }, { type: 'notice', notice: { kind: 'ask', who: '舰长', what: 'Q', ref: 'Q' } });
  assert.equal(alerted.phase, 'open');
  assert.equal(alerted.answered, true);
});

test('island: 弹一下的胶囊至少比收着时宽一圈，只在刚进去那一帧定', () => {
  assert.equal(BUMP_GROW_PX, 24);
  assert.equal(bumpMinWidth('rest', 'bump', 154), 178);
  assert.equal(bumpMinWidth('rest', 'bump', 154.4), 179, '宽度向上取整，不差那零点几像素');
  // 已经在弹着再弹不改：免得一句比一句宽。
  assert.equal(bumpMinWidth('bump', 'bump', 300), 0);
  // 不是进弹一下就不限制。
  assert.equal(bumpMinWidth('bump', 'rest', 200), 0);
  assert.equal(bumpMinWidth('rest', 'open', 200), 0);
  // 量不到宽度（胶囊藏着）就不限制。
  assert.equal(bumpMinWidth('rest', 'bump', 0), 0);
  assert.equal(bumpMinWidth('rest', 'bump', NaN), 0);
});

test('focusMember: 卡住的人比等负责人定的更该看', () => {
  const nodes = memberView(demoBoard, members);
  assert.equal(focusMember(nodes).id, 'crew-c');
  assert.equal(focusMember([{ id: 'owner', state: 'asking' }, { id: 'captain', state: 'working' }]).id, 'owner');
  assert.equal(focusMember([]), null);
});

test('islandAnchor: 有刘海时报刘海那一格的中心；没刘海、不画胶囊时就是窗口正中', () => {
  assert.equal(islandAnchor(185, 73.5, true, true), 73.5);
  assert.equal(islandAnchor(154, 76.5, false, true), 77, '没刘海按取整后的宽度居中，窗口摆出来才不差半个点');
  assert.equal(islandAnchor(59, NaN, true, false), 29.5, '收着不画（窗口就是刘海）时是正中');
  assert.equal(islandAnchor(336, NaN, true, false), 168, '展开成卡片时是正中');
  assert.equal(islandAnchor(120, NaN, true, true), 60, '量不到那一格也回正中');
  assert.equal(islandAnchor(120, 'x', true, true), 60);
  assert.equal(islandAnchor(NaN, NaN, true, true), 0, '宽度不是数又量不到那一格');
  assert.equal(islandAnchor(NaN, 50, true, true), 50, '宽度不是数但量到了那一格，照那一格');
});

test('notchProgress: 从视口宽度算动画演到哪了；弹簧冲过头的几帧照着算，离两头远了才算演完', () => {
  assert.equal(notchProgress(185, 336, 185), 0);
  assert.equal(notchProgress(185, 336, 260.5), 0.5);
  assert.equal(notchProgress(185, 336, 336), 1);
  assert.equal(notchProgress(185, 336, 340), (340 - 185) / 151, '比终态还宽：窗口此刻确实这么宽');
  assert.equal(notchProgress(336, 185, 260.5), 0.5, '缩回去也一样');
  assert.equal(notchProgress(243, 249, 246), 0.5, '两头很短时余量至少 6 像素');
  assert.equal(notchProgress(243, 249, 256), null);
  assert.equal(notchProgress(185, 336, 600), null, '视口不在两头之间：不是这次动画');
  assert.equal(notchProgress(185, 336, 420), null);
  assert.equal(notchProgress(185, 336, 130), null);
  assert.equal(notchProgress(185, 185, 185), null, '宽度没变就没有动画');
  assert.equal(notchProgress(185, 336, NaN), null);
  assert.equal(notchProgress('x', 336, 200), null);
});

test('notchViewX: 刘海在窗口里的位置从起点锚点走到终点锚点，冲过头也照着往外推', () => {
  assert.equal(notchViewX(73.5, 168, 0), 73.5);
  assert.equal(notchViewX(73.5, 168, 0.5), 120.75);
  assert.equal(notchViewX(73.5, 168, 1), 168);
  assert.ok(notchViewX(73.5, 168, 1.03) > 168);
  assert.equal(notchViewX(73.5, 168, NaN), 168);
  assert.equal(notchViewX(73.5, 168, 'x'), 168);
  assert.equal(notchViewX('x', 168, 0), 168);
});

test('岛跟着刘海挪: 展开的每一帧里，让给刘海的那一格都落在窗口里的刘海正上方', () => {
  // 原生：窗口左边 = 刘海中心 − 锚点，按同一个进度从 (185, 73.5) 走到 (336, 168)，弹簧会冲过一点头。
  const notchMid = 756;
  const a0 = 73.5;
  const a1 = 168;
  const w0 = 185;
  const w1 = 336;
  for (const v of [185, 215, 253, 291, 321, 336, 340]) {
    const progress = (v - w0) / (w1 - w0);
    const windowLeft = (notchMid - a0) + ((notchMid - a1) - (notchMid - a0)) * progress;
    // 网页：只看得到视口宽度，算出这一刻刘海在窗口里的位置，把这块挪过去。
    const left = notchViewX(a0, a1, notchProgress(w0, w1, v)) - a1;
    const gapOnScreen = windowLeft + left + a1;
    assert.ok(Math.abs(gapOnScreen - notchMid) < 1e-9, `视口 ${v} 时那一格偏到了 ${gapOnScreen}`);
  }
  // 缩回去（336 → 185）同理。
  for (const v of [336, 291, 230, 200, 185]) {
    const progress = (v - w1) / (w0 - w1);
    const windowLeft = (notchMid - a1) + ((notchMid - a0) - (notchMid - a1)) * progress;
    const left = notchViewX(a1, a0, notchProgress(w1, w0, v)) - a0;
    assert.ok(Math.abs(windowLeft + left + a0 - notchMid) < 1e-9, `视口 ${v} 时那一格偏了`);
  }
});

test('islandNotices: 新题、交回执、卡住各报一条；第一份看板不报', () => {
  assert.deepEqual(islandNotices(null, demoBoard), []);
  const next = JSON.parse(JSON.stringify(demoBoard));
  next.questions.push({ qid: 'Q-NEW', unanswered: true, answer: '', question: '新题' });
  next.crew.find((c) => c.role === '舰员甲').status = '卡住';
  next.exchanges.unshift({ id: 'receipt:T-NEW', kind: 'receipt', who: '舰员乙', ref: 'T-NEW', conclusion: 'PASS' });
  const notes = islandNotices(demoBoard, next);
  const kinds = notes.map((n) => n.kind).sort();
  assert.deepEqual(kinds, ['ask', 'blocked', 'receipt']);
  assert.equal(notes.filter((n) => n.ref === 'Q-NEW').length, 1);
});

test('pendingQuestions: 已答过的和已落库的不再列入', () => {
  const open = pendingQuestions(demoBoard, []);
  assert.ok(open.length >= 1);
  const skip = pendingQuestions(demoBoard, new Set(['Q-A', 'Q-B', 'Q-C']));
  assert.equal(skip.length, 0);
});
