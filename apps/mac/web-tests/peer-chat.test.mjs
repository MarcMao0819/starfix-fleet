import assert from 'node:assert/strict';
import test from 'node:test';
import {memberView} from '../Sources/FleetApp/Resources/web/fleet.js';

import {mountChat} from './peer-chat-harness.mjs';
import {Doc} from './fake-dom.mjs';

test('外舰组在主窗和停靠镜像都有徽章、互加两行、上游悬停和待送条数', async () => {
  const t = await mountChat();
  const dock = t.document.createElement('section');
  t.chat.paintGroup(dock);
  for (const group of [t.group, dock]) {
    assert.equal(group.all('peer-chat-row').length, 6);
    assert.equal(group.all('peer-chat-badge').length, 6);
    assert.match(group.textContent, /外舰.*非本舰队.*我加的/);
    assert.match(group.textContent, /Aster 的上游书记.*加我的/);
    assert.match(group.textContent, /待送 2/);
    assert.match(group.all('peer-chat-row')[1].title, /AbCdEf12/);
    assert.match(group.all('peer-chat-row')[0].title, /Aster.*Desk.*两条通道/);
  }
  t.peers.peers[3].queued = 0;
  await t.poll(5000);
  assert.doesNotMatch(t.group.textContent, /待送/);
});

test('停靠栏点同一外舰仍唤起主窗，主窗点选不重复唤起', async () => {
  const t = await mountChat();
  const dock = new Doc().createElement('section');
  t.chat.paintGroup(dock);
  t.group.all('peer-chat-row')[1].click();
  assert.deepEqual(t.sent, []);
  dock.all('peer-chat-row')[1].click();
  assert.deepEqual(t.sent, [{type:'moduleLayout', command:'present', id:'member'}]);
  assert.equal(t.pane.hidden, false);
  t.input('从停靠栏发话');
  t.pane.querySelector('.send-btn').click();
  assert.equal(t.sent.at(-1).type, 'peerSay');
  assert.equal(t.sent.at(-1).peer, t.peers.peers[1].id);
});

test('外舰行不进 @ 全体、本地人数或群发的成员名单', async () => {
  const t = await mountChat();
  assert.equal(t.group.all('peer-chat-row').length, t.peers.peers.length);
  const recipients = memberView({members:t.F.state.members}, t.F.state.members).filter(row => row.key);
  assert.deepEqual(recipients.map(row => row.key), ['local']);
  for (const row of t.group.all('peer-chat-row')) {
    assert.equal(row.dataset.key, undefined);
    assert.equal(row.classList.contains('mrow'), false);
  }
});

test('四态、离线三种小字、连接中覆盖和 waiting 算忙', async () => {
  const t = await mountChat();
  const rows = () => t.group.all('peer-chat-row');
  const states = () => rows().map(row => row.dataset.live);
  assert.deepEqual(states(), ['busy','online','idle','offline','offline','offline']);
  assert.match(rows()[3].textContent, /离线 · 上次在线 08:30/);
  assert.match(rows()[4].textContent, /还没连上过/);
  assert.match(rows()[5].textContent, /对方书记没在跑/);
  t.peers.peers[0].secretary_live = 'waiting';
  await t.poll(5000);
  assert.equal(states()[0], 'busy');
  t.win.FleetRemote = {isOfflineTransition:id => id === 'desk-a'};
  t.chat.refresh();
  assert.equal(states()[0], 'offline');
});

test('外舰对话面板里没有小飞机元素或小飞机发送请求', async () => {
  const t = await mountChat();
  await t.open();
  t.input('Hello');
  t.pane.querySelector('.send-btn').click();
  const walk = n => [n, ...n.children.flatMap(walk)];
  assert.ok(walk(t.pane).some(n => n.classList.contains('chat-bubble')));
  assert.equal(walk(t.pane).some(n => /plane/i.test(n.className + n.id)), false);
  assert.deepEqual(t.sent.map(p => p.type), ['peerSay']);
});

test('排队送到后原地改状态，保留气泡节点并按 seq 排', async () => {
  const t = await mountChat();
  await t.open();
  const rows = () => t.pane.all('peer-chat-message');
  const before = rows();
  const index = before.findIndex(n => n.textContent.includes('对方上线后自动送到'));
  const row = t.log.messages.find(m => m.reason === 'offline');
  row.rev = ++t.log.next;
  row.state = 'delivered'; row.reason = null;
  await t.poll(2000);
  assert.equal(rows().length, before.length);
  assert.equal(rows()[index], before[index]);
  assert.match(rows()[index].textContent, /已送达/);
  assert.deepEqual(rows().map(n => +n.dataset.seq), t.log.messages.filter(m => m.kind === 'msg').map(m => m.seq));
  assert.match(t.requests.at(-1), new RegExp('since=' + (row.rev - 1) + '(&|$)'));
});

test('只有 exit 1 回填，发送立刻清空，迟到回执只认同一条请求', async () => {
  const t = await mountChat();
  await t.open();
  for (const [exit, code] of [[0,'DELIVERED'],[3,'OFF'],[4,'TIMEOUT'],[1,'INVALID']]) {
    const input = t.input('原文 ' + exit);
    const original = input.value;
    t.pane.querySelector('.send-btn').click();
    t.pane.querySelector('.send-btn').click();
    const msg = t.sent.at(-1);
    assert.deepEqual(msg, {type:'peerSay', text:original, peer:'desk-a', id:msg.id});
    assert.match(msg.id, /^[0-9a-f]{32}$/);
    assert.equal(input.value, '');
    t.F.receivePeerSay({id:'unknown',code,exit:1});
    assert.equal(input.value, '');
    t.F.receivePeerSay({id:msg.id, code, exit});
    assert.equal(input.value, exit === 1 ? original : '');
  }
  assert.equal(t.sent.length, 4);
});

