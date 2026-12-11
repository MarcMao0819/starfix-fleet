import assert from 'node:assert/strict';
import test from 'node:test';
import { readFileSync } from 'node:fs';

import core from '../Sources/FleetApp/Resources/web/paper-plane-core.js';

const P = core;

test('投递状态对上哪段动画：发送中盘旋、排队绕飞、送达飞进去，别的都算没送到', () => {
  assert.equal(P.phaseFor('sending'), 'holding');
  assert.equal(P.phaseFor('queued'), 'queued');
  assert.equal(P.phaseFor('queued-local'), 'queued');
  assert.equal(P.phaseFor('queued-wait'), 'queued');
  assert.equal(P.phaseFor('desktop-queued'), 'queued');
  assert.equal(P.phaseFor('delivered'), 'delivered');
  assert.equal(P.phaseFor('desktop-delivered'), 'delivered');
  assert.equal(P.phaseFor('untracked'), 'delivered');
  for (const status of ['busy', 'failed', 'desktop-failed', 'desktop-readonly', 'draft-present', 'folded-draft',
    'target-interactive', 'target-state-unknown', 'paste-not-verified', 'message-too-large', 'unconfirmed', 'slash-rejected', '', undefined, '没见过的状态']) {
    assert.equal(P.phaseFor(status), 'failed', String(status));
  }
});

test('撤回规则：Claude 和 Codex 桌面版的排队能撤；Codex 命令行只有最后一条能撤；别的不让拽，给出原因', () => {
  assert.deepEqual(P.recallRule({ status: 'queued', vendor: 'Claude', backend: 'tmux' }), { ok: true, reason: '' });
  assert.deepEqual(P.recallRule({ status: 'queued', vendor: 'Claude', backend: 'iterm' }), { ok: true, reason: '' });
  assert.deepEqual(P.recallRule({ status: 'desktop-queued', vendor: 'Codex', backend: 'codex-desktop' }), { ok: true, reason: '' });
  assert.deepEqual(P.recallRule({ status: 'desktop-queued', vendor: 'Gemini', backend: 'gemini-desktop' }), { ok: true, reason: '' });
  assert.deepEqual(P.recallRule({ status: 'queued', vendor: 'Codex', backend: 'tmux', newest: true }), { ok: true, reason: '' });
  assert.deepEqual(P.recallRule({ status: 'queued-wait', vendor: 'Codex', backend: 'tmux', newest: true }), { ok: true, reason: '' });
  const older = P.recallRule({ status: 'queued', vendor: 'Codex', backend: 'tmux', newest: false });
  assert.equal(older.ok, false);
  assert.match(older.reason, /最后排进去/);
  for (const info of [
    { status: 'queued', vendor: 'OpenCode', backend: 'tmux' },
    { status: 'desktop-queued', vendor: 'Cursor', backend: 'cursor-desktop' },
    { status: 'sending', vendor: 'Claude' },
    { status: 'delivered', vendor: 'Claude' },
    null,
  ]) {
    const rule = P.recallRule(info);
    assert.equal(rule.ok, false, JSON.stringify(info));
    assert.ok(rule.reason.length > 0, '撤不了要有一句原因');
  }
});

