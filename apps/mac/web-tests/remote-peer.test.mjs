import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { createContext, runInContext } from 'node:vm';

import { Fleet } from '../Sources/FleetApp/Resources/web/fleet.js';

import {mountChat} from './peer-chat-harness.mjs';

const web = new URL('../Sources/FleetApp/Resources/web/', import.meta.url);
const peerSrc = readFileSync(new URL('remote-peer.js', web), 'utf8');
const viewSrc = readFileSync(new URL('remote-view.js', web), 'utf8');

class El {
  constructor(doc, tag) {
    Object.assign(this, { ownerDocument: doc, tag, id: '', className: '', textContent: '', value: '', title: '',
      hidden: false, disabled: false, open: false, children: [], listeners: {}, attributes: {} });
  }
  get firstChild() { return this.children[0] || null; }
  append(...items) { this.children.push(...items); }
  prepend(...items) { this.children.unshift(...items); }
  replaceChildren(...items) { this.children = [...items]; }
  insertBefore(node) { this.children.push(node); }
  remove() {}
  setAttribute(k, v) { this.attributes[k] = v; }
  removeAttribute(k) { delete this.attributes[k]; }
  hasAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attributes, k); }
  addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
  dispatch(type, ev = {}) { for (const fn of this.listeners[type] || []) fn(ev); }
  click() { if (!this.disabled) this.dispatch('click', {}); }
  close() { this.shown = false; this.dispatch('close', {}); }
  showModal() { this.shown = true; }
  querySelector(sel) { return sel === '.rail-foot' ? this.foot : null; }
}

function mount(lang = 'zh', host = 'h1') {
  const created = [];
  const doc = {
    createElement(tag) { const e = new El(doc, tag); created.push(e); return e; },
    querySelector(sel) { return sel === '.rail' ? doc.rail : sel === '#membersCol' ? doc.membersCol : null; },
  };
  doc.body = doc.createElement('body');
  doc.rail = doc.createElement('aside');
  doc.rail.foot = doc.createElement('div');
  doc.membersCol = doc.createElement('div');
  const sent = [], opened = [];
  const win = {
    webkit: { messageHandlers: { fleet: {} } },
    document: doc,
    matchMedia: () => ({ matches: false, addEventListener() {} }),
    crypto: { randomUUID: () => 'req' },
    Fleet: { state: { lang }, openPeerChat(id) { opened.push(id); }, tr: Fleet.tr, postNative(msg) { sent.push(msg); return true; } },
  };
  const context = createContext({ window: win, document: doc, matchMedia: win.matchMedia, crypto: win.crypto, TextEncoder });
  runInContext(peerSrc, context);
  runInContext(viewSrc, context);
  win.FleetRemote.list([{ id: host, address: 'peer@desk', alias: '旁边那台' }]);
  const card = () => created.filter(e => e.className === 'peer-card').at(-1);
  const find = (root, pred) => {
    if (pred(root)) return root;
    for (const child of root.children || []) { const hit = find(child, pred); if (hit) return hit; }
    return null;
  };
  const all = (root, pred, out = []) => {
    if (pred(root)) out.push(root);
    for (const child of root.children || []) all(child, pred, out);
    return out;
  };
  const text = root => [root.textContent, ...(root.children || []).map(text)].filter(Boolean).join(' ');
  const update = data => win.FleetRemote.update({ host, data });
  return { win, doc, sent, opened, created, card, find, all, text, update };
}

// Messages are built inside the page realm; compare their plain JSON shape.
const plain = value => JSON.parse(JSON.stringify(value));
const ROSTER = [
  { key: 'sec', name: '书记甲', live: 'busy', role: 'secretary' },
  { key: 'crew', name: '舰员乙', live: 'idle', role: 'captain' },
];
const PEER = { secretary: null, release: '1076', log: [], running: null, result: null, online: true, manual_off: false, push: true };

