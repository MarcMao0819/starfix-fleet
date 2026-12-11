'use strict';

(() => {
  const connected = new Set();
  const selected = new Map();
  const versions = new Map();
  const busy = new Set();
  let notice, addDialog;
  function tell(text) { if (notice) notice.textContent = text; }
  async function api(msg) {
    const res = await fetch('/api/window', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(msg)});
    const data = await res.json();
    if (!res.ok) throw Error(data.error || '指挥台未能完成操作');
    return data;
  }
  async function list() {
    const res = await fetch('/api/remotes');
    if (!res.ok) throw Error('远程主机清单不可读');
    window.FleetRemote.list(await res.json());
  }
  async function remote(msg) {
    const id = msg.host, type = msg.type;
    if (type === 'remoteAdd') { addDialog.showModal(); return; }
    if (type === 'remoteMember') selected.set(id, msg.member);
    if (['remoteConnect', 'remoteDisconnect', 'remoteRemove'].includes(type)) {
      versions.set(id, (versions.get(id) || 0) + 1);
      connected.delete(id);
      selected.delete(id);
    }
    const version = versions.get(id);
    const update = data => {
      if (versions.get(id) === version) window.FleetRemote.update({host:id, data});
    };
    if (type === 'remoteConnect') update({connecting:true});
    try {
      const data = await api(msg);
      if (versions.get(id) !== version) return;
      if (type === 'remoteRemove') { await list(); return; }
      if (type === 'remoteConnect') connected.add(id);
      if (type === 'remoteSay' && selected.get(id) !== msg.member) return;
      if (type !== 'remoteMember' || msg.member) update(data);
    } catch (err) {
      if (versions.get(id) !== version) return;
      connected.delete(id);
      update({error:err.message});
      tell(err.message);
    }
  }
  async function poll() {
    await Promise.all([...connected].filter(id => !busy.has(id)).map(async id => {
      busy.add(id);
      try {
        await remote({type:'remotePoll',host:id});
        const member = selected.get(id);
        if (connected.has(id) && member) await remote({type:'remoteMember',host:id,member});
      } finally { busy.delete(id); }
    }));
    setTimeout(poll, 5000);
  }
  function importMatters() {
    const input = document.createElement('input');
    input.type = 'file'; input.accept = '.json';
    input.onchange = async () => {
      try {
        const file = input.files[0];
        if (!file) return;
        if (file.size > 3 << 20) throw Error('事项文件过大');
        await api({type:'importMatters',board:JSON.parse(await file.text())});
        window.FleetClient.matterChanged('事项已导入');
      } catch (err) { window.FleetClient.matterChanged(err.message); }
    };
    input.click();
  }
  function postMessage(msg) {
    const fleet = window.Fleet;
    if (msg.type.startsWith('remote')) { remote(msg); return; }
    switch (msg.type) {
      case 'say':
        api(msg).then(r => fleet.deliveryResult(msg.id,r.status)).catch(err => {tell(err.message); fleet.deliveryResult(msg.id,'failed');});
        return;
      case 'setRole':
        api(msg).then(() => {window.__onFleetSwitchResult(msg.id,'delivered'); fleet.refreshBoard();})
          .catch(err => window.__onFleetSwitchResult(msg.id,'failed',err.message));
        return;
      case 'matterAck': case 'matterAnswer':
        api(msg).then(() => window.FleetClient.matterChanged({id:msg.id,note:'已保存'}))
          .catch(err => window.FleetClient.matterChanged({id:msg.id,note:err.message}));
        return;
      case 'importMatters': importMatters(); return;
      case 'saveAttachment':
        api(msg).then(reply => window.FleetClient.attachmentSaved(reply))
          .catch(() => window.FleetClient.attachmentSaved({id:msg.id,error:'failed'}));
        return;
      case 'openTerminal':
        api(msg).catch(err => tell(err.message)); return;
      case 'newSecretary': case 'newCaptain': case 'importFleet':
        api({type:'openPane'}).then(() => tell('在新窗格里启动 Claude 或 Codex，回到指挥台即可选择成员。')).catch(err => tell(err.message)); return;
      case 'memberOpened': case 'ready': case 'setLang': case 'fetchUsage': return;
      case 'fetchBoard': tell('本机看板暂时不可读'); return;
      case 'fetchTranscript': fleet.receiveTranscript(msg.id,null); return;
      default: throw Error('此操作请在舰员的 WezTerm 窗格完成');
    }
  }
  // The shared remote-view script detects the bridge as it loads.
  window.webkit = {messageHandlers:{fleet:{postMessage}}};
  window.addEventListener('DOMContentLoaded', () => {
    const fleet = window.Fleet;
    const rail = document.querySelector('.rail-foot');
    const host = document.createElement('a');
    host.href = 'host.html'; host.textContent = '远程发话权限';
    const pane = document.createElement('button');
    pane.type = 'button'; pane.textContent = '打开舰员终端';
    pane.onclick = () => api({type:'openPane'}).catch(err => tell(err.message));
    rail.prepend(pane, host);
    notice = document.createElement('span'); notice.setAttribute('role','status');
    document.querySelector('.command-right').prepend(notice);
    addDialog = document.createElement('dialog');
    addDialog.innerHTML = '<form><h2>添加远程主机</h2><label>主机地址<input name="address" required></label><label>Windows 账号<input name="user" required></label><label>SSH 端口<input name="ssh_port" type="number" value="22" min="1" max="65535"></label><label>那台的看板端口<input name="port" type="number" min="1" max="65535" required></label><label>本机私钥的完整路径<input name="key" required></label><label>这台指挥台的称呼<input name="alias" maxlength="40" required></label><p role="status"></p><button type="submit">保存并连接</button> <button type="button">取消</button></form>';
    addDialog.querySelectorAll('label').forEach(label => {label.style.display='grid'; label.style.marginBottom='8px';});
    addDialog.querySelector('[type=button]').onclick = () => addDialog.close();
    addDialog.querySelector('form').onsubmit = async event => {
      event.preventDefault();
      const form = event.target;
      const button = form.querySelector('[type=submit]'); button.disabled = true;
      try {
        const {id} = await api({...Object.fromEntries(new FormData(form)),type:'remoteAdd'});
        await list(); addDialog.close(); form.reset();
        await remote({type:'remoteConnect',host:id});
      } catch(err) { form.querySelector('[role=status]').textContent = err.message; }
      finally {button.disabled = false;}
    };
    document.body.append(addDialog);
    const paint = fleet.state.onUpdate;
    fleet.state.onUpdate = () => {
      if (fleet.state.board) fleet.state.members = fleet.state.board.members || [];
      paint();
      const members = fleet.state.members || [];
      const nodes = fleet.memberView(fleet.state.board, members);
      const loose = nodes.filter(n => n.key && !n.lead && !n.captainKey);
      const col = document.querySelector('#membersCol');
      let group = col.querySelector('.loose-crew');
      if (!group && loose.length) {
        group = document.createElement('div'); group.className = 'loose-crew'; col.append(group);
      }
      if (group) fleet.renderMemberRows(document, group, loose, fleet.state.lang, null);
      document.querySelector('#clientTitle').textContent = 'Starfix';
    };
    document.title = 'Starfix';
    fleet.setBoard(location.origin);
    list().catch(err => tell(err.message));
    poll();
  }, {once:true});
})();
