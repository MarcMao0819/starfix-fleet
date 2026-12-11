import assert from 'node:assert/strict';
import test from 'node:test';

import motionMod from '../Sources/FleetApp/Resources/web/motion.js';

const M = motionMod.FleetMotion;

test('dockScale: 停在谁身上谁最大，隔得越远越不动，出了半径就是 1', () => {
  assert.equal(M.dockScale(0), 1.24);
  assert.equal(M.dockScale(1) > 1, true);
  assert.equal(M.dockScale(1) < M.dockScale(0), true);
  assert.equal(M.dockScale(2) < M.dockScale(1), true);
  assert.equal(M.dockScale(2.2), 1);
  assert.equal(M.dockScale(5), 1);
  assert.equal(M.dockScale(-1), 1);
  assert.equal(M.dockScale(0, { max: 1.5 }), 1.5);
  assert.equal(M.dockScale(1, { radius: 0.5 }), 1);
});

test('dockScales: 没停在人身上全是 1；停在中间时左右对称', () => {
  assert.deepEqual(M.dockScales(0, -1), []);
  assert.deepEqual(M.dockScales(3, -1), [1, 1, 1]);
  assert.deepEqual(M.dockScales(3, 1.7), [1, 1, 1]);
  const scales = M.dockScales(5, 2, { radius: 2, max: 1.3 });
  assert.equal(scales.length, 5);
  assert.equal(scales[2], 1.3);
  assert.equal(scales[1], scales[3]);
  assert.equal(scales[0], scales[4]);
  assert.equal(scales[0], 1);
  for (const v of scales) assert.ok(v >= 1 && v <= 1.3);
});

test('dockWave: 停在谁身上谁最大，隔得越远越小，出了半径就是 1', () => {
  const centers = [28, 92, 156, 220];
  assert.deepEqual(M.dockWave(centers, NaN), [1, 1, 1, 1]);
  assert.deepEqual(M.dockWave(centers, 92, { radius: 0 }), [1, 1, 1, 1]);
  assert.deepEqual(M.dockWave([], 92), []);
  const onSecond = M.dockWave(centers, 92);
  assert.equal(onSecond[1], 1.5);
  assert.equal(onSecond[0], 1.25);
  assert.equal(onSecond[2], 1.25);
  assert.equal(onSecond[3], 1);
  assert.deepEqual(M.dockWave(centers, 92, { max: 1.3 })[1], 1.3);
  // 到半径边上平着落回 1，不在那里跳一下。
  assert.equal(M.dockWave(centers, 92 + 96)[1], 1);
  assert.ok(M.dockWave(centers, 92 + 95.9)[1] < 1.001);
});

test('dockShifts: 停的那个不挪，上面的往上、下面的往下，相邻两个盒子之间始终留着原来的间距', () => {
  const size = 56;
  const gap = 8;
  const centers = [28, 92, 156, 220, 284];
  for (const pointer of [28, 60, 92, 130, 156, 220, 250, 284]) {
    const scales = M.dockWave(centers, pointer);
    const shifts = M.dockShifts(scales, size, centers, pointer);
    assert.equal(shifts.length, centers.length);
    for (let i = 0; i < centers.length - 1; i += 1) {
      const below = centers[i] + shifts[i] + (size * scales[i]) / 2;
      const above = centers[i + 1] + shifts[i + 1] - (size * scales[i + 1]) / 2;
      assert.ok(Math.abs(above - below - gap) < 0.02, `pointer ${pointer} gap ${i} = ${above - below}`);
    }
  }
  const onThird = M.dockShifts(M.dockWave(centers, 156), size, centers, 156);
  assert.equal(onThird[2], 0);
  assert.ok(onThird[0] < 0 && onThird[1] < 0);
  assert.ok(onThird[3] > 0 && onThird[4] > 0);
  assert.deepEqual(M.dockShifts([], size, [], 0), []);
  assert.deepEqual(M.dockShifts([1, 1], size, [28, 92], NaN), [0, 0]);
});

test('dockEndOverflow: 56 的头像、8 的间距、放大到 1.5，停在任何地方两头最多顶出 38 以内（列表两头留的就是 38）', () => {
  const worst = M.dockEndOverflow(6, 56, 8, { radius: 96, max: 1.5 });
  assert.ok(worst > 30 && worst <= 38, `worst ${worst}`);
  assert.equal(M.dockEndOverflow(0, 56, 8), 0);
  assert.equal(M.dockEndOverflow(3, 56, 8, { max: 1 }), 0);
});

test('spring: 从 0 起到 1 落，中间冲过头一点', () => {
  assert.equal(M.spring(0), 0);
  assert.ok(Math.abs(M.spring(1) - 1) < 0.01, `spring(1)=${M.spring(1)}`);
  let peak = 0;
  for (let i = 0; i <= 100; i += 1) peak = Math.max(peak, M.spring(i / 100));
  assert.ok(peak > 1.02, `peak ${peak}`);
  assert.ok(peak < 1.5, `peak ${peak}`);
});

