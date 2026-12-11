import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { runInNewContext } from 'node:vm';

import { memberView, railLine, Fleet, vendorHint, shownVendor, shownModelOf, modelText, LIVE_FIELDS } from '../Sources/FleetApp/Resources/web/fleet.js';
import { Doc } from './fake-dom.mjs';

// 成员原地换了 Agent／模型，界面要显示实际在跑的，名册和实际对不上时给一句提示。
// 看板行提供 vendor_live、model_live、vendor_basis。

function board(rows) {
  return {
    crew: [], questions: [], exchanges: [], chat: [],
    captain: { role: '舰长', awaiting_ids: [], pending_questions: 0 },
    members: rows,
  };
}

const hint = '名册写的是 Claude，实际在跑 agy';
const hintEn = 'Roster says Claude, actually running agy';

function nodeOf(rows, members, key) {
  return memberView(board(rows), members).find((node) => node.key === key);
}

function renderRow(node, lang, members) {
  const doc = new Doc();
  const container = doc.createElement('div');
  Fleet.renderMemberRows(doc, container, memberView(board([]), members).map((n) => (n.key === node.key ? node : n)), lang, members);
  return container.children.find((row) => row.dataset.key === node.key);
}

test('读数使用看板声明的三个实时厂商字段', () => {
  assert.deepEqual(LIVE_FIELDS, { vendor: 'vendor_live', model: 'model_live', basis: 'vendor_basis' });
});

test('basis=live 且厂商不同（名册 Claude、实跑 agy）：副标题显示实跑，悬停和坞里头像都出提示', () => {
  const rows = [{ key: 'a', vendor_basis: 'live', vendor_live: 'agy', model_live: '' }];
  const members = [{ key: 'lead', name: '甲舰长', role: 'captain', main: true, vendor: 'Claude' },
                   { key: 'a', name: '乙', role: 'crew', captain: 'lead', vendor: 'Claude', display_vendor: 'Claude' }];
  const node = nodeOf(rows, members, 'a');
  assert.equal(node.lead, false);
  assert.equal(node.vendorBasis, 'live');
  assert.equal(node.displayVendor, 'agy');
  assert.equal(node.rosterVendor, 'Claude');
  assert.equal(node.vendor, 'Claude', '名册值原样留着，投递选通道那边照旧读 vendor');
  assert.equal(railLine(node, 'zh').extra, 'agy');
  assert.equal(railLine(node, 'en').extra, 'agy');
  assert.equal(vendorHint(node, 'zh'), hint);
  assert.equal(vendorHint(node, 'en'), hintEn);
  assert.equal(Fleet.dockTip(node, 'zh').status, `看不出忙闲 · agy · ${hint}`);
  assert.equal(Fleet.dockTip(node, 'en').status, `Can’t tell if busy · agy · ${hintEn}`);

  const rowZh = renderRow(node, 'zh', members);
  assert.equal(rowZh.dataset.displayVendor, 'agy');
  assert.equal(rowZh.querySelector('.ms').textContent, '看不出忙闲 · agy');
  assert.ok(!rowZh.querySelector('.ms').textContent.includes('Claude'), '副标题不再写名册的 Claude');
  assert.equal(rowZh.title, `乙 · agy · ${hint}`);
  const rowEn = renderRow(node, 'en', members);
  assert.equal(rowEn.querySelector('.ms').textContent, 'Can’t tell if busy · agy');
  assert.equal(rowEn.title, `乙 · agy · ${hintEn}`);
});

test('舰长那一行同样处理：悬停和坞里头像出提示，副标题照旧写带几个人', () => {
  const rows = [{ key: 'cap', vendor_basis: 'live', vendor_live: 'agy' }, { key: 'a', vendor_basis: 'live', vendor_live: 'Claude' }];
  const members = [
    { key: 'cap', name: '甲舰长', role: 'captain', main: true, vendor: 'Claude' },
    { key: 'a', name: '乙', role: 'crew', captain: 'cap', vendor: 'Claude' },
  ];
  const cap = nodeOf(rows, members, 'cap');
  assert.equal(cap.lead, true);
  assert.equal(cap.displayVendor, 'agy');
  assert.deepEqual(railLine(cap, 'zh', 1), { status: '看不出忙闲', extra: '1 个舰员' });
  assert.equal(Fleet.dockTip(cap, 'zh').status, `看不出忙闲 · agy · ${hint}`);
  assert.equal(renderRow(cap, 'zh', members).title, `甲舰长 · agy · ${hint}`);
  assert.equal(vendorHint(nodeOf(rows, members, 'a'), 'zh'), '', '名下舰员一致就不提');
});