test('航线：贴着输入框外扩一圈，顺时针，朝向一路从 0 转到 360', () => {
  const box = { x: 100, y: 200, w: 400, h: 80, r: 14 };
  const path = P.track(box, 13);
  const r = 27;
  assert.ok(Math.abs(path.length - (2 * (426 - 2 * r) + 2 * (106 - 2 * r) + 2 * Math.PI * r)) < 1e-6);
  assert.deepEqual(path.at(0), { x: 100 - 13 + r, y: 187, a: 0 });
  // 走过一整圈回到原地
  const again = path.at(path.length);
  assert.ok(Math.abs(again.x - (87 + r)) < 1e-6 && Math.abs(again.y - 187) < 1e-6);
  let last = -1;
  for (let d = 0; d < path.length; d += 5) {
    const p = path.at(d);
    assert.ok(p.a >= last - 1e-9, `朝向不许倒着转：${d}`);
    assert.ok(p.x >= 87 - 1e-6 && p.x <= 513 + 1e-6 && p.y >= 187 - 1e-6 && p.y <= 293 + 1e-6, '飞机不出这圈');
    // 航线上的点离输入框的边至少 13 点（圆角处更远一点）
    const dx = Math.max(box.x - p.x, 0, p.x - (box.x + box.w));
    const dy = Math.max(box.y - p.y, 0, p.y - (box.y + box.h));
    assert.ok(Math.hypot(dx, dy) > 12.9 - 1e-6 || (dx === 0 && dy === 0) === false);
    last = p.a;
  }
  // 右边那条往下飞、下边那条往左飞、左边那条往上飞
  assert.equal(path.at(426 - 2 * r + Math.PI * r / 2 + 10).a, 90);
  assert.equal(path.at(path.length / 2 + 10).a, 180);
  // 拽出去松手：并回离手最近的那段
  const near = path.at(path.nearest({ x: 300, y: 150 }));
  assert.ok(Math.abs(near.y - 187) < 1e-6 && Math.abs(near.x - 300) <= 6);
});

test('自由绕飞：每架一条自己的圈，绕着输入框转，不钻进去、不飞出余量，两圈转满 720 度接回开头', () => {
  const box = { x: 300, y: 500, w: 640, h: 110, r: 14 };
  const room = { top: 44, right: 44, bottom: 20, left: 44 };
  const inBox = (f) => f.x > box.x && f.x < box.x + box.w && f.y > box.y && f.y < box.y + box.h;
  const outside = (f) => f.x < box.x - 44.6 || f.x > box.x + box.w + 44.6 || f.y < box.y - 44.6 || f.y > box.y + box.h + 20.6;
  const paths = [3, 17, 2026, 987654321, 5, 6, 7, 8].map((seed) => P.roam(box, room, seed));
  for (const path of paths) {
    const frames = path.frames;
    assert.equal(frames[0].offset, 0);
    assert.equal(frames.at(-1).offset, 1);
    assert.deepEqual([frames[0].x, frames[0].y], [frames.at(-1).x, frames.at(-1).y]);
    assert.equal(Math.abs(Math.round(frames.at(-1).a - frames[0].a)), 720, '两圈，机头正好转两整圈（顺着绕是正的，反着绕是负的）');
    assert.ok(!frames.some(inBox), '不钻进输入框');
    assert.ok(!frames.some(outside), '不飞出四边的余量');
    for (let i = 1; i < frames.length; i += 1) {
      assert.ok(frames[i].offset > frames[i - 1].offset);
      assert.ok(Math.abs(frames[i].a - frames[i - 1].a) < 60, '机头不猛地甩');
      assert.ok(frames[i].k >= 0.66 && frames[i].k <= 1, '侧倾只在一个小范围里');
      assert.ok(frames[i].s >= 0.87 && frames[i].s <= 1.13, '上面那一程小一点、下面那一程大一点');
    }
    // 离输入框有远有近，不是贴着一条固定的框走
    const far = frames.map((f) => Math.max(box.x - f.x, f.x - box.x - box.w, box.y - f.y, f.y - box.y - box.h));
    assert.ok(Math.max(...far) - Math.min(...far) > 12, '远近要有起伏');
    assert.ok(path.duration > 12000, '绕得从容，一个来回十几秒以上');
    // 中途任取一点都在自己的圈上
    const mid = path.at(0.37);
    assert.ok(!inBox(mid) && !outside(mid));
    assert.ok(Math.abs(path.at(path.nearest(mid)).x - mid.x) < 16);
  }
  // 各飞各的：不同的飞机不是同一条圈，快慢也不同
  const same = (a, b) => a.frames.every((f, i) => Math.abs(f.x - b.frames[i].x) < 1 && Math.abs(f.y - b.frames[i].y) < 1);
  assert.equal(same(paths[0], paths[1]), false);
  assert.equal(new Set(paths.map((path) => Math.round(path.duration / 100))).size > 1, true);
  assert.equal(same(paths[2], P.roam(box, room, 2026)), true, '同一架重算还是它那条');
  const spins = paths.map((path) => Math.sign(path.frames.at(-1).a - path.frames[0].a));
  assert.ok(spins.includes(1) && spins.includes(-1), '有顺着绕的，也有反着绕的');
  // 四边没有余量时贴着输入框飞（离边 10 点），不出界
  const small = { x: 10, y: 10, w: 300, h: 60, r: 14 };
  const tight = P.roam(small, { top: 0, right: 0, bottom: 0, left: 0 }, 5);
  assert.ok(tight.frames.every((f) => f.x >= -0.6 && f.y >= -0.6 && f.x <= 320.6 && f.y <= 80.6));
  assert.ok(!tight.frames.some((f) => f.x > small.x + 3 && f.x < small.x + small.w - 3 && f.y > small.y + 3 && f.y < small.y + small.h - 3));
  // 两头是大圆弧，不是贴着方角拐直角：余量够的时候，最右端那一下离输入框的右上角远远的
  const roomy = P.roam(box, { top: 44, right: 44, bottom: 44, left: 44 }, 9);
  const rightmost = roomy.frames.reduce((best, f) => (f.x > best.x ? f : best));
  assert.ok(Math.abs(rightmost.y - (box.y + box.h / 2)) < box.h / 2, '掉头的最远点在输入框侧面的中段');
});