test('PEER-SEC-FE: exactly one remote secretary is preselected and registered only on confirm', () => {
  const t = mount();
  t.update({ members: ROSTER });
  t.update({ peer: PEER });
  const card = t.card();
  assert.match(t.text(card), /对方的书记是 书记甲/);
  assert.equal(t.find(card, e => e.className === 'peer-pick'), null);
  assert.equal(t.sent.filter(m => m.type === 'remotePeerRegister').length, 0, 'nothing is written before the click');
  const register = t.find(card, e => e.className === 'peer-register');
  assert.equal(register.textContent, '登记为同事书记');
  register.click();
  assert.deepEqual(plain(t.sent.at(-1)), { type: 'remotePeerRegister', host: 'h1', member: 'sec' });
});

test('PEER-SEC-FE: several secretaries are chosen among secretaries only; none means explain and refresh', () => {
  const t = mount();
  t.update({ members: [...ROSTER, { key: 'sec2', name: '书记丙', live: 'idle', role: 'secretary' }] });
  t.update({ peer: PEER });
  let card = t.card();
  assert.match(t.text(card), /对方有 2 位书记，请挑一位/);
  const pick = t.find(card, e => e.className === 'peer-pick');
  assert.deepEqual(pick.children.map(o => o.value), ['', 'sec', 'sec2'], 'non-secretaries are not offered');
  const register = t.find(card, e => e.className === 'peer-register');
  assert.equal(register.disabled, true);
  pick.value = 'sec2';
  pick.dispatch('change');
  assert.equal(register.disabled, false);
  register.click();
  assert.deepEqual(plain(t.sent.at(-1)), { type: 'remotePeerRegister', host: 'h1', member: 'sec2' });

  t.update({ members: ROSTER.map(m => ({ ...m, role: 'captain' })) });
  card = t.card();
  assert.match(t.text(card), /对方 Starfix 里还没有书记，请对方先登记书记，再点刷新/);
  assert.equal(t.find(card, e => e.className === 'peer-pick'), null);
  assert.equal(t.find(card, e => e.className === 'peer-register'), null);
  t.find(card, e => e.className === 'peer-refresh').click();
  assert.deepEqual(plain(t.sent.at(-1)), { type: 'remoteMember', host: 'h1', member: '' });
});

test('PEER-SEC-FE: registered card shows live state, builds, pending reports and a conversation history entry', () => {
  const t = mount();
  t.update({ members: ROSTER, version: '1070', peer_outbox: { pending: 3, last_error: 'UNREACHABLE', last_ok_at: null } });
  const log = Array.from({ length: 25 }, (_, i) => ({ ts: '1999-01-02T10:00:00+08:00', dir: i % 2 ? 'report_in' : 'out', code: 'DELIVERED', preview: '第' + i + '条' }));
  t.update({ peer: { ...PEER, secretary: { key: 'sec', name: '书记甲' }, log } });
  const card = t.card();
  const body = t.text(card);
  assert.match(body, /书记甲 忙/);
  assert.match(body, /已连接/);
  const pushButton = t.find(card, e => e.className === 'peer-push');
  assert.equal(pushButton.textContent, '推送更新 1070 → 1076');
  assert.equal(pushButton.title, '推送更新（对方 1070 → 本机发布 1076）');
  assert.equal(pushButton.attributes['aria-label'], pushButton.title);
  assert.match(body, /3 条汇报待投/);
  assert.match(body, /上次没投进：连不上那台电脑/);
  const history = t.find(card, e => e.className === 'peer-open-chat');
  assert.equal(history.textContent, '打开对话');
  history.click();
  assert.deepEqual(t.opened, ['h1']);
  assert.doesNotMatch(body, /往来记录|第0条/);
  t.find(card, e => e.className === 'peer-drop').click();
  assert.deepEqual(plain(t.sent.at(-1)), { type: 'remotePeerUnregister', host: 'h1' });
  t.find(card, e => e.className === 'peer-push').click();
  assert.deepEqual(plain(t.sent.at(-1)), { type: 'remotePeerPush', host: 'h1' });
});

