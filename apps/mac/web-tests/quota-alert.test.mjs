import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import test from 'node:test';
import { fileURLToPath } from 'node:url';

import * as U from '../Sources/FleetApp/Resources/web/usage.js';
import { memberView, Fleet } from '../Sources/FleetApp/Resources/web/fleet.js';
import { Doc } from './fake-dom.mjs';

// 检查 /api/usage 的额度告警和 /api/board 中成员的顶班状态。
// 夹具覆盖告警数据的常见变体：active 空、enabled=false、同账号两窗口、short_reset 空串、周 95、
// 没有 swap 键／available=false／available=true，另加顶班中 swap.active=true。

const CJK = /[⺀-鿿　-〿＀-￯]/;

const alert = (window, level, pct, members = ['m1'], reset = '23:10', account = 'Claude 2') => ({
  account, window, level, pct, reset, since: new Date().toISOString(), members,
});

function usage(active, { enabled = true, shortReset = '23:10' } = {}) {
  return {
    quota: [
      { name: 'Claude', week: 40, short: 12, reset: '12-08 09:00', short_reset: '' },
      { name: 'Claude 2', week: 51, short: 96, reset: '12-07 14:00', short_reset: shortReset, note: '' },
    ],
    quota_alerts: {
      enabled, thresholds: { short: [80, 90, 95], week: [85, 95] }, active,
      push: { mode: 'yield', heartbeat_age: 12, last_push: null, note: '' },
    },
  };
}

const swapReady = { available: true, reason: '', active: false, vendor: 'agy', since: null, return: 'auto' };
const host = () => new Doc().createElement('div');

function strip(data, member, lang = 'zh') {
  const el = host();
  U.renderMemberQuota(el, data, member, lang);
  return el;
}

function swapButton(el) {
  return el.all('quota-swap')[0] || null;
}

// 一次只装一个 FleetSwap 桩，跑完拆掉，别漏到别的测试里。
function withSwapStub(run) {
  const calls = [];
  globalThis.FleetSwap = { requestSwap: (key, trigger) => calls.push([key, trigger]) };
  try { run(calls); } finally { delete globalThis.FleetSwap; }
}

test('成员卡 80 档：琥珀条写实际百分比和重置时间，不出按钮（中英）', () => {
  const data = usage([alert('short', 80, 83)]);
  const zh = strip(data, { key: 'm1', swap: swapReady });
  assert.equal(zh.hidden, false);
  assert.equal(zh.dataset.tone, 'amber');
  assert.equal(zh.textContent, '额度 83%·23:10 重置');
  assert.equal(swapButton(zh), null);
  const en = strip(data, { key: 'm1', swap: swapReady }, 'en');
  assert.equal(en.textContent, 'Quota 83% · resets 23:10');
  assert.ok(!CJK.test(en.textContent + en.title), en.textContent + en.title);
  const week = strip(usage([alert('week', 85, 88, ['m1'], '12-07 14:00')]), { key: 'm1' });
  assert.equal(week.dataset.tone, 'amber');
  assert.equal(week.textContent, '额度 88%·12-07 14:00 重置');
  const noReset = strip(usage([alert('short', 80, 81, ['m1'], '')]), { key: 'm1' });
  assert.equal(noReset.textContent, '额度 81%');
});

test('成员卡 90 档：橙条「额度高危」，有 swap 也不出按钮（中英）', () => {
  const data = usage([alert('short', 90, 92)]);
  const zh = strip(data, { key: 'm1', swap: swapReady });
  assert.equal(zh.dataset.tone, 'orange');
  assert.equal(zh.textContent, '额度高危');
  assert.equal(swapButton(zh), null);
  const en = strip(data, { key: 'm1', swap: swapReady }, 'en');
  assert.equal(en.textContent, 'Quota critical');
  assert.ok(!CJK.test(en.textContent + en.title));
});

test('成员卡 95 档＋available=true：红条＋可点的「换顶班」，点了调 FleetSwap.requestSwap(成员键)', () => {
  const data = usage([alert('short', 95, 96, ['starfix', 'm1'])]);
  const zh = strip(data, { key: 'm1', swap: swapReady });
  assert.equal(zh.dataset.tone, 'red');
  assert.match(zh.textContent, /^这个座位快满了，回复可能变慢或中断/);
  const button = swapButton(zh);
  assert.ok(button);
  assert.equal(button.name, 'button');
  assert.equal(button.type, 'button');
  assert.equal(button.textContent, '换顶班');
  assert.equal(button.dataset.swapKey, 'm1');
  assert.equal(button.disabled, false);
  withSwapStub((calls) => {
    button.click();
    assert.deepEqual(calls, [['m1', button]]);
  });
  // FleetSwap 未加载时，点击不会触发请求或报错。
  assert.doesNotThrow(() => button.click());
  const en = strip(data, { key: 'm1', swap: swapReady }, 'en');
  assert.equal(en.textContent, 'This seat is nearly out of quota. Replies may slow down or stop.Swap in a stand-in');
  assert.ok(!CJK.test(en.textContent + en.title));
});