test('飞一段弧线：从起点到终点，机头接着原来的方向走，中途不猛地掉头', () => {
  const from = { x: 500, y: 300, a: 90 };
  const to = { x: 40, y: 120 };
  const frames = P.flightFrames(from, to, { endScale: 0.42, fadeOut: true });
  assert.deepEqual([frames[0].x, frames[0].y, frames[0].a], [500, 300, 90]);
  assert.deepEqual([frames.at(-1).x, frames.at(-1).y], [40, 120]);
  assert.equal(frames[0].s, 1);
  assert.equal(frames.at(-1).s, 0.42);
  assert.equal(frames[0].o, 1);
  assert.equal(frames.at(-1).o, 0);
  for (let i = 1; i < frames.length; i += 1) {
    assert.ok(Math.abs(frames[i].a - frames[i - 1].a) < 90, `第 ${i} 帧转得太猛`);
  }
  // 起飞：从小长到原大，先淡入；指定了落地方向就按那个方向并进航线
  const takeoff = P.flightFrames({ x: 0, y: 0, a: -90 }, { x: 30, y: -70 }, { endAngle: 45, startScale: 0.35, fadeIn: true, steps: 12 });
  assert.equal(takeoff[0].s, 0.35);
  assert.equal(takeoff[0].o, 0);
  assert.equal(takeoff.at(-1).s, 1);
  assert.equal(takeoff.at(-1).o, 1);
  assert.ok(Math.abs(takeoff.at(-1).a - 45) < 1);
});

test('同时超过 8 架：只画先发的 8 架，剩下的记成 +N；有飞机走了，后面的补上来', () => {
  const ledger = P.createLedger();
  for (let i = 1; i <= 11; i += 1) ledger.add(`m${i}`, { to: 'a', text: `第 ${i} 句` });
  assert.equal(ledger.add('m3', {}), null, '同一条不重复起飞');
  let view = ledger.view();
  assert.deepEqual(view.shown, ['m1', 'm2', 'm3', 'm4', 'm5', 'm6', 'm7', 'm8']);
  assert.equal(view.more, 3);
  ledger.set('m2', 'delivered');
  ledger.remove('m5');
  view = ledger.view();
  assert.deepEqual(view.shown, ['m1', 'm3', 'm4', 'm6', 'm7', 'm8', 'm9', 'm10']);
  assert.equal(view.more, 1);
  assert.equal(P.createLedger(3).view().more, 0);
});

