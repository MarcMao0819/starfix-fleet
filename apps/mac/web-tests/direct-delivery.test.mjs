import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { createRequire } from 'node:module';
import test from 'node:test';
import { fileURLToPath } from 'node:url';

const require = createRequire(import.meta.url);
const source = require.resolve('../Sources/FleetApp/Resources/web/fleet.js');
const start = Date.UTC(2000, 0, 1, 0, 0, 0, 750);
const text = 'Same message';

function client(t, lang = 'en') {
  t.mock.timers.enable({ apis: ['Date'], now: start });
  delete require.cache[source];
  const { Fleet } = require(source);
  function send(id, key = 'pilot') {
    Fleet.state.pendingDeliveries.push({ id, recipientKey: key, text, status: 'sending', tsSec: Date.now() / 1000 });
  }
  const reply = (id, status = 'delivered', key = 'pilot') => Fleet.deliveryResult(id, status, null, key);
  function row(id, key = 'pilot', extra = {}) {
    return { from: '负责人', to: 'Pilot', text, ts: Math.floor(start / 1000),
      ...(id ? { deliveryId: id, recipientKey: key } : {}), ...extra };
  }
  const board = rows => {
    Fleet.receiveBoard({ chat: structuredClone(rows) });
    return Fleet.buildTimeline(Fleet.state.board, lang);
  };
  const status = rows => board(rows).map(r => r.deliveryStatus);
  return { Fleet, send, reply, row, board, status };
}

for (const lang of ['zh', 'en']) {
  test('direct receipt remains on its journal ID across six polls in ' + lang, t => {
    const { Fleet, send, reply, row, status } = client(t, lang);
    send('say-1');
    reply('say-1');
    for (let tick = 1; tick <= 6; tick++) {
      t.mock.timers.tick(3000);
      assert.deepEqual(status([row(), row('say-1')]), [undefined, 'delivered'], 'T+' + tick * 3);
      assert.equal(Fleet.state.pendingDeliveries.length, 0);
    }
  });
}

test('a pre-send row sampled before the receipt cannot retire or receive the new delivery', t => {
  const { Fleet, send, reply, row, status } = client(t);
  send('fresh');
  const old = row();
  reply('fresh');
  assert.deepEqual(status([old, old]), [undefined, undefined]);
  assert.equal(Fleet.state.pendingDeliveries.length, 1);
  assert.deepEqual(status([old, row('fresh', 'pilot', { ts: old.ts + 1 })]), [undefined, 'delivered']);
  assert.equal(Fleet.state.pendingDeliveries.length, 0);
});

test('window rollover and a late snapshot cannot transfer a receipt or revive an evicted one', t => {
  const { send, reply, row, status } = client(t);
  send('one');
  reply('one');
  assert.deepEqual(status([row('one')]), ['delivered']);
  const filler = Array.from({ length: 198 }, (_, i) => row(null, 'pilot', { text: String(i) }));
  assert.ok(status([row(), row('two'), ...filler]).every(s => s === undefined));
  assert.deepEqual(status([row(), row('one')]), [undefined, undefined]);
  reply('two');
  assert.deepEqual(status([row(), row('two')]), [undefined, 'delivered']);
  status([]);
  assert.deepEqual(status([row('two')]), [undefined]);
});

for (const firstResult of ['delivered', 'failed', 'queued', 'recalled']) {
  test('identical sends, reversed writes and native replies, first result ' + firstResult, t => {
    const { Fleet, send, reply, row, status } = client(t);
    send('one');
    send('two');
    reply('two');
    const rows = [row(), row('two'), row('one')];
    assert.deepEqual(status(rows), [undefined, 'delivered', undefined]);
    assert.deepEqual(Fleet.state.pendingDeliveries.map(p => p.id), ['one']);
    reply('one', firstResult);
    assert.deepEqual(status(rows), [undefined, 'delivered', firstResult === 'delivered' ? 'delivered' : undefined]);
  });
}

