// orbitMs 只管发送中的飞机（holding，绕够就停泊省电）。
// 排队的用同一个图标停住，即使宿主没给气泡旁的停车位。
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

// 排队的在飞完起飞动画后就停住。发送中的按原来的上限和余量检查。
function mismatches(page, fleet, orbitMs) {
  const now = page.win.performance.now();
  const bad = [];
  for (const plane of fleet) {
    const el = page.plane(plane.id);
    if (!el) { bad.push(`${plane.id} 没画出来`); continue; }
    const parked = el.classList.contains('is-parked');
    const age = now - plane.since;
    const wrong = plane.queued ? !parked
      : orbitMs === 0 || age < orbitMs ? parked
      : age >= orbitMs + WAKE_MIN && !parked;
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

test('排队停泊后保留独立点击位置，窄输入框换行也不重叠', async () => {
  for (const width of [400, 140]) {
    const page = makePage();
    const r = rig(page);
    const anchor = page.doc.createElement('div', { left: 30, top: 600, width, height: 60 });
    page.doc.body.appendChild(anchor);
    const points = [];
    for (let i = 0; i < 8; i++) {
      const id = 'waiting-' + i;
      assert.equal(r.planes.launch(id, { ...launchInfo(r), anchor }), true);
      r.planes.status(id, 'queued');
      await settle(page);
      const el = page.plane(id);
      assert.equal(el.classList.contains('is-parked'), true);
      const point = page.spot(el);
      assert.ok(point.x >= 30 && point.x <= 30 + width);
      for (const other of points) assert.ok(Math.hypot(point.x - other.x, point.y - other.y) > 44);
      points.push(point);
    }
    assert.equal(r.planes.stats().running, 0);
  }
});

test('发送中的绕够 1 秒停泊，排队的一落位便停住且没有省电计时器', async () => {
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
  assert.equal(queued.classList.contains('is-parked'), true);
  assert.equal(queued.children[0].children[0].className, 'pp-glyph');

  page.tick(1500);
  await settle(page);
  assert.equal(sending.classList.contains('is-parked'), true, '发送中的绕够（加余量）停泊');
  assert.equal(queued.classList.contains('is-parked'), true, '没有气泡位，排队图标也停住');
  assert.equal(r.planes.stats().running, 0, '两架都已停住');

  page.tick(60000);
  await settle(page);
  assert.equal(page.plane('queued'), queued, '仍是原来的图标');
  assert.equal(queued.classList.contains('is-parked'), true, '再过一分钟仍停住');
  assert.equal(queued.dataset.phase, 'queued');

  // 只剩一架排队的：它已经停住，不需要省电计时器。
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
  assert.equal(solo.plane('only-queued').classList.contains('is-parked'), true);
  assert.equal(one.planes.stats().running, 0);
});

test(`绕飞上限只管发送中的（${CASES} 组固定种子）：排队的即使没有气泡位也停住`, async () => {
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