test('推送按钮和历史同时保留版本号与构建号', () => {
  const t = mount();
  t.update({ members: ROSTER, version: 1070, app_version: '3.4.4' });
  const log = [{dir: 'push', code: 'prompted', preview: '1075', app_version: '3.4.3'}];
  t.update({peer: {...PEER, release_version: '3.4.5', secretary: {key: 'sec', name: '书记甲'}, log}});
  const push = t.find(t.card(), e => e.className === 'peer-push');
  assert.equal(push.textContent, '推送更新 3.4.4（1070） → 3.4.5（1076）');
  assert.equal(push.attributes['aria-label'], push.title);
  assert.match(t.text(t.card()), /3.4.3（1075）/);
});

test('PEER-SEC-FE: offline backoff and a missing release build are explained, push stays disabled', () => {
  const t = mount();
  t.update({ error: '已断开' });
  t.update({ peer: { ...PEER, online: false, release: null, secretary: { key: 'sec', name: '书记甲' }, retry: { seconds: 30, attempt: 2 } } });
  const card = t.card();
  assert.match(t.text(card), /已断开，30 秒后重连（第 2 次）/);
  assert.match(t.text(card), /书记甲 离线/);
  const push = t.find(card, e => e.className === 'peer-push');
  assert.equal(push.disabled, true);
  assert.equal(push.textContent, '推送更新 未知 → 未知');
  assert.match(push.title, /对方 未知 → 本机发布 未知/);
  assert.match(t.text(card), /读不到本机发布版本/);
});

test('PEER-SEC-FE: registered secretary row and both card actions open the same chat, other members keep their transcript', () => {
  const t = mount();
  t.update({members:ROSTER});
  t.update({peer:{...PEER, secretary:ROSTER[0]}});
  t.find(t.card(), e => e.className === 'peer-say').click();
  const people = t.created.filter(e => e.className === 'person').slice(-2);
  people[0].click();
  t.find(t.card(), e => e.className === 'peer-open-chat').click();
  assert.deepEqual(t.opened, ['h1','h1','h1']);
  assert.equal(t.created.find(e => e.id === 'peerSay'), undefined);
  assert.equal(t.sent.length, 0);
  people[1].click();
  assert.deepEqual(plain(t.sent.at(-1)), {type:'remoteMember', host:'h1', member:'crew'});
});

test('registered secretary row presents the opened chat only from the detached remote module', async () => {
  const chat = await mountChat();
  const t = mount('zh', chat.log.peer);
  t.win.Fleet.openPeerChat = chat.F.openPeerChat;
  t.update({ members: ROSTER });
  t.update({ peer: { ...PEER, secretary: ROSTER[0] } });
  const hosts = t.created.find(e => e.id === 'remoteHosts');
  const secretary = t.find(hosts, e => e.className === 'person' && e.textContent.startsWith(ROSTER[0].name));
  const openAndCheck = () => {
    secretary.click();
    assert.equal(chat.chat.isOpen, true);
    const selected = chat.group.all('peer-chat-row').find(row => row.getAttribute('aria-current') === 'true');
    assert.equal(selected?.dataset.peer, chat.log.peer);
  };
  openAndCheck();
  assert.deepEqual(t.sent, []);
  chat.chat.close();

  // Detaching adopts the existing module and its buttons into the popup document.
  const popupDocument = {};
  for (const node of t.all(hosts, () => true)) node.ownerDocument = popupDocument;
  openAndCheck();
  assert.deepEqual(plain(t.sent), [{ type: 'moduleLayout', command: 'present', id: 'member' }]);
});

