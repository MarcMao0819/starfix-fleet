import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

import { Fleet as F } from '../Sources/FleetApp/Resources/web/fleet.js';
import memberChat from '../Sources/FleetApp/Resources/web/member-chat.js';

const CLIENT = fs.readFileSync(new URL('../Sources/FleetApp/Resources/web/client.html', import.meta.url), 'utf8');
const PAINT = CLIENT.slice(CLIENT.indexOf('function deliveryBadgeText('), CLIENT.indexOf('function refreshQueueNotes('));

function paintTag(item, lang) {
  const node = { dataset: {}, textContent: '', title: '', firstElementChild: null };
  let created = 0;
  vm.runInNewContext(`${PAINT}; paintDeliveryNote(node, item.deliveryStatus, item.deliveryId, lang, item);`, {
    node, item, status: item.deliveryStatus, lang, F, window: { MemberChat: memberChat, FleetModules: { all: () => [] } },
    document: { createElement: () => { created += 1; return { addEventListener() {}, dataset: {} }; } },
    queueActions: { state: () => '' }, retryActions: { used: () => false },
    draftRoster: null, memberOnRoster: () => false, readOnlyReason: () => '', memberNote: null,
  });
  return { node, created };
}

test('conversation tags follow stage in both languages and leave old rows unchanged', () => {
  const old = paintTag({ deliveryStatus: 'pending-local', deliveryId: 'old' }, 'zh');
  assert.equal(old.node.textContent, '对方正忙，等它空下来自动送');
  assert.match(old.node.title, /还在你这台电脑上排着/);
  const oldEn = paintTag({ deliveryStatus: 'delivered', deliveryId: 'old-en' }, 'en');
  assert.equal(oldEn.node.textContent, 'Delivered');

  const samples = [
    ['queued', 'deferred', 'transcript', '排队 这句话还在你这台电脑上排着，没打进对方窗口；对方一空下来会自动送，也可以撤回', 'Queued. Still queued on this computer. It has not reached their window yet; it will be sent automatically when they are free, or you can withdraw it.'],
    ['queued', 'cli', 'desktop', '排队 已排队，对方这一步做完就看到', 'Queued. They will see this after their current step.'],
    ['written', '', 'transcript', '已写入', 'Typed in'],
    ['delivered', '', 'screen', '已送达（读屏）', 'Delivered (screen check)'],
    ['unconfirmed', '', 'screen', '未确认（读屏），请先查看对话再重发', 'Unconfirmed (screen check). Check the conversation before resending.'],
  ];
  for (const [stage, queue, evidence, zh, en] of samples) {
    const item = { deliveryStatus: stage === 'written' ? 'delivered' : stage, deliveryId: stage, deliveryStage: stage, deliveryEvidence: evidence, deliveryQueue: queue };
    const painted = paintTag(item, 'zh');
    assert.equal(painted.node.textContent, zh, stage);
    assert.equal(painted.node.title, '');
    assert.equal(paintTag(item, 'en').node.textContent, en);
    assert.equal(en.includes('·'), false);
    if (evidence !== 'screen') assert.equal(zh.includes('读屏'), false);
  }
});

test('a later stage changes the same tag and does not open a notice', () => {
  const item = { deliveryStatus: 'delivered', deliveryId: 'up', deliveryStage: 'written', deliveryEvidence: 'transcript' };
  const first = paintTag(item, 'zh');
  assert.equal(first.node.textContent, '已写入');
  assert.equal(first.created, 0);
  item.deliveryStage = 'unconfirmed';
  item.deliveryEvidence = 'transcript';
  item.deliveryStatus = 'unconfirmed';
  const mid = paintTag(item, 'zh');
  assert.equal(mid.node.textContent, '未确认，请先查看对话再重发');
  assert.equal(mid.created, 0);
  item.deliveryStage = 'delivered';
  item.deliveryStatus = 'delivered';
  const last = paintTag(item, 'en');
  assert.equal(last.node.textContent, 'Delivered');
  assert.equal(last.created, 0);
});

