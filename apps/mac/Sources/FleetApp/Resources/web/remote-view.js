// Enabled only with the Mac native bridge. Remote member keys never enter the local bridge's say/openTerminal routes.
(() => {
  if (!window.webkit?.messageHandlers?.fleet) return;
  const rail = document.querySelector('.rail');
  if (!rail) return;
  const tr = key => window.Fleet.tr(key, window.Fleet.state.lang);
  const hosts = new Map();
  const send = (type, fields = {}) => window.Fleet.postNative({type, ...fields});
  let groups;
  const el = (tag, text, doc = groups?.ownerDocument || document) => {
    const node = doc.createElement(tag);
    if (text) node.textContent = text;
    return node;
  };
  function button(text, action, doc) {
    const b = el('button', text, doc);
    b.type = 'button';
    b.addEventListener('click', action);
    return b;
  }
  const local = el('small', '本机', document);
  local.className = 'remote-local-label';
  local.hidden = true;
  rail.insertBefore(local, document.querySelector('#membersCol'));
  groups = el('section', '', document);
  groups.id = 'remoteHosts';
  groups.setAttribute('aria-label', tr('远程主机'));
  rail.insertBefore(groups, rail.querySelector('.rail-foot'));
  const add = button('添加远程主机…', () => send('remoteAdd'));
  const manage = el('button');
  manage.id = 'remoteManage';
  const controls = el('div');
  controls.id = 'remoteControls';
  manage.type = 'button';
  manage.popoverTargetElement = controls;
  controls.append(add);
  groups.append(manage, controls);
  const narrow = matchMedia('(max-width: 719px)');
  function sizeControls() {
    if (narrow.matches && groups.ownerDocument === document) controls.setAttribute('popover','auto');
    else {
      if (controls.hasAttribute('popover') && controls.matches?.(':popover-open')) controls.hidePopover?.();
      controls.removeAttribute('popover');
    }
  }
  narrow.addEventListener('change',sizeControls);
  sizeControls();
  const dialog = el('dialog', '', document), title = el('h3', '', document), transcript = el('article', '', document);
  const hint = el('p', '', document), box = el('textarea', '', document), result = el('p', '', document);
  const routing = el('p', '', document);
  routing.id = 'remoteDeliveryNote';
  function deliveryNote(data) {
    return data?.delivery === 'secretary' ? tr('这台机会把话一律转给对方书记') : '';
  }
  function updateRouting(data) {
    routing.textContent = deliveryNote(data);
    routing.hidden = !routing.textContent;
  }
  hint.id = 'remoteSendHint';
  box.id = 'remoteSendBox';
  result.id = 'remoteSendResult';
  let active;
  let sending = false;
  function syncRemoteSay() {
    say.disabled = sending || !active || !String(box.value || '').trim();
  }
  const say = button('发话', () => {
    const text = box.value;
    if (sending || !active || !text.trim()) return;
    sending = true;
    syncRemoteSay();
    result.textContent = tr('发送中…');
    if (send('remoteSay', {host: active.host, member: active.member, text, request: crypto.randomUUID()}) === false) {
      sending = false;
      syncRemoteSay();
      result.textContent = tr('没送到');
    }
  }, document);
  box.addEventListener('input', syncRemoteSay);
  dialog.id = 'remoteRead';
  dialog.className = 'first-card fleet-dialog';
  const close = button('关闭', () => dialog.close(), document), actions = el('div', '', document);
  close.className = 'btn'; say.className = 'btn primary'; actions.className = 'first-acts';
  actions.append(close, say);
  dialog.append(title, routing, transcript, hint, box, result, actions);
  document.body.append(dialog);
  function showSend(status) {
    sending = false;
    if (status && (status.code === 'sent' || status.code === 'duplicate')) {
      if (['DELIVERED', 'ALREADY_DELIVERED', 'QUEUED'].includes(status.result)) {
        box.value = '';
      }
      syncRemoteSay();
      result.textContent = tr(({
        DELIVERED: '已送到', ALREADY_DELIVERED: '已送到',
        QUEUED: '已排队，对方这一步做完就看到',
        TARGET_INTERACTIVE: '对方正在确认，没发',
        TARGET_STATE_UNKNOWN: '看不出对方现在的状态，没发',
        COMPOSER_BUSY_ABORT: '没送到，对方正忙',
        UNSUPPORTED: '这种终端接不了，换 WezTerm 或 WSL',
      })[status.result] || '没送到');
      return;
    }
    if (status && status.code === 'invalid') {
      syncRemoteSay();
      result.textContent = tr(status.text || '没送到');
      return;
    }
    const paired = status && status.code === 'paired';
    hint.hidden = paired;
    box.hidden = !paired;
    say.hidden = !paired;
    syncRemoteSay();
    result.textContent = '';
    hint.textContent = paired ? '' : tr((status && status.text) || '那台电脑还没允许这台 Mac 发话，到那台上点允许');
  }
  dialog.addEventListener('close', () => {
    sending = false;
    syncRemoteSay();
    window.FleetModules?.closeDialog?.(dialog);
    if (active) send('remoteMember', {host: active.host, member: ''});
    active = null;
  });
  function open(host, member, anchor) {
    active = {host, member: member.key, terminalNote: member.terminal_note};
    title.textContent = member.name;
    updateRouting(hosts.get(host).data);
    transcript.textContent = tr('正在读取…');
    box.value = '';
    const known = hosts.get(host).permit;
    if (member.terminal_note) showSend({text: member.terminal_note});
    else if (known && known.code === 'paired') showSend(known);
    else {
      showSend(known || {text: '正在询问那台电脑允不允许发话…'});
      send('remoteAnnounce', {host});
    }
    if (controls.hasAttribute('popover') && controls.matches?.(':popover-open')) controls.hidePopover?.();
    if (!anchor || anchor.ownerDocument === document || !window.FleetModules?.openDialog?.(anchor, dialog)) {
      dialog.showModal();
    }
    send('remoteMember', active);
  }
  function draw(host, data) {
    host.data = data;
    host.content.replaceChildren();
    const isOn = Array.isArray(data.members) || data.connecting;
    host.content.append(button(tr(isOn ? '断开' : '连接'), () => send(isOn ? 'remoteDisconnect' : 'remoteConnect', {host: host.id})),
      button(tr('编辑'), () => send('remoteEdit', {host: host.id})),
      button(tr('移除'), () => send('remoteRemove', {host: host.id})));
    if (host.peer?.address_unreachable) host.content.append(el('p', tr('离线：现在连不上这个地址')));
    else if (data.error || data.connecting) host.content.append(el('p', data.error || tr('连接中…')));
    // Any line on the reader's input makes it fetch the board at once; keep the open transcript's member.
    const refresh = () => send('remoteMember', {host: host.id, member: active?.host === host.id ? active.member : ''});
    if (window.FleetRemotePeer) host.content.append(window.FleetRemotePeer.card({host, data, el, button, send, refresh}));
    if (Array.isArray(data.members) && !data.members.length) host.content.append(el('p', tr('主机尚无已登记成员')));
    const note = deliveryNote(data);
    if (note && data.members?.length) host.content.append(el('p', note));
    if (active?.host === host.id) updateRouting(data);
    for (const member of data.members || []) {
      const state = member.terminal_note ? member.terminal_note : ({busy: '忙', idle: '空闲', waiting: '等你确认'}[member.live] || '状态未知');
      const b = button(member.name + ' · ' + tr(state), () => {
        if (member.role === 'secretary' && host.peer?.secretary?.key === member.key) {
          const detached = b.ownerDocument !== document;
          window.Fleet.openPeerChat(host.id);
          if (detached) send('moduleLayout', {command: 'present', id: 'member'});
        } else {
          open(host.id, member, b);
        }
      });
      b.className = 'person';
      host.content.append(b);
    }
  }
  const recent = el('details'), history = el('div');
  recent.append(el('summary', '最近的远程发话'), history);
  recent.hidden = true;
  controls.prepend(recent);
  const paint = window.Fleet.state.onUpdate;
  let previousBoard, lastLanguage;
  function localize() {
    const language = window.Fleet.state.lang;
    if (lastLanguage === language) return;
    lastLanguage = language;
    local.textContent = tr('本机'); add.textContent = tr('添加远程主机…');
    groups.setAttribute('aria-label',tr('远程主机'));
    manage.title = tr('远程主机'); manage.setAttribute('aria-label',manage.title);
    recent.firstChild.textContent = tr('最近的远程发话');
    say.textContent = tr('发话'); close.textContent = tr('关闭');
    box.setAttribute('aria-label', tr('发话'));
    for (const host of hosts.values()) draw(host, host.data || {});
    if (active) openText();
  }
  function openText() {
    const host = hosts.get(active.host);
    showSend(active.terminalNote ? {text: active.terminalNote} : host?.permit);
    if (active.result && !active.terminalNote) showSend(active.result);
    if (active.messages) window.FleetRemote.update({host:active.host, data:active.messages});
    else transcript.textContent = tr('正在读取…');
  }
  localize();
  window.Fleet.state.onUpdate = () => {
    paint?.();
    localize();
    const board = window.Fleet.state.board;
    if (!board || board === previousBoard) return;
    previousBoard = board;
    const rows = (board.chat || []).filter(c => typeof c.from === 'string' && c.from.startsWith('remote:')).slice(-10).reverse();
    recent.hidden = !rows.length;
    history.replaceChildren(...rows.map(c => el('p', [c.ts, c.from, '→', c.to, c.text].join(' '))));
  };
  window.FleetRemote = {
    syncLayout: sizeControls,
    isAddressLabel(id, label) {
      return !!label && hosts.get(id)?.address === label;
    },
    addressUnreachable(id) { return !!hosts.get(id)?.peer?.address_unreachable; },
    isOfflineTransition(id) {
      const host = hosts.get(id);
      return !!(host?.peer?.address_unreachable || host?.data?.connecting || host?.data?.error || host?.peer?.manual_off || host?.peer?.retry);
    },
    showCard(id) {
      const host = hosts.get(id);
      if (!host) return;
      window.FleetModules?.revealModule?.('remote');
      if (controls.hasAttribute('popover') && !controls.matches(':popover-open')) controls.showPopover();
      host.root.open = true;
      host.root.scrollIntoView({block:'nearest'});
      host.root.querySelector('summary')?.focus();
    },
    list(rows) {
      const ids = new Set(rows.map(r => r.id));
      for (const [id, host] of hosts) if (!ids.has(id)) {
        host.root.remove(); hosts.delete(id);
        if (active?.host === id) dialog.close();
      }
      local.hidden = !rows.length;
      for (const row of rows) {
        const existing = hosts.get(row.id);
        if (existing) {
          Object.assign(existing, row);
          existing.root.firstChild.textContent = row.address;
          continue;
        }
        const root = el('details'), content = el('div');
        root.open = true;
        root.append(el('summary', row.address), content);
        controls.insertBefore(root, add);
        const host = {...row, root, content};
        hosts.set(row.id, host);
        draw(host, {});
      }
      window.FleetPeerView?.refresh();
    },
    update({host: id, data}) {
      const host = hosts.get(id);
      if (!host) return;
      if (data.peer) {
        host.peer = data.peer;
        draw(host, host.data || {});
        window.FleetPeerView?.refresh();
        return;
      }
      if (data.send_status) {
        const delivery = ['sent','duplicate','invalid'].includes(data.send_status.code);
        if (!delivery) host.permit = data.send_status;
        if (active?.host === id && !active.terminalNote) {
          active.result = delivery ? data.send_status : null;
          showSend(data.send_status);
        }
        if (data.send_status.code === 'stale') send('remoteAnnounce', {host: id});
        return;
      }
      if (data.error || data.connecting) host.permit = null;
      if (data.member) {
        if (active?.host !== id || active.member !== data.member) return;
        active.messages = data;
        const body = (data.messages || []).filter(m => m.text).map(m =>
          [m.time, tr({user: '用户', assistant: '助手'}[m.role] || m.role)].filter(Boolean).join(' · ') + '\n' + m.text).join('\n\n');
        const text = body || data.reason || tr('会话尚无可显示的消息');
        if (transcript.textContent !== text) transcript.textContent = text;
        return;
      }
      const signature = JSON.stringify(data);
      if (host.signature !== signature) {
        host.signature = signature;
        draw(host, data);
        window.FleetPeerView?.refresh();
      }
      if (active?.host === id && (data.error || (data.members && !data.members.some(m => m.key === active.member)))) {
        transcript.textContent = data.error || tr('这位成员已离开主机清单');
      }
    }
  };
})();