test('basis=live 且厂商相同：不提示', () => {
  const rows = [{ key: 'a', vendor_basis: 'live', vendor_live: 'Claude', model_live: '' }];
  const members = [{ key: 'a', name: '甲', role: 'crew', vendor: 'Claude', display_vendor: 'Claude' }];
  const node = nodeOf(rows, members, 'a');
  assert.equal(node.displayVendor, 'Claude');
  assert.equal(vendorHint(node, 'zh'), '');
  assert.equal(Fleet.dockTip(node, 'zh').status, '看不出忙闲 · Claude');
  assert.equal(renderRow(node, 'zh', members).title, '甲 · Claude');
});

test('basis=roster：照名册，哪怕 vendor_live 写了别的也不用、不提示', () => {
  const rows = [{ key: 'a', vendor_basis: 'roster', vendor_live: 'agy', model_live: 'gemini' }];
  const members = [{ key: 'a', name: '甲', role: 'crew', vendor: 'Claude', display_vendor: 'Claude' }];
  const node = nodeOf(rows, members, 'a');
  assert.equal(node.vendorBasis, '');
  assert.equal(node.displayVendor, 'Claude');
  assert.equal(node.displayModel, '');
  assert.equal(railLine(node, 'zh').extra, 'Claude');
  assert.equal(vendorHint(node, 'zh'), '');
  assert.equal(vendorHint(node, 'en'), '');
  assert.equal(renderRow(node, 'zh', members).title, '甲 · Claude');
});

test('字段缺失（旧看板）：照旧，名册写什么显示什么，不提示', () => {
  const rows = [{ key: 'a', live: 'busy' }, { key: 'b' }];
  const members = [
    { key: 'a', name: '甲', role: 'crew', vendor: 'codex', display_vendor: 'MiniMax M2.5', cmd: 'codex --profile minimax' },
    { key: 'b', name: '乙', role: 'crew', vendor: null, display_vendor: null, cmd: 'agy' },
  ];
  const a = nodeOf(rows, members, 'a');
  const b = nodeOf(rows, members, 'b');
  assert.equal(a.displayVendor, 'MiniMax M2.5');
  assert.equal(a.vendorBasis, '');
  assert.equal(railLine(a, 'zh').extra, 'MiniMax M2.5');
  assert.equal(vendorHint(a, 'zh'), '');
  assert.equal(b.displayVendor, 'agy', '名册没写厂商还是按命令认');
  assert.deepEqual(Fleet.providerFace(b.displayVendor), { icon: 'agy.png' });
  assert.equal(shownVendor({ cmd: 'echo ready', original_cmd: 'opencode' }), 'opencode');
  assert.equal(shownVendor(null), '');
});

test('只看厂商家族：名册 MiniMax M2.5 对实跑 MiniMax、Codex（custom）对 Codex 都算一致', () => {
  const same = (roster, live) => vendorHint(nodeOf([{ key: 'a', vendor_basis: 'live', vendor_live: live }],
    [{ key: 'a', name: '甲', role: 'crew', vendor: 'codex', display_vendor: roster }], 'a'), 'zh');
  assert.equal(same('MiniMax M2.5', 'MiniMax'), '');
  assert.equal(same('Codex（custom）', 'Codex'), '');
  assert.equal(same('MiniMax M2.5', 'Codex'), '名册写的是 MiniMax M2.5，实际在跑 Codex');
  assert.equal(same('Claude', 'claude'), '');
  // 后端补签点名：Cursor／cursor-agent 是一家，归一后不提示。
  assert.equal(same('cursor-agent', 'Cursor'), '');
  assert.equal(same('Cursor', 'agy'), '名册写的是 Cursor，实际在跑 agy');
  assert.equal(same('Gemini 桌面版', 'Gemini'), '');
});

test('名册没写厂商时不提示（没有「名册写的是 X」可说）', () => {
  const rows = [{ key: 'a', vendor_basis: 'live', vendor_live: 'agy' }];
  const members = [{ key: 'a', name: '甲', role: 'crew', vendor: '', display_vendor: '', cmd: 'claude' }];
  const node = nodeOf(rows, members, 'a');
  assert.equal(node.displayVendor, 'agy');
  assert.equal(node.rosterVendor, 'claude', '名册的启动命令是 claude，名册值按命令认');
  assert.equal(vendorHint(node, 'zh'), '名册写的是 claude，实际在跑 agy');
  const blank = nodeOf(rows, [{ key: 'a', name: '甲', role: 'crew' }], 'a');
  assert.equal(vendorHint(blank, 'zh'), '');
});