test('a later feed line upgrades the stage without launching again', () => {
  const source = fs.readFileSync(new URL('../Sources/FleetApp/Resources/web/paper-plane-client.js', import.meta.url), 'utf8');
  const calls = [];
  const alive = new Set();
  const tips = [];
  const window = {
    document: { hidden: false, querySelector: () => null, addEventListener() {}, removeEventListener() {} },
    PaperPlane: {
      create() {
        return {
          launch(id) { alive.add(id); calls.push(['launch', id]); return true; },
          status(id, status) {
            calls.push(['status', id, status]);
            if (status === 'delivered' || status === 'desktop-delivered') alive.delete(id);
          },
          has: (id) => alive.has(id),
          noteStage(id, fields) { calls.push(['note', id, fields.stage, fields.evidence, fields.queue]); },
          settleDelivery(id, _key, status) { calls.push(['settle', id, status]); },
          shootDown(id) { calls.push(['shoot', id]); alive.delete(id); },
          recalling: () => false,
          queuedFor: () => false,
          setCovered() {},
          refresh() {},
          clear() {},
          pointerLeft() {},
          near: () => false,
          observe() {},
        };
      },
    },
  };
  vm.runInNewContext(source, { window });
  const row = {
    isConnected: true,
    getClientRects: () => [{}],
    getBoundingClientRect: () => ({ width: 40, height: 28, left: 0, top: 0, right: 40, bottom: 28 }),
    querySelector: () => null,
    closest: () => null,
  };
  const client = window.PlaneClient.connect({
    features: () => ({ sendPlanes: true, planeDuels: false }),
    reduced: () => true,
    label: (zh) => zh,
    name: (key) => key,
    member: () => ({ vendor: 'Claude', backend: 'tmux' }),
    post: () => { tips.push('post'); return false; },
    row: () => row,
    secretary: () => 'sec',
    cursor: () => '',
    reveal: () => () => {},
    openChat() { tips.push('open'); },
  });
  client.feed({
    after: '1',
    events: [
      { id: 'room-1', from: 'sec', to: 'crew', source: 'tmux', status: 'delivered', stage: 'written', evidence: 'transcript' },
      { id: 'room-1', from: 'sec', to: 'crew', source: 'tmux', status: 'delivered', stage: 'delivered', evidence: 'transcript' },
      { id: 'room-2', from: 'sec', to: 'crew', source: 'tmux', status: 'unconfirmed', stage: 'unconfirmed', evidence: 'screen' },
      { id: 'room-2', from: 'sec', to: 'crew', source: 'tmux', status: 'delivered', stage: 'delivered', evidence: 'transcript' },
    ],
  });
  assert.deepEqual(calls.filter((row) => row[0] === 'launch'), [['launch', 'room-1']]);
  assert.deepEqual(calls.filter((row) => row[0] === 'status'), [['status', 'room-1', 'delivered']]);
  assert.deepEqual(calls.filter((row) => row[0] === 'note').map((row) => row.slice(1)), [
    ['room-1', 'written', 'transcript', ''],
    ['room-1', 'delivered', 'transcript', ''],
    ['room-2', 'unconfirmed', 'screen', ''],
    ['room-2', 'delivered', 'transcript', ''],
  ]);
  assert.deepEqual(tips, []);
  calls.length = 0;
  client.feed({
    after: '2',
    events: [
      { id: 'legacy-1', from: 'sec', to: 'crew', source: 'tmux', status: 'delivered' },
      { id: 'legacy-1', from: 'sec', to: 'crew', source: 'tmux', status: 'recalled' },
      { id: 'legacy-2', from: 'sec', to: 'crew', source: 'tmux', status: 'delivered' },
      { id: 'legacy-2', from: 'sec', to: 'crew', source: 'tmux', status: 'failed' },
    ],
  });
  assert.deepEqual(calls, [
    ['launch', 'legacy-1'], ['status', 'legacy-1', 'delivered'], ['shoot', 'legacy-1'],
    ['launch', 'legacy-2'], ['status', 'legacy-2', 'delivered'], ['settle', 'legacy-2', 'queue-failed'],
  ]);
});

test('失败、撤回、不再跟踪不借旧阶段显示排队，重发按钮文案正确', () => {
  const item = { deliveryId: 'q-fail', recipientKey: 'crew', originalText: '去查日志',
    deliveryStage: 'queued', deliveryQueue: 'cli', deliveryEvidence: 'transcript', deliveryStatus: 'queue-failed' };
  const node = {
    dataset: {}, ownerDocument: { createElement: () => ({ dataset: {}, addEventListener() {} }) },
    replaceChildren(button) { this.button = button; },
  };
  const context = vm.createContext({
    F, node, item, window: { MemberChat: memberChat, webkit: { messageHandlers: { fleet: { postMessage() {} } } } },
    draftRoster: {}, memberOnRoster: () => true, readOnlyReason: () => '', retryActions: { used: () => false },
  });
  vm.runInContext(PAINT + "paintDeliveryNote(node, 'queued', item.deliveryId, 'zh', item);", context);
  assert.equal(node.button.textContent, '没送到，点重发');
  for (const status of ['queue-failed', 'recalled', 'failed', 'untracked']) {
    assert.equal(context.deliveryBadgeText(status, 'zh', true, item), memberChat.deliveryNote(status, true));
  }
});

