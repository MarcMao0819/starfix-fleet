import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import test from 'node:test';

import { Fleet } from '../Sources/FleetApp/Resources/web/fleet.js';
import paperPlane from '../Sources/FleetApp/Resources/web/paper-plane.js';
import { makePage, LONG, NAMES, TEXT, rig, queued } from './paper-plane-harness.mjs';

const require = createRequire(import.meta.url);
const memberChat = require('../Sources/FleetApp/Resources/web/member-chat.js');

const { create } = paperPlane;

test('停在排队飞机上出一张牌：谁 → 谁 · 刚排上 / 话的前 20 个字 / 在对方输入框排队，可撤回［撤回］', async () => {
  const page = makePage();
  const r = rig(page, { now: () => 0 });
  const el = await queued(r, page, 'q-1');
  el.fire('pointerenter');
  const card = page.tip();
  assert.ok(card, '有提示牌');
  assert.equal(card.classList.contains('is-card'), true, '是牌不是一句胶囊');
  assert.equal(card.hidden, false);
  const [head, body, foot] = card.children;
  assert.equal(head.textContent, `${TEXT}刚排上`);
  assert.equal(body.textContent, '先把今晚的观测窗口对一遍，表格第三列的单…');
  assert.deepEqual(foot.children.map((node) => node.textContent), ['在对方输入框排队，可撤回', '撤回']);
  assert.equal(foot.children[1].type, 'button');
  assert.equal(r.planes.stats().running, 0, '指着的时候飞机悬停不飞');
  assert.equal(r.planes.stats().planes, 1, '排队的不设绕飞上限，一直在名册里');
  // 牌摆在飞机旁边，没出窗口
  const at = page.spot(el);
  assert.ok(at && Math.abs(parseFloat(card.style.left) - (at.x + 16)) < 0.01 && Math.abs(parseFloat(card.style.top) - (at.y + 18)) < 0.01);
  page.tick(60000);
  assert.equal(page.tip().hidden, false, '牌自己不会收，直到鼠标离开');
});

test('排了多久按整分钟算；书记用脚本发的话写他的名字', async () => {
  let now = 5000;
  const page = makePage();
  const r = rig(page, { now: () => now });
  const mine = await queued(r, page, 'q-1');
  mine.fire('pointerenter');
  assert.equal(page.tip().children[0].textContent, `${TEXT}刚排上`);
  mine.fire('pointerleave');
  page.tick(400);
  assert.equal(page.tip().hidden, true);
  now += 90000;
  mine.fire('pointerenter');
  assert.equal(page.tip().children[0].textContent, `${TEXT}排队 1 分钟`);
  mine.fire('pointerleave');
  page.tick(400);
  const script = await queued(r, page, 'q-2', '表格第三列的单位改成毫米', { sender: 'sec' });
  script.fire('pointerenter');
  const [head, body] = page.tip().children;
  assert.equal(head.textContent, '值班书记 → 舰员甲 · 刚排上');
  assert.equal(body.textContent, '表格第三列的单位改成毫米', '短话不加省略号');
});

test('鼠标离开飞机：牌留 400 毫秒给人挪上去，这会儿飞机不飞；挪上去就留着，挪走才收', async () => {
  const page = makePage();
  const r = rig(page);
  const el = await queued(r, page, 'q-1');
  el.fire('pointerenter');
  el.fire('pointerleave');
  assert.equal(page.tip().hidden, false, '刚离开时牌还在');
  assert.equal(r.planes.stats().running, 0, '牌还亮着，飞机不飞');
  page.tick(399);
  assert.equal(page.tip().hidden, false);
  page.tick(1);
  assert.equal(page.tip().hidden, true, '到点没挪上去就收');
  assert.equal(r.planes.stats().running, 0, '收了牌飞机仍停着');

  el.fire('pointerenter');
  el.fire('pointerleave');
  page.tip().fire('pointerenter');
  page.tick(5000);
  assert.equal(page.tip().hidden, false, '挪到牌上就留着');
  assert.equal(r.planes.stats().running, 0);
  page.tip().fire('pointerleave');
  assert.equal(page.tip().hidden, true, '从牌上挪走就收');
  assert.equal(r.planes.stats().running, 0);
  assert.equal(r.planes.stats().timers, 0, '不留计时器');
});