test('literal failure prefixes stay in successful text, an anonymous failure never gets the badge', t => {
  const { send, reply, row, board } = client(t);
  for (const prefix of ['（没送到）', '（没送到，排队失败）', '（没送到，对方框里有折叠草稿）']) {
    const body = prefix + text;
    send('literal');
    reply('literal');
    const items = board([row(null, 'pilot', { text: body }), row('literal', 'pilot', { text: body })]);
    assert.notEqual(items[0].deliveryStatus, 'delivered');
    assert.equal(items[1].deliveryStatus, 'delivered');
    assert.equal(items[1].text, body);
  }
});

test('only the native recipient and exact ID own a badge even after a displayed name is reused', t => {
  const { Fleet, send, reply, row, status } = client(t);
  send('renamed', 'stale');
  reply('renamed', 'delivered', 'actual');
  const rows = [row(null, 'other'), row('renamed', 'stale'), row('wrong', 'actual'), row('renamed', 'actual', { to: 'New Pilot' })];
  assert.deepEqual(status(rows), [undefined, undefined, undefined, 'delivered']);
  assert.equal(Fleet.state.pendingDeliveries.length, 0);
  assert.deepEqual(status([row('renamed', '', {}), row('renamed', 'actual', { from: 'New Pilot' })]), [undefined, undefined]);
  send('legacy');
  Fleet.deliveryResult('legacy', 'delivered');
  assert.deepEqual(status([row('legacy'), row()]), [undefined, undefined]);
});

test('board states win over a native receipt; no new success comes from a prefix or a negative callback', t => {
  const { send, reply, row, status } = client(t);
  send('owned');
  reply('owned');
  for (const state of ['pending-local', 'queued', 'recalled', 'queue-failed', 'unconfirmed', 'delivered']) {
    assert.deepEqual(status([row('owned', 'pilot', { deliveryStatus: state })]), [state]);
  }
  for (const state of ['failed', 'queued', 'recalled']) {
    send(state);
    reply(state, state);
    assert.deepEqual(status([row(state), row()]), [undefined, undefined]);
  }
});

test('没号的同文行一律不挂已送达：发送前、同秒首次出现、滚入窗口', t => {
  const { send, reply, row, status } = client(t);
  const before = row();
  before.ts -= 1;
  const rolledIn = row(); // Written in the send second, outside the first visible window.
  assert.deepEqual(status([before]), [undefined]);
  send('confirmed');
  reply('confirmed');
  const sameSecond = row();
  const confirmed = row('confirmed');
  assert.deepEqual(status([before, sameSecond, confirmed]), [undefined, undefined, 'delivered']);
  const window = Array.from({ length: 199 }, (_, i) => row(null, 'pilot', { text: String(i), ts: rolledIn.ts + i + 1 }));
  assert.deepEqual(status([rolledIn, ...window]), Array(200).fill(undefined));
});

test('Codex＋tmux 旧排队气泡按号结算：无编号原生代取后退出窗口也不重现', async t => {
  const { Fleet, send, row, status } = client(t);
  const requests = [];
  const previousWindow = Object.getOwnPropertyDescriptor(globalThis, 'window');
  Object.defineProperty(globalThis, 'window', { configurable: true,
    value: { webkit: { messageHandlers: { fleet: { postMessage: msg => requests.push(msg) } } } } });
  t.after(() => {
    if (previousWindow) Object.defineProperty(globalThis, 'window', previousWindow);
    else delete globalThis.window;
  });
  const url = '/fallback.json';
  Fleet.state.boardUrl = url;
  t.mock.method(globalThis, 'fetch', async () => { throw new Error('use native board'); });
  Fleet.refreshBoard();
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(requests, [{ type: 'fetchBoard', url }]);

  send('codex');
  Fleet.deliveryResult('codex', 'queued-wait');
  status([row('other-id'), row('codex', 'other-member')]);
  assert.deepEqual(Fleet.state.pendingDeliveries.map(p => [p.id, p.status]), [['codex', 'queued-wait']]);
  for (const state of ['queued', 'delivered']) {
    // status() calls the native fallback entry Fleet.receiveBoard(data) without a sequence number.
    assert.deepEqual(status([row('codex', 'pilot', { deliveryStatus: state })]), [state]);
    assert.equal(Fleet.state.pendingDeliveries.length, 0);
  }
  assert.deepEqual(status(Array.from({ length: 200 }, () => row())), Array(200).fill(undefined));
  assert.equal(Fleet.state.pendingDeliveries.length, 0);
});