test('负责人那一行永远不提示', () => {
  const rows = [{ key: '', vendor_basis: 'live', vendor_live: 'agy' }];
  const owner = memberView(board(rows), []).find((node) => node.isOwner);
  assert.equal(owner.vendorBasis, '');
  assert.equal(vendorHint(owner, 'zh'), '');
});

test('模型名同法：basis=live 用 model_live，roster 或缺失照名册 model', () => {
  const roster = { key: 'a', name: '甲', role: 'crew', vendor: 'Claude', model: 'sonnet' };
  const live = nodeOf([{ key: 'a', vendor_basis: 'live', vendor_live: 'Claude', model_live: 'opus' }], [roster], 'a');
  assert.equal(live.displayModel, 'opus');
  assert.equal(live.rosterModel, 'sonnet');
  assert.equal(vendorHint(live, 'zh'), '名册写的模型是 sonnet，实际在跑 opus');
  assert.equal(vendorHint(live, 'en'), 'Roster model is sonnet, actually running opus');
  const rosterOnly = nodeOf([{ key: 'a', vendor_basis: 'roster', model_live: 'opus' }], [roster], 'a');
  assert.equal(rosterOnly.displayModel, 'sonnet');
  assert.equal(vendorHint(rosterOnly, 'zh'), '');
  const missing = nodeOf([{ key: 'a' }], [roster], 'a');
  assert.equal(missing.displayModel, 'sonnet');
  const liveEmpty = nodeOf([{ key: 'a', vendor_basis: 'live', vendor_live: 'Claude', model_live: '' }], [roster], 'a');
  assert.equal(liveEmpty.displayModel, 'sonnet', 'model_live 读不出给空串时回落名册');
  assert.equal(vendorHint(liveEmpty, 'zh'), '');
  assert.equal(shownModelOf({ model: ' x ' }), 'x');
  assert.equal(shownModelOf(null, null), '');
});

test('厂商和模型都对不上时只提厂商那一句', () => {
  const rows = [{ key: 'a', vendor_basis: 'live', vendor_live: 'agy', model_live: 'gemini' }];
  const members = [{ key: 'a', name: '甲', role: 'crew', vendor: 'Claude', model: 'sonnet' }];
  assert.equal(vendorHint(nodeOf(rows, members, 'a'), 'zh'), hint);
});

// 成员详情抬头：client.html paintMember 里写 #memberMeta 的那几行。把源码抽出来真跑，不只做正则。
function memberMetaText(node, lang) {
  const client = readFileSync(new URL('../Sources/FleetApp/Resources/web/client.html', import.meta.url), 'utf8');
  const source = client.match(/const metaHint = F\.vendorHint\(node, lang\);\n\s*setText\(memberMeta, [^\n]+\);\n/);
  assert.ok(source, 'client.html 里抬头那几行还在原位，且走的是 fleet.js 的 vendorHint');
  const memberMeta = {};
  const setText = (el, text) => { el.textContent = String(text); };
  runInNewContext(source[0], { F: Fleet, node, lang, memberMeta, setText });
  return memberMeta.textContent;
}