test('near()：鼠标在牌上、或者在飞机到牌那一段上，都算凑在飞机边——浮窗那层靠它接鼠标；收了牌就不算', async () => {
  const page = makePage();
  const r = rig(page);
  const el = await queued(r, page, 'q-1');
  el.fire('pointerenter');
  const card = page.tip();
  const at = page.spot(el);
  // 牌在飞机右下 (16, 18)，宽 200 高 72：牌里离飞机最远的地方
  assert.equal(r.planes.near({ x: at.x + 150, y: at.y + 60 }), true, '牌上算');
  assert.equal(r.planes.near({ x: at.x + 150, y: at.y + 120 }), false, '牌外面不算');
  // 牌被窗口边挤开、离飞机远远的：从飞机到牌那一段路（宽 3 点）算，旁边的空白不算
  card.style.left = '8px';
  card.style.top = '8px';
  const corner = { x: 208, y: 80 };
  const mid = { x: (at.x + corner.x) / 2, y: (at.y + corner.y) / 2 };
  assert.ok(Math.hypot(mid.x - at.x, mid.y - at.y) > 24, '这一点够不着飞机，只能靠那一段路');
  assert.equal(r.planes.near(mid), true, '飞机到牌那一段算');
  assert.equal(r.planes.near({ x: mid.x + 12, y: mid.y }), false, '路旁边不算');
  assert.equal(r.planes.near({ x: at.x + 150, y: at.y + 120 }), false, '牌外面不算');
  el.fire('pointerleave');
  page.tick(400);
  assert.equal(r.planes.near(mid), false, '牌收了就不算');
  assert.equal(r.planes.near({ x: 100, y: 100 }), false);
});

test('飞机贴着窗口右下角：牌换个方位放，不盖住飞机——盖住了人就点不到飞机、抓不着拖', async () => {
  const page = makePage();
  const r = rig(page);
  const el = await queued(r, page, 'q-1');
  el.fire('pointerenter');
  const at = page.spot(el);
  el.fire('pointerleave');                     // 放开、收牌，飞机接着绕
  page.tick(400);
  assert.equal(page.tip().hidden, true);
  page.win.innerWidth = at.x + 100;            // 右边只剩 100 点，牌 200 宽；底下只剩 60 点，牌 72 高：
  page.win.innerHeight = at.y + 60;            // 右下放不下，挤回来正好压在飞机上（真浏览器里点下去点在牌上）
  el.fire('pointerenter');
  const card = page.tip();
  assert.equal(card.hidden, false);
  const box = card.getBoundingClientRect();
  assert.deepEqual(page.spot(el), at, '再指上去停在同一处');
  const covers = (x, y) => x > box.left - 6 && x < box.right + 6 && y > box.top - 6 && y < box.bottom + 6;
  assert.equal(covers(at.x, at.y), false, `牌没盖住飞机（牌 ${[box.left, box.top, box.right, box.bottom]}，飞机 ${[at.x, at.y]}）`);
  assert.ok(box.left >= 8 && box.top >= 8 && box.right <= page.win.innerWidth - 8 && box.bottom <= page.win.innerHeight - 8, '牌整个还在窗口里');
  assert.equal(r.planes.near({ x: (box.left + box.right) / 2, y: (box.top + box.bottom) / 2 }), true, '牌上照样算凑在飞机边');
});

