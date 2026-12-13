import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const {
  clickTarget, confirmCloud, contextText, createSession, deliveryNote, needsKeypress, reasonText, resolveCurrentTask, stripPastedContent, transcriptUrl,
} = require('../Sources/FleetApp/Resources/web/member-chat.js');

const board = 'http://127.0.0.1:8793/api/board';
const message = (id, text, type = 'text') => ({ id, type, role: 'assistant', text });

test('member click opens chat and ignores a row with no key', () => {
  assert.equal(clickTarget('crew-a'), 'chat');
  assert.equal(clickTarget(''), 'ignore');
  const session = createSession();
  const opened = session.open('crew-a', '舰员甲');
  assert.equal(opened.showChat, true);
  assert.equal(opened.showTerminal, false);
  assert.equal(opened.mode, 'member');
  assert.equal(session.open('').mode, 'member');
  session.board();
  assert.equal(session.snapshot().showChat, false);
});

test('a saved supplement without a lead is complete and has no delivery claim', () => {
  const session = createSession();
  session.open('crew-a', '舰员甲');
  session.compose('先核第一批', 'saved');
  const outcome = session.result('saved', 'answer-saved');
  assert.equal(outcome.status, 'answer-saved');
  assert.equal(outcome.restore, '');
  assert.equal(outcome.note, '未找到直属舰长，答复仅保存在 Fleet');
});

test('transcript address stays on the local board and carries one cursor', () => {
  const tail = transcriptUrl(board, 'crew-a');
  assert.equal(tail, 'http://127.0.0.1:8793/api/transcript?member=crew-a');
  const newer = transcriptUrl(board, 'crew-a', { after: 'c1' });
  assert.equal(new URL(newer).searchParams.get('after'), 'c1');
  const older = transcriptUrl(board, 'crew-a', { before: 'c0' });
  assert.equal(new URL(older).searchParams.get('before'), 'c0');
  assert.equal(transcriptUrl('http://127.0.0.1:8793/api/usage', 'crew-a'), '');
  assert.equal(transcriptUrl('https://127.0.0.1:8793/api/board', 'crew-a'), '');
  assert.equal(transcriptUrl(board, ''), '');
});

test('each delivery result has one sentence', () => {
  assert.equal(deliveryNote('sending'), '发送中…');
  assert.equal(deliveryNote('delivered'), '已送达');
  assert.equal(deliveryNote('busy'), '没送到，对方正忙，可以再点一次发送');
  assert.equal(deliveryNote('draft-present'), '没送到，对方框里有没发出的字');
  assert.equal(deliveryNote('slash-rejected'), '对方不认这个斜杠命令，没发出去');
  assert.equal(deliveryNote('queued-wait'), '这家不支持插话，做完这一步才看到');
  assert.equal(deliveryNote('session-gone'), '对方已经退出（会话不在了）');
  assert.equal(deliveryNote('session-mismatch'), '清单里的窗口号对不上，找不到会话');
  assert.equal(deliveryNote('cursor-turn'), '对方这一轮还没跑完，跑完才读得到');
  assert.equal(deliveryNote('unconfirmed'), '暂未确认送达，请先查看对话再重发');
  assert.equal(deliveryNote('answer-save-failed'), '没答上，请再试');
  assert.equal(deliveryNote('failed'), '发送失败');
  assert.equal(deliveryNote('other'), '发送失败');
  const session = createSession();
  session.open('crew-a', '舰员甲');
  const sent = session.compose('你好\n下一行', 'say-1');
  assert.deepEqual(sent, { type: 'say', id: 'say-1', text: '你好\n下一行', to: 'crew-a' });
  assert.equal(session.snapshot().note, '发送中…');
  assert.equal(session.result('other', 'delivered').matched, false);
  assert.equal(session.result('say-1', 'busy').restore, '你好\n下一行');
  assert.equal(session.snapshot().note, '没送到，对方正忙，可以再点一次发送');
  session.compose('保留我的原文', 'say-draft');
  const draft = session.result('say-draft', 'draft-present');
  assert.equal(draft.note, '没送到，对方框里有没发出的字');
  assert.equal(draft.restore, '保留我的原文');
  session.compose('再试', 'say-2');
  assert.equal(session.result('say-2', 'failed').note, '发送失败');
  session.compose('第三次', 'say-3');
  const confirmed = session.result('say-3', 'unconfirmed');
  assert.equal(confirmed.note, '暂未确认送达，请先查看对话再重发');
  assert.equal(confirmed.restore, '第三次');
  session.compose('第四次', 'say-4');
  assert.equal(session.result('say-4', 'delivered').note, '已送达');
  session.compose('没保存上', 'say-5');
  const saveFailed = session.result('say-5', 'answer-save-failed');
  assert.equal(saveFailed.status, 'answer-save-failed');
  assert.equal(saveFailed.note, '没答上，请再试');
  assert.equal(saveFailed.restore, '没保存上');
  assert.equal(session.viewTerminal().type, 'openTerminal');
  assert.equal(session.viewTerminal().key, 'crew-a');
});

