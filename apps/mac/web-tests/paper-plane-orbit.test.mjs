// A queued message orbits until its delivery state settles.
// 那笔提交里带的「测试」只有 paper-plane-browser.py：仓里没有 .test.mjs 带它，test.sh 只跑 swift test，
// 等于没跑；在它自己的提交上把 paper-plane.js 的改动整笔还原、整组跑一遍也没红。
// 钉住的规矩：绕飞上限 orbitMs 只管发送中的（holding，绕够就停泊省电）；
// 排队的不设气泡位（宿主没给 queueParking）就一直绕，直到送达、失败或被追回，也不为它留省电计时器。
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';

import { makePage, rig, LONG } from './paper-plane-harness.mjs';
import { rng } from './seed-random.mjs';

const CASES = Number(process.env.PLANE_ORBIT_CASES || 300);
const FIRST_SEED = 200000;   // 失败时打印种子以便复现
const launchInfo = (r) => ({ anchor: r.anchor, from: r.sendBtn, home: r.input, to: 'crew-a', text: LONG, cursor: '' });

// 省电计时器留的余量（照 paper-plane.js 的 settle()）：到点前最后一次摆位置在 s，计时器定在 max(30, 上限 - s + 10) 毫秒后，
// 所以发送中的最晚在上限后 30 毫秒停泊；上限之前不许停；中间那 30 毫秒停不停都行。
const WAKE_MIN = 30;
test('余量的算法没变：计时器定在 max(30, 到点还差的毫秒数 + 10) 之后', () => {
  const source = readFileSync(new URL('../Sources/FleetApp/Resources/web/paper-plane.js', import.meta.url), 'utf8');
  assert.match(source, /win\.setTimeout\(settle, Math\.max\(30, wake - win\.performance\.now\(\) \+ 10\)\)/);
});

// 这一刻每架该不该停泊：只有发送中的会停，而且要绕够上限（再加余量）才停；排队的永远不停。回对不上的说明。
function mismatches(page, fleet, orbitMs) {
  const now = page.win.performance.now();
  const bad = [];
  for (const plane of fleet) {
    const el = page.plane(plane.id);
    if (!el) { bad.push(`${plane.id} 没画出来`); continue; }
    const parked = el.classList.contains('is-parked');
    const age = now - plane.since;
    const wrong = plane.queued || orbitMs === 0 || age < orbitMs ? parked : age >= orbitMs + WAKE_MIN ? !parked : false;
    if (wrong) {
      bad.push(`${plane.id}（${plane.queued ? '排队' : '发送中'}，起飞后 ${age}ms，上限 ${orbitMs}ms）${parked ? '停泊了' : '还在绕'}`);
    }
  }
  return bad;
}

async function settle(page) {
  await page.flush();
  await page.flush();
}

test('最小的例子：发送中的绕够 1 秒停泊，排队的一直绕，也不为它留省电计时器', async () => {
  const page = makePage();
  const r = rig(page, { orbitMs: 1000 });
  assert.equal(r.planes.launch('sending', launchInfo(r)), true);
  assert.equal(r.planes.launch('queued', launchInfo(r)), true);
  r.planes.status('queued', 'queued');
  await settle(page);
  const sending = page.plane('sending');
  const queued = page.plane('queued');
  assert.ok(sending && queued, '两架都画出来了');
  assert.equal(sending.classList.contains('is-parked'), false, '还没绕够：发送中的也在绕');
  assert.equal(queued.classList.contains('is-parked'), false);

  page.tick(1500);
  await settle(page);
  assert.equal(sending.classList.contains('is-parked'), true, '发送中的绕够（加余量）停泊');
  assert.equal(queued.classList.contains('is-parked'), false, '排队的没排到气泡位，绕够了也不停');
  assert.ok(r.planes.stats().running >= 1, '排队的那架还在绕');

  page.tick(60000);
  await settle(page);
  assert.equal(queued.classList.contains('is-parked'), false, '再过一分钟也不停');
  assert.equal(queued.dataset.phase, 'queued');

  // 只剩一架排队的：不该有省电计时器等它（它不会因为绕够而停）。
  r.planes.status('sending', 'delivered');
  await settle(page);
  await settle(page);
  const solo = makePage();
  const one = rig(solo, { orbitMs: 1000 });
  one.planes.launch('only-queued', launchInfo(one));
  one.planes.status('only-queued', 'queued');
  await settle(solo);
  assert.equal(one.planes.stats().timers, 0, '不为排队的留省电计时器');
  solo.tick(1500);
  await settle(solo);
  assert.equal(solo.plane('only-queued').classList.contains('is-parked'), false);
});

test(`绕飞上限只管发送中的（${CASES} 组固定种子）：排队的不设气泡位就一直绕`, async () => {
  for (let seed = FIRST_SEED; seed < FIRST_SEED + CASES; seed += 1) {
    const random = rng(seed);
    const orbitMs = random.pick([0, 120, 600, 2000]);
    const page = makePage();
    const r = rig(page, { orbitMs });
    const fleet = [];
    const check = (where) => {
      const bad = mismatches(page, fleet, orbitMs);
      assert.deepEqual(bad, [], `种子 ${seed}，${where}：${bad.join('；')}`);
    };
    const count = random.int(1, 4);
    for (let index = 0; index < count; index += 1) {
      const id = `p${index}`;
      assert.equal(r.planes.launch(id, launchInfo(r)), true);
      const isQueued = random.chance(0.6);
      if (isQueued) r.planes.status(id, 'queued');
      fleet.push({ id, queued: isQueued, since: page.win.performance.now() });
      await settle(page);
      check(`第 ${index + 1} 架起飞后`);
      if (random.chance(0.5)) page.tick(random.int(0, orbitMs * 2));
    }
    for (let step = 1; step <= 8; step += 1) {
      page.tick(random.int(0, orbitMs * 2 + 300));
      await settle(page);
      check(`走过第 ${step} 步（现在 ${page.win.performance.now()}ms）`);
    }
    for (const plane of fleet) {
      assert.equal(page.plane(plane.id).dataset.phase, plane.queued ? 'queued' : 'holding', `种子 ${seed}：${plane.id} 的状态没被动过`);
    }
  }
});