test('点牌上的「撤回」：走拖回输入框那条路（问能不能撤 → recall → 飞回输入框 → 原文放回草稿）', async () => {
  const page = makePage();
  const r = rig(page);
  const el = await queued(r, page, 'q-1');
  el.fire('pointerenter');
  const button = page.tip().children[2].children[1];
  button.fire('click');
  assert.deepEqual(r.log.recalls.map((p) => p.id), ['q-1'], '只问了一次撤回');
  assert.equal(el.classList.contains('is-pending'), true, '等回话时飞机标成等');
  assert.equal(page.tip().hidden, true, '牌收了');
  await page.flush();
  await page.flush();
  page.tick(0);
  assert.deepEqual(r.log.recalled, [['q-1', LONG]], '撤回来了原文交给宿主放回草稿');
  assert.equal(r.planes.has('q-1'), false);
  assert.ok(!page.plane('q-1'), '飞机飞进输入框收起来');
});

test('没撤成时那句原因不会被悬停牌盖掉：飞机飞回圈从鼠标底下一过，还是那句原因，说完自己收', async () => {
  const page = makePage();
  const r = rig(page, { recall: () => Promise.resolve({ status: 'failed', reason: '对方输入框里正有字，没敢动' }) });
  const el = await queued(r, page, 'q-1');
  el.fire('pointerenter');
  el.fire('pointerdown', { clientX: 100, clientY: 100 });
  el.fire('pointermove', { clientX: 500, clientY: 630 });
  el.fire('pointerup', { clientX: 500, clientY: 630 });
  await page.flush();
  await page.flush();
  const pill = page.tip();
  assert.equal(pill.classList.contains('is-card'), false, '没撤成给的是一句短话，不是牌');
  assert.equal(pill.hidden, false);
  assert.equal(pill.textContent, '对方输入框里正有字，没敢动');
  // 飞机从输入框飞回自己那条圈，从鼠标底下一过：牌不许盖掉这句，飞机照旧停下
  el.fire('pointerleave');
  el.fire('pointerenter');
  assert.equal(page.tip(), pill);
  assert.equal(pill.textContent, '对方输入框里正有字，没敢动', '牌不许盖掉这句');
  assert.equal(pill.classList.contains('is-card'), false);
  assert.equal(r.planes.stats().running, 0);
  page.tick(3199);
  assert.equal(pill.hidden, false);
  page.tick(1);
  assert.equal(pill.hidden, true, '说完自己收');
  // 收了以后再指上去才出牌
  el.fire('pointerleave');
  el.fire('pointerenter');
  assert.equal(page.tip().classList.contains('is-card'), true);
  assert.equal(page.tip().children[2].textContent, '在对方输入框排队，可撤回撤回');
});

test('撤不了的不给按钮，原因写在最后一行；点一下照样切到收话人的聊天，不撤', async () => {
  const page = makePage();
  const r = rig(page);
  r.rules['q-1'] = { ok: false, reason: 'Codex 只能撤回最后排进去的那条，先撤后面的' };
  const el = await queued(r, page, 'q-1', LONG, {}, 'no');
  el.fire('pointerenter');
  const card = page.tip();
  assert.equal(card.classList.contains('is-card'), true);
  const foot = card.children[2];
  assert.equal(foot.textContent, 'Codex 只能撤回最后排进去的那条，先撤后面的');
  assert.equal(foot.children.length, 0, '没有按钮');
  const before = el.style.transform;
  el.fire('pointerdown', { clientX: 100, clientY: 100 });
  assert.equal(el.style.transform, before, '按下去飞机不动');
  assert.equal(page.tip().hidden, false, '牌上已经写了原因，按下去留着牌');
  el.fire('pointerup', { clientX: 103, clientY: 100 });
  assert.deepEqual(r.log.opened.map((p) => p.id), ['q-1'], '点一下：切到收话人');
  assert.deepEqual(r.log.recalls, [], '不撤');
  assert.equal(r.planes.has('q-1'), true, '飞机还在');
  assert.equal(page.tip().hidden, true, '点完牌收了');
  assert.equal(el.listeners('pointerup'), 0, '松手的监听不留');

  // 没有悬停可看的（摸屏）：按下去给一句短的原因
  page.tick(100);
  const card2 = page.tip();
  el.fire('pointerdown', { clientX: 100, clientY: 100 });
  assert.equal(card2.classList.contains('is-card'), false);
  assert.equal(card2.textContent, 'Codex 只能撤回最后排进去的那条，先撤后面的');
  // 按下去又挪开了：不算点一下，监听收掉
  el.fire('pointerleave', { clientX: 100, clientY: 100 });
  assert.equal(el.listeners('pointerup'), 0);
  assert.deepEqual(r.log.opened.map((p) => p.id), ['q-1'], '还是只切了那一次');
});