test('成员卡 95 档＋没有 swap 键：红条照出，不出按钮', () => {
  const data = usage([alert('short', 95, 96)]);
  const el = strip(data, { key: 'm1' });
  assert.equal(el.dataset.tone, 'red');
  assert.equal(el.textContent, '这个座位快满了，回复可能变慢或中断');
  assert.equal(swapButton(el), null);
  assert.equal(swapButton(strip(data, { key: 'm1', swap: null })), null);
});

test('成员卡 95 档＋available=false：按钮置灰，悬停是 reason_code 的中英词条；点了不调 FleetSwap', () => {
  const data = usage([alert('short', 95, 99)]);
  const codes = ['agy_quota', 'agy_unavailable', 'untrusted_dir', 'locked', 'handoff_running', 'not_claude', 'secretary',
    'binding_required', 'read_only'];
  const seen = new Set();
  for (const code of codes) {
    const swap = { available: false, reason: '后端原话', reason_code: code, active: false };
    const zh = swapButton(strip(data, { key: 'm1', swap }));
    const en = swapButton(strip(data, { key: 'm1', swap }, 'en'));
    assert.equal(zh.disabled, true);
    assert.equal(en.disabled, true);
    assert.ok(zh.title && CJK.test(zh.title), code);
    assert.ok(en.title && !CJK.test(en.title), code + ': ' + en.title);
    // 按钮和菜单共用 fleet.js 的原因提示。
    assert.equal(zh.title, Fleet.swapReason(swap, 'zh'), code);
    assert.equal(en.title, Fleet.swapReason(swap, 'en'), code);
    seen.add(en.title);
    withSwapStub((calls) => {
      zh.click();
      assert.deepEqual(calls, []);
    });
  }
  assert.equal(seen.size, codes.length, '九个码各有一句');
  assert.equal(swapButton(strip(data, { key: 'm1', swap: { available: false, reason_code: 'untrusted_dir' } })).title,
    '请先在 agy 里信任这个成员的工作目录');
  // 不认识的码：中文用后端原话，英文不露中文，给一句通用的。
  const odd = { available: false, reason: '后端原话', reason_code: 'new_code' };
  assert.equal(swapButton(strip(data, { key: 'm1', swap: odd })).title, '后端原话');
  assert.equal(swapButton(strip(data, { key: 'm1', swap: odd }, 'en')).title, 'Swapping is not available right now');
});

test('顶班中显示告警文案及顶班条，隐藏顶班按钮', () => {
  const data = usage([alert('short', 95, 97)]);
  const el = strip(data, { key: 'm1', swap: { ...swapReady, active: true, available: false } });
  assert.equal(el.dataset.tone, 'red');
  assert.equal(el.textContent, '这个座位快满了，回复可能变慢或中断');
  assert.equal(swapButton(el), null);
});

test('同一成员多条取最高档；周 95 也是红条；不在名单、enabled=false、active 空都不出条', () => {
  const both = usage([alert('short', 80, 82), alert('week', 95, 95, ['m1'], '12-07 14:00')]);
  assert.equal(strip(both, { key: 'm1' }).dataset.tone, 'red');
  const mixed = usage([alert('week', 85, 86, ['m1'], '12-07 14:00'), alert('short', 90, 91)]);
  assert.equal(strip(mixed, { key: 'm1' }).dataset.tone, 'orange');
  const other = strip(both, { key: 'm2', swap: swapReady });
  assert.equal(other.hidden, true);
  assert.equal(other.children.length, 0);
  const off = strip(usage([alert('short', 95, 99)], { enabled: false }), { key: 'm1', swap: swapReady });
  assert.equal(off.hidden, true);
  assert.equal(strip(usage([]), { key: 'm1' }).hidden, true);
  assert.equal(strip(null, { key: 'm1' }).hidden, true);
  assert.equal(strip(both, null).hidden, true);
  // 档位回落后条要收掉，不留上一份。
  const el = strip(both, { key: 'm1' });
  U.renderMemberQuota(el, usage([]), { key: 'm1' }, 'zh');
  assert.equal(el.hidden, true);
  assert.equal(el.textContent, '');
  assert.equal(el.dataset.tone, undefined);
});