test('现场样本：名册只有 cmd=claude、没有 vendor 字段，实际前台跑 agy —— 副标题写 agy，提示说名册是 claude', () => {
  // fleet-table.json 里大部分舰长就这一种：没有 vendor／display_vendor，只有启动命令。负责人看到「换了还写 Claude」就是它。
  const members = [{ key: 'cap', name: '甲舰长', role: 'captain', main: true, cmd: 'claude', backend: 'tmux' },
                   { key: 'a', name: '乙', role: 'crew', captain: 'cap', cmd: 'claude', backend: 'tmux' }];
  const rows = [{ key: 'cap', live: 'busy', vendor_basis: 'live', vendor_live: 'agy' },
                { key: 'a', live: 'busy', vendor_basis: 'live', vendor_live: 'agy' }];
  const cap = nodeOf(rows, members, 'cap');
  const node = nodeOf(rows, members, 'a');
  assert.equal(node.vendor, '', '名册根本没有 vendor 字段');
  assert.equal(node.rosterVendor, 'claude', '名册值按启动命令认');
  assert.equal(node.displayVendor, 'agy');
  assert.equal(railLine(node, 'zh').extra, 'agy');
  assert.equal(railLine(node, 'en').extra, 'agy');
  const said = '名册写的是 claude，实际在跑 agy';
  const saidEn = 'Roster says claude, actually running agy';
  assert.equal(vendorHint(node, 'zh'), said);
  assert.equal(vendorHint(node, 'en'), saidEn);
  const rowZh = renderRow(node, 'zh', members);
  assert.equal(rowZh.querySelector('.ms').textContent, '施工中 · agy', '副标题不再写名册的 claude');
  assert.equal(rowZh.title, `乙 · agy · ${said}`);
  assert.equal(rowZh.dataset.displayVendor, 'agy', '成员标签（侧栏镜像、坞里弹窗）从这一项取，跟着写 agy');
  const rowEn = renderRow(node, 'en', members);
  assert.equal(rowEn.querySelector('.ms').textContent, 'In progress · agy');
  assert.equal(rowEn.title, `乙 · agy · ${saidEn}`);
  assert.equal(memberMetaText(node, 'zh'), `agy · ${said}`);
  assert.equal(memberMetaText(node, 'en'), `agy · ${saidEn}`);
  assert.deepEqual(Fleet.providerFace(node.displayVendor), { icon: 'agy.png' });
  assert.deepEqual(railLine(cap, 'zh', 1), { status: '施工中', extra: '1 个舰员' }, '舰长行副标题照旧写带几个人');
  assert.equal(renderRow(cap, 'zh', members).title, `甲舰长 · agy · ${said}`, '舰长行悬停（负责人说的「找你的下面的描述」）写 agy');
  // 后端认不出（basis=roster）时照名册：还是 claude，不提示——那不是「对不上」，是没认出来。
  const rosterOnly = nodeOf([{ key: 'a', live: 'busy', vendor_basis: 'roster', vendor_live: '' }], members, 'a');
  assert.equal(railLine(rosterOnly, 'zh').extra, 'claude');
  assert.equal(vendorHint(rosterOnly, 'zh'), '');
  // 旧看板（没字段）同上。
  const legacy = nodeOf([{ key: 'a', live: 'busy' }], members, 'a');
  assert.equal(railLine(legacy, 'zh').extra, 'claude');
  assert.equal(vendorHint(legacy, 'zh'), '');
});

test('成员详情抬头：写实际在跑的厂商名；对不上时接一句提示，文案和成员行悬停共用同一个函数', () => {
  const roster = { key: 'a', name: '甲', role: 'crew', vendor: 'Claude', display_vendor: 'Claude' };
  const mismatch = nodeOf([{ key: 'a', vendor_basis: 'live', vendor_live: 'agy' }], [roster], 'a');
  assert.equal(memberMetaText(mismatch, 'zh'), `agy · ${hint}`);
  assert.equal(memberMetaText(mismatch, 'en'), `agy · ${hintEn}`);
  assert.equal(vendorHint(mismatch, 'zh'), hint, '抬头那句和成员行悬停是同一句');
  const same = nodeOf([{ key: 'a', vendor_basis: 'live', vendor_live: 'Claude' }], [roster], 'a');
  assert.equal(memberMetaText(same, 'zh'), 'Claude');
  assert.equal(memberMetaText(same, 'en'), 'Claude');
  const rosterOnly = nodeOf([{ key: 'a', vendor_basis: 'roster', vendor_live: 'agy' }], [roster], 'a');
  assert.equal(memberMetaText(rosterOnly, 'zh'), 'Claude');
  const legacy = nodeOf([{ key: 'a' }], [roster], 'a');
  assert.equal(memberMetaText(legacy, 'zh'), 'Claude');
  const model = nodeOf([{ key: 'a', vendor_basis: 'live', vendor_live: 'Claude', model_live: 'opus' }],
    [{ ...roster, model: 'sonnet' }], 'a');
  assert.equal(memberMetaText(model, 'zh'), 'Claude · 名册写的模型是 sonnet，实际在跑 opus');
});