test('点一下能撤的飞机：切到收话人的聊天，不撤、飞机不跳到手底下、输入框上不闪落点框，接着绕', async () => {
  const page = makePage();
  const r = rig(page);
  const el = await queued(r, page, 'q-1');
  el.fire('pointerenter');
  const before = el.style.transform;
  el.fire('pointerdown', { clientX: 100, clientY: 100 });
  assert.equal(el.classList.contains('is-held'), true);
  assert.equal(el.style.transform, before, '按下去飞机不跳到手底下');
  assert.equal(page.layer().children.some((child) => child.classList.contains('pp-drop')), false, '只是按一下，输入框上不闪落点框');
  assert.equal(page.tip().hidden, true);
  el.fire('pointerup', { clientX: 102, clientY: 101 });
  assert.deepEqual(r.log.opened.map((p) => [p.id, p.to]), [['q-1', 'crew-a']], '切到收话人');
  assert.deepEqual(r.log.recalls, [], '没撤');
  assert.equal(r.planes.has('q-1'), true, '飞机还在');
  assert.equal(el.classList.contains('is-held'), false);
  await page.flush();
  await page.flush();
  assert.equal(r.planes.stats().running, 0, '点一下之后仍停着');
  assert.equal(r.planes.stats().shown, 1);
  // 拖回输入框那条路照旧：按下、挪进去、松手 = 撤回
  el.fire('pointerdown', { clientX: 100, clientY: 100 });
  el.fire('pointermove', { clientX: 500, clientY: 630 });
  el.fire('pointerup', { clientX: 500, clientY: 630 });
  assert.deepEqual(r.log.recalls.map((p) => p.id), ['q-1'], '拖进输入框松手还是撤回');
  assert.equal(r.log.opened.length, 1, '拖回去不算点一下');
});

test('飞机落了（送达）牌跟着收', async () => {
  const page = makePage();
  const r = rig(page);
  const el = await queued(r, page, 'q-1');
  el.fire('pointerenter');
  assert.equal(page.tip().hidden, false);
  r.planes.status('q-1', 'delivered');
  assert.equal(page.tip().hidden, true, '送达时牌收了');
  await page.flush();
  page.tick(0);
  assert.equal(r.planes.has('q-1'), false);
  assert.equal(page.layer(), null, '飞机都走了，图层也撤了');
});

test('两套飞机层（主窗口、桌面浮窗）各有各的牌，内容一样，各收各的', async () => {
  // 另一份文档、另一个引擎（桌面浮窗那一层）：同一句话，牌一样
  const page = makePage();
  const desk = makePage({ width: 608, height: 242 });
  const main = rig(page);
  const d = rig(desk);
  const a = await queued(main, page, 'q-2', LONG, { sender: 'sec' });
  const b = await queued(d, desk, 'q-2', LONG, { sender: 'sec' });
  a.fire('pointerenter');
  b.fire('pointerenter');
  const heads = [page.tip().children[0].textContent, desk.tip().children[0].textContent];
  assert.deepEqual(heads, ['值班书记 → 舰员甲 · 刚排上', '值班书记 → 舰员甲 · 刚排上']);
  assert.equal(page.tip().children[1].textContent, desk.tip().children[1].textContent);
  // 浮窗那层：牌报「凑在飞机边」，原生那扇小窗才接鼠标（小窗只有 608×242，牌被挤到边上）
  const deskCard = desk.tip();
  assert.equal(d.planes.near({ x: parseFloat(deskCard.style.left) + 100, y: parseFloat(deskCard.style.top) + 36 }), true);
  assert.equal(d.planes.near({ x: 5, y: 5 }), false);
  b.fire('pointerleave');
  desk.tick(400);
  assert.equal(desk.tip().hidden, true, '浮窗那层同样留 400 毫秒再收');
  assert.equal(d.planes.stats().running, 0);
  assert.equal(main.planes.stats().running, 0, '主窗口那架还指着，不动');
  assert.equal(page.tip().hidden, false, '主窗口的牌不受影响');
  // 主窗口那架点「撤回」：只走主窗口这一层的撤回通路
  page.tip().children[2].children[1].fire('click');
  assert.deepEqual(main.log.recalls.map((p) => p.id), ['q-2']);
  assert.deepEqual(d.log.recalls, [], '浮窗那层没被牵动');
});