test('页面重拉多轮和滚动 200 行后，已送达不串给同文异号行或无号行', async t => {
  const { Fleet, send, reply, row } = client(t);
  Fleet.state.boardUrl = '/board.json';
  let chat;
  t.mock.method(globalThis, 'fetch', async () => ({ ok: true, json: async () => ({ chat: structuredClone(chat) }) }));
  async function reload(rows) {
    chat = rows;
    Fleet.refreshBoard();
    await new Promise(resolve => setImmediate(resolve));
    return Fleet.buildTimeline(Fleet.state.board).filter(item => item.text === text)
      .map(item => [item.deliveryId, item.deliveryStatus]);
  }
  const original = row('original'), other = row('other'), anonymous = row();
  send('original');
  reply('original');
  const expected = [['original', 'delivered'], ['other', undefined], [undefined, undefined]];
  for (let poll = 0; poll < 6; poll++) {
    t.mock.timers.tick(3000);
    assert.deepEqual(await reload([original, other, anonymous]), expected);
  }
  const filler = Array.from({ length: 200 }, (_, i) => row(null, 'pilot', { text: 'next ' + i }));
  assert.deepEqual(await reload([original, other, anonymous, ...filler.slice(0, 197)]), expected);
  assert.deepEqual(await reload([other, anonymous, ...filler.slice(0, 198)]), expected.slice(1));
  assert.deepEqual(await reload(filler), []);
  assert.deepEqual(await reload([other, anonymous]), [['other', undefined], [undefined, undefined]]);
});

test('a new board address starts without previous receipts', t => {
  const { Fleet, send, reply, row, status } = client(t);
  t.mock.method(globalThis, 'fetch', () => new Promise(() => {}));
  Fleet.setBoard('/first.json');
  t.after(() => Fleet.setBoard(''));
  send('owned');
  reply('owned');
  assert.deepEqual(status([row('owned')]), ['delivered']);
  Fleet.setBoard('/second.json');
  assert.deepEqual(status([row('owned')]), [undefined]);
  Fleet.setBoard('/first.json');
  assert.deepEqual(status([row('owned')]), [undefined]);
});

test('a native reply arriving after the row settles the existing bubble before it rolls out', t => {
  const { Fleet, send, reply, row, status } = client(t);
  send('late');
  assert.deepEqual(status([row('late')]), [undefined]);
  reply('late');
  assert.equal(Fleet.buildTimeline(Fleet.state.board)[0].deliveryStatus, 'delivered');
  assert.equal(Fleet.state.pendingDeliveries.length, 0);
  assert.deepEqual(status([row()]), [undefined]);
  assert.deepEqual(status([row('late')]), [undefined]);
});

test('withheld fetches cannot lend delivery to an earlier same-second row', async t => {
  const { Fleet, send, reply, row } = client(t);
  const replies = [];
  t.mock.method(globalThis, 'fetch', () => new Promise(resolve => replies.push(resolve)));
  Fleet.state.boardUrl = '/board.json';
  const poll = () => Fleet.refreshBoard();
  const release = async (index, chat) => {
    replies[index]({ ok: true, json: async () => ({ chat }) });
    await new Promise(resolve => setImmediate(resolve));
    return Fleet.buildTimeline(Fleet.state.board).map(r => r.deliveryStatus);
  };
  const old = row();
  const actual = row('fresh', 'pilot', { ts: old.ts + 1 });
  poll();
  send('fresh');
  poll(); // sampled only the pre-send row before native confirmation
  reply('fresh');
  assert.deepEqual(await release(1, [old]), [undefined]);
  poll();
  assert.deepEqual(await release(2, [old, actual]), [undefined, 'delivered']);
  assert.deepEqual(await release(0, [old]), [undefined]);
  // A separate send: both rows are new to the page in the same response.
  send('together');
  reply('together');
  poll();
  assert.deepEqual(await release(3, [old, row('together', 'pilot', { ts: old.ts + 1 })]), [undefined, 'delivered']);
});