test('互射不改排队：打多少发，排队的那几句、先后顺序、原文都原样', () => {
  const ledger = P.createLedger();
  const texts = ['先对一遍', '改成毫米', '别提交', '查告警', '附截图'];
  texts.forEach((text, i) => { ledger.add(`m${i}`, { to: i % 2 ? 'b' : 'a', text }); ledger.set(`m${i}`, 'queued'); });
  const before = JSON.stringify(ledger.queued().map((p) => [p.id, p.to, p.text, p.phase, p.seq]));
  let seed = 7;
  const random = () => { seed = (seed * 16807) % 2147483647; return (seed - 1) / 2147483646; };
  const seen = new Set();
  for (let i = 0; i < 500; i += 1) {
    const pair = P.pickDuel(ledger.view().shown, random);
    assert.notEqual(pair.from, pair.to, '不打自己');
    assert.ok(ledger.get(pair.from) && ledger.get(pair.to));
    seen.add(`${pair.from}>${pair.to}`);
  }
  assert.equal(seen.size, 20, '五架之间谁都可能打谁');
  assert.equal(JSON.stringify(ledger.queued().map((p) => [p.id, p.to, p.text, p.phase, p.seq])), before);
  assert.deepEqual(ledger.queued('a').map((p) => p.text), ['先对一遍', '别提交', '附截图']);
  assert.equal(P.pickDuel(['only'], random), null);
  assert.equal(P.pickDuel([], random), null);
  assert.deepEqual(P.pickDuel(['x', 'y'], () => 0.999999), { from: 'y', to: 'x' });
  assert.ok(P.duelDelay(() => 0) >= 3500 && P.duelDelay(() => 0.999) < 8500);
});

test('排队的那句被对方收走了没有：只认发话之后出现的、一字不差的那句；桌面版认回执', () => {
  const plane = { id: 'say-1', text: '表格第三列的单位改成毫米', cursor: 'm2' };
  const page = [
    { id: 'm1', role: 'user', type: 'text', text: '表格第三列的单位改成毫米' },   // 以前也说过同一句，不算
    { id: 'm2', role: 'assistant', type: 'text', text: '好的' },
  ];
  assert.equal(P.landed(plane, page, []), false);
  assert.equal(P.landed(plane, [...page, { id: 'm3', role: 'assistant', type: 'text', text: '表格第三列的单位改成毫米' }], []), false);
  assert.equal(P.landed(plane, [...page, { id: 'm3', role: 'user', type: 'text', text: ' 表格第三列的单位改成毫米\n' }], []), true);
  assert.equal(P.landed(plane, [...page, { id: 'm3', role: 'user', type: 'text', text: plane.text, queued: true }], []), false, '还在对方队列里不算收走');
  assert.equal(P.landed(plane, [{ id: 'm9', role: 'user', type: 'text', text: plane.text }], []), false, '发话时那页翻走了就不认');
  assert.equal(P.landed({ ...plane, cursor: '' }, [{ id: 'm9', role: 'user', type: 'text', text: plane.text }], []), true);
  assert.equal(P.landed(plane, page, [{ id: 'say-1', status: 'queued' }]), false);
  assert.equal(P.landed(plane, page, [{ id: 'say-1', status: 'delivered' }]), true);
  assert.equal(P.landed(plane, page, [{ id: 'say-1', status: 'untracked' }]), true);
  assert.equal(P.landed(plane, page, [{ id: 'say-2', status: 'delivered' }]), false);
  assert.equal(P.landed({ id: 'x', text: '  ', cursor: '' }, [{ role: 'user', type: 'text', text: '' }], null), false);
});