test('an open tip follows the same delivery from the local queue into the recipient queue', async () => {
  const page = makePage();
  const r = rig(page, { now: () => 0 });
  const el = await queued(r, page, 'tip-phase');
  r.planes.settleDelivery('tip-phase', 'crew-a', 'queued-local');
  el.fire('pointerenter');
  const [localHead, , localFoot] = page.tip().children;
  assert.equal(localHead.textContent, TEXT + '对方正忙，等它空下来自动送');
  assert.deepEqual(localFoot.children.map(n => n.textContent), ['这句话还在你这台电脑上排着，没打进对方窗口；对方一空下来会自动送，也可以撤回', '撤回']);
  r.planes.settleDelivery('tip-phase', 'crew-a', 'queued');
  const [remoteHead, , remoteFoot] = page.tip().children;
  assert.equal(remoteHead.textContent, TEXT + '已进对方排队');
  assert.deepEqual(remoteFoot.children.map(n => n.textContent), ['在对方输入框排队，可撤回', '撤回']);
});

test('短提示胶囊（pill）悬停时暂缓收起、移开即收；失焦释放悬停后按原时长自动收起，不会永久卡死', async () => {
  const page = makePage();
  const r = rig(page, { recall: () => Promise.resolve({ status: 'failed', reason: '对方正忙，稍后再试' }) });
  const el = await queued(r, page, 'q-pill');
  el.fire('pointerdown', { clientX: 100, clientY: 100 });
  el.fire('pointermove', { clientX: 500, clientY: 630 });
  el.fire('pointerup', { clientX: 500, clientY: 630 });
  await page.flush();
  await page.flush();
  const pill = page.tip();
  assert.equal(pill.hidden, false);
  assert.equal(pill.classList.contains('is-card'), false);

  pill.fire('pointerenter');
  page.tick(4000);
  assert.equal(pill.hidden, false, '指针停在胶囊上时暂缓收起');

  pill.fire('pointerleave');
  assert.equal(pill.hidden, true, '移开即收');

  // 悬停期间若遇到 pointerLeft / blur 释放，也会自动补挂倒计时而不永久悬停
  el.fire('pointerdown', { clientX: 100, clientY: 100 });
  el.fire('pointermove', { clientX: 500, clientY: 630 });
  el.fire('pointerup', { clientX: 500, clientY: 630 });
  await page.flush();
  await page.flush();
  pill.fire('pointerenter');
  r.planes.pointerLeft();
  page.tick(3200);
  assert.equal(pill.hidden, true, '失焦释放悬停后同样按原时长自动收起');
});