test('a snapshot without chat drops receipts for rows that left view', t => {
  const { Fleet, send, reply, row, status } = client(t);
  send('gone');
  reply('gone');
  assert.deepEqual(status([row('gone')]), ['delivered']);
  Fleet.receiveBoard({ members: [] });
  assert.deepEqual(status([row('gone')]), [undefined]);
});

test('timeline copies stage fields and leaves old rows unchanged', t => {
  const { row, board } = client(t);
  const items = board([
    row('old'),
    row('new', 'pilot', { deliveryStatus: 'delivered', deliveryStage: 'written', deliveryEvidence: 'transcript' }),
    row('screen', 'pilot', { deliveryStatus: 'delivered', deliveryStage: 'delivered', deliveryEvidence: 'screen' }),
    row('wait', 'pilot', { deliveryStatus: 'queued', deliveryStage: 'queued', deliveryQueue: 'cli', deliveryEvidence: 'desktop' }),
  ]);
  assert.equal(items[0].deliveryStage, undefined);
  assert.equal(items[0].deliveryEvidence, undefined);
  assert.equal(items[0].deliveryQueue, undefined);
  assert.equal(items[1].deliveryStatus, 'delivered');
  assert.equal(items[1].deliveryStage, 'written');
  assert.equal(items[1].deliveryEvidence, 'transcript');
  assert.equal(items[1].deliveryQueue, undefined);
  assert.equal(items[2].deliveryEvidence, 'screen');
  assert.equal(items[3].deliveryStage, 'queued');
  assert.equal(items[3].deliveryQueue, 'cli');
  assert.equal(items[3].deliveryEvidence, 'desktop');
});

test('only explicit owner rows use the native receipt and their supplied board state wins', t => {
  const { Fleet, send, reply, row, status } = client(t);
  send('verified');
  reply('verified');
  const marked = row('verified', 'pilot', { deliveryStatus: 'recalled' });
  const withoutSender = row('verified');
  delete withoutSender.from;
  assert.deepEqual(status([marked, withoutSender]), ['recalled', undefined]);
  const oldFailure = new Set([Fleet.deliveryKey('pilot', 'verified')]);
  assert.equal(Fleet.buildTimeline(Fleet.state.board, 'en', oldFailure)[0].deliveryStatus, 'recalled');
});

test('reopening the client displays projected direct delivery history in both languages', () => {
  const script = fileURLToPath(new URL('./delivery-reopen-browser.py', import.meta.url));
  execFileSync('python3', [script], { timeout: 45000 });
});

test('看板队列覆写为失败、撤回或不再跟踪时丢弃旧阶段字段', t => {
  const { Fleet, row } = client(t);
  const failed = new Set([Fleet.deliveryKey('pilot', 'q-fail')]);
  for (const status of ['pending-local', 'queue-failed', 'failed', 'recalled', 'untracked']) {
    const board = { chat: [row('q-fail', 'pilot', { deliveryStatus: status, deliveryStage: 'queued',
      deliveryQueue: 'deferred', deliveryEvidence: 'transcript' })] };
    const [item] = Fleet.buildTimeline(board, 'zh', status === 'pending-local' ? failed : undefined);
    assert.equal(item.deliveryStatus, status === 'pending-local' ? 'queue-failed' : status);
    for (const field of ['deliveryStage', 'deliveryEvidence', 'deliveryQueue']) assert.equal(field in item, false);
  }
});