test('a demoted registered secretary opens their own history and receives member-addressed messages', () => {
  const t = mount();
  t.update({ members: ROSTER, delivery: 'member' });
  t.update({ peer: PEER });
  t.find(t.card(), e => e.className === 'peer-register').click();
  assert.deepEqual(plain(t.sent.at(-1)), { type: 'remotePeerRegister', host: 'h1', member: 'sec' });
  t.update({ peer: { ...PEER, secretary: ROSTER[0] } });
  t.update({ members: [{ ...ROSTER[0], role: 'crew' }, ROSTER[1]], delivery: 'member' });
  t.update({ send_status: { code: 'paired' } });
  t.created.findLast(e => e.className === 'person' && e.textContent.startsWith(ROSTER[0].name)).click();
  assert.deepEqual(t.opened, []);
  assert.deepEqual(plain(t.sent.at(-1)), { type: 'remoteMember', host: 'h1', member: 'sec' });
  t.update({ member: 'sec', messages: [{ role: 'user', text: '成员自己的记录' }] });
  const dialog = t.created.find(e => e.id === 'remoteRead');
  assert.equal(dialog.shown, true);
  assert.match(t.find(dialog, e => e.tag === 'article').textContent, /成员自己的记录/);
  const box = t.find(dialog, e => e.id === 'remoteSendBox');
  box.value = '给所点成员';
  box.dispatch('input');
  t.find(dialog, e => e.className === 'btn primary').click();
  assert.deepEqual(plain(t.sent.at(-1)), {
    type: 'remoteSay', host: 'h1', member: 'sec', text: '给所点成员', request: 'req',
  });
});

test('PEER-SEC-FE: English card shows no Chinese copy, keys or full fingerprints', () => {
  const t = mount('en');
  t.update({ members: [{ key: 'sec-key', name: 'Desk', live: 'idle', role: 'secretary' }], version: '1070' });
  const log = [{ ts: '1999-01-02T10:00:00+08:00', dir: 'push', code: 'failed:sha256', preview: 'build' },
    { ts: '1999-01-02T10:00:00+08:00', dir: 'out', code: 'QUEUED', preview: 'hello' }];
  t.update({ peer: { ...PEER, secretary: { key: 'sec-key', name: 'Desk' }, log,
    result: { action: 'push', code: 'up_to_date', text: '对方已经是 1076' } } });
  const body = t.text(t.card());
  assert.doesNotMatch(body, /[一-鿿]/);
  assert.doesNotMatch(body, /sec-key|peer_secretary|fp8/);
  assert.match(body, /Peer secretary/);
  assert.match(body, /Desk Idle/);
  assert.match(body, /Update push: The remote computer is already up to date/);
  assert.doesNotMatch(body, /Update push →|failed:sha256/);
  t.find(t.card(), e => e.textContent === 'Open chat').click();
  assert.deepEqual(t.opened, ['h1']);
  assert.match(body, /Push update 1070 → 1076/);
});

const pushFailures = {
  upload_denied: ['对方看板拒收了安装包（没配对、凭据过期、对方正忙或包超过上限）', 'The remote board refused the update package (not paired, expired credentials, busy, or over the size limit)'],
  upload_timeout: ['传送安装包超时', 'The update upload timed out'],
  bad_release: ['本机安装包缺失或校验不通过', 'The local update package is missing or failed verification'],
  bad_package: ['对方没收到可核验的安装包', 'The remote computer could not verify the update package'],
};

for (const [languageIndex, language] of ['zh', 'en'].entries()) {
  test(`PUSH-NAT-FE: update failures read naturally in the result and history (${language})`, () => {
    const t = mount(language);
    t.update({ members: ROSTER, version: 1070 });
    const log = Object.keys(pushFailures).map(code => ({
      ts: '1999-01-02T10:00:00+08:00', dir: 'push', code: `failed:${code}`, preview: '1076',
    }));
    for (const [reason, copy] of Object.entries(pushFailures)) {
      t.update({ peer: { ...PEER, secretary: ROSTER[0], log,
        result: { action: 'push', code: `failed:${reason}`, text: reason } } });
      const history = t.find(t.card(), e => e.className === 'peer-push-history');
      assert.ok(history);
      const historyText = t.text(history);
      for (const words of Object.values(pushFailures)) assert.ok(historyText.includes(words[languageIndex]));
      assert.ok(t.all(t.card(), e => e.className === 'peer-note').some(e => e.textContent === (language === 'zh'
        ? `推送：没成功：${copy[languageIndex]}` : `Update push: Failed: ${copy[languageIndex]}`)));
      assert.doesNotMatch(t.text(t.card()), /upload_denied|upload_timeout|bad_release|bad_package|·/);
    }
  });
}