test('a keypress prompt is recognized and ordinary text is not', () => {
  assert.equal(needsKeypress([message('p', 'Do you trust the files in this folder?')]), true);
  assert.equal(needsKeypress([message('p', 'Yes, I trust this folder')]), true);
  assert.equal(needsKeypress([message('p', 'Do you trust the contents of this directory?')]), true);
  assert.equal(needsKeypress([message('p', 'Press Enter to log in')]), true);
  assert.equal(needsKeypress([message('p', 'Press any key to continue')]), true);
  assert.equal(needsKeypress([message('p', 'Do you want to proceed?')]), true);
  assert.equal(needsKeypress([message('p', 'Do you want to allow this edit?')]), true);
  assert.equal(needsKeypress([message('q', 'Please review the directory and tell me what you think.')]), false);
  assert.equal(needsKeypress([message('q', 'The login page is ready.')]), false);
  assert.equal(needsKeypress([message('old', 'Do you want to proceed?'), message('new', '继续看方案')]), false);
  assert.equal(needsKeypress([{ id: 't', type: 'tool_call', text: 'Do you want to proceed?' }]), false);
  const padded = `Do you want to proceed?\n${'普通说明'.repeat(80)}`;
  assert.equal(needsKeypress([message('long', padded)]), false);
});

test('an empty record shows its reason in both languages', () => {
  assert.equal(reasonText('演示模式没有本地会话记录', 'zh'), '演示模式没有本地会话记录');
  assert.equal(reasonText('演示模式没有本地会话记录', 'en'), 'Demo mode has no local session record');
  assert.equal(reasonText('没有找到成员的会话记录', 'en'), 'No session record was found for this person');
  assert.equal(reasonText('', 'zh'), '正在读取…');
  assert.equal(reasonText('see the transcript', 'zh'), '没有可显示的内容');
  assert.equal(reasonText('see the transcript', 'en'), 'Nothing to show for this person');
  for (const lang of ['zh', 'en']) {
    for (const status of ['sending', 'delivered', 'busy', 'unconfirmed', 'failed']) {
      assert.equal(/tmux|iterm|transcript/i.test(deliveryNote(status)), false);
    }
    assert.equal(/tmux|iterm|transcript/i.test(reasonText('会话尚无可显示的消息', lang)), false);
  }
});

test('history, new messages and the keypress banner follow the page', () => {
  const session = createSession();
  const opened = session.open('crew-a', '舰员甲');
  assert.equal(session.initialUrl(board), 'http://127.0.0.1:8793/api/transcript?member=crew-a');
  const empty = session.accept({ messages: [], reason: '会话尚无可显示的消息', after: 'a0' }, opened.generation, true);
  assert.equal(empty.initial, true);
  assert.equal(session.snapshot().hasMessages, false);
  assert.equal(session.snapshot().rawReason, '会话尚无可显示的消息');
  assert.equal(session.snapshot().banner, false);
  assert.equal(session.pollUrl(board), 'http://127.0.0.1:8793/api/transcript?member=crew-a&after=a0');
  const first = session.accept({
    messages: [message('m1', 'Do you trust the files in this folder?')],
    after: 'a1',
    before: 'b1',
  }, opened.generation, false);
  assert.equal(session.snapshot().hasMessages, true);
  assert.equal(session.snapshot().banner, true);
  assert.equal(session.beforeUrl(board, 'b1').includes('before=b1'), true);
  session.accept({ messages: [message('m2', '方案可以继续')], after: 'a2' }, opened.generation, false);
  assert.equal(session.snapshot().banner, false);
  assert.equal(first.ignored, false);
  const stale = session.accept({ messages: [message('m3', 'Do you want to proceed?')] }, opened.generation + 9, false);
  assert.equal(stale.ignored, true);
  assert.equal(session.snapshot().banner, false);
});