test('stagger: 一个比一个晚，最多晚到上限；负数和乱值不当场炸', () => {
  assert.equal(M.stagger(0), 0);
  assert.equal(M.stagger(1), 28);
  assert.equal(M.stagger(10), 220);
  assert.equal(M.stagger(100), 220);
  assert.equal(M.stagger(2, 10, 15), 15);
  assert.equal(M.stagger(-3), 0);
});

test('groupTimeline: 同一人 300 秒内连说并成一组，隔久了或换了人就另起', () => {
  const items = [
    { id: 'a', from: '舰长', at: 1000, text: '1' },
    { id: 'b', from: '舰长', at: 1200, text: '2' },
    { id: 'c', from: '舰长', at: 1700, text: '3' },
    { id: 'd', from: '舰员甲', at: 1710, text: '4' },
    { id: 'e', from: '舰员甲', at: 1900, text: '5' },
  ];
  const groups = M.groupTimeline(items, 300);
  assert.equal(groups.length, 3);
  assert.deepEqual(groups[0].items.map((i) => i.id), ['a', 'b']);
  assert.equal(groups[0].at, 1200);
  assert.deepEqual(groups[1].items.map((i) => i.id), ['c']);
  assert.deepEqual(groups[2].items.map((i) => i.id), ['d', 'e']);
  assert.equal(groups[0].key, '舰长:a');
  assert.deepEqual(M.groupTimeline(null), []);
  assert.deepEqual(M.groupTimeline([null, { id: 'x', from: '负责人', at: 1 }]).length, 1);
});

test('scrollPlan: 本来在底下才跟着滚，否则只亮「新消息」；没新消息什么都不做', () => {
  assert.deepEqual(M.scrollPlan(true, 1), { stick: true, pill: false });
  assert.deepEqual(M.scrollPlan(false, 1), { stick: false, pill: true });
  assert.deepEqual(M.scrollPlan(true, 0), { stick: false, pill: false });
  assert.deepEqual(M.scrollPlan(false, -2), { stick: false, pill: false });
});

test('signalKeyframes: 从头像起到气泡落，三帧带 offset，终点在气泡上', () => {
  const from = { x: 40, y: 300 };
  const to = { x: 400, y: 120 };
  const frames = M.signalKeyframes(from, to);
  assert.equal(frames.length, 3);
  assert.deepEqual(frames.map((f) => f.offset), [0, 0.35, 1]);
  assert.equal(frames[0].transform, 'translate(40px, 300px) scale(.35)');
  assert.equal(frames[0].opacity, 0);
  assert.equal(frames[1].opacity, 1);
  assert.equal(frames[2].transform, 'translate(400px, 120px) scale(.5)');
  assert.equal(frames[2].opacity, 0);
  // 近距离时弧不乱飞：中点抬高不超过两点间横向距离的三成。
  const near = M.signalKeyframes({ x: 0, y: 0 }, { x: 10, y: 40 });
  assert.equal(near[1].transform, 'translate(5.5px, 1px) scale(1)');
  const far = M.signalKeyframes({ x: 0, y: 0 }, { x: 400, y: 40 });
  assert.equal(far[1].transform, 'translate(220px, -22px) scale(1)');
});

test('countUp: 先快后慢，首尾对得上', () => {
  assert.equal(M.countUp(0, 500, 10, 110), 10);
  assert.equal(M.countUp(500, 500, 10, 110), 110);
  const quarter = M.countUp(125, 500, 0, 100);
  assert.ok(quarter > 50 && quarter < 100, `quarter ${quarter}`);
  assert.equal(M.countUp(300, 0, 0, 1), 1);
});

test('sparkPoints: 点落在框里，峰值顶到上边，坏值当 0', () => {
  assert.equal(M.sparkPoints([], 100, 20), '');
  assert.equal(M.sparkPoints([1, 2], 0, 20), '');
  const pts = M.sparkPoints([0, 5, 10], 100, 20).split(' ').map((p) => p.split(',').map(Number));
  assert.deepEqual(pts[0], [0, 20]);
  assert.deepEqual(pts[1], [50, 10]);
  assert.deepEqual(pts[2], [100, 0]);
  const flat = M.sparkPoints([0, 0, 0], 60, 20).split(' ').map((p) => p.split(',').map(Number));
  assert.deepEqual(flat.map((p) => p[1]), [20, 20, 20]);
  const bad = M.sparkPoints([-1, 'x', NaN, 4], 30, 10).split(' ').map((p) => p.split(',').map(Number));
  assert.deepEqual(bad[0], [0, 10]);
  assert.deepEqual(bad[3], [30, 0]);
});

test('clamp / lerp: 纯算数', () => {
  assert.equal(M.clamp(5, 0, 3), 3);
  assert.equal(M.clamp(-5, 0, 3), 0);
  assert.equal(M.lerp(10, 20, 0.5), 15);
});
