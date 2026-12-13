// 用固定种子验证聊天室隔离及送达标记的持久性。
// 真前端（vm 里真的 owner-room.js 等）+ 真后端（owner-room-board-fixture.py 起的 server.Handler）。
import assert from 'node:assert/strict';
import {rmSync, statSync, writeFileSync} from 'node:fs';
import {join} from 'node:path';
import {after, before, test} from 'node:test';
import {FAILURES, RECEIPT_FAILURES, World, oracle, serialize, stamp} from './owner-room-world.mjs';
import {mountRoom, rng, startBoard} from './owner-room-harness.mjs';

const CASES = Number(process.env.OWNER_ROOM_PROPS_CASES || 500);
const SEED = 12050000;
const dirs = [];
let board;

before(async () => { board = await startBoard(); });
after(() => {
  board?.stop();
  for (const dir of dirs.splice(0)) rmSync(dir, {recursive: true, force: true});
});

const brief = rows => rows.map(row => `${row.direction === 'out' ? 'owner' : 'member'}:${row.id}:${row.text}:${row.delivery}`).join(' | ');
const diff = (expected, rendered) => `expected [${brief(expected.map(row => ({...row, direction: row.from === 'owner' ? 'out' : 'in'})))}] got [${brief(rendered)}]`;
const readSize = path => statSync(path).size;
const writeQueue = (world, row) => writeFileSync(join(world.dir, '.send-queue', row.id + '.json'), JSON.stringify(row));

function failure(seed, label, detail) {
  return new Error(`seed=${seed} ${label}\n${detail}`);
}