test('the drawer opens chat and the client does not open a terminal from a member row', () => {
  const root = new URL('../Sources/FleetApp/Resources/web/', import.meta.url);
  const drawer = fs.readFileSync(new URL('drawer.html', root), 'utf8');
  const client = fs.readFileSync(new URL('client.html', root), 'utf8');
  assert.match(drawer, /type:\s*'openChat'/);
  assert.doesNotMatch(drawer, /openTerminal/);
  assert.match(client, /openMemberChat\(row\.dataset\.key/);
  assert.match(client, /看终端/);
  assert.doesNotMatch(client, /type:\s*'openTerminal',\s*key,\s*name:\s*row\.dataset\.name/);
});

test('context shows a percentage only when the window size is known', () => {
  assert.deepEqual(contextText({ used: 158182, window: null }),
    { text: '上下文 已用 15.8 万 词元', percent: null, detail: '' });
  assert.deepEqual(contextText({ used: 39881, window: 828400 }),
    { text: '上下文 已用 5%', percent: 5, detail: '4.0 万 / 82.8 万 词元' });
  assert.equal(contextText({ used: 900, window: 1000 }, 'en').text, 'Context 90% used');
  assert.equal(contextText({ used: 158182 }, 'en').text, 'Context 158.2k tokens used');
  assert.equal(contextText({ used: 2000, window: 1000 }).percent, 100);
  assert.equal(contextText(null), null);
  assert.equal(contextText({ used: 0, window: 1000 }), null);
});

for (const status of ['folded-draft', 'paste-not-verified', 'message-too-large', 'unconfirmed', 'slash-rejected', 'session-gone', 'session-mismatch', 'cursor-turn']) {
  test(`late ${status} restores the complete draft to its original recipient once`, () => {
    const session = createSession();
    const store = require('../Sources/FleetApp/Resources/web/drafts.js').createStore(() => ({ getItem: () => null, setItem() {} }));
    const text = '  ' + '测试\n'.repeat(3000) + '\n  ';
    const file = { name: 'sample.txt', path: '/sample.txt' };
    const original = { text, start: 2, end: 7, direction: 'backward', files: [file] };
    session.open('first');
    store.capture('first', { value: text, selectionStart: 2, selectionEnd: 7, selectionDirection: 'backward' });
    store.get('first').files.push(file);
    session.compose(text.trim(), 'first-send', store.take('first'));
    session.open('second');
    session.compose('another', 'second-send', store.take('second'));
    const outcome = session.result('first-send', status);
    assert.equal(outcome.key, 'first');
    assert.equal(outcome.status, status);
    assert.ok(outcome.restore);
    store.restore(outcome.key, outcome.draft);
    assert.equal(session.snapshot().noteStatus, 'sending');
    assert.equal(store.has('second'), false);
    assert.equal(session.result('second-send', 'delivered').restore, '');
    assert.equal(session.open('first').note, deliveryNote(status));
    assert.deepEqual(store.get('first'), original);
    assert.equal(session.result('first-send', status).matched, false);
  });
}

test('queued is accepted and an unreadable target restores only its own draft', () => {
  const session = createSession();
  session.open('a', 'A');
  session.compose('first', 'send-a');
  session.open('b', 'B');
  session.compose('second', 'send-b');
  const failed = session.result('send-a', 'target-state-unknown');
  assert.equal(failed.key, 'a');
  assert.equal(failed.restore, 'first');
  assert.equal(failed.note, '看不出对方现在的状态，没敢发');
  assert.equal(session.snapshot().noteStatus, 'sending');
  assert.equal(session.result('send-b', 'queued').restore, '');
  assert.equal(session.snapshot().note, '已排队，对方这一步做完就看到');
  assert.equal(session.open('a', 'A').noteStatus, 'target-state-unknown');
});

test('a delivered feed clears the queued note on that send', () => {
  const session = createSession();
  session.open('a', 'A');
  session.compose('排队这句话', 'send-a');
  assert.equal(session.result('send-a', 'queued').note, '已排队，对方这一步做完就看到');
  session.taken('send-a');
  assert.equal(session.snapshot().noteStatus, 'delivered');
  assert.equal(session.snapshot().note, '已送达');
  session.compose('排队等做完', 'send-c');
  assert.equal(session.result('send-c', 'queued-wait').note, '这家不支持插话，做完这一步才看到');
  session.taken('send-c');
  assert.equal(session.snapshot().note, '已送达');
  session.taken('send-a');
  assert.equal(session.snapshot().noteStatus, 'delivered');
});

test('a send pulled back into the box says so, and lands once it is sent', () => {
  const session = createSession();
  session.open('a', 'A');
  session.compose('拖回这句', 'send-a');
  assert.equal(session.result('send-a', 'queued').note, '已排队，对方这一步做完就看到');
  session.recalled('send-a');
  assert.equal(session.snapshot().noteStatus, 'recalled');
  assert.equal(session.snapshot().note, '已撤回，没发出去');
  session.taken('send-a');
  assert.equal(session.snapshot().noteStatus, 'delivered');
  assert.equal(session.snapshot().note, '已送达');
});

test('stored receipts preserve the original text and translate their status in the timeline', () => {
  const { buildTimeline } = require('../Sources/FleetApp/Resources/web/fleet.js');
  const chat = [{ from: '负责人', to: 'A', text: '（已排队，对方这一步做完就看到）原文' }];
  for (const language of ['en', 'zh']) {
    const [row] = buildTimeline({ chat }, language);
    assert.equal(row.text, '原文');
    assert.equal(row.deliveryStatus, 'queued');
  }
});

test('send now requires confirmation for the same queue receipt and sends no duplicate key', () => {
  const messages = [];
  const { createQueueActions } = require('../Sources/FleetApp/Resources/web/member-chat.js');
  const queue = createQueueActions(msg => { messages.push(msg); return true; });
  queue.add('one', 'A', 'original');
  queue.add('two', 'B', 'other');
  queue.click('unknown');
  queue.click('one');
  assert.equal(queue.state('one'), 'confirm');
  queue.click('two');
  assert.equal(messages.length, 0);
  queue.click('one');
  queue.click('one');
  assert.deepEqual(messages, [{ type: 'sendQueuedNow', id: 'one' }]);
  queue.finish('one', 'send-now-requested');
  assert.equal(queue.state('one'), 'send-now-requested');
  assert.equal(queue.state('two'), 'confirm');
});

test('desktop receipt upgrades only for the queued send in the selected session', () => {
  const session = createSession();
  const view = session.open('desktop', 'Desk');
  session.compose('test', 'first');
  assert.equal(session.result('first', 'desktop-queued').restore, '');
  const accept = id => session.accept({messages: [], desktop_receipts: [{id, status: 'delivered'}]}, view.generation);
  accept('other');
  assert.equal(session.snapshot().note, '已排队，这轮做完再给他');
  accept('first');
  assert.equal(session.snapshot().note, '已送到会话');
  session.compose('next', 'second');
  assert.equal(session.result('second', 'desktop-failed').restore, 'next');
});

test('cloud delivery requires explicit consent in the same document for each message', async () => {
  const message = {}, recipient = {};
  const dialog = {
    open: false, returnValue: 'send', closeListener: null,
    querySelector: k => k === '[data-message]' ? message : recipient,
    showModal() { this.open = true; },
    addEventListener(name, fn) { assert.equal(name, 'close'); this.closeListener = fn; },
    close(answer) { this.open = false; this.returnValue = answer; this.closeListener(); },
  };
  const first = confirmCloud(dialog, '示例', '只发送这句');
  assert.equal(message.textContent, '只发送这句');
  assert.equal(dialog.returnValue, '');
  assert.equal(await confirmCloud(dialog, '另一位', '其他文字'), false);
  assert.equal(message.textContent, '只发送这句');
  dialog.close('cancel');
  assert.equal(await first, false);
  const second = confirmCloud(dialog, '示例', '已核对');
  dialog.close('send');
  assert.equal(await second, true);
});

test('stripPastedContent removes Claude pasted_content wrappers and outer blank lines without altering normal text', () => {
  assert.equal(
    stripPastedContent('\n\n<pasted_content id="663c">第一行\n第二行</pasted_content id="663c">\n'),
    '第一行\n第二行',
  );
  assert.equal(
    stripPastedContent('\n\n<pasted_content id="a1">\n守则标题\n\n正文内容\n</pasted_content>\n\n'),
    '守则标题\n\n正文内容',
  );
  assert.equal(
    stripPastedContent('请按下面执行：\n\n<pasted_content id="9f">步骤一\n步骤二</pasted_content id="9f">\n谢谢'),
    '请按下面执行：\n\n步骤一\n步骤二\n谢谢',
  );
  assert.equal(
    stripPastedContent('<timestamp>Thursday, Mar 14, 2024, 10:28 PM (UTC+8)</timestamp>\n<user_query>\n陪练就位请回复\n</user_query>\n'),
    '陪练就位请回复',
  );
  const longSingleLine = '甲'.repeat(6620);
  assert.equal(
    stripPastedContent(`\n\n<pasted_content id="663c">${longSingleLine}</pasted_content id="663c">\n`),
    longSingleLine,
  );
  assert.equal(stripPastedContent('  普通用户消息\n带缩进 '), '  普通用户消息\n带缩进 ');
});

test('settled queue notes distinguish both waits and identify a failed resend in both languages', () => {
  const { Fleet: F } = require('../Sources/FleetApp/Resources/web/fleet.js');
  for (const [status, zh, en] of [
    ['pending-local', '对方正忙，等它空下来自动送', 'Recipient is busy; will send when free'],
    ['queued', '已进对方排队', 'In the recipient’s queue'],
    ['queue-failed', '没送到，点重发', 'Not delivered. Tap to resend.'],
  ]) {
    assert.equal(deliveryNote(status, true), zh);
    assert.equal(F.tr(deliveryNote(status, true), 'en'), en);
  }
});

test('retry claims a failed delivery once across buttons, preserving the original recipient and text', () => {
  const { createRetryActions } = require('../Sources/FleetApp/Resources/web/member-chat.js');
  const sent = [];
  const actions = createRetryActions(item => sent.push([item.deliveryId, item.recipientKey, item.originalText]));
  const failed = { deliveryId: 'one', recipientKey: 'a', deliveryStatus: 'queue-failed', originalText: 'same' };
  assert.equal(actions.run({ ...failed, deliveryStatus: 'queued' }), false);
  assert.deepEqual(sent, []);
  assert.equal(actions.run(failed), true);
  assert.equal(actions.run({ ...failed }), false);
  assert.equal(actions.used(failed), true);
  assert.equal(actions.run({ ...failed, deliveryId: 'two' }), true);
  assert.deepEqual(sent, [['one', 'a', 'same'], ['two', 'a', 'same']]);
});

test('a reload keeps only the last 200 resent recipient and delivery pairs', () => {
  const { createRetryActions } = require('../Sources/FleetApp/Resources/web/member-chat.js');
  const db = new Map();
  const storage = () => ({ getItem: k => db.get(k), setItem: (k, v) => db.set(k, v) });
  const item = (id, key = 'pilot') => ({ deliveryId: String(id), recipientKey: key, deliveryStatus: 'queue-failed', originalText: 'private body' });
  const first = createRetryActions(() => {}, storage);
  for (let i = 0; i <= 200; i++) assert.ok(first.run(item(i)));
  const replay = createRetryActions(() => assert.fail('already resent'), storage);
  assert.equal(replay.run(item(200)), false);
  assert.equal(replay.used(item(1)), true);
  assert.equal(replay.used(item(0)), false);
  assert.equal(replay.used(item(200, 'other')), false);
  const [saved] = db.values();
  assert.equal(JSON.parse(saved).length, 200);
  assert.ok(!saved.includes('private body'));
});

test('storage denied or invalid leaves the in-memory resend guard working', () => {
  const { createRetryActions } = require('../Sources/FleetApp/Resources/web/member-chat.js');
  const deny = () => { throw Error('denied'); };
  const row = { deliveryId: 'one', recipientKey: 'a', deliveryStatus: 'queue-failed' };
  for (const storage of [deny, () => ({ getItem: () => '{', setItem: deny })]) {
    let count = 0;
    const actions = createRetryActions(() => count++, storage);
    assert.ok(actions.run(row));
    assert.equal(actions.run(row), false);
    assert.equal(count, 1);
  }
});

test('a full read-only store cannot displace more recent in-memory claims', () => {
  const { createRetryActions } = require('../Sources/FleetApp/Resources/web/member-chat.js');
  const saved = JSON.stringify(Array.from({ length: 200 }, (_, i) => ['pilot', String(i)]));
  const actions = createRetryActions(() => {}, () => ({
    getItem: () => saved, setItem() { throw Error('quota'); },
  }));
  const row = id => ({ deliveryId: id, recipientKey: 'pilot', deliveryStatus: 'queue-failed' });
  assert.ok(actions.run(row('new-1')));
  assert.ok(actions.run(row('new-2')));
  assert.equal(actions.run(row('new-1')), false);
});

test('stage words stay on the four labels, screen mark, and the two existing queue phrases', () => {
  const { stageNote } = require('../Sources/FleetApp/Resources/web/member-chat.js');
  const { Fleet } = require('../Sources/FleetApp/Resources/web/fleet.js');
  const deferred = '排队 这句话还在你这台电脑上排着，没打进对方窗口；对方一空下来会自动送，也可以撤回';
  const cli = '排队 已排队，对方这一步做完就看到';
  const cases = [
    ['queued', '', 'deferred', deferred],
    ['queued', 'screen', 'deferred', '排队（读屏） 这句话还在你这台电脑上排着，没打进对方窗口；对方一空下来会自动送，也可以撤回'],
    ['queued', 'transcript', 'cli', cli],
    ['queued', 'desktop', 'cli', cli],
    ['queued', 'screen', 'cli', '排队（读屏） 已排队，对方这一步做完就看到'],
    ['written', 'transcript', '', '已写入'],
    ['written', 'screen', '', '已写入（读屏）'],
    ['delivered', 'transcript', '', '已送达'],
    ['delivered', 'desktop', '', '已送达'],
    ['delivered', 'screen', '', '已送达（读屏）'],
    ['unconfirmed', 'transcript', '', '未确认，请先查看对话再重发'],
    ['unconfirmed', 'screen', '', '未确认（读屏），请先查看对话再重发'],
  ];
  for (const [stage, evidence, queue, zh] of cases) {
    assert.equal(stageNote(stage, evidence, queue), zh);
    const en = Fleet.tr(zh, 'en');
    assert.equal(en.includes('·'), false, en);
    assert.notEqual(en, zh);
  }
  assert.equal(stageNote('delivered', 'transcript', '').includes('读屏'), false);
  assert.equal(stageNote('delivered', 'desktop', '').includes('读屏'), false);
  assert.equal(stageNote('', 'screen', 'cli'), '');
  assert.equal(deliveryNote('unconfirmed'), '暂未确认送达，请先查看对话再重发');
  assert.equal(deliveryNote('queued'), '已排队，对方这一步做完就看到');
  assert.equal(deliveryNote('pending-local'), '对方正忙，等它空下来自动送');
});

for (const status of ['已结', '已办', '已完', '兑现', '已兑现']) {
  test(`resolveCurrentTask ignores inactive matter with status ${status}`, () => {
    const board = {
      matters: {
        lines: [
          {
            member: 'captain',
            items: [
              { id: 'M-1', member: 'pilot', status, active: false, title: `已结束事项：${status}` },
            ],
          },
        ],
      },
    };
    assert.equal(resolveCurrentTask({ key: 'pilot', name: 'Pilot', board, messages: [] }), null);
  });
}

test('resolveCurrentTask only picks active matters owned by the member, not group-level teammates', () => {
  const board = {
    matters: {
      lines: [
        {
          member: 'captain',
          items: [
            { id: 'M-other', member: 'crew-a', status: '推进中', active: true, title: '舰员甲手头事项' },
            { id: 'M-done', member: 'captain', status: '已结', active: false, title: '舰长已结束事项' },
          ],
        },
      ],
    },
  };
  assert.equal(resolveCurrentTask({ key: 'captain', name: 'Captain', board, messages: [] }), null);
  const crewTask = resolveCurrentTask({ key: 'crew-a', name: 'Crew A', board, messages: [] });
  assert.equal(crewTask?.badge, 'M-other');
  assert.equal(crewTask?.text, '舰员甲手头事项');
  assert.equal(crewTask?.source, 'matter');
});

test('切人保留在途号，结算后切走清提示，编辑或新发话使旧回调失效', () => {
  const session = createSession();
  session.open('a');
  session.compose('直投', 'direct');
  session.startRoom('a', 'first');
  session.startRoom('a', 'second');
  assert.equal(session.finishRoom('a', 'second', '拒发'), true);
  assert.equal(session.finishRoom('a', 'first', ''), false);
  assert.equal(session.result('direct', 'delivered').matched, true);
  assert.equal(session.snapshot().noteStatus, '');
  assert.equal(session.snapshot().roomNotice, '拒发');
  session.dismissRoom('a');
  assert.equal(session.snapshot().roomNotice, '');
  assert.equal(session.finishRoom('a', 'second', '旧失败'), false);
  session.startRoom('a', 'third');
  session.open('b');
  assert.equal(session.finishRoom('a', 'third', '在途拒发'), true);
  assert.equal(session.snapshot().roomNotice, '');
  assert.equal(session.open('a').roomNotice, '在途拒发');
  session.board();
  assert.equal(session.open('a').roomNotice, '');
  session.startRoom('a', 'before-board');
  session.board();
  session.open('a');
  assert.equal(session.finishRoom('a', 'before-board', '拒发'), true);
  session.startRoom('a', 'before-edit');
  session.dismissRoom('a');
  assert.equal(session.finishRoom('a', 'before-edit', '拒发'), false);
  session.startRoom('a', 'fourth');
  session.compose('新直投', 'new-direct');
  assert.equal(session.finishRoom('a', 'fourth', '旧失败'), false);
  assert.equal(session.snapshot().noteStatus, 'sending');
});

test('旧话恢复到成员草稿时只显示其拒发原因，新投递仍能独立结算', () => {
  for (const type of ['sending', 'delivered', 'room']) {
    const session = createSession();
    session.open('a');
    if (type === 'room') session.startRoom('a', 'new');
    else session.compose('新话', 'new');
    if (type === 'delivered') session.result('new', 'delivered');
    session.recoveredRoom('a', '旧话拒发');
    assert.equal(session.snapshot().roomNotice, '旧话拒发');
    assert.equal(session.snapshot().noteStatus, '');
    if (type === 'sending') assert.equal(session.result('new', 'delivered').matched, true);
    if (type === 'room') assert.equal(session.finishRoom('a', 'new', ''), true);
    assert.equal(session.snapshot().roomNotice, '旧话拒发');
    assert.equal(session.snapshot().noteStatus, '');
    session.dismissRoom('a');
    assert.equal(session.snapshot().roomNotice, '');
    assert.equal(session.snapshot().noteStatus, '');
    session.compose('编辑后的话', 'next');
    session.result('next', 'delivered');
    assert.equal(session.snapshot().noteStatus, 'delivered');
  }
});