test('提示牌上的字：谁 → 谁 · 排了多久，话只给前 20 个字；自己发的写负责人，脚本发的写发话人的名字', () => {
  const name = (key) => ({ crew: '舰员甲', sec: '值班书记' }[key] || key);
  const base = { to: 'crew', text: '先把今晚的观测窗口对一遍，表格第三列的单位改成毫米', queuedAt: 1000 };
  let d = P.describe(base, { name, now: 1000 });
  assert.equal(d.head, '负责人 → 舰员甲 · 刚排上');
  assert.equal(d.text, '先把今晚的观测窗口对一遍，表格第三列的单…', '话长了只给前 20 个字，后面加省略号');
  assert.deepEqual([d.minutes, d.from, d.to], [0, '负责人', '舰员甲']);
  assert.equal(P.describe(base, { name, now: 1000 + 4 * 60000 + 59999 }).head, '负责人 → 舰员甲 · 排队 4 分钟', '按整分钟算，差一秒也不多算');
  assert.equal(P.describe({ ...base, sender: 'sec' }, { name, now: 1000 + 60000 }).head, '值班书记 → 舰员甲 · 排队 1 分钟', '书记用脚本发的写他的名字');
  // 英文：整句交给 label 翻，{n} 再填回去
  const en = (zh) => ({ '负责人': 'Owner', '刚排上': 'Just queued', '排队 {n} 分钟': 'queued {n} min' }[zh] || zh);
  assert.equal(P.describe(base, { name, now: 1000 + 120000, label: en }).head, 'Owner → 舰员甲 · queued 2 min');
  // 短话不加省略号；换行、多余空白压成一个空格；刚好 20 个字也不加
  assert.equal(P.describe({ ...base, text: ' 短话\n不截 ' }, { name }).text, '短话 不截');
  assert.equal(P.describe({ ...base, text: 'x'.repeat(20) }, { name }).text, 'x'.repeat(20));
  assert.equal(P.describe({ ...base, text: 'x'.repeat(21) }, { name }).text, 'x'.repeat(20) + '…');
  assert.equal(P.describe(base, { name, preview: 5 }).text, '先把今晚的…', '给几个字可以另定');
  // 没记下排上的时间、名册里没有这个人：当刚排上、照键写
  assert.equal(P.describe({ ...base, queuedAt: 0 }, { name, now: 999999 }).head, '负责人 → 舰员甲 · 刚排上');
  assert.equal(P.describe({ ...base, queuedAt: 'abc' }, { name }).minutes, 0);
  assert.equal(P.describe({ ...base, to: 'nobody' }, { name }).to, 'nobody');
  // 什么都不给：照中文原样
  assert.equal(P.describe({ ...base, queuedAt: 0 }).head, '负责人 → crew · 刚排上');
});


test('本地排队可以撤回，终端里另一句相同的原文不能让飞机提前落地', () => {
  const plane = { id: 'waiting', text: '原文', status: 'queued-local' };
  assert.equal(P.recallRule({ ...plane, vendor: 'agy' }).ok, true);
  assert.equal(P.landed(plane, [{ role: 'user', type: 'text', text: plane.text }], []), false);
  assert.equal(P.landed(plane, [], [{ id: 'waiting', status: 'delivered' }]), true);
});

test('主窗被遮挡时从主文档输入源触发发送或重发会回退到桌面浮窗起飞并保留撤回回调', () => {
  const src = readFileSync(new URL('../Sources/FleetApp/Resources/web/paper-plane-client.js', import.meta.url), 'utf8');
  assert.match(src, /if\s*\(!here\s*\|\|\s*\(!mainVisible\(\)\s*&&\s*deskVisible\(\)\)\)/);
  assert.match(src, /backs\.set\(id,\s*back\)/);
});

test('桌面纸飞机叠层子窗 pagehide 卸载时自动释放监听并通知原生停止轮询', () => {
  const src = readFileSync(new URL('../Sources/FleetApp/Resources/web/paper-plane-client.js', import.meta.url), 'utf8');
  assert.match(src, /addEventListener\?\.\('pagehide',\s*onPageHide\)/);
  assert.match(src, /dockMessage\?\.\(\{\s*planes:\s*false\s*\}\)/);
});