// 顶栏：active 空时和没有 quota_alerts 的老样子一模一样。
function shape(node) {
  return [node.name, node.cls, node.title, node._text, node.style.width || '', node.children.map(shape)];
}

function cluster(data, lang = 'zh') {
  const el = host();
  U.renderCluster(el, data, lang);
  return el;
}

test('顶栏：active 空或 enabled=false 时一像素不变；active 非空打点并写「额度告警 N」', () => {
  const plain = usage([]);
  delete plain.quota_alerts;
  const before = shape(cluster(plain));
  assert.deepEqual(shape(cluster(usage([]))), before);
  assert.deepEqual(shape(cluster(usage([alert('short', 95, 99)], { enabled: false }))), before);

  const amber = cluster(usage([alert('short', 80, 83), alert('week', 85, 86, ['m2'], '12-07 14:00', 'Claude')]));
  const chip = amber.all('uc-alert')[0];
  assert.ok(chip);
  assert.ok(chip.classList.contains('t-amber'));
  assert.equal(chip.all('uc-alert-dot').length, 1);
  assert.equal(chip.textContent, '额度告警 2');
  assert.equal(chip.title, 'Claude 第二号 · 5 小时 · 83% · 23:10 重置 · 坐了 1 位成员\nClaude 主号 · 本周 · 86% · 12-07 14:00 重置 · 坐了 1 位成员');
  // 告警簇不算一格额度条，折叠和挤位只量真正的额度格。
  assert.equal(amber.all('uc-meter').length, 2);

  for (const red of [usage([alert('short', 80, 83), alert('short', 95, 96)]), usage([alert('week', 95, 95)])]) {
    assert.ok(cluster(red).all('uc-alert')[0].classList.contains('t-red'));
  }
  const en = cluster(usage([alert('short', 95, 96, ['a', 'b'])]), 'en').all('uc-alert')[0];
  assert.equal(en.textContent, 'Quota alert 1');
  assert.equal(en.title, 'Claude second · 5 hours · 96% · resets 23:10 · 2 members on this seat');
  assert.ok(!CJK.test(en.textContent + en.title));
});

test('顶栏分开挂（token、额度两处）：告警出现、消失都跟着换，额度格照常复用', () => {
  const el = host();
  const tokens = host();
  const quota = host();
  U.renderCluster(el, usage([]), 'zh', tokens, quota);
  assert.equal(quota.all('uc-alert').length, 0);
  U.renderCluster(el, usage([alert('short', 90, 91)]), 'zh', tokens, quota);
  assert.equal(quota.all('uc-alert')[0].textContent, '额度告警 1');
  assert.equal(quota.all('uc-meter').length, 2);
  U.renderCluster(el, usage([]), 'zh', tokens, quota);
  assert.equal(quota.all('uc-alert').length, 0);
  assert.equal(quota.all('uc-meter').length, 2);
});

function detail(data, lang = 'zh') {
  const el = host();
  U.renderDetail(el, data, lang, { tokens: false });
  return el;
}

test('浮层：有 short_reset 两行重置（周＋五小时），空串只一行；≥90 临近上限、≥95 已触顶，字带颜色', () => {
  const two = detail(usage([]));
  const rows = two.all('usage-quota-row');
  assert.equal(rows.length, 2);
  assert.equal(rows[0].all('usage-reset')[0].textContent, '重置12-08 09:00');
  assert.equal(rows[0].all('usage-short-reset').length, 0);
  assert.equal(rows[1].all('usage-reset')[0].textContent, '周重置12-07 14:00五小时 23:10 重置');
  const levels = rows[1].all('usage-level');
  assert.deepEqual(levels.map((node) => [node.textContent, node.cls]), [['已触顶', 'usage-level t-red']]);
  const empty = detail(usage([], { shortReset: '' }));
  assert.equal(empty.all('usage-short-reset').length, 0);
  assert.equal(empty.all('usage-quota-row')[1].all('usage-reset')[0].textContent, '重置12-07 14:00');
  const near = detail({ quota: [{ name: 'Codex', week: 90, short: 89.5, reset: 'Mon' }] });
  assert.deepEqual(near.all('usage-level').map((node) => [node.textContent, node.cls]), [['临近上限', 'usage-level t-orange']]);

  const en = detail(usage([]), 'en');
  assert.equal(en.all('usage-quota-row')[1].all('usage-reset')[0].textContent, 'Week resets12-07 14:005-hour resets 23:10');
  assert.equal(en.all('usage-level')[0].textContent, 'At limit');
  assert.ok(!CJK.test(en.textContent), en.textContent);
});