test('施工中副舰长的纸飞机随实时 pending 结算落地，且窄侧栏内自动内缩与跟随折叠展开行', async () => {
  const page = makePage();
  let now = 1000;
  let deputyVisible = false;
  const captainBox = page.doc.createElement('div', { left: 6, top: 120, width: 208, height: 42 });
  const deputyBox = page.doc.createElement('div', { left: 0, top: 0, width: 0, height: 0 });
  page.doc.body.append(captainBox, deputyBox);
  const setDeputyVisible = (visible) => {
    deputyVisible = visible;
    deputyBox._rect = visible
      ? { left: 22, top: 168, width: 192, height: 38 }
      : { left: 0, top: 0, width: 0, height: 0 };
  };

  const landed = [];
  const failed = [];
  const planes = create({
    document: page.doc,
    settings: () => ({ planes: true, missiles: false }),
    reduced: () => false,
    now: () => now,
    bounds: () => ({ left: 0, top: 0, right: 220, bottom: 700 }),
    resolveAnchor: () => (deputyVisible ? deputyBox : captainBox),
    target: () => ({ el: deputyVisible ? deputyBox : captainBox }),
    onLanded: (p) => landed.push(p.id),
    onFailed: (p) => failed.push(p.id),
  });

  // 1) 窄侧栏内边距只有 6px 时自动内缩航道，飞机不会贴死在窗口最左边缘 (x < 4)
  planes.launch('dep-1', { anchor: captainBox, from: captainBox, to: 'fe-deputy', text: '修复副舰长小飞机', cursor: 'old-cur', guest: true });
  planes.status('dep-1', 'queued');
  await page.flush();
  await page.flush();
  const el = page.plane('dep-1');
  assert.ok(el);
  assert.ok(page.spot(el).x >= 4, `窄侧栏航道内缩后 x=${page.spot(el).x} 不贴死左边缘`);
  assert.equal(planes.queuedFor('fe-deputy'), true);

  // 2) 舰长组展开/收起时，refresh() 通过 resolveAnchor 将飞机平滑切到当前可见行
  setDeputyVisible(true);
  planes.refresh();
  assert.ok(page.spot(el).y > 130);
  setDeputyVisible(false);
  planes.refresh();
  setDeputyVisible(true);
  planes.refresh();

  // 3) 副舰长仍在施工中 (idle = false) 且旧 cursor 已滚出当前窗口，pending 队列结清后小飞机正常落地消失
  planes.observe('fe-deputy', [], false, undefined, [{ id: 'dep-1', text: '修复副舰长小飞机', status: 'queued' }]);
  assert.equal(planes.has('dep-1'), true);
  planes.observe('fe-deputy', [], false, undefined, []);
  await page.flush();
  await page.flush();
  await page.flush();
  page.tick(0);
  assert.deepEqual(landed, ['dep-1']);
  assert.equal(planes.queuedFor('fe-deputy'), false);

  // 4) pending 标记 failed 时直接触发失败收起，不永久悬停
  planes.launch('dep-fail', { anchor: deputyBox, from: deputyBox, to: 'fe-deputy', text: '失败样本', cursor: 'c2', guest: true });
  planes.status('dep-fail', 'queued');
  await page.flush();
  await page.flush();
  planes.observe('fe-deputy', [], false, undefined, [{ id: 'dep-fail', text: '失败样本', status: 'failed' }]);
  await page.flush();
  await page.flush();
  page.tick(0);
  assert.deepEqual(failed, ['dep-fail']);
  assert.equal(planes.has('dep-fail'), false);
});

test('排队停在同一个纸飞机图标上，撤回照旧能用', async () => {
  const page = makePage();
  const r = rig(page);
  const el = await queued(r, page, 'still');
  assert.equal(el.children[0].children[0].className, 'pp-glyph');
  assert.equal(r.planes.stats().running, 0);
  el.fire('pointerenter');
  page.tip().children[2].children[1].fire('click');
  await page.flush();
  await page.flush();
  page.tick(0);
  assert.deepEqual(r.log.recalled, [['still', LONG]]);
  assert.equal(r.planes.has('still'), false);
});