test('PEER-SEC-FE: a registered secretary who left or lost the role is flagged and can be replaced in place', () => {
  const t = mount();
  const registered = { ...PEER, secretary: { key: 'sec', name: '书记甲' } };
  t.update({ members: [{ key: 'new', name: '新书记', live: 'idle', role: 'secretary' }, ROSTER[1]] });
  t.update({ peer: registered });
  let card = t.card();
  assert.match(t.text(card), /已登记的书记不在对方名册里/);
  assert.match(t.text(card), /书记甲 不在对方名册里/);
  assert.match(t.text(card), /对方的书记是 新书记/);
  const again = t.find(card, e => e.className === 'peer-register');
  assert.equal(again.textContent, '重新登记');
  again.click();
  assert.deepEqual(plain(t.sent.at(-1)), { type: 'remotePeerRegister', host: 'h1', member: 'new' });

  t.update({ members: [{ ...ROSTER[0], role: 'captain' }, ROSTER[1]] });
  card = t.card();
  assert.match(t.text(card), /已登记的那位在对方名册里已不是书记/);
  assert.equal(t.find(card, e => e.className === 'peer-pick'), null, 'the stale key and non-secretaries are not offered');
  assert.ok(t.find(card, e => e.className === 'peer-refresh'));

  t.update({ members: ROSTER });
  card = t.card();
  assert.equal(t.find(card, e => e.className === 'peer-stale'), null);
  assert.equal(t.find(card, e => e.className === 'peer-register'), null);
});

test('PEER-SEC-FE: a registration the Mac refuses as not a secretary is explained on the card', () => {
  const t = mount();
  t.update({ members: ROSTER });
  t.update({ peer: { ...PEER, result: { action: 'register', code: 'NOT_SECRETARY', text: '' } } });
  assert.match(t.text(t.card()), /这位在对方名册里不是书记，没有登记/);
  assert.ok(t.find(t.card(), e => e.className === 'peer-register'), 'the user can still register the real secretary');
});

test('PEER-SEC-FE: with pushing updates switched off by the Mac, the card shows no push button or release note', () => {
  const t = mount();
  t.update({ members: ROSTER, version: '1070' });
  t.update({ peer: { ...PEER, push: false, release: null, secretary: { key: 'sec', name: '书记甲' } } });
  let card = t.card();
  assert.equal(t.find(card, e => e.className === 'peer-push'), null);
  assert.doesNotMatch(t.text(card), /推送更新|本机发布版本/);
  assert.ok(t.find(card, e => e.className === 'peer-say') && t.find(card, e => e.className === 'peer-drop'));
  const { push: _omitted, ...older } = PEER;
  t.update({ peer: { ...older, secretary: { key: 'sec', name: '书记甲' } } });
  card = t.card();
  assert.equal(t.find(card, e => e.className === 'peer-push'), null, 'no switch from the Mac means off');
});