test('浮层：告警逐条列账号、窗口、百分比、几点重置、坐了几位；enabled=false 不列', () => {
  const data = usage([alert('short', 95, 96, ['starfix', 'crew-00000002']), alert('week', 85, 86, ['m2'], '12-07 14:00')]);
  const zh = detail(data);
  const items = zh.all('usage-alert');
  assert.equal(zh.all('usage-alerts-heading')[0].textContent, '额度告警 2');
  assert.deepEqual(items.map((item) => item.textContent), [
    'Claude 第二号5 小时96%已触顶23:10 重置坐了 2 位成员',
    'Claude 第二号本周86%12-07 14:00 重置坐了 1 位成员',
  ]);
  assert.ok(items[0].classList.contains('t-red'));
  assert.ok(items[1].classList.contains('t-amber'));
  assert.equal(detail(usage(data.quota_alerts.active, { enabled: false })).all('usage-alerts').length, 0);
  assert.equal(detail(usage([])).all('usage-alerts').length, 0);
  const en = detail(data, 'en');
  assert.deepEqual(en.all('usage-alert').map((item) => item.textContent), [
    'Claude second5 hours96%At limitresets 23:102 members on this seat',
    'Claude secondWeek86%resets 12-07 14:001 member on this seat',
  ]);
  assert.ok(!CJK.test(en.textContent), en.textContent);
});

function railRow(key, lang = 'zh') {
  const members = [
    { key: 'lead', name: '甲舰长', role: 'captain', main: true, vendor: 'Claude' },
    { key: 'm1', name: '乙', vendor: 'Claude' },
  ];
  const board = { crew: [], questions: [], exchanges: [], chat: [], captain: { role: '舰长' }, members: [] };
  const doc = new Doc();
  const container = doc.createElement('div');
  Fleet.renderMemberRows(doc, container, memberView(board, members), lang, members);
  return container.children.find((row) => row.dataset.key === key);
}

test('左栏成员行：头像角上加小标记（不加行内格子），悬停说明；没有告警不加', () => {
  const saved = Fleet.state.usage;
  globalThis.FleetUsage = U;
  try {
    Fleet.state.usage = null;
    const plain = railRow('m1');
    const plainShape = plain.children.map((child) => child.cls);
    Fleet.state.usage = usage([alert('short', 95, 96)]);
    const row = railRow('m1');
    assert.deepEqual(row.children.map((child) => child.cls), plainShape);
    const mark = row.querySelector('.av-wrap').querySelector('.quota-mark');
    assert.ok(mark);
    assert.equal(mark.dataset.tone, 'red');
    assert.equal(mark.title, '额度告警：Claude 第二号 · 5 小时 · 96% · 23:10 重置 · 坐了 1 位成员');
    assert.equal(mark.getAttribute('aria-label'), mark.title);
    assert.ok(row.title.endsWith(mark.title));
    assert.equal(railRow('lead').querySelector('.quota-mark'), null);
    const en = railRow('m1', 'en').querySelector('.quota-mark');
    assert.equal(en.title, 'Quota alert: Claude second · 5 hours · 96% · resets 23:10 · 1 member on this seat');
    assert.ok(!CJK.test(en.title));
  } finally {
    Fleet.state.usage = saved;
    delete globalThis.FleetUsage;
  }
});

test('额度条关掉时告警跟着藏：quota_alerts 跟 quota 一起被遮掉', () => {
  const saved = { features: Fleet.state.features, usage: Fleet.state.usage, onUpdate: Fleet.state.onUpdate };
  try {
    Fleet.state.onUpdate = null;
    Fleet.state.features = { quota: false, tokens: true };
    Fleet.receiveUsage(usage([alert('short', 95, 99)]));
    assert.equal(Fleet.state.usage.quota_alerts, null);
    Fleet.state.features = { quota: true, tokens: true };
    Fleet.receiveUsage(usage([alert('short', 95, 99)]));
    assert.equal(Fleet.state.usage.quota_alerts.active.length, 1);
  } finally {
    Object.assign(Fleet.state, saved);
  }
});

// 无头测试验证顶班确认框和 FleetSwap 桩，两种路径都不发送写请求。
test('无头浏览器：顶栏、浮层、成员卡三档，点换顶班走到接缝（中英）', () => {
  const out = execFileSync('python3', [fileURLToPath(new URL('./quota-alert-browser.py', import.meta.url))], { timeout: 90000 });
  assert.match(String(out), /QUOTA ALERT BROWSER PASS/);
});