// ─── A. 两室隔离 ────────────────────────────────────────────────────────────
async function isolationCase(seed, stepLimit = Infinity) {
  const random = rng(seed);
  const world = new World(random, {count: 0, queue: [], file: ''});
  await world.open(board);
  dirs.push(world.dir);
  const storage = new Map();
  let h = mountRoom({board, storage});
  const typed = new Map();
  let current = null;
  const trace = [];
  const steps = Math.min(random.int(6, 14), stepLimit);
  const snapshot = step => ({roster: world.roster, trace: [...trace, step], lines: world.lines.length});
  const invariants = (label, expected) => {
    const rendered = h.rendered();
    const ids = new Set();
    for (const row of rendered) {
      assert.ok(!ids.has(row.id), failure(seed, `${label}: 同一行出现两条气泡`, JSON.stringify(snapshot(label)) + '\n' + brief(rendered)));
      ids.add(row.id);
      const want = expected.find(item => item.id === row.id);
      assert.ok(want, failure(seed, `${label}: 成员 ${current} 的聊天室里出现了不属于该成员的行`, JSON.stringify(snapshot(label)) + '\n' + diff(expected, rendered)));
      assert.equal(row.text, want.text, failure(seed, `${label}: 正文不对`, JSON.stringify(snapshot(label))));
      assert.equal(row.delivery, want.delivery, failure(seed, `${label}: 送达标记不对`, JSON.stringify(snapshot(label)) + `\n${row.id}: expected ${want.delivery} got ${row.delivery}`));
    }
    for (let i = 1; i < rendered.length; i += 1) {
      assert.ok(rendered[i - 1].seq < rendered[i].seq, failure(seed, `${label}: 气泡顺序乱了`, JSON.stringify(snapshot(label)) + '\n' + brief(rendered)));
    }
  };
  try {
    for (let index = 0; index < steps; index += 1) {
      const kind = random.pick(['append', 'append', 'switch', 'switch', 'switch', 'rename', 'lang', 'reset', 'overlap', 'refresh', 'tabs', 'crew', 'poll']);
      trace.push(kind);
      if (kind === 'append') {
        world.write(world.take(random.int(0, 6)));
        if (random.chance(0.5)) world.write(world.flushPartial());
      } else if (kind === 'switch' && world.enabled().length) {
        const previous = current;
        if (current) {
          if (random.chance(0.6)) { const text = `草稿-${current}-${index}`; typed.set(current, text); h.type(text); }
          if (random.chance(0.6)) h.log().scrollTop = random.int(0, 400);
        }
        current = random.pick(world.enabled()).key;
        h.room.sync(world.members().find(member => member.key === current), h.host);
        await h.settle();
        assert.equal(h.box().value, typed.get(current) || '', failure(seed, `switch→${current}: 草稿串了`, JSON.stringify(snapshot(kind))));
        if (current !== previous) {
  // Switching rooms scrolls to the newest message.
          const most = Math.max(0, h.log().scrollHeight - h.log().clientHeight);
          assert.equal(h.log().scrollTop, most, failure(seed, `switch→${current}: 切回房间未滚到最底`, JSON.stringify(snapshot(kind)) + ` now=${h.log().scrollTop}/${most}`));
        }
      } else if (kind === 'rename') {
        world.rename();
      } else if (kind === 'lang') {
        h.F.state.lang = h.F.state.lang === 'zh' ? 'en' : 'zh';
        if (current) h.room.sync(world.members().find(member => member.key === current), h.host);
      } else if (kind === 'reset') {
        world.settlePartial();
        world.reset();
        // 文件被换过，前端要等下一轮回包才知道整页重画；这一步一定轮询。
        await h.tick();
      } else if (kind === 'overlap') {
        h.overlap(random.int(1, 4));
      } else if (kind === 'refresh') {
        // 整页刷新：草稿和滚动位置只活在内存里，刷新就不留了（现有行为），从这一步重新记。
        h.dispose();
        h = mountRoom({board, storage});
        typed.clear();
        if (current) h.room.sync(world.members().find(member => member.key === current), h.host);
      } else if (kind === 'tabs' && current && world.enabled().some(member => member.key === current)) {
        const tabs = h.host.all('owner-room-tabs')[0];
        const [conversation, room] = tabs.children;
        conversation.click();
        h.room.sync(world.members().find(member => member.key === current), h.host);
        assert.equal(h.room.open, false, failure(seed, 'tabs: 点了「对话」聊天室还开着', JSON.stringify(snapshot(kind))));
        room.click();
        h.room.sync(world.members().find(member => member.key === current), h.host);
        assert.equal(h.room.open, true, failure(seed, 'tabs: 点了「聊天室」没开', JSON.stringify(snapshot(kind))));
      } else if (kind === 'crew') {
        const crew = world.members().find(member => !member.capabilities.length);
        if (crew) {
          h.room.sync(crew, h.host);
          assert.equal(h.room.open, false, failure(seed, 'crew: 没聊天室资格的成员开了聊天室', JSON.stringify(snapshot(kind))));
          if (current) h.room.sync(world.members().find(member => member.key === current), h.host);
        }
      }
      if (random.chance(0.6)) await h.tick();
      await h.settle();
      if (!current || !h.room.open) continue;
      const expected = oracle(world, current);
      invariants(kind, expected);
      // 追上了看板（最后一次回包的 rev 等于文件大小）就必须一行不多一行不少。
      const last = [...h.requestLog].reverse().find(entry => entry.key === current);
      if (last && last.rev === readSize(world.journal)) {
        assert.equal(brief(h.rendered()), brief(expected.map(row => ({...row, direction: row.from === 'owner' ? 'out' : 'in'}))),
          failure(seed, `${kind}: 成员 ${current} 的聊天室行数不对（rev 已追平）`, JSON.stringify(snapshot(kind)) + '\n' + diff(expected, h.rendered())));
      }
    }
  } finally {
    h.dispose();
  }
}

// ─── B. 送达标记不消失 ──────────────────────────────────────────────────────
function plan(random, kind) {
  const shuffle = events => random.shuffle(events);
  switch (kind) {
    case 'direct': return shuffle([['journal', 'delivered'], ['queue', 'delivered'], ['receipt', 'delivered']]);
    case 'target': return [...shuffle([['queue', 'queued'], ['journal', 'queued'], ['receipt', 'queued']]), ['queue', 'delivered']];
    case 'local': return [...shuffle([['queue', 'deferred'], ['journal', 'queued'], ['receipt', 'queued']]), ['queue', 'submitting'], ['queue', 'queued'], ['queue', random.pick(['delivered', 'failed'])]];
    case 'fail': return shuffle([['journal', 'failed'], ['receipt', random.pick(RECEIPT_FAILURES)], ...random.chance(0.5) ? [['queue', 'failed']] : []]);
    case 'unconfirmed': return [['journal', 'unconfirmed'], ['receipt', 'unconfirmed'], ['queue', 'unconfirmed'], ['queue', random.pick(['delivered', 'recalled'])]];
    case 'codex': return [...shuffle([['queue', 'queued'], ['journal', 'queued'], ['receipt', 'queued-wait']]), ['queue', 'delivered']];
    case 'disabled': return [['receipt', 'owner-room-disabled']];
    default: return [['receipt', 'message-too-large']];
  }
}

