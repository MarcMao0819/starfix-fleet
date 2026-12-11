// Shared conversation panel. Peer and member IDs belong to separate rosters.
(() => {
  const t = (key, values) => window.FleetRemotePeer.chatText(key, values);
  function element(doc, tag, cls, text) {
    const node = doc.createElement(tag);
    node.className = cls;
    if (text !== undefined) node.textContent = text;
    return node;
  }
  function add(parent, tag, cls, text) {
    const node = element(parent.ownerDocument, tag, cls, text);
    parent.appendChild(node);
    return node;
  }
  function button(parent, cls, label, click) {
    const node = add(parent, 'button', cls, label);
    node.type = 'button';
    node.addEventListener('click', click);
    return node;
  }
  const clock = at => {
    const date = new Date(at);
    return Number.isNaN(date.valueOf()) ? '' : [date.getHours(), date.getMinutes()].map(n => String(n).padStart(2, '0')).join(':');
  };
  // Older registrations can use the SSH destination as their display alias.
  function display(value) {
    const name = String(value || '').trim();
    return /[@:/]|\b[\w-]+\.[\w.-]+\b|[a-f\d]{16,}/i.test(name) ? '' : name;
  }
  const aliasOf = peer => (peer.kind === 'card' && window.FleetRemote?.isAddressLabel?.(peer.id, peer.alias))
    ? t('group') : display(peer.alias) || t('group');
  function upstreamFp8(peer) {
    return peer?.kind === 'upstream' && typeof peer.fp8 === 'string' ? peer.fp8.slice(0, 8) : '';
  }
  function nameOf(peer) {
    return t(peer.kind === 'upstream' && !peer.secretary_name ? 'upstream' : 'name', {alias:aliasOf(peer)});
  }
  function live(peer) {
    if (peer.connection !== 'connected') return 'offline';
    if (peer.kind === 'upstream') return 'online';
    if (window.FleetRemote?.isOfflineTransition?.(peer.id) || peer.secretary_live === 'exited') return 'offline';
    return ({busy:'busy', waiting:'busy', idle:'idle'})[peer.secretary_live] || 'online';
  }
  function subtitle(peer, state) {
    if (state !== 'offline') return t(state);
    if (peer.kind === 'card' && window.FleetRemote?.addressUnreachable?.(peer.id)) return t('addressUnreachable');
    if (peer.secretary_live === 'exited') return t('exited');
    return peer.last_connected_at ? t('lastSeen', {time:clock(peer.last_connected_at)}) : t('never');
  }

  const reasons = new Set(['off','not_authorized','not_paired_legacy','no_secretary','target_busy',
    'host_key_unknown','host_key_changed']);
  function statusKey(row) {
    if (row.state === 'queued') return reasons.has(row.reason) ? row.reason : 'offlineQueue';
    if (row.state === 'delivered') return row.reason === 'queued_at_target' ? row.reason : 'delivered';
    if (row.state === 'unconfirmed' || row.state === 'dropped') return row.state;
    if (row.legacy) return 'legacyFailed';
    return ['revoked','too_long'].includes(row.reason) ? row.reason : 'invalid';
  }
  const icons = {queued:'◷', delivered:'✓', unconfirmed:'✓', dropped:'−', failed:'×'};
  const replyKeys = {DELIVERED:'delivered', QUEUED:'queued_at_target', QUEUED_OFFLINE:'offlineQueue',
    OFF:'off', NOT_AUTHORIZED:'not_authorized', NOT_PAIRED:'not_paired_legacy', NO_SECRETARY:'no_secretary',
    TARGET_BUSY:'target_busy', HOST_KEY_UNKNOWN:'host_key_unknown', HOST_KEY_CHANGED:'host_key_changed',
    UNCONFIRMED:'unconfirmed', TIMEOUT:'timeout', REVOKED:'revoked', TOO_LONG:'too_long'};

  function buildPanel(pane, sendText, {decorate, jumpLabel} = {}) {
    const head = add(pane, 'header', 'chat-head');
    const who = add(head, 'div', 'who'), line = add(who, 'div', 'nm');
    const title = add(line, 'strong', 'peer-chat-name');
    const header = decorate?.(head, who, line);
    const log = add(pane, 'div', 'chat-transcript member-transcript');
    const hint = add(log, 'div', 'chat-empty');
    const items = add(log, 'div', 'chat-items');
    const jump = jumpLabel && button(pane, 'chat-jump', jumpLabel(), () => {
      log.scrollTop = log.scrollHeight;
      jump.hidden = true;
    });
    if (jump) {
      jump.hidden = true;
      log.addEventListener('scroll', () => { if (atBottom(log)) jump.hidden = true; });
    }
    const wrap = add(pane, 'div', 'composer-wrap');
    const guidance = add(wrap, 'p', 'peer-chat-guidance');
    const composer = add(wrap, 'div', 'composer');
    const well = add(composer, 'div', 'composer-well');
    const box = add(well, 'textarea', 'composer-input');
    box.rows = 2;
    const bar = add(well, 'div', 'cbar'), right = add(bar, 'div', 'cright');
    const send = button(right, 'send-btn', '↑', sendText);
    const result = add(wrap, 'div', 'hint');
    result.setAttribute('role', 'status');
    window.Fleet.bindEnterToSend(box, sendText);
    return {title, ...header, items, hint, log, jump, guidance, box, send, result};
  }

  function drawMessage(node, row, peer) {
    if (row.kind === 'note') {
      const key = row.note === 'dropped' ? 'droppedNote' : row.note;
      node.textContent = ['droppedNote','auto_paired','imported'].includes(key) ? t(key, {n:row.count}) : '';
      return;
    }
    const from = ['owner','secretary','peer_owner','peer_secretary'].includes(row.from) ? row.from : 'peer_secretary';
    const {foot} = drawBubble(node, {
      order:row.seq, direction:row.dir, at:row.at, sender:t(from, {alias:aliasOf(peer)}),
      text:row.text + (row.legacy ? t('truncated') : ''),
    }, content => {
      const foot = add(content, 'small', 'peer-chat-status');
      add(foot, 'i', 'peer-chat-icon').setAttribute('aria-hidden','true');
      add(foot, 'span', '');
      return foot;
    });
    foot.dataset.state = row.state;
    foot.firstChild.textContent = row.reason === 'host_key_changed' ? '⚠' : icons[row.state] || '';
    foot.children[1].textContent = t(statusKey(row));
    foot.title = foot.children[1].textContent;
  }

  function drawBubble(node, {order, direction, at, sender, text}, makeFooter) {
    node.dataset.seq = String(order);
    node.dataset.direction = direction;
    let content = node.firstChild;
    if (!content) {
      content = add(node, 'div', 'peer-chat-content');
      add(content, 'small', 'peer-chat-sender');
      add(content, 'div', 'chat-bubble');
      makeFooter?.(content);
    }
    const [label, body, foot] = content.children;
    label.textContent = sender + (at ? ' · ' + clock(at) : '');
    if (body.textContent !== text) body.textContent = text;
    return {body, foot};
  }

  function putRow(items, rows, key, row, order, message = true) {
    let entry = rows.get(key);
    if (entry && entry.row.rev > row.rev) return;
    if (!entry) {
      const node = element(items.ownerDocument, 'div', message ? 'peer-chat-message' : 'chat-notice');
      // Notes retain their original place. Only a new message needs an insertion point.
      const before = message && [...items.children].find(n => Number(n.dataset.seq) > order);
      items.insertBefore(node, before || null);
      entry = {node};
      rows.set(key, entry);
    }
    entry.row = row;
    return entry;
  }

  const atBottom = log => log.scrollHeight - log.scrollTop - log.clientHeight < 12;
  function restoreDraft(drafts, key, text, editor) {
    const draft = editor?.value ?? drafts.get(key);
    const recovered = draft ? text + '\n' + draft : text;
    drafts.set(key, recovered);
    if (editor) editor.value = recovered;
  }

  function read(board, namespace, path, signal) {
    const url = window.MemberRules.endpoint(board, namespace + '/' + path);
    if (url) return window.BoardRequest.fetch(url, {cache:'no-store', signal});
  }

  function connect({group, pane, enter, leave, rosterChanged}) {
    const F = window.Fleet;
    const view = buildPanel(pane, submit, {decorate(head, who, line) {
      return {
        badge:add(line, 'span', 'peer-chat-badge'),
        notice:add(who, 'div', 'meta'),
        legacy:add(who, 'div', 'meta'),
        back:button(head, 'btn', '×', () => leave()),
      };
    }});
    const drafts = new Map(), pending = new Map(), results = new Map();
    let peers = [], board, readingPeers, active, timer, groupStamp, language;
    let menu, menuEvents;
    const peerFor = id => peers.find(peer => peer.id === id);
    const current = () => active && peerFor(active.id);
    function dismissMenu() {
      menuEvents?.abort();
      menu?.remove();
      menu = null;
    }
    function showMenu(event, peer, open) {
      event.preventDefault();
      event.stopPropagation();
      dismissMenu();
      const doc = event.currentTarget.ownerDocument;
      const pop = menu = add(doc.body, 'div', 'peer-chat-menu');
      pop.setAttribute('popover','manual');
      menuEvents = new AbortController();
      const options = {capture:true, signal:menuEvents.signal};
      doc.addEventListener('pointerdown', e => { if (!pop.contains(e.target)) dismissMenu(); }, options);
      doc.addEventListener('keydown', e => { if (e.key === 'Escape') dismissMenu(); }, options);
      doc.defaultView.addEventListener('blur', dismissMenu, {signal:menuEvents.signal});
      const action = (key, fn) => button(pop, '', t(key), () => { dismissMenu(); fn(); });
      action('open', open);
      if (peer.kind === 'card') action('settings', () => window.FleetRemote?.showCard(peer.id));
      else action('incoming', () => F.postNative({type:'openPeerSettings'}));
      pop.addEventListener('toggle', e => { if (e.newState === 'closed' && menu === pop) dismissMenu(); });
      pop.showPopover();
      pop.style.left = Math.max(0, Math.min(event.clientX, doc.documentElement.clientWidth - pop.offsetWidth)) + 'px';
      pop.style.top = Math.max(0, Math.min(event.clientY, doc.documentElement.clientHeight - pop.offsetHeight)) + 'px';
    }
    function paintGroup(target) {
      target.replaceChildren();
      target.hidden = !peers.length;
      if (!peers.length) return;
      add(target, 'strong', 'peer-chat-group-title', t('group'));
      for (const peer of peers) {
        const state = live(peer);
        const mutual = peers.some(p => p.kind !== peer.kind && p.alias === peer.alias);
        const open = () => {
          F.openPeerChat(peer.id);
          // The dock is a separate document. The peer composer lives in the main window.
          if (target.ownerDocument !== pane.ownerDocument) {
            F.postNative({type:'moduleLayout', command:'present', id:'member'});
          }
        };
        const row = button(target, 'peer-chat-row', '', open);
        row.dataset.peer = peer.id;
        row.dataset.live = state;
        row.setAttribute('aria-current', String(peer.id === active?.id));
        row.title = [aliasOf(peer), display(peer.secretary_name) || nameOf(peer),
          upstreamFp8(peer), mutual && t('mutual')].filter(Boolean).join(' · ');
        add(row, 'span', 'peer-chat-avatar', t('avatar'));
        const info = add(row, 'span', 'peer-chat-info');
        add(info, 'span', 'peer-chat-name', nameOf(peer));
        add(info, 'span', 'peer-chat-badge', t('badge'));
        if (mutual) add(info, 'small', 'peer-chat-link', t(peer.kind === 'card' ? 'added' : 'adder'));
        add(info, 'span', 'peer-chat-live', subtitle(peer, state));
        if (peer.queued > 0) add(row, 'small', 'peer-chat-count', t('queuedCount', {n:peer.queued}));
        row.addEventListener('contextmenu', e => showMenu(e, peer, open));
      }
    }
    function syncInput() {
      const peer = current();
      const excess = new TextEncoder().encode(view.box.value || '').length - 4000;
      view.box.disabled = !peer || peer.revoked_by_peer;
      view.send.disabled = view.box.disabled || excess > 0 || !view.box.value?.trim();
      view.guidance.textContent = !peer ? t('unavailable') : peer.revoked_by_peer ? t('revokedHint')
        : excess > 0 ? t('excess', {n:excess}) : live(peer) === 'offline' ? t('offlineHint') : '';
      view.guidance.hidden = !view.guidance.textContent;
      const key = results.get(active?.id)?.key;
      view.result.textContent = key ? t(key) : '';
    }
    view.box.addEventListener('input', syncInput);
    function refresh() {
      if (board !== F.state.boardUrl) { switchBoard(); return; }
      const stamp = JSON.stringify([F.state.lang, active?.id, peers.map(p =>
        [p.id, p.kind, p.alias, aliasOf(p), p.secretary_name, p.fp8, p.queued, live(p), subtitle(p, live(p))])]);
      if (stamp !== groupStamp) {
        groupStamp = stamp;
        paintGroup(group);
        rosterChanged();
      }
      if (!active) return;
      const peer = current();
      const name = peer ? t('name', {alias:aliasOf(peer)}) : t('group');
      view.title.textContent = [name, upstreamFp8(peer)].filter(Boolean).join(' · ');
      view.badge.textContent = t('badge');
      view.notice.textContent = t('notice');
      view.legacy.textContent = peer?.legacy ? t('legacy') : '';
      view.legacy.hidden = !peer?.legacy;
      view.back.setAttribute('aria-label', t('close'));
      view.back.title = t('close');
      view.box.placeholder = t('write');
      view.box.setAttribute('aria-label', view.box.placeholder);
      view.send.setAttribute('aria-label', t('send'));
      view.hint.textContent = active.hint ? t(active.hint) : '';
      view.hint.hidden = !active.hint;
      const identity = JSON.stringify([F.state.lang, peer?.alias]);
      if (peer && language !== identity) {
        for (const entry of active.rows.values()) drawMessage(entry.node, entry.row, peer);
        language = identity;
      }
      syncInput();
    }
    function merge(page, session) {
      const peer = current();
      const bottom = atBottom(view.log);
      const first = !session.rows.size;
      for (const row of page.messages) {
        if (row.kind !== 'msg' && row.kind !== 'note') continue;
        const key = row.kind === 'note' ? 'note:' + row.rev : row.request_id;
        const entry = putRow(view.items, session.rows, key, row, row.seq, row.kind === 'msg');
        if (!entry) continue;
        drawMessage(entry.node, row, peer);
        if (results.get(peer.id)?.id === row.request_id) results.delete(peer.id);
      }
      if (bottom || first) view.log.scrollTop = view.log.scrollHeight;
    }
    async function readPeer(path, signal) {
      const response = await read(board, 'peer-chat', path, signal);
      if (!response) return;
      if (!response.ok) throw new Error('board request failed');
      return response.json();
    }
    async function pollLog() {
      const session = active;
      if (!session || !current() || session.request) return;
      const request = session.request = new AbortController();
      const timeout = setTimeout(() => request.abort(), 10000);
      try {
        let more;
        do {
          const query = new URLSearchParams({peer:session.id, since:session.since, limit:100});
          const page = await readPeer('log?' + query, request.signal);
          if (active !== session || F.state.boardUrl !== board) return;
          if (!page || page.peer !== session.id || !Array.isArray(page.messages) || !Number.isSafeInteger(page.next)) throw new Error('invalid log');
          more = page.more && page.next > session.since;
          merge(page, session);
          session.since = Math.max(session.since, page.next);
        } while (more);
        session.hint = session.rows.size ? '' : 'empty';
      } catch {
        if (session === active) session.hint = 'readError';
      } finally {
        clearTimeout(timeout);
        session.request = null;
        if (session === active) refresh();
      }
    }
    async function pollPeers() {
      if (board !== F.state.boardUrl) { switchBoard(); return; }
      if (!board || readingPeers) return;
      const request = readingPeers = new AbortController();
      const timeout = setTimeout(() => request.abort(), 10000);
      try {
        const data = await readPeer('peers', request.signal);
        if (request !== readingPeers || F.state.boardUrl !== board || !Array.isArray(data?.peers)) return;
        const hadPeer = current();
        peers = data.peers;
        refresh();
        if (active && !hadPeer && current()) pollLog();
      } catch {
        // Keep the last good roster during a transient board failure.
      } finally {
        clearTimeout(timeout);
        if (readingPeers === request) readingPeers = null;
      }
    }
    function close() {
      dismissMenu();
      if (!active) return;
      if (view.box.value) drafts.set(active.id, view.box.value);
      else drafts.delete(active.id);
      active.request?.abort();
      active = null;
      clearInterval(timer);
      pane.hidden = true;
      view.items.replaceChildren();
      refresh();
    }
    function switchBoard() {
      board = F.state.boardUrl;
      readingPeers?.abort(); readingPeers = null;
      peers = [];
      const wasOpen = !!active;
      close();
      drafts.clear(); pending.clear(); results.clear();
      refresh();
      if (wasOpen) leave();
      pollPeers();
    }
    F.openPeerChat = id => {
      if (typeof id !== 'string' || !/^[A-Za-z0-9._-]{1,64}$/.test(id)) return;
      if (board !== F.state.boardUrl) switchBoard();
      if (active?.id === id) return;
      close();
      active = {id, rows:new Map(), since:0, hint:'loading'};
      pane.hidden = false;
      enter();
      language = null;
      view.box.value = drafts.get(id) || '';
      refresh();
      if (!current()) pollPeers();
      pollLog();
      timer = setInterval(pollLog, 2000);
    };
    function submit() {
      syncInput();
      if (view.send.disabled) return;
      const peer = active.id, text = view.box.value;
      const id = Array.from(crypto.getRandomValues(new Uint8Array(16)), b => b.toString(16).padStart(2,'0')).join('');
      pending.set(id, {peer, text});
      results.set(peer, {id, key:'sending'});
      if (F.postNative({type:'peerSay', id, peer, text})) {
        drafts.delete(peer);
        view.box.value = '';
      } else {
        pending.delete(id);
        results.set(peer, {id, key:'invalid'});
      }
      syncInput();
    }
    F.receivePeerSay = ({id, code, exit}) => {
      const sent = pending.get(id);
      if (!sent || F.state.boardUrl !== board) return;
      pending.delete(id);
      const {peer, text} = sent;
      if (exit === 1) restoreDraft(drafts, peer, text, active?.id === peer ? view.box : null);
      if (results.get(peer)?.id === id) results.set(peer, {id, key:replyKeys[code] || 'invalid'});
      if (active?.id === peer) { syncInput(); pollLog(); }
    };
    switchBoard();
    setInterval(pollPeers, 5000);
    return {close, paintGroup, refresh,
      get isOpen() { return !!active; },
      get stamp() { return groupStamp; },
    };
  }
  window.FleetPeerChat = {connect, panel:{add, element, button, buildPanel, drawBubble, putRow, atBottom, restoreDraft, read}};
})();