const inboxFailures = [
  ['UNREGISTERED', '同事书记的登记已变更，请核对登记', 'The peer secretary registration has changed. Check the registration.'],
  ['UNSUPPORTED', '对方的 Starfix 版本太旧，取不到汇报，请对方升级', 'The remote Starfix version is too old to fetch reports. Ask them to update.'],
];
const localReportCauses = [
  ['READ_ONLY', '这把钥匙只能看，收不了汇报', 'This key only allows viewing. It cannot receive reports.'],
  ['NO_SECRETARY', '本机名册里没有唯一的书记', 'The local roster does not have exactly one secretary.'],
  ['NO_TARGET', '本机书记没有能接收汇报的终端', 'The local secretary has no terminal available to receive reports.'],
  ['COMPOSER_BUSY_ABORT', '本机书记的输入框正忙', 'The local secretary’s message box is busy.'],
  ['TARGET_INTERACTIVE', '本机书记的终端正在等人确认或选择', 'The local secretary’s terminal is waiting for a confirmation or a choice.'],
  ['TARGET_STATE_UNKNOWN', '看不出本机书记的终端现在是什么状态', 'The status of the local secretary’s terminal is unknown.'],
  ['TARGET_RATE_LIMITED', '本机书记的 AI 用量到上限了', 'The local secretary has reached the AI usage limit.'],
  ['SESSION_GONE', '找不到本机书记接收汇报的会话', 'The local secretary’s receiving session could not be found.'],
  ['SESSION_MISMATCH', '本机书记的当前会话和登记的对不上', 'The local secretary’s current session does not match the registered one.'],
];
for (const [code, zh, en] of [...inboxFailures, ...localReportCauses]) {
  test('PEER-NEXT-FE: inbox cause ' + code + ' in both languages', () => {
    for (const lang of ['zh', 'en']) {
      const t = mount(lang);
      t.update({ peer: { ...PEER, secretary: ROSTER[0] } });
      t.update({ members: ROSTER, peer_outbox: { pending: 1, last_error: code } });
      const expected = lang === 'zh' ? '上次没投进：' + zh : 'Last attempt: ' + en;
      assert.ok(t.find(t.card(), e => e.textContent === expected), code + ' ' + lang);
    }
  });
}

test('PEER-NEXT-FE: failed report exchanges render each imported report with its status and hover title', async () => {
  const log = localReportCauses.map(([code], i) => ({
    dir: 'report_in', code, preview: 'Report ' + (i + 1), request_id: (i + 1).toString(16).padStart(32, '0'),
  }));
  for (const lang of ['zh', 'en']) {
    const chat = await mountChat(lang);
    const t = mount(lang, chat.log.peer);
    // The import endpoint preserves the preview and id, and normalizes these failures to invalid.
    chat.log.messages = log.map((report, i) => ({
      rev: i + 1, seq: i + 1, request_id: report.request_id, kind: 'msg', dir: 'in', from: 'peer_secretary',
      at: '1999-01-02T08:30:00+08:00', text: report.preview, state: 'failed', reason: 'invalid',
      legacy: true, truncated: true,
    }));
    chat.log.next = log.length;
    t.win.Fleet.openPeerChat = chat.F.openPeerChat;
    t.update({ members: ROSTER });
    t.update({ peer: { ...PEER, secretary: ROSTER[0], log } });
    t.find(t.card(), e => e.className === 'peer-open-chat').click();
    await new Promise(resolve => setImmediate(resolve));
    const query = new URLSearchParams(chat.requests.at(-1).split('?')[1]);
    assert.equal(query.get('peer'), chat.log.peer);
    const rows = chat.pane.all('peer-chat-message');
    assert.equal(rows.length, log.length);
    const expected = lang === 'zh' ? '当时没送出（升级前的记录）' : 'Not sent at the time (from before the update)';
    const suffix = lang === 'zh' ? '…（只留了前 80 字）' : '… (first 80 characters only)';
    for (const [i, [code, zh, en]] of localReportCauses.entries()) {
      const status = rows[i].querySelector('.peer-chat-status');
      assert.equal(rows[i].querySelector('.chat-bubble').textContent, log[i].preview + suffix, code);
      assert.equal(status.dataset.state, 'failed', code);
      assert.equal(status.children[1].textContent, expected, code);
      assert.equal(status.title, expected, code);
      assert.equal(t.win.FleetRemotePeer.codeText(code, undefined, {report:true}),
        lang === 'zh' ? '汇报未送达：' + zh : 'Report not delivered: ' + en);
    }
  }
});

test('PEER-NEXT-FE: stale warning follows role presence and roster membership', () => {
  const t = mount();
  const member = { key: 'sec', name: '书记甲' };
  const demoted = '已登记的那位在对方名册里已不是书记';
  t.update({ peer: { ...PEER, secretary: member } });
  for (const [members, expected] of [
    [[{ ...member, role: '' }], demoted],
    [[{ ...member, role: 'crew' }], demoted],
    [[{ ...member, role: 'secretary' }], undefined],
    [[member], undefined],
    [[], '已登记的书记不在对方名册里'],
  ]) {
    t.update({ members });
    assert.equal(t.find(t.card(), e => e.className === 'peer-stale')?.textContent, expected);
  }
});

