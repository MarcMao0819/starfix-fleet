'use strict';

const CONFIRM = '打开以后，配对过的那台 Mac 上的 Fleet 能往这台电脑的舰队里发话，等于能让它们干活。确定打开吗？';
document.getElementById('back').hidden = !sessionStorage.getItem('starfix-window');
const banner = document.getElementById('banner');
const state = document.getElementById('state');
const paired = document.getElementById('paired');
const recent = document.getElementById('recent');
const pair = document.getElementById('pair');
const pairText = document.getElementById('pairText');
let waiting = null;

function line(text) {
  const item = document.createElement('li');
  item.textContent = text;
  return item;
}

async function post(path, body) {
  await fetch(path, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body || {})});
  refresh();
}

function draw(data) {
  document.getElementById('port').textContent = data.port ? '另一台指挥台上要填的看板端口为 ' + data.port : '';
  const rows = Array.isArray(data.paired) ? data.paired : [];
  banner.hidden = !data.enabled;
  banner.textContent = '远程发话已开 · ' + rows.length + ' 台';
  state.textContent = data.enabled ? '发话已打开。' : '发话是关的。';
  paired.replaceChildren(...rows.map(row => {
    const item = line(row.alias + ' · ' + row.fingerprint);
    const button = document.createElement('button');
    button.type = 'button';
    button.textContent = '撤掉';
    button.addEventListener('click', () => post('/api/host-revoke', {fingerprint: row.fingerprint}));
    item.append(' ', button);
    return item;
  }));
  const words = {
    DELIVERED: '送到', QUEUED: '排队', TARGET_INTERACTIVE: '对方正在确认，没发',
    TARGET_STATE_UNKNOWN: '看不出状态，没发', UNSUPPORTED: '这种终端接不了',
    NOT_PAIRED: '还没允许', OFF: '发话没开', STALE: '凭据已作废', COMPOSER_BUSY_ABORT: '输入框已有草稿，保留原文',
    PASTE_NOT_VERIFIED: '粘贴尚未核实，未回车', UNCONFIRMED: '没送到',
  };
  const events = Array.isArray(data.recent) ? data.recent : [];
  recent.replaceChildren(...events.slice().reverse().map(row => line(
    [row.at, row.alias, '→', row.member, words[row.result] || '没送到'].join(' '))));
  const next = (Array.isArray(data.pending) ? data.pending : [])[0];
  if (next && (!pair.open || waiting !== next.fingerprint)) {
    waiting = next.fingerprint;
    pairText.textContent = next.alias + '（别名 ' + next.alias + '、钥匙指纹 ' + next.fingerprint + '）想往这台电脑的舰队里发话，允许吗';
    if (!pair.open) pair.showModal();
  }
  if (!next && pair.open) pair.close();
}

async function refresh() {
  const reply = await fetch('/api/host-status');
  if (reply.ok) draw(await reply.json());
}

document.getElementById('ask').addEventListener('click', () => document.getElementById('confirm').showModal());
document.getElementById('cancel').addEventListener('click', () => document.getElementById('confirm').close());
document.getElementById('open').addEventListener('click', () => {
  document.getElementById('confirm').close();
  post('/api/host-enable', {confirm: CONFIRM});
});
document.getElementById('allow').addEventListener('click', () => post('/api/host-allow', {fingerprint: waiting}));
document.getElementById('refuse').addEventListener('click', () => post('/api/host-revoke', {fingerprint: waiting}));
banner.addEventListener('click', () => document.getElementById('log').showModal());
document.getElementById('closeLog').addEventListener('click', () => document.getElementById('log').close());
document.getElementById('stop').addEventListener('click', () => {
  document.getElementById('log').close();
  post('/api/host-disable', {});
});
refresh();
setInterval(refresh, 3000);