test('输入限制按 UTF-8 字节、离线能发、撤销禁用', async () => {
  const t = await mountChat();
  await t.open('desk-c');
  assert.match(t.pane.textContent, /对方离线，发出的话会排队，上线后按顺序送到/);
  t.input('外'.repeat(1333) + 'x');
  const send = t.pane.querySelector('.send-btn');
  assert.equal(send.disabled, false);
  t.input('外'.repeat(1334));
  assert.equal(send.disabled, true);
  assert.match(t.pane.textContent, /2 字节/);
  await t.open('desk-e');
  assert.equal(t.pane.querySelector('textarea').disabled, true);
  assert.equal(send.disabled, true);
  assert.match(t.pane.textContent, /对方已撤销配对，发不进/);
});

const labels = [
  ["排队中，对方上线后自动送到", "Queued — will be delivered when they're back online"],
  ["排队中：对方没开远程来话，开了就送", "Queued: they haven't turned on Remote messages yet"],
  ["排队中：对方还没把本机公钥加进 authorized_keys", "Queued: they haven't added this Mac's key yet"],
  ["排队中：对方是旧版，要对方在设置里点同意", "Queued: they're on an older version and need to approve"],
  ["排队中：对方现在没有书记", "Queued: they have no secretary right now"],
  ["排队中：对方书记这次没接上，过一会儿再试", "Queued: their secretary couldn't take it; retrying shortly"],
  ["排队中：对方电脑的主机指纹将在首次连接时自动记下", "Queued: their host key will be recorded on first connection"],
  ["排队中：对方电脑的主机钥匙变了，先跟对方核对", "Queued: their host key changed — check with them first"],
  ["已送达", "Delivered"],
  ["已送达，对方书记正忙，排在它手上", "Delivered — their secretary is busy and has it queued"],
  ["已送到对方电脑，未确认对方书记收到", "Reached their computer; not confirmed their secretary got it"],
  ["未送出：排队太久已丢弃", "Not sent: expired in the queue"],
  ["发不进：对方已撤销配对", "Not sent: they revoked the pairing"],
  ["发不进：超过 4000 字节", "Not sent: over 4000 bytes"],
  ["发不进：这句话不能发", "Not sent: this message can't be sent"],
  ["负责人", "Owner"],
  ["书记", "Secretary"],
  ["外舰·Aster", "Aster"],
  ["外舰·Aster·负责人", "Aster · owner"],
  ["对方是旧版，收到的话不带负责人标记", "They're on an older version, so your messages won't show as from the owner"],
  ["当时没送出（升级前的记录）", "Not sent at the time (from before the update)"],
  ["…（只留了前 80 字）", "… (first 80 characters only)"],
  ["有 2 条排队太久没送出，已丢弃", "2 queued messages expired and were dropped"],
  ["对方第一次发话，已自动配上", "Paired automatically on their first message"],
  ["以下是升级前的往来记录，只留了前 80 字", "Earlier history from before the update (first 80 characters only)"],
];
for (const [index, lang] of ['zh','en'].entries()) {
  test('全部状态原因、系统提示、四种署名和升级前记录 ' + lang, async () => {
    const t = await mountChat(lang);
    await t.open();
    const statusIndex = [20,0,1,2,3,4,5,6,7,8,9,10,11,11,12,13,14,14];
    const messages = t.pane.all('peer-chat-message');
    const bySender = {owner:15, secretary:16, peer_secretary:17, peer_owner:18};
    const expected = t.log.messages.filter(row => row.kind === 'msg');
    assert.equal(messages.length, expected.length);
    for (const [i, node] of messages.entries()) {
      assert.equal(node.querySelector('.peer-chat-status').children[1].textContent, labels[statusIndex[i]][index]);
      assert.equal(node.querySelector('.peer-chat-sender').textContent,
        labels[bySender[expected[i].from]][index] + ' · 08:30');
    }
    for (const pair of labels) assert.ok(t.pane.textContent.includes(pair[index]), pair[index]);
    assert.doesNotMatch(t.pane.textContent, /peerChat\.|peer_secretary|peer_owner/);
  });
}

test('同名对话抬头只给上游加 fp8，中英切换和卡片切换均不串号', async () => {
  const t = await mountChat();
  const [card, upstream] = t.peers.peers;
  const title = t.pane.querySelector('.peer-chat-name');
  for (const [lang, name] of [['zh','Aster 的书记'], ['en',"Aster's secretary"]]) {
    t.F.state.lang = lang;
    await t.open(upstream.id);
    assert.equal(title.textContent, name + ' · AbCdEf12');
    await t.open(card.id);
    assert.equal(title.textContent, name);
  }
  upstream.fp8 = 'AbCdEf12more';
  card.fp8 = 'CARD1234';
  await t.poll(5000);
  assert.equal(title.textContent, "Aster's secretary");
  await t.open(upstream.id);
  assert.equal(title.textContent, "Aster's secretary · AbCdEf12");
  upstream.fp8 = null;
  await t.poll(5000);
  assert.equal(title.textContent, "Aster's secretary");
});