test('有档时牌按档显示，英文不含间隔点；落地后升档不弹牌', async () => {
  globalThis.MemberChat = memberChat;
  const page = makePage();
  const r = rig(page, { label: (zh) => Fleet.tr(zh, 'en') });
  const el = await queued(r, page, 'stage-1');
  r.planes.noteStage('stage-1', { stage: 'queued', evidence: 'screen', queue: 'deferred' });
  el.fire('pointerenter');
  const head = page.tip().children[0].textContent;
  const foot = page.tip().children[2].children[0].textContent;
  assert.equal(head.includes('·'), false, head);
  assert.match(head, /Queued$/);
  assert.equal(foot, Fleet.tr(memberChat.stageNote('queued', 'screen', 'deferred'), 'en'));
  assert.equal(foot.includes('·'), false);
  el.fire('pointerleave');
  page.tick(400);
  r.planes.noteStage('stage-1', { stage: 'queued', evidence: 'desktop', queue: 'cli' });
  assert.equal(page.tip().hidden, true, '没指着的时候升档不弹牌');
  el.fire('pointerenter');
  assert.equal(page.tip().children[2].children[0].textContent, Fleet.tr(memberChat.stageNote('queued', 'desktop', 'cli'), 'en'));
  r.planes.status('stage-1', 'delivered');
  assert.equal(page.tip().hidden, true, '落地时牌收掉');
  await page.flush();
  await page.flush();
  page.tick(0);
  assert.equal(r.planes.has('stage-1'), false, 'written 的 status 仍是 delivered，飞机照现在落地');
  r.planes.noteStage('stage-1', { stage: 'delivered', evidence: 'transcript' });
  assert.notEqual(page.tip()?.hidden, false);
});

test('不能撤回的纸飞机也显示四档、队列和读屏证据，仍给出原因', async t => {
  const saved = globalThis.MemberChat;
  globalThis.MemberChat = memberChat;
  t.after(() => { globalThis.MemberChat = saved; });
  for (const lang of ['zh', 'en']) {
    const page = makePage();
    const label = text => Fleet.tr(text, lang);
    const r = rig(page, { label, recallable: () => ({ ok: false, reason: '这条撤不回' }) });
    const el = await queued(r, page, 'remote', LONG, { sender: 'sec' }, 'no');
    el.fire('pointerenter');
    const card = page.tip();
    for (const [stage, evidence, queue] of [
      ['queued', 'transcript', 'deferred'], ['queued', 'desktop', 'cli'],
      ['written', 'transcript'], ['unconfirmed', 'screen'], ['delivered', 'screen'],
    ]) {
      r.planes.noteStage('remote', { stage, evidence, queue });
      const note = label(memberChat.stageNote(stage, evidence, queue, false));
      assert.equal(card, page.tip());
      assert.equal(card.children[2].textContent, note + ' ' + label('这条撤不回'));
      assert.doesNotMatch(card.children[2].textContent, /也可以撤回|you can withdraw it/);
      if (queue === 'deferred') assert.match(note, lang === 'zh' ? /这台电脑/ : /this computer/);
      if (queue === 'cli') assert.match(note, lang === 'zh' ? /这一步做完/ : /current step/);
      assert.equal(card.children[2].children.some(node => node.tagName === 'BUTTON'), false);
      assert.equal(card.children[2].textContent.includes(lang === 'zh' ? '读屏' : 'screen check'), evidence === 'screen');
      if (lang === 'en') assert.equal(card.textContent.includes('·'), false);
      assert.equal(r.planes.stats().running, 0);
    }
    assert.deepEqual(r.log.recalls, []);
  }
});

test('英文模式下撤回失败，胶囊不冒中文：对方输入框里有字，没敢动', async () => {
  const page = makePage();
  const r = rig(page, {
    label: (text) => Fleet.tr(text, 'en'),
    recall: () => Promise.resolve({ status: 'failed', reason: '对方输入框里有字，没敢动' }),
  });
  const el = await queued(r, page, 'q-i18n');
  el.fire('pointerdown', { clientX: 100, clientY: 100 });
  el.fire('pointermove', { clientX: 500, clientY: 630 });
  el.fire('pointerup', { clientX: 500, clientY: 630 });
  await page.flush();
  await page.flush();
  const pill = page.tip();
  assert.ok(pill && !pill.hidden, '有胶囊');
  assert.equal(pill.classList.contains('is-card'), false, '没撤成给的是一句短话');
  assert.doesNotMatch(pill.textContent, /[\u3400-\u9fff]/, `英文模式下胶囊出了中文：${pill && pill.textContent}`);
});