function composerFeed() {
  const note = key => ({ dataset: { receipt: 'say-s1', recipientKey: key, nativeStatus: 'queued' },
    classList: { remove() {} }, textContent: '' });
  const sayNote = note('crew');
  const reportNote = note('other');
  const memberSession = memberChat.createSession();
  const memberNote = {
    dataset: {}, ownerDocument: { createElement: () => ({}) },
    replaceChildren(child) { this.textContent = child.textContent; },
  };
  const context = vm.createContext({
    F: { ...F, state: { lang: 'zh' } }, window: { MemberChat: memberChat }, sayNote, reportNote,
    plane: { feed() {} }, ownerRoom: null, memberSession, memberNote, memberTray: { saving: () => false },
    roomRejectNote: null, setText(node, text) { node.textContent = text; }, retryActions: { used: () => false },
    deliveryRows: [], queueActions: { forget() {}, state: () => '' }, failedDeliveries: new Set(),
    renderAll() { context.paintMember(); },
  });
  const composer = CLIENT.slice(CLIENT.indexOf('function bindComposerReceipt('), CLIENT.indexOf('function paintBubbleFooter('));
  const member = CLIENT.slice(CLIENT.indexOf('if (!memberTray.saving()) {'),
    CLIENT.indexOf('const accepted = window.MemberChat.accepted(memberNote.dataset.deliveryStatus)'));
  const start = CLIENT.indexOf('plane.feed(payload?.sends)');
  const callback = CLIENT.slice(start, CLIENT.indexOf('return payload;', start));
  vm.runInContext(PAINT + composer +
    'function paintMember() { const snap = memberSession.snapshot(), lang = F.state.lang; ' + member + ' }' +
    'function receive(payload) { ' + callback + ' }', context);
  const send = (status, stage, evidence, to = 'crew', queue, id = 'say-s1') => context.receive({
    sends: { events: [{ id, to, status, stage, evidence, queue }] },
  });
  return { sayNote, reportNote, memberNote, memberSession, send, context };
}

test('主框已写入、未确认保留回执，读屏送达时才结清，另一收件人不串号', () => {
  const { sayNote, reportNote, send, context } = composerFeed();
  send('delivered', 'written', 'transcript');
  assert.equal(sayNote.textContent, '已写入');
  assert.equal(sayNote.dataset.receipt, 'say-s1');
  send('unconfirmed', 'unconfirmed', 'screen');
  assert.equal(sayNote.textContent, '未确认（读屏），请先查看对话再重发');
  assert.equal(sayNote.dataset.receipt, 'say-s1');
  context.paintComposerReceipt(sayNote, sayNote.dataset.nativeStatus, 'say-s1', 'crew', 'en');
  assert.equal(sayNote.textContent, 'Unconfirmed (screen check). Check the conversation before resending.');
  send('delivered', 'delivered', 'screen');
  assert.equal(sayNote.textContent, '已送达（读屏）');
  assert.equal(sayNote.dataset.receipt, undefined);
  assert.equal(reportNote.textContent, '');
  assert.equal(reportNote.dataset.receipt, 'say-s1');
});

test('报告框单独收到未确认事件后仍能升档，旧式送达仍可结清', () => {
  const { sayNote, reportNote, send } = composerFeed();
  send('unconfirmed', 'unconfirmed', 'transcript', 'other');
  assert.equal(reportNote.textContent, '未确认，请先查看对话再重发');
  assert.equal(reportNote.dataset.receipt, 'say-s1');
  send('delivered', 'delivered', 'transcript', 'other');
  assert.equal(reportNote.textContent, '已送达');
  assert.equal(reportNote.dataset.receipt, undefined);
  send('delivered');
  assert.equal(sayNote.textContent, '已送达');
  assert.equal(sayNote.dataset.receipt, undefined);
});

test('主框保留队列类型，滞后的排队快照不覆盖已写入，撤回不继承旧阶段', () => {
  const { sayNote, send, context } = composerFeed();
  send('queued', 'queued', 'transcript', 'crew', 'deferred');
  assert.match(sayNote.textContent, /还在你这台电脑上排着/);
  assert.equal(sayNote.dataset.receipt, 'say-s1');
  send('delivered', 'written', 'transcript');
  context.deliveryRows.push({ deliveryId: 'say-s1', recipientKey: 'crew', boardStatus: 'queued',
    deliveryStatus: 'queued', deliveryStage: 'queued', deliveryQueue: 'cli' });
  context.paintComposerReceipt(sayNote, sayNote.dataset.nativeStatus, 'say-s1', 'crew', 'zh');
  assert.equal(sayNote.textContent, '已写入');
  send('recalled', 'queued', 'transcript');
  assert.equal(sayNote.textContent, '已撤回，没发出去');
  assert.equal(sayNote.dataset.receipt, undefined);
});