async function deliveryCase(seed, stepLimit = Infinity) {
  const random = rng(seed);
  const world = new World(random, {count: 0, queue: [], file: ''});
  await world.open(board);
  dirs.push(world.dir);
  const storage = new Map();
  let h = mountRoom({board, storage});
  const members = world.enabled();
  let current = random.pick(members).key;
  const member = () => world.members().find(row => row.key === current);
  h.room.sync(member(), h.host);
  await h.settle();
  await h.tick();
  const seen = new Map();
  const messages = [];
  const trace = [];
  const snapshot = label => JSON.stringify({trace: [...trace, label], messages: messages.map(message => ({id: message.id, key: message.key, kind: message.kind, at: message.at, events: message.events.length}))});
  const observe = label => {
    const rendered = h.rendered();
    const counts = new Map();
    for (const row of rendered) counts.set(row.id, (counts.get(row.id) || 0) + 1);
    for (const [id, count] of counts) {
      assert.equal(count, 1, failure(seed, `${label}: 同一投递号 ${id} 出现 ${count} 条气泡`, snapshot(label)));
    }
    for (const row of rendered) {
      const state = seen.get(row.id) || {delivered: false, failed: false, key: current};
      if (state.delivered) {
        assert.equal(row.delivery, 'delivered', failure(seed, `${label}: 已显示「送达」的 ${row.id} 变成了 ${row.delivery}`, snapshot(label) + '\n' + brief(rendered)));
      }
      if (state.failed) {
        assert.ok(FAILURES.has(row.delivery), failure(seed, `${label}: 已显示失败的 ${row.id} 变成了 ${row.delivery}`, snapshot(label) + '\n' + brief(rendered)));
      }
      if (row.delivery === 'delivered') state.delivered = true;
      if (FAILURES.has(row.delivery)) state.failed = true;
      seen.set(row.id, state);
    }
    // 只有最后一次回包的 rev 等于文件大小，才算前端追平了看板；没追平时不比多少。
    const last = [...h.requestLog].reverse().find(entry => entry.key === current && entry.status === 200);
    if (!last || last.rev !== readSize(world.journal)) return;
    const expected = oracle(world, current).slice(-200);
    for (const [id, state] of seen) {
      if (state.key !== current || state.removed || rendered.some(row => row.id === id)) continue;
      if (expected.some(row => row.id === id)) {
        throw failure(seed, `${label}: 看板里还有 ${id}，气泡却没了`, snapshot(label) + '\n' + brief(rendered));
      }
    }
    for (const row of expected) {
      assert.ok(rendered.some(item => item.id === row.id), failure(seed, `${label}: 看板里有 ${row.id}，聊天室里没画`, snapshot(label) + '\n' + brief(rendered)));
    }
  };
  try {
    observe('start');
    const steps = Math.min(random.int(8, 18), stepLimit);
    for (let index = 0; index < steps; index += 1) {
      const kind = random.pick(['send', 'send', 'event', 'event', 'event', 'poll', 'switch', 'refresh', 'lang', 'append', 'overlap']);
      trace.push(kind);
      if (kind === 'send') {
        const text = `话-${index}`;
        h.type(text);
        h.sendButton().click();
        const sent = h.sent.at(-1);
        assert.equal(sent?.type, 'say', failure(seed, 'send: 没发出', snapshot(kind)));
        assert.equal(h.box().value, '', failure(seed, 'send: 发出后输入框没清', snapshot(kind)));
        const life = random.pick(['direct', 'target', 'local', 'fail', 'unconfirmed', 'codex', 'disabled', 'large']);
        messages.push({id: sent.id, key: current, text, kind: life, events: plan(random, life), at: index});
        if (life === 'disabled') seen.set(sent.id, {delivered: false, failed: false, key: current, removed: true});
      } else if (kind === 'event') {
        const open = messages.filter(message => message.events.length);
        if (open.length) {
          const message = random.pick(open);
          const [event, value] = message.events.shift();
          const key = message.key;
          if (event === 'journal') {
            world.write(serialize({row: {ts: stamp(random), room: true, recipientKey: key, from: '负责人', deliveryId: message.id,
              to: world.roster[key].name, text: message.text, deliveryState: value}}));
          } else if (event === 'queue') {
            const row = {id: message.id, status: value, recipientKey: key, text: message.text, ts: index};
            if (random.chance(0.3)) { delete row.recipientKey; row.local = true; row.target = key; row.backend = 'tmux'; }
            writeQueue(world, row);
          } else {
            h.room.receipt(message.id, value);
          }
        }
      } else if (kind === 'poll') {
        for (let i = 0; i < random.int(1, 3); i += 1) await h.tick();
      } else if (kind === 'switch' && members.length > 1) {
        current = random.pick(members).key;
        h.room.sync(member(), h.host);
      } else if (kind === 'refresh') {
        h.dispose();
        h = mountRoom({board, storage});
        h.room.sync(member(), h.host);
      } else if (kind === 'lang') {
        h.F.state.lang = h.F.state.lang === 'zh' ? 'en' : 'zh';
        h.room.sync(member(), h.host);
      } else if (kind === 'append') {
        world.write(world.take(random.int(1, 3)));
        if (world.partial && random.chance(0.5)) world.write(world.flushPartial());
      } else if (kind === 'overlap') {
        h.overlap(3);
      }
      await h.settle();
      if (random.chance(0.7)) await h.tick();
      observe(kind);
    }
  } finally {
    h.dispose();
  }
}