test('后端补签①：比较按厂商别名归一——Claude/claude、Cursor/cursor-agent、Gemini 桌面版/Gemini 都不误报', () => {
  const same = (roster, live) => vendorHint(nodeOf([{ key: 'a', vendor_basis: 'live', vendor_live: live }],
    [{ key: 'a', name: '甲', role: 'crew', vendor: roster }], 'a'), 'zh');
  for (const [roster, live] of [['Claude', 'claude'], ['claude', 'Claude'], ['Cursor', 'cursor-agent'], ['cursor-agent', 'Cursor'],
    ['Gemini 桌面版', 'Gemini'], ['MiniMax', 'minimax'], ['Codex（custom）', 'Codex']]) {
    assert.equal(same(roster, live), '', `${roster} 对 ${live} 是一家，不该提示`);
  }
  assert.equal(same('Claude', 'Codex'), '名册写的是 Claude，实际在跑 Codex', '真不同还是要提');
  assert.equal(same('Cursor', 'agy'), '名册写的是 Cursor，实际在跑 agy');
});

test('后端补签②「跨厂商不借用旧模型」：换了厂商且 model_live 空时不显示名册模型（写「模型未知」，中英）；同一家才沿用', () => {
  const roster = { key: 'a', name: '甲', role: 'crew', vendor: 'Claude', model: 'sonnet' };
  const cross = nodeOf([{ key: 'a', vendor_basis: 'live', vendor_live: 'agy', model_live: '' }], [roster], 'a');
  assert.equal(cross.displayModel, '', '名册的 sonnet 是 Claude 的，agy 在跑就不写它');
  assert.equal(cross.modelUnknown, true);
  assert.equal(Fleet.modelText(cross, 'zh'), '模型未知');
  assert.equal(Fleet.modelText(cross, 'en'), 'Model unknown');
  assert.equal(vendorHint(cross, 'zh'), hint, '只提厂商那一句，不拿别家的模型说事');
  const sameVendor = nodeOf([{ key: 'a', vendor_basis: 'live', vendor_live: 'Claude', model_live: '' }], [roster], 'a');
  assert.equal(sameVendor.displayModel, 'sonnet', '同一家、live 没给模型：沿用名册模型');
  assert.equal(sameVendor.modelUnknown, false);
  assert.equal(Fleet.modelText(sameVendor, 'zh'), 'sonnet');
  assert.equal(vendorHint(sameVendor, 'zh'), '');
  const rosterBasis = nodeOf([{ key: 'a', vendor_basis: 'roster', vendor_live: 'agy', model_live: '' }], [roster], 'a');
  assert.equal(rosterBasis.displayModel, 'sonnet', '看板没认过：照名册');
  assert.equal(rosterBasis.modelUnknown, false);
  assert.equal(Fleet.modelText(rosterBasis, 'en'), 'sonnet');
  const legacy = nodeOf([{ key: 'a' }], [roster], 'a');
  assert.equal(legacy.displayModel, 'sonnet', '旧看板：照名册');
  const crossWithModel = nodeOf([{ key: 'a', vendor_basis: 'live', vendor_live: 'agy', model_live: 'gemini-3' }], [roster], 'a');
  assert.equal(crossWithModel.displayModel, 'gemini-3');
  assert.equal(crossWithModel.modelUnknown, false);
  // 名册没写厂商：没法证明同一家，也不借。
  const unknownRoster = nodeOf([{ key: 'a', vendor_basis: 'live', vendor_live: 'agy', model_live: '' }],
    [{ key: 'a', name: '甲', role: 'crew', model: 'sonnet' }], 'a');
  assert.equal(unknownRoster.displayModel, '');
  assert.equal(Fleet.modelText(unknownRoster, 'zh'), '模型未知');
  assert.equal(shownModelOf({ vendor: 'Claude', model: ' sonnet ' }, null), 'sonnet', '没有 live 时直接给名册模型');
  assert.equal(modelText(null, 'zh'), '');
});