for (const lang of ['zh', 'en']) {
  test('PEER-NEXT-FE: failed peer say uses the contracted reason and restores text in the conversation (' + lang + ')', async () => {
    const t = await mountChat(lang);
    await t.open();
    for (const [code, zh, en] of [
      ['INVALID','发不进：这句话不能发',"Not sent: this message can't be sent"],
      ['TOO_LONG','发不进：超过 4000 字节','Not sent: over 4000 bytes'],
      ['REVOKED','发不进：对方已撤销配对','Not sent: they revoked the pairing'],
    ]) {
      const box = t.input('hello');
      t.pane.querySelector('.send-btn').click();
      t.F.receivePeerSay({id:t.sent.at(-1).id, code, exit:1});
      assert.equal(t.pane.querySelector('.hint').textContent, lang === 'en' ? en : zh);
      assert.equal(box.value, 'hello');
    }
  });
}

for (const lang of ['zh', 'en']) {
  for (const mode of ['secretary', 'member', undefined]) {
    test(`legacy member picker and message dialog use the declared delivery mode (${lang}, ${mode})`, () => {
      const t = mount(lang);
      const snapshot = {members: ROSTER};
      if (mode !== undefined) snapshot.delivery = mode;
      t.update(snapshot);
      t.update({send_status: {code: 'paired'}});
      const notice = lang === 'en' ? 'This machine forwards every message to its secretary.' : '这台机会把话一律转给对方书记';
      const list = t.created.find(e => e.className === 'person');
      const contents = t.created.find(e => e.children.includes(list));
      assert.equal(contents.children.some(e => e.textContent === notice), mode === 'secretary');
      list.click();
      const note = t.created.find(e => e.id === 'remoteDeliveryNote');
      assert.equal(note.hidden, mode !== 'secretary');
      assert.equal(note.textContent, mode === 'secretary' ? notice : '');
      const box = t.created.find(e => e.id === 'remoteSendBox');
      box.value = 'draft';
      box.dispatch('input');
      const dialog = t.created.find(e => e.id === 'remoteRead');
      t.find(dialog, e => e.className === 'btn primary').click();
      assert.deepEqual(plain(t.sent.at(-1)), {type: 'remoteSay', host: 'h1', member: 'sec', text: 'draft', request: 'req'});
      t.update({members: ROSTER, delivery: 'secretary'});
      assert.equal(note.textContent, notice);
      t.update({members: ROSTER});
      assert.equal(note.hidden, true);
    });
  }
}

test('NO_SECRETARY on an outgoing message describes the remote roster and the queued message', async () => {
  for (const lang of ['zh','en']) {
    const t = await mountChat(lang);
    await t.open();
    const box = t.input('hello');
    t.pane.querySelector('.send-btn').click();
    t.F.receivePeerSay({id:t.sent.at(-1).id, code:'NO_SECRETARY', exit:3});
    assert.equal(t.pane.querySelector('.hint').textContent,
      lang === 'zh' ? '排队中：对方现在没有书记' : 'Queued: they have no secretary right now');
    assert.equal(box.value, '');
  }
});

test('editing addresses the same card and fingerprints use the selected language', () => {
  for (const [lang, edit, missing, prefix] of [
    ['zh', '编辑', '主机指纹：首次连接时自动记下', '对方主机指纹'],
    ['en', 'Edit', 'Host key: recorded on first connection', 'Remote host key'],
  ]) {
    const t = mount(lang);
    assert.ok(t.text(t.card()).includes(missing));
    t.created.find(node => node.textContent === edit).click();
    assert.deepEqual(plain(t.sent.at(-1)), {type:'remoteEdit', host:'h1'});
    t.update({peer:{...PEER, fp8:'g2fNZv3R'}});
    assert.ok(t.text(t.card()).includes(prefix + ' g2fNZv3R'));
  }
});