// 找最短会失败的步骤前缀，作为最小反例。
async function shrink(seed, runner) {
  let low = 1, high = 64, hit = null;
  while (low <= high) {
    const mid = (low + high) >> 1;
    try { await runner(seed, mid); low = mid + 1; } catch (error) { hit = {steps: mid, message: error.message}; high = mid - 1; }
  }
  return hit;
}

test(`A 两室隔离：${CASES} 组随机名册、改名重名、老行、键对不上的行、乱序、翻页重叠，成员 K 的聊天室只显示属于该成员的来信和回复`, async () => {
  const failures = [];
  for (let index = 0; index < CASES; index += 1) {
    const seed = SEED + index;
    try { await isolationCase(seed); } catch (error) {
      const minimal = await shrink(seed, (s, limit) => isolationCase(s, limit));
      failures.push(error.message + (minimal ? `\n最小反例：前 ${minimal.steps} 步即可复现` : ''));
      if (failures.length >= 3) break;
    }
  }
  assert.deepEqual(failures, [], `A 性质失败 ${failures.length} 组：\n${failures.join('\n\n')}`);
});

test(`B 送达标记不消失：${CASES} 组发出→排队→送达/失败→轮询→切室→刷新→换语言→新行交错，已显示「送达」的不回退，失败不被盖，同号一条气泡`, async () => {
  const failures = [];
  for (let index = 0; index < CASES; index += 1) {
    const seed = SEED + index;
    try { await deliveryCase(seed); } catch (error) {
      const minimal = await shrink(seed, (s, limit) => deliveryCase(s, limit));
      failures.push(error.message + (minimal ? `\n最小反例：前 ${minimal.steps} 步即可复现` : ''));
      if (failures.length >= 3) break;
    }
  }
  assert.deepEqual(failures, [], `B 性质失败 ${failures.length} 组：\n${failures.join('\n\n')}`);
});

test('夹具 tick：同一拍里前一个超时 clearTimeout 掉的后一个超时不再执行', async () => {
  const h = mountRoom({board, storage: new Map()});
  try {
    let aRuns = 0, bRuns = 0;
    const idA = 1001, idB = 1002;
    h.timeouts.set(idA, {ms: 100, fn: () => { aRuns += 1; h.timeouts.delete(idB); }});
    h.timeouts.set(idB, {ms: 100, fn: () => { bRuns += 1; }});
    await h.tick(100);
    assert.equal(aRuns, 1);
    assert.equal(bRuns, 0);
  } finally {
    h.dispose();
  }
});

test('夹具 tick：同一周期里前一个周期定时器 clearInterval 掉的后一个不再执行', async () => {
  const h = mountRoom({board, storage: new Map()});
  try {
    let cRuns = 0, dRuns = 0;
    const idC = 2001, idD = 2002;
    h.timers.set(idC, {ms: 500, fn: () => { cRuns += 1; h.timers.delete(idD); }});
    h.timers.set(idD, {ms: 500, fn: () => { dRuns += 1; }});
    await h.tick(500);
    assert.equal(cRuns, 1);
    assert.equal(dRuns, 0);
    await h.tick(500);
    assert.equal(cRuns, 2);
    assert.equal(dRuns, 0);
  } finally {
    h.dispose();
  }
});