test('名册 Claude／opus、实跑 agy、model_live 空 → 不显示 opus（写「模型未知」）；同一家才沿用 opus；basis=roster 照旧', () => {
  const roster = { key: 'a', name: '甲', role: 'crew', vendor: 'Claude', display_vendor: 'Claude', model: 'opus' };
  const cross = nodeOf([{ key: 'a', live: 'busy', vendor_basis: 'live', vendor_live: 'agy', model_live: '' }], [roster], 'a');
  assert.equal(cross.displayModel, '', 'opus 是 Claude 的，agy 在跑就不写它');
  assert.equal(`${cross.displayVendor} · ${cross.displayModel}`, 'agy · ', '不会拼出「agy · opus」');
  assert.equal(Fleet.modelText(cross, 'zh'), '模型未知');
  assert.equal(Fleet.modelText(cross, 'en'), 'Model unknown');
  assert.equal(vendorHint(cross, 'zh'), hint, '只提厂商那一句');
  const same = nodeOf([{ key: 'a', vendor_basis: 'live', vendor_live: 'claude', model_live: '' }], [roster], 'a');
  assert.equal(same.displayModel, 'opus', '同一家（大小写不计）、live 没给模型：沿用名册 opus');
  assert.equal(Fleet.modelText(same, 'en'), 'opus');
  assert.equal(vendorHint(same, 'zh'), '');
  const rosterBasis = nodeOf([{ key: 'a', vendor_basis: 'roster', vendor_live: 'agy', model_live: '' }], [roster], 'a');
  assert.equal(rosterBasis.displayModel, 'opus', 'basis=roster 照旧');
  assert.equal(Fleet.modelText(rosterBasis, 'zh'), 'opus');
  assert.equal(vendorHint(rosterBasis, 'zh'), '');
});

test('GLM／MiniMax 展示名各自独立：中英都写自己的名字，不并成 Codex 或 Claude', () => {
  assert.equal(Fleet.tr('GLM', 'zh'), 'GLM');
  assert.equal(Fleet.tr('GLM', 'en'), 'GLM');
  assert.equal(Fleet.tr('MiniMax', 'en'), 'MiniMax');
  const glm = nodeOf([{ key: 'a', vendor_basis: 'live', vendor_live: 'GLM' }],
    [{ key: 'a', name: '甲', role: 'crew', vendor: 'Claude', display_vendor: 'Claude' }], 'a');
  assert.equal(railLine(glm, 'zh').extra, 'GLM');
  assert.equal(railLine(glm, 'en').extra, 'GLM');
  assert.equal(vendorHint(glm, 'zh'), '名册写的是 Claude，实际在跑 GLM');
  assert.equal(vendorHint(glm, 'en'), 'Roster says Claude, actually running GLM');
  const minimax = nodeOf([{ key: 'a', vendor_basis: 'live', vendor_live: 'MiniMax' }],
    [{ key: 'a', name: '甲', role: 'crew', vendor: 'GLM 5.4', display_vendor: 'GLM 5.4' }], 'a');
  assert.equal(railLine(minimax, 'en').extra, 'MiniMax');
  assert.equal(vendorHint(minimax, 'zh'), '名册写的是 GLM 5.4，实际在跑 MiniMax', 'GLM 和 MiniMax 是两家');
  assert.notDeepEqual(Fleet.providerFace('GLM'), Fleet.providerFace('MiniMax'));
  assert.notDeepEqual(Fleet.providerFace('GLM'), Fleet.providerFace('Codex'));
  assert.notDeepEqual(Fleet.providerFace('MiniMax'), Fleet.providerFace('Claude'));
});

test("实跑厂商切换后切座徽章与 quotaSeat 同步跟随实跑厂商", () => {
  const reseatSrc = readFileSync(new URL("../Sources/FleetApp/Resources/web/reseat.js", import.meta.url), "utf8");
  const ctx = { window: {} };
  runInNewContext(reseatSrc, ctx);
  globalThis.ClaudeSeats = ctx.window.ClaudeSeats;
  try {
    const members = [
      { key: "a", name: "甲", role: "crew", vendor: "Claude", quota_seat: "Claude · 2 号" },
      { key: "b", name: "乙", role: "crew", vendor: "Codex", quota_seat: "Codex" },
    ];
    const swappedToCodex = nodeOf([
      { key: "a", vendor: "Claude", seat: "pro", can_reseat: true, reseat_reason: null, vendor_basis: "live", vendor_live: "Codex" },
    ], members, "a");
    assert.equal(swappedToCodex.seatInfo, null, "名册 Claude 实跑 Codex 时不应再挂 Claude 座位信息");
    assert.equal(swappedToCodex.quotaSeat, "Codex", "实跑切到 Codex 后 quotaSeat 应联动切到 Codex");

    const swappedToClaude = nodeOf([
      { key: "b", vendor: "Codex", seat: "main", can_reseat: true, reseat_reason: null, vendor_basis: "live", vendor_live: "Claude" },
    ], members, "b");
    assert.equal(swappedToClaude.seatInfo?.seat, "main", "实跑切到 Claude 时应识别 Claude 座位");
    assert.equal(swappedToClaude.quotaSeat, "Claude");
  } finally {
    delete globalThis.ClaudeSeats;
  }
});