function boardReceipt(status, stage, queue, deliveryId = 'say-s1', recipientKey = 'crew') {
  return { deliveryId, recipientKey, boardStatus: status, deliveryStatus: status,
    deliveryStage: stage, deliveryQueue: queue, deliveryEvidence: 'transcript' };
}

test('本机排队的旧事件不能盖掉看板上的对方排队，新到的旧事件也不能倒退', () => {
  const { sayNote, send, context } = composerFeed();
  send('queued', 'queued', 'transcript', 'crew', 'deferred');
  context.deliveryRows.push(boardReceipt('queued', 'queued', 'cli'));
  context.paintComposerReceipt(sayNote, 'queued', 'say-s1', 'crew', 'zh');
  const queued = '排队 已排队，对方这一步做完就看到';
  assert.equal(sayNote.textContent, queued);
  send('queued', 'queued', 'transcript', 'crew', 'deferred');
  assert.equal(sayNote.textContent, queued);
});

test('看板没有阶段字段时按状态比较，送达不被旧排队和已写入覆盖，同档以看板为准', () => {
  for (const [status, stage] of [['queued', 'queued'], ['delivered', 'written']]) {
    const { reportNote, send, context } = composerFeed();
    send(status, stage, 'transcript', 'other', 'deferred');
    for (const board of ['delivered', 'desktop-delivered', 'unconfirmed', 'queued-wait', 'desktop-queued',
      'queued', 'pending-local', 'queued-local', 'untracked', 'recalled']) {
      context.deliveryRows[0] = boardReceipt(board, undefined, undefined, 'say-s1', 'other');
      context.paintComposerReceipt(reportNote, status, 'say-s1', 'other', 'zh');
      const ahead = stage === 'written' && ['queued-wait', 'desktop-queued', 'queued', 'pending-local', 'queued-local'].includes(board);
      assert.equal(reportNote.textContent, ahead ? '已写入' : memberChat.deliveryNote(board, true), board);
    }
  }
});

function queuedMember() {
  const fixture = composerFeed();
  const { memberSession, context, send } = fixture;
  memberSession.open('crew');
  memberSession.compose('去查日志', 'say-m');
  memberSession.result('say-m', 'queued-local');
  context.paintMember();
  const event = (status, stage, evidence, to = 'crew', queue) => send(status, stage, evidence, to, queue, 'say-m');
  return { ...fixture, event };
}

test('成员栏在看板未刷新时依次显示已写入、未确认和读屏送达', () => {
  const { event, memberNote, memberSession, context } = queuedMember();
  event('delivered', 'written', 'transcript');
  assert.equal(memberNote.textContent, '已写入');
  event('unconfirmed', 'unconfirmed', 'screen');
  assert.equal(memberSession.snapshot().noteStatus, 'unconfirmed');
  assert.equal(memberNote.textContent, '未确认（读屏），请先查看对话再重发');
  event('delivered', 'delivered', 'screen');
  assert.equal(memberSession.snapshot().noteStatus, 'delivered');
  assert.equal(memberNote.textContent, '已送达（读屏）');
  context.F.state.lang = 'en';
  context.paintMember();
  assert.equal(memberNote.textContent, 'Delivered (screen check)');
});

test('成员栏按人和投递号匹配，落后的看板不盖掉写入，新发送清缓存', () => {
  const { event, memberNote, memberSession, context } = queuedMember();
  context.deliveryRows.push(boardReceipt('pending-local', 'queued', 'deferred', 'say-m'));
  event('delivered', 'written', 'transcript');
  assert.equal(memberNote.textContent, '已写入');
  event('unconfirmed', 'unconfirmed', 'screen', 'other');
  assert.equal(memberNote.textContent, '已写入');
  context.deliveryRows[0] = boardReceipt('delivered', undefined, undefined, 'say-m');
  context.paintMember();
  assert.equal(memberNote.textContent, '已送达');
  memberSession.compose('下一句', 'next');
  context.paintMember();
  assert.equal(memberNote.feedReceipt, undefined);
  event('delivered', 'delivered', 'screen');
  assert.equal(memberNote.textContent, '发送中…');
});

test('成员切走期间本人的回执仍更新，失败和撤回清掉阶段', () => {
  for (const status of ['failed', 'recalled']) {
    const { event, memberNote, memberSession, context } = queuedMember();
    memberSession.open('other');
    memberSession.compose('另一句', 'other-id');
    event('delivered', 'written', 'transcript');
    assert.equal(memberNote.textContent, '发送中…');
    memberSession.open('crew');
    context.paintMember();
    assert.equal(memberNote.textContent, '已写入');
    event(status);
    assert.equal(memberNote.feedReceipt, undefined);
    assert.equal(memberNote.textContent, status === 'failed' ? '没送到' : '已撤回，没发出去');
  }
});
