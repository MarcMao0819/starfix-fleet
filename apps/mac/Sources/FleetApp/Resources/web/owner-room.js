'use strict';

(() => {
  const {add, element, button, buildPanel, drawBubble, putRow, atBottom, restoreDraft, read} = window.FleetPeerChat.panel;
  const storageKey = 'starfix.memberChatPages';
  const maxMessageBytes = 16000;
  const logInterval = 2000;
  const waitingInterval = 650;
  const streamInterval = 260;
  const streamStaleMs = 90000;
  const clockInterval = 30000;
  const unsettled = new Set(['queued', 'pending-local', 'unconfirmed', 'untracked']);
  function deliveryUnsettled(delivery) {
    if (!delivery || typeof delivery !== 'object') return false;
    if (delivery.stage === 'queued' || delivery.stage === 'written') return true;
    return unsettled.has(delivery.state);
  }
  function revisitSince(rev, polls, rows, staleStream = () => false) {
    let since = rev;
    if (polls % 3 === 0) {
      for (const row of [...rows].slice(-200)) {
        if (deliveryUnsettled(row?.delivery) || staleStream(row)) since = Math.min(since, row.rev - 1);
      }
    }
    return Math.max(0, since);
  }
  const memberKey = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/;
  const openExtensions = /\.(html?|pdf|png|jpe?g|gif|webp|svg|mp4|mov)$/i;
  const words = {
    tabs:['成员对话', 'Member conversation'],
    conversation:['对话', 'Conversation'],
    room:['聊天室', 'Chat Room'],
    title:['只有你和 {name}', 'Just you and {name}'],
    waiting:['{name}还没回 · {n} 分钟', "{name} hasn't replied · {n} min"],
    justWaiting:['{name}还没回 · 不到 1 分钟', "{name} hasn't replied · under 1 min"],
    typing:['{name} 正在输入…', '{name} is typing…'],
    streamingTag:['正在输入…', 'Typing…'],
    interrupted:['没说完（中断）', 'Interrupted'],
    empty:['这里只有你和 {name} 的对话。他终端里的输出不会出现在这里。',
      'Only you and {name} talk here. Their terminal output never shows up here.'],
    write:['发给 {name}…', 'Message {name}…'],
    missing:['文件已不在：{name}', 'File no longer exists: {name}'],
    blank:['先写点什么', 'Type a message first'],
    off:['聊天室现在没开，话没发出去', 'The chat room is off; your message was not sent'],
    large:['正文超过 {n} 字节', 'Message exceeds {n} bytes'],
    loading:['正在读取…', 'Loading…'],
    readError:['聊天室读取失败，稍后重试', 'Could not load the chat room. Retrying…'],
    me:['我', 'Me'],
    flagNav:['Agent 回复导航', 'Agent reply navigation'],
    flagToc:['Agent 回复目录（{n}）', 'Agent Replies ({n})'],
    flagJumpHint:['点击跳转', 'Jump to'],
    flagTop:['↑ 开头', '↑ Top'],
    flagStickyTitle:['点击回到本条回复开头', 'Click to jump to the start of this reply'],
  };

  function capable(row) {
    return memberKey.test(row?.key || '') && Array.isArray(row.capabilities) && row.capabilities.includes('owner_room');
  }

  function waitingMinutes(since, now = Date.now()) {
    const start = typeof since === 'string' ? Date.parse(since) : NaN;
    return Number.isFinite(start) ? Math.max(0, Math.floor((now - start) / 60000)) : null;
  }

  function validPage(page, key) {
    return page?.member_key === key && typeof page.enabled === 'boolean' &&
      Number.isSafeInteger(page.rev) && page.rev >= 0 && Array.isArray(page.rows) &&
      page.rows.every(row => row && (row.member_key === undefined || row.member_key === key) &&
        (row.from !== 'member' || row.from_key === key));
  }

  function connect({mount, home, tabsHost, change, requestID, paintDelivery, nextVisible, onExternalSend, onExternalResult, now}) {
    const F = window.Fleet;
    const translation = (key, values = {}) => words[key][Number(F.state.lang === 'en')]
      .replace(/\{(\w+)\}/g, (token, name) => values[name] ?? token);
    const tr = key => F.tr(key, F.state.lang);
    const drafts = new Map(), rooms = new Map(), pending = new Map(), openings = new Map();
    const preferences = new Map();
    try {
      for (const [key, page] of Object.entries(JSON.parse(window.localStorage.getItem(storageKey)) || {})) {
        if (memberKey.test(key) && ['room', 'conversation'].includes(page)) preferences.set(key, page);
      }
    } catch { /* Local preferences might be unavailable. */ }

    let board, selected, room, view, pane, tabs, tabButtons, host, observed;
    let request, requestTimer, pollTimer, clockTimer, running = false, savedScroll = 0;
    let scrollFrame = null, flagFrame = null, flagObserver = null, lastAutoScrollTop = null;
    let flagSide = normalizeFlagSide(F.state.features?.sessionFlagSide);
    let flagItems = [], flagSig = '', activeFlagIdx = 0;
    let flagUI = null;
    const visible = () => Boolean(room && host && nextVisible(host));
    const clock = () => {
      const value = typeof now === 'function' ? now() : Date.now();
      return Number.isFinite(value) ? value : Date.now();
    };
    const reducedMotion = () =>
      typeof window.matchMedia === 'function' && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    const hasRaf = () =>
      typeof window.requestAnimationFrame === 'function' && typeof window.cancelAnimationFrame === 'function';
    const streamAge = entry => entry?.streamSeenAt ? clock() - entry.streamSeenAt : 0;
    const locallyStale = entry => Boolean(
      entry?.row?.from === 'member' && entry.row.streaming === true && entry.row.interrupted !== true &&
      entry.streamSeenAt && entry.streamSeenText === entry.row.text && streamAge(entry) >= streamStaleMs
    );
    const isEntryStreaming = entry => Boolean(
      entry?.row?.from === 'member' && entry.row.streaming === true && entry.row.interrupted !== true &&
      !locallyStale(entry)
    );
    const showInterrupted = entry => Boolean(
      entry?.row?.from === 'member' && entry.row.interrupted === true
    );
    function paintStreamChrome(entry) {
      const streaming = isEntryStreaming(entry);
      const interrupted = showInterrupted(entry);
      if (!streaming) {
        cancelStream(entry);
        if (entry.body && entry.row && entry.body.textContent !== entry.row.text) {
          entry.shownText = entry.row.text;
          entry.body.textContent = entry.row.text;
        }
      }
      entry.node.classList?.toggle?.('is-streaming', streaming);
      entry.node.classList?.toggle?.('is-interrupted', interrupted);
      if (streaming) entry.node.dataset.streaming = 'true';
      else delete entry.node.dataset.streaming;
      const body = entry.body;
      if (!body) return;
      if (streaming) {
        if (!entry.streamTag && body.ownerDocument) {
          entry.streamTag = element(body.ownerDocument, 'span', 'owner-room-streaming-tag');
          body.after(entry.streamTag);
        }
        if (entry.streamTag) {
          entry.streamTag.hidden = false;
          entry.streamTag.textContent = translation('streamingTag');
        }
      } else if (entry.streamTag) {
        entry.streamTag.remove();
        entry.streamTag = null;
      }
      if (interrupted) {
        if (!entry.interruptTag && body.ownerDocument) {
          entry.interruptTag = element(body.ownerDocument, 'span', 'owner-room-interrupted');
          body.after(entry.interruptTag);
        }
        if (entry.interruptTag) {
          entry.interruptTag.hidden = false;
          entry.interruptTag.textContent = translation('interrupted');
        }
      } else if (entry.interruptTag) {
        entry.interruptTag.remove();
        entry.interruptTag = null;
      }
    }
    function expireStaleStreams(session) {
      if (!session) return;
      for (const entry of session.entries.values()) {
        if (entry?.row?.from !== 'member') continue;
        if (entry.row.streaming === true || entry.row.interrupted === true || entry.interruptTag) paintStreamChrome(entry);
      }
    }
    const roomStreaming = session => {
      if (!session) return false;
      expireStaleStreams(session);
      return [...session.entries.values()].some(isEntryStreaming);
    };
    const nextPollDelay = () => {
      if (roomStreaming(room)) return streamInterval;
      if (room?.waitingSince || room?.local?.size) return waitingInterval;
      return logInterval;
    };

    function schedulePoll() {
      clearTimeout(pollTimer);
      pollTimer = null;
      if (!running) return;
      pollTimer = setTimeout(poll, nextPollDelay());
    }

    function cancelStream(entry) {
      if (entry?.streamFrame != null) {
        if (typeof window.cancelAnimationFrame === 'function') window.cancelAnimationFrame(entry.streamFrame);
        entry.streamFrame = null;
      }
    }

    function cancelStreams(session) {
      if (!session) return;
      for (const entry of session.entries.values()) cancelStream(entry);
    }

    function advanceStream(entry) {
      entry.streamFrame = null;
      const target = entry.targetText || '';
      const live = isEntryStreaming(entry);
      if (!running || !room || !entry.body || !live || reducedMotion()) {
        if (entry.body && (!live || reducedMotion())) {
          entry.shownText = target;
          if (entry.body.textContent !== target) entry.body.textContent = target;
        }
        return;
      }
      let shown = entry.shownText || '';
      if (!target.startsWith(shown) || shown.length >= target.length) {
        entry.shownText = target;
        if (entry.body.textContent !== target) entry.body.textContent = target;
        return;
      }
      const follow = atBottom(view.log) || Boolean(room.snapToBottom || room.follow);
      const remaining = target.length - shown.length;
      let nextLen = Math.min(target.length, shown.length + Math.max(2, Math.ceil(remaining / 6)));
      // Keep UTF-16 surrogate pairs intact while revealing characters.
      if (nextLen < target.length) {
        const code = target.charCodeAt(nextLen - 1);
        if (code >= 0xd800 && code <= 0xdbff) nextLen += 1;
      }
      shown = target.slice(0, nextLen);
      entry.shownText = shown;
      entry.body.textContent = shown;
      if (follow) scrollToLatest(false);
      if (nextLen < target.length) {
        entry.streamFrame = window.requestAnimationFrame(() => advanceStream(entry));
      }
    }

    function decorate(_head, who) {
      const waiting = add(who, 'p', 'owner-room-waiting');
      waiting.hidden = true;
      waiting.setAttribute('role', 'status');
      return {waiting};
    }

    function normalizeFlagSide(side) {
      if (window.FleetChat?.normalizeSessionFlagSide) return window.FleetChat.normalizeSessionFlagSide(side);
      return side === 'left' || side === 'off' ? side : 'right';
    }

    function extractSummary(text, lang) {
      if (window.FleetChat?.extractReplySummary) {
        const res = window.FleetChat.extractReplySummary(text, lang);
        if (res?.text) return res.text;
      }
      const limit = lang === 'en' ? 60 : 34;
      const cleaned = String(text || '').replace(/\s+/g, ' ').trim();
      if (!cleaned) return '';
      const first = lang === 'en'
        ? (cleaned.split(/(?<=[.!?])\s+/)[0] || cleaned)
        : (cleaned.split(/[。！？!?；;]/)[0] || cleaned);
      return first.length <= limit ? first : first.slice(0, limit).replace(/[ ,.;:，。；：、-]+$/, '') + '…';
    }

    function formatClock(at) {
      const date = new Date(at);
      return Number.isNaN(date.valueOf()) ? ''
        : [date.getHours(), date.getMinutes()].map(n => String(n).padStart(2, '0')).join(':');
    }

    function cancelScrollFrame() {
      if (scrollFrame != null) {
        if (typeof window.cancelAnimationFrame === 'function') window.cancelAnimationFrame(scrollFrame);
        scrollFrame = null;
      }
    }

    function cancelFlagFrame() {
      if (flagFrame != null) {
        if (typeof window.cancelAnimationFrame === 'function') window.cancelAnimationFrame(flagFrame);
        flagFrame = null;
      }
    }

    function scrollToLatest(defer = true, clearSnap = false) {
      if (!view?.log) return;
      view.log.scrollTop = view.log.scrollHeight;
      lastAutoScrollTop = view.log.scrollTop;
      view.jump.hidden = true;
      if (room) { room.newMessages = false; room.follow = true; }
      updateActiveFlag();
      if (defer && hasRaf()) {
        cancelScrollFrame();
        const targetRoom = room;
        scrollFrame = window.requestAnimationFrame(() => {
          scrollFrame = null;
          if (!room || room !== targetRoom || !view?.log) return;
          if (room.snapToBottom || atBottom(view.log)) {
            view.log.scrollTop = view.log.scrollHeight;
            lastAutoScrollTop = view.log.scrollTop;
            view.jump.hidden = true;
            room.newMessages = false;
            updateActiveFlag();
          }
          if (clearSnap) room.snapToBottom = false;
        });
      } else if (clearSnap && room) {
        room.snapToBottom = false;
      }
    }

    function nodeTopInLog(node) {
      const log = view?.log;
      if (!log || !node) return 0;
      if (typeof log.getBoundingClientRect === 'function' && typeof node.getBoundingClientRect === 'function') {
        const lr = log.getBoundingClientRect();
        const nr = node.getBoundingClientRect();
        if (lr && nr && Number.isFinite(lr.top) && Number.isFinite(nr.top)) {
          return (log.scrollTop || 0) + (nr.top - lr.top);
        }
      }
      return node.offsetParent === log
        ? (node.offsetTop || 0)
        : (node.offsetTop || 0) - (log.offsetTop || 0);
    }

    function syncFlagPosition() {
      if (!flagUI || !pane || !view?.log) return;
      const log = view.log;
      let top = 0, height = 0;
      if (typeof log.getBoundingClientRect === 'function' && typeof pane.getBoundingClientRect === 'function') {
        const lr = log.getBoundingClientRect();
        const pr = pane.getBoundingClientRect();
        if (lr && pr && Number.isFinite(lr.top) && Number.isFinite(pr.top) && Number.isFinite(lr.height) && lr.height > 0) {
          top = Math.max(0, lr.top - pr.top);
          height = lr.height;
        }
      }
      if (!height) {
        top = Math.max(0, (log.offsetTop || 0) - (pane.offsetTop || 0));
        height = log.clientHeight || log.offsetHeight || 0;
      }
      if (flagUI.stickyAnchor?.style) flagUI.stickyAnchor.style.top = `${Math.round(top)}px`;
      if (flagUI.flagAnchor?.style && height > 0) {
        flagUI.flagAnchor.style.top = `${Math.round(top + height / 2)}px`;
      }
    }

    function stickyClearance() {
      if (flagSide === 'off' || !flagUI?.stickyBar) return 0;
      const bar = flagUI.stickyBar;
      const rectH = typeof bar.getBoundingClientRect === 'function' ? bar.getBoundingClientRect()?.height : 0;
      const barH = (Number.isFinite(rectH) && rectH > 0) ? rectH : ((bar.offsetHeight > 0) ? bar.offsetHeight : 32);
      return barH + 14;
    }

    function jumpToFlag(idx) {
      if (!flagItems.length || !view?.log) return;
      const clamped = Math.max(0, Math.min(flagItems.length - 1, idx));
      const item = flagItems[clamped];
      if (!item?.node) return;
      if (room) { room.snapToBottom = false; room.follow = false; }
      cancelScrollFrame();
      syncFlagPosition();
      const top = Math.max(0, nodeTopInLog(item.node) - stickyClearance());
      if (typeof view.log.scrollTo === 'function') {
        view.log.scrollTo({top, behavior: reducedMotion() ? 'auto' : 'smooth'});
      } else {
        view.log.scrollTop = top;
      }
      activeFlagIdx = clamped;
      updateActiveFlag();
      item.node.classList?.toggle?.('chat-flag-flash', false);
      void item.node.offsetWidth;
      item.node.classList?.toggle?.('chat-flag-flash', true);
      const win = host?.ownerDocument?.defaultView || window;
      win?.setTimeout?.(() => item.node.classList?.toggle?.('chat-flag-flash', false), 900);
    }

    function updateActiveFlag() {
      if (!flagUI) return;
      syncFlagPosition();
      if (!room || flagSide === 'off' || !flagItems.length) {
        flagUI.stickyAnchor.classList?.toggle?.('is-visible', false);
        flagUI.stickyBar.classList?.toggle?.('is-hidden', true);
        flagUI.flagAnchor.hidden = true;
        return;
      }
      flagUI.flagAnchor.hidden = false;
      const log = view.log;
      let chosen = 0;
      let shouldStick = false;
      const clearance = stickyClearance();
      const hasRect = typeof log.getBoundingClientRect === 'function' && typeof flagItems[0].node.getBoundingClientRect === 'function';
      const logRect = hasRect ? log.getBoundingClientRect() : null;
      if (logRect && logRect.height > 0) {
        const focalLine = logRect.top + clearance + 6;
        const firstRect = flagItems[0].node.getBoundingClientRect();
        shouldStick = firstRect.top < logRect.top + 22;
        for (let i = 0; i < flagItems.length; i++) {
          if (flagItems[i].node.getBoundingClientRect().top <= focalLine) chosen = i;
          else break;
        }
      } else if (log.scrollTop > 0) {
        const focalTop = log.scrollTop + clearance + 6;
        shouldStick = nodeTopInLog(flagItems[0].node) < log.scrollTop + 22;
        for (let i = 0; i < flagItems.length; i++) {
          if (nodeTopInLog(flagItems[i].node) <= focalTop) chosen = i;
          else break;
        }
      }
      activeFlagIdx = chosen;
      const active = flagItems[chosen];
      flagUI.stickyAnchor.classList?.toggle?.('is-visible', shouldStick);
      flagUI.stickyBar.classList?.toggle?.('is-hidden', !shouldStick);
      flagUI.stickyTurn.textContent = `#${active.num}`;
      flagUI.stickyText.textContent = active.summary;
      flagUI.stickyTime.textContent = active.timeText;
      flagUI.stickyTime.hidden = !active.timeText;
      flagUI.stickyJump.textContent = translation('flagTop');
      flagUI.stickyBar.setAttribute('title', translation('flagStickyTitle'));
      const tickChildren = flagUI.flagTicks.children || [];
      for (let i = 0; i < tickChildren.length; i++) {
        tickChildren[i].classList?.toggle?.('is-active', i === chosen);
      }
      const popChildren = flagUI.flagList.children || [];
      for (let i = 0; i < popChildren.length; i++) {
        popChildren[i].classList?.toggle?.('is-active', i === chosen);
      }
    }

    function scheduleFlagSync() {
      if (flagFrame != null) return;
      if (hasRaf()) {
        flagFrame = window.requestAnimationFrame(() => {
          flagFrame = null;
          updateActiveFlag();
        });
      } else {
        updateActiveFlag();
      }
    }

    function syncFlags() {
      if (!flagUI || !view?.log) return;
      if (view.log.dataset) view.log.dataset.flagSide = flagSide;
      if (flagUI.stickyAnchor.dataset) flagUI.stickyAnchor.dataset.flagSide = flagSide;
      if (flagUI.flagAnchor.dataset) flagUI.flagAnchor.dataset.flagSide = flagSide;
      if (!room || flagSide === 'off') {
        flagItems = [];
        flagSig = '';
        updateActiveFlag();
        return;
      }
      const ordered = [...room.entries.values()]
        .filter(entry => entry?.row?.from === 'member' && typeof entry.row.text === 'string' && entry.row.text.trim())
        .sort((a, b) => (a.seq ?? Number(a.node?.dataset?.seq || 0)) - (b.seq ?? Number(b.node?.dataset?.seq || 0)));
      const items = [];
      for (const entry of ordered) {
        const summary = extractSummary(entry.row.text, F.state.lang);
        if (!summary) continue;
        const num = items.length + 1;
        items.push({
          index: items.length,
          num,
          node: entry.node,
          summary,
          timeText: entry.row.at ? formatClock(entry.row.at) : '',
        });
      }
      flagItems = items;
      const sig = `${room.key}|${F.state.lang}|${items.map(i => `${i.num}:${i.summary}:${i.timeText}`).join('|')}`;
      if (flagSig !== sig) {
        flagSig = sig;
        const doc = pane.ownerDocument || host?.ownerDocument;
        flagUI.flagRail.setAttribute('aria-label', translation('flagNav'));
        flagUI.flagPopTitle.textContent = translation('flagToc', {n: items.length});
        flagUI.flagPopHint.textContent = translation('flagJumpHint');
        const tickNodes = items.map(item => {
          const btn = element(doc, 'button', 'chat-flag-tick');
          btn.type = 'button';
          if (btn.dataset) btn.dataset.flagIdx = String(item.index);
          btn.setAttribute('title', `#${item.num} ${item.summary}`);
          btn.setAttribute('aria-label', `#${item.num} ${item.summary}`);
          add(btn, 'span', 'chat-flag-line');
          return btn;
        });
        const popNodes = items.map(item => {
          const btn = element(doc, 'button', 'chat-flag-item');
          btn.type = 'button';
          if (btn.dataset) btn.dataset.flagIdx = String(item.index);
          add(btn, 'span', 'chat-flag-item-idx', `#${item.num}`);
          add(btn, 'span', 'chat-flag-item-text', item.summary);
          add(btn, 'span', 'chat-flag-item-time', item.timeText);
          return btn;
        });
        flagUI.flagTicks.replaceChildren(...tickNodes);
        flagUI.flagList.replaceChildren(...popNodes);
      }
      updateActiveFlag();
    }

    function setFlagSide(side) {
      flagSide = normalizeFlagSide(side);
      syncFlags();
    }

    function createSurface() {
      const doc = host.ownerDocument;
      tabs = element(doc, 'div', 'owner-room-tabs');
      tabs.setAttribute('role', 'group');
      tabButtons = {};
      for (const page of ['conversation', 'room']) {
        tabButtons[page] = button(tabs, 'btn', translation(page), () => {
          if (!selected) return;
          if (Boolean(room) === (page === 'room')) {
            if (page === 'room' && room) {
              room.snapToBottom = true;
              scrollToLatest(true, true);
            }
            return;
          }
          preferences.set(selected.key, page);
          try { window.localStorage.setItem(storageKey, JSON.stringify(Object.fromEntries(preferences))); } catch {}
          change();
        });
      }
      pane = element(doc, 'section', 'owner-room chat-column');
      pane.id = 'ownerRoomPane';
      pane.hidden = true;
      view = buildPanel(pane, submit, {decorate, jumpLabel: () => tr('有新消息')});
      const stickyAnchor = add(pane, 'div', 'chat-sticky-anchor');
      const stickyBar = add(stickyAnchor, 'div', 'chat-sticky-summary is-hidden');
      stickyBar.setAttribute('role', 'button');
      stickyBar.setAttribute('tabindex', '0');
      const stickyTurn = add(stickyBar, 'span', 'chat-sticky-turn');
      const stickyText = add(stickyBar, 'span', 'chat-sticky-text');
      const stickyTime = add(stickyBar, 'span', 'chat-sticky-time');
      const stickyJump = add(stickyBar, 'span', 'chat-sticky-jump');
      const flagAnchor = add(pane, 'div', 'chat-flag-anchor');
      flagAnchor.hidden = true;
      const flagRail = add(flagAnchor, 'nav', 'chat-session-flag');
      flagRail.setAttribute('data-float-drag', 'off');
      const flagTicks = add(flagRail, 'div', 'chat-flag-ticks');
      const flagPopover = add(flagRail, 'div', 'chat-flag-popover');
      flagPopover.setAttribute('role', 'menu');
      const flagPopHd = add(flagPopover, 'div', 'chat-flag-popover-hd');
      const flagPopTitle = add(flagPopHd, 'span', '');
      const flagPopHint = add(flagPopHd, 'span', '');
      const flagList = add(flagPopover, 'div', 'chat-flag-list');
      flagUI = {
        stickyAnchor, stickyBar, stickyTurn, stickyText, stickyTime, stickyJump,
        flagAnchor, flagRail, flagTicks, flagPopover, flagPopTitle, flagPopHint, flagList,
      };
      stickyBar.addEventListener('click', () => jumpToFlag(activeFlagIdx));
      stickyBar.addEventListener('keydown', event => {
        if (event.key === 'Enter' || event.key === ' ') {
          event.preventDefault?.();
          jumpToFlag(activeFlagIdx);
        }
      });
      flagRail.addEventListener('click', event => {
        const btn = event.target?.closest?.('[data-flag-idx]');
        if (!btn) return;
        const idx = parseInt(btn.dataset.flagIdx, 10);
        if (Number.isInteger(idx)) jumpToFlag(idx);
      });
      view.jump?.addEventListener?.('click', () => {
        if (!room) return;
        room.snapToBottom = true;
        room.follow = true;
        scrollToLatest(false);
      });
      view.log.addEventListener?.('wheel', event => {
        if (event?.deltaY < 0 && room) {
          lastAutoScrollTop = null;
          room.snapToBottom = false;
          room.follow = false;
          cancelScrollFrame();
        }
      }, {passive: true});
      view.log.addEventListener?.('scroll', () => {
        const isAuto = lastAutoScrollTop !== null && view.log.scrollTop === lastAutoScrollTop;
        if (isAuto) {
          lastAutoScrollTop = null;
        } else if (room && view.log.clientHeight) {
          const bottomNow = atBottom(view.log);
          room.follow = bottomNow;
          if (!bottomNow) {
            room.snapToBottom = false;
            cancelScrollFrame();
          }
        }
        scheduleFlagSync();
      });
      view.box.addEventListener('input', () => {
        if (!room) return;
        drafts.set(room.key, view.box.value);
        room.notice = '';
        paintHeader();
      });
    }

    function observe(doc) {
      if (observed === doc) return;
      observed?.removeEventListener('visibilitychange', visibility);
      flagObserver?.disconnect?.();
      flagObserver = null;
      observed = doc;
      observed?.addEventListener('visibilitychange', visibility);
      if (doc && view?.log && view?.items) {
        const Observer = doc.defaultView?.ResizeObserver || window.ResizeObserver;
        if (typeof Observer === 'function') {
          try {
            flagObserver = new Observer(() => {
              if (room && (room.snapToBottom || room.follow) && view.log.clientHeight) {
                scrollToLatest(false);
              } else {
                scheduleFlagSync();
              }
            });
            flagObserver.observe(view.log);
            flagObserver.observe(view.items);
          } catch { flagObserver = null; }
        }
      }
    }

    function sync(member, destination = home) {
      if (board !== F.state.boardUrl) {
        stop();
        board = F.state.boardUrl;
        rooms.clear(); pending.clear(); drafts.clear(); openings.clear();
        room = null;
        view?.items.replaceChildren();
        syncFlags();
      }
      selected = capable(member) ? member : null;
      if (!selected) {
        detachRoom();
        tabs?.remove();
        pane?.remove();
        observe(null);
        host = null;
        return false;
      }
      host = destination;
      if (!view) createSurface();
      const tabParent = (typeof tabsHost === 'function' && tabsHost(host)) || host.querySelector('#memberBar .who');
      if (tabParent && tabs.parentNode !== tabParent) {
        tabParent.appendChild(tabs);
      }
      if (pane.parentNode !== host) {
        mount(host, pane);
        observe(host.ownerDocument);
        if (room) {
          if (room.snapToBottom || room.follow) scrollToLatest(true);
          else view.log.scrollTop = savedScroll;
        }
        syncFlagPosition();
      }
      tabs.setAttribute('aria-label', translation('tabs'));
      for (const [page, tab] of Object.entries(tabButtons)) {
        tab.textContent = translation(page);
        tab.setAttribute('aria-pressed', String(page === (preferences.get(selected.key) || 'room')));
      }
      if (preferences.get(selected.key) === 'conversation') {
        detachRoom();
        return false;
      }
      if (room?.key !== selected.key) {
        detachRoom();
        room = rooms.get(selected.key) || {key:selected.key, entries:new Map(), confirmed:new Map(), local:new Map(), scroll:0};
        rooms.set(room.key, room);
        const nodes = [...room.entries.values()].map(entry => entry.node);
        nodes.sort((a, b) => Number(a.dataset.seq) - Number(b.dataset.seq));
        view.items.replaceChildren(...nodes);
        view.box.value = drafts.get(room.key) || '';
        room.fallbackName = selected.name || room.key;
        room.snapToBottom = true;
        room.follow = true;
        room.newMessages = false;
        pane.hidden = false;
        view.jump.hidden = true;
        repaintRows();
        syncFlags();
        scrollToLatest(true);
      }
      pane.hidden = false;
      if (room.language !== F.state.lang) {
        room.language = F.state.lang;
        repaintRows();
        syncFlags();
      }
      paintHeader();
      visibility();
      return true;
    }

    function paintHeader() {
      if (!room) return;
      const name = room.name || room.fallbackName;
      view.title.textContent = translation('title', {name});
      pane.setAttribute('aria-label', view.title.textContent);
      view.box.placeholder = translation('write', {name});
      view.box.setAttribute('aria-label', view.box.placeholder);
      view.send.setAttribute('aria-label', tr('发送'));
      view.jump.textContent = tr('有新消息');
      view.send.disabled = room.enabled !== true;
      view.hint.hidden = room.enabled === true && room.confirmed.size + room.local.size > 0;
      const hint = room.enabled === false ? 'off' : room.error ? 'readError' : room.enabled ? 'empty' : 'loading';
      view.hint.textContent = view.hint.hidden ? '' : translation(hint, {name});
      const notice = room.notice;
      view.result.textContent = notice ? words[notice] ? translation(notice, {n:maxMessageBytes})
        : tr(window.MemberChat.deliveryNote(notice)) : '';
      paintWaiting();
    }

    function paintWaiting() {
      if (!room || !view) return;
      const streaming = Boolean(room.enabled && roomStreaming(room));
      if (streaming) {
        view.waiting.hidden = false;
        view.waiting.classList.toggle('is-late', false);
        view.waiting.classList.toggle('is-streaming', true);
        view.waiting.textContent = translation('typing', {name: room.name || room.fallbackName});
        return;
      }
      view.waiting.classList.toggle('is-streaming', false);
      const n = room.enabled ? waitingMinutes(room.waitingSince) : null;
      view.waiting.hidden = n === null;
      view.waiting.classList.toggle('is-late', n !== null && n >= 10);
      view.waiting.textContent = n === null ? '' :
        translation(n ? 'waiting' : 'justWaiting', {n, name:room.name});
    }

    function stop() {
      running = false;
      clearTimeout(pollTimer);
      pollTimer = null;
      clearTimeout(requestTimer);
      requestTimer = null;
      clearInterval(clockTimer);
      clockTimer = null;
      request?.abort();
      request = null;
      if (room) {
        cancelStreams(room);
        releaseFiles(room);
      }
    }

    function detachRoom() {
      if (room) {
        room.scroll = view.log.scrollTop;
        room.newMessages = !view.jump.hidden;
        room.snapToBottom = false;
      }
      lastAutoScrollTop = null;
      cancelScrollFrame();
      cancelFlagFrame();
      stop();
      room = null;
      if (pane) pane.hidden = true;
      syncFlags();
    }

    function move() {
      if (room) savedScroll = view.log.scrollTop;
    }

    function visibility() {
      if (visible() === running) return;
      if (!visible()) { stop(); return; }
      running = true;
      poll();
      clockTimer = setInterval(paintWaiting, clockInterval);
    }

    async function poll() {
      if (!running || request || !board) return;
      clearTimeout(pollTimer);
      pollTimer = null;
      const session = room;
      const control = request = new AbortController();
      const timeout = requestTimer = setTimeout(() => control.abort(), 10000);
      const query = new URLSearchParams({member:session.key});
      if (Number.isSafeInteger(session.rev)) {
        // Queue receipts and stale streaming rows can change without appending to the chat journal.
        // Keep the normal cursor and revisit them every third read.
        session.polls = (session.polls || 0) + 1;
        query.set('since', revisitSince(session.rev, session.polls, session.confirmed.values(), row =>
          row.from === 'member' && row.streaming === true && row.interrupted !== true &&
          locallyStale(session.entries.get(row.id))));
      }
      try {
        const response = await read(board, 'owner-room', 'log?' + query, control.signal);
        if (!response?.ok) throw new Error('room request failed');
        const page = await response.json();
        if (control !== request || session !== room || !validPage(page, session.key)) return;
        session.error = false;
        session.name = page.member_name;
        session.enabled = page.enabled;
        session.waitingSince = page.waiting_since;
        session.rev = page.enabled ? page.rev : undefined;
        merge(page);
      } catch {
        if (control === request) session.error = true;
      } finally {
        clearTimeout(timeout);
        if (requestTimer === timeout) requestTimer = null;
        if (control === request) {
          request = null;
          paintHeader();
          schedulePoll();
        }
      }
    }

    function merge(page) {
      const scroll = view.log.scrollTop;
      const first = !room.entries.size;
      const bottom = atBottom(view.log);
      const snap = Boolean(room.snapToBottom);
      if (page.reset || !page.enabled) {
        cancelStreams(room);
        releaseFiles(room);
        room.entries.clear();
        room.confirmed.clear();
        view.items.replaceChildren();
      }
      if (!page.enabled) {
        syncFlags();
        return;
      }
      let added = false;
      for (const incoming of [...page.rows].sort((a, b) => a.rev - b.rev)) {
        if (!['owner', 'member'].includes(incoming.from) || typeof incoming.id !== 'string' ||
            typeof incoming.text !== 'string' || !Number.isSafeInteger(incoming.rev)) continue;
        const previous = room.confirmed.get(incoming.id);
        if (previous && previous.rev > incoming.rev) continue;
        const row = keepLanded(room, incoming);
        added ||= !room.entries.has(row.id);
        room.confirmed.set(row.id, row);
        room.local.delete(row.id);
        paintRow(row, !first && !page.reset);
      }
      for (const row of room.local.values()) paintRow(row, false);
      for (const entry of room.entries.values()) loadPictures(entry);
      syncFlags();
      if (first || bottom || snap || room.follow) {
        scrollToLatest(true, true);
      } else {
        if (page.reset) view.log.scrollTop = scroll;
        if (added) view.jump.hidden = false;
      }
    }

    function repaintRows() {
      if (!room?.enabled) return;
      for (const {row} of room.entries.values()) paintRow(row, false);
    }

    function paintRow(row, animateStream = false) {
      const owner = row.from === 'owner';
      const existing = room.entries.get(row.id);
      const baseSeq = Number.isSafeInteger(row.started_rev)
        ? row.started_rev
        : (!owner && existing && !existing.row?.local && Number.isFinite(existing.seq) ? existing.seq : row.rev);
      const order = row.local ? Number.MAX_SAFE_INTEGER : baseSeq;
      const move = existing && Number(existing.node.dataset.seq) !== order;
      const entry = putRow(view.items, room.entries, row.id, row, order);
      if (!entry) return;
      entry.seq = order;
      if (!owner && row.streaming === true && row.interrupted !== true) {
        if (entry.streamSeenText !== row.text || !entry.streamSeenAt) {
          entry.streamSeenText = row.text;
          entry.streamSeenAt = clock();
        }
      } else {
        entry.streamSeenAt = 0;
        entry.streamSeenText = row.text;
      }
      const streaming = !owner && isEntryStreaming(entry);
      const shouldReveal = streaming && animateStream && hasRaf() && !reducedMotion();
      const prevShown = typeof entry.shownText === 'string' ? entry.shownText : '';
      const initialText = shouldReveal && row.text.startsWith(prevShown) && row.text.length > prevShown.length
        ? prevShown
        : row.text;
      const {body, foot} = drawBubble(entry.node, {
        order, direction:owner ? 'out' : 'in', at:row.at,
        sender:owner ? translation('me') : room.name || room.fallbackName, text:initialText,
      }, owner ? content => add(content, 'span', 'delivery-tag') : undefined);
      entry.body = body;
      entry.targetText = row.text;
      if (shouldReveal && initialText.length < row.text.length) {
        entry.shownText = initialText;
        if (entry.streamFrame == null) {
          entry.streamFrame = window.requestAnimationFrame(() => advanceStream(entry));
        }
      } else {
        cancelStream(entry);
        entry.shownText = row.text;
        if (body.textContent !== row.text) body.textContent = row.text;
      }
      if (!owner) paintStreamChrome(entry);
      if (move) {
        const before = [...view.items.children].find(node => node !== entry.node && Number(node.dataset.seq) > order);
        view.items.insertBefore(entry.node, before || null);
      }
      if (owner) {
        const state = row.delivery?.state;
        const stage = typeof row.delivery?.stage === 'string' ? row.delivery.stage : '';
        const evidence = typeof row.delivery?.evidence === 'string' ? row.delivery.evidence : '';
        const queue = typeof row.delivery?.queue === 'string' ? row.delivery.queue : '';
        foot.hidden = !state;
        const signature = `${F.state.lang}\0${state || ''}\0${stage}\0${evidence}\0${queue}`;
        if (entry.deliveryPainted !== signature) {
          entry.deliveryPainted = signature;
          const delivery = {deliveryStatus:state, deliveryId:row.id, recipientKey:room.key,
            originalText:row.text, room:true};
          if (stage) {
            delivery.deliveryStage = stage;
            if (evidence) delivery.deliveryEvidence = evidence;
            if (queue) delivery.deliveryQueue = queue;
          }
          if (state === 'untracked' && window.FleetChat?.paintUntracked) {
            window.FleetChat.paintUntracked(foot, delivery, F.state.lang);
          } else if (state) {
            delete foot.dataset.untrackedState;
            delete foot.dataset.untrackedId;
            delete foot.repaintUntracked;
            paintDelivery(foot, delivery, F.state.lang);
          }
        }
      } else {
        const stamp = JSON.stringify(row.files);
        if (entry.fileStamp !== stamp) {
          disposePictures(entry);
          entry.files = [];
          entry.attachments?.remove();
          entry.fileStamp = stamp;
          if (Array.isArray(row.files) && row.files.length) {
            entry.attachments = element(body.ownerDocument, 'div', 'owner-room-files');
            body.after(entry.attachments);
            for (const file of row.files) {
              const node = add(entry.attachments, 'span', 'owner-room-file');
              const attachment = {file, node, id:row.id, rev:row.rev, key:room.key};
              entry.files.push(attachment);
              paintFile(attachment);
            }
          }
        }
        for (const attachment of entry.files || []) {
          if (!attachment.file.ok || attachment.missing) paintFile(attachment);
        }
      }
    }

    function paintFile(attachment) {
      const {file, node} = attachment;
      const absent = !file.ok || attachment.missing;
      node.classList.toggle('is-missing', Boolean(absent));
      node.title = file.path;
      node.replaceChildren();
      if (absent || !openExtensions.test(file.path)) {
        node.textContent = absent ? translation('missing', {name:file.name}) : file.name;
        return;
      }
      const link = add(node, 'a', 'chat-file', file.name);
      link.href = 'fleet-delivery:' + encodeURIComponent(file.path);
      link.addEventListener('click', event => {
        if (event.button !== 0 || !window.webkit?.messageHandlers?.fleet) return;
        event.preventDefault();
        const token = requestID();
        if (F.postNative({type:'openOwnerRoomFile', id:token, member:attachment.key, row:attachment.id,
          rev:attachment.rev, index:file.i})) openings.set(token, attachment);
      });
      if (attachment.url) {
        const keepBottom = Boolean(room && (room.snapToBottom || room.follow || atBottom(view.log)));
        const image = add(link, 'img', '');
        image.addEventListener?.('load', () => {
          if (room && (keepBottom || room.snapToBottom || room.follow)) scrollToLatest(false);
        });
        image.src = attachment.url;
        image.alt = file.name;
      }
    }

    async function loadPicture(attachment) {
      const {file, id, key} = attachment;
      if (!running || !file.ok || file.kind !== 'image' || attachment.missing || attachment.fallback ||
          attachment.url || attachment.request) return;
      const control = attachment.request = new AbortController();
      try {
        const query = new URLSearchParams({member:key, id, i:file.i});
        const response = await read(board, 'owner-room', 'file?' + query, control.signal);
        if (control !== attachment.request) return;
        if (response?.status === 404) attachment.missing = true;
        if ([413, 415].includes(response?.status)) attachment.fallback = true;
        if (response?.ok) {
          const blob = await response.blob();
          if (control !== attachment.request) return;
          attachment.url = URL.createObjectURL(blob);
        }
        paintFile(attachment);
      } catch { /* The existing file link stays available. */ }
      finally { if (attachment.request === control) attachment.request = null; }
    }

    function loadPictures(entry) {
      for (const attachment of entry.files || []) loadPicture(attachment);
    }

    function disposePictures(entry) {
      for (const attachment of entry.files || []) {
        attachment.request?.abort();
        attachment.request = null;
        if (attachment.url) {
          URL.revokeObjectURL(attachment.url);
          attachment.url = '';
          paintFile(attachment);
        }
      }
    }

    function releaseFiles(session) {
      for (const entry of session.entries.values()) disposePictures(entry);
    }

    function submit() {
      if (!room || !visible()) return;
      const text = view.box.value;
      room.notice = !text.trim() ? 'blank' : new TextEncoder().encode(text).length > maxMessageBytes ? 'large' : '';
      if (!room.notice && room.enabled === true) {
        send(text);
        drafts.delete(room.key);
        view.box.value = '';
      }
      paintHeader();
    }

    function send(text, external = false) {
      const id = requestID();
      const row = {id, rev:-1, at:new Date().toISOString(), from:'owner', text,
        local:true, delivery:{state:'sending'}};
      pending.set(id, {session:room, row, external});
      room.local.set(id, row);
      paintRow(row);
      view.hint.hidden = true;
      scrollToLatest(false);
      if (external) onExternalSend?.(room.key, id);
      if (!F.postNative({type:'say', id, to:room.key, text, room:true})) {
        queueMicrotask(() => receipt(id, 'failed'));
      }
      return id;
    }

    function normalizedStatus(status) {
      return status === 'queued-local' ? 'pending-local' : status;
    }

    function rememberLanded(session, id, status) {
      if (status !== 'delivered') return;
      if (!session.landed) session.landed = new Set();
      session.landed.add(id);
    }

    function blocksDowngrade(session, id, status) {
      return Boolean(session.landed?.has(id)) && unsettled.has(normalizedStatus(status));
    }

    // 旧日志还停在排队时，不要把已经核到的送达盖回去。
    function keepLanded(session, row) {
      if (!session.landed?.has(row.id) || !row.delivery || row.delivery.stage ||
          !unsettled.has(row.delivery.state)) return row;
      return { ...row, delivery: { ...row.delivery, state: 'delivered' } };
    }

    function roomReplay(text) {
      const raw = String(text || '');
      if (!raw.startsWith('【负责人·聊天室】\n')) return null;
      const lines = raw.split('\n');
      let cut = -1;
      for (let i = lines.length - 1; i >= 1; i -= 1) {
        if (lines[i].startsWith('回话（')) { cut = i; break; }
      }
      const body = (cut >= 0 ? lines.slice(1, cut) : lines.slice(1)).join('\n');
      const id = ((lines[lines.length - 1] || '').match(/--re\s+(\S+)/) || [])[1] || '';
      return { body, id };
    }

    function paintStatus(session, row, status) {
      const next = normalizedStatus(status);
      // 有档的行继续用看板回读。旧的送达回话可能只表示屏上已写入。
      if (next === 'delivered' && row.delivery?.stage) return false;
      const {stage, evidence, queue, ...delivery} = row.delivery || {};
      row.delivery = { ...delivery, state: next };
      rememberLanded(session, row.id, next);
      if (next !== 'delivered') session.landed?.delete(row.id);
      if (room === session) paintRow(row);
      return true;
    }

    // 第一次回执已经把 pending 清掉之后，排队后来的送达还要落到同一条气泡上。
    function settleLater(id, status) {
      const next = normalizedStatus(status);
      if (!['delivered', 'recalled', 'failed', 'queue-failed'].includes(next)) return false;
      for (const session of rooms.values()) {
        const row = session.local.get(id) || session.confirmed.get(id);
        if (!row || row.from !== 'owner') continue;
        const state = row.delivery?.state;
        if (state !== 'sending' && !unsettled.has(state)) return false;
        if (blocksDowngrade(session, id, next)) return true;
        paintStatus(session, row, next);
        return true;
      }
      return false;
    }

    function observeSession(key, messages) {
      const session = rooms.get(key);
      if (!session || !Array.isArray(messages)) return false;
      const ids = new Set();
      const unnamedBodies = new Set();
      for (const message of messages) {
        if (!message || message.placeholder || message.role !== 'user') continue;
        const replay = roomReplay(message.text);
        if (!replay) continue;
        if (replay.id) ids.add(replay.id);
        else if (replay.body) unnamedBodies.add(replay.body);
      }
      if (!ids.size && !unnamedBodies.size) return false;
      const rows = [...session.local.values(), ...session.confirmed.values()].filter((row) => row.from === 'owner');
      let changed = false;
      for (const row of rows) {
        const state = row.delivery?.state;
        if (state !== 'sending' && !unsettled.has(state)) continue;
        const named = ids.has(row.id);
        // 旧回读没有投递号时才按正文认，同文还有别的行就不认，免得第二遍被标成已送达。
        const onlyCopy = !named && unnamedBodies.has(row.text) && rows.filter((other) => other.text === row.text).length === 1;
        if (!named && !onlyCopy) continue;
        if (paintStatus(session, row, 'delivered')) changed = true;
      }
      return changed;
    }

    function receipt(id, status) {
      const sent = pending.get(id);
      if (!sent) return settleLater(id, status);
      pending.delete(id);
      const {session, row, external} = sent;
      const current = room === session;
      if (!session.confirmed.has(id)) {
        if (status === 'owner-room-disabled') {
          session.landed?.delete(id);
          session.local.delete(id);
          session.entries.get(id)?.node.remove();
          session.entries.delete(id);
        } else if (!blocksDowngrade(session, id, status)) {
          row.delivery.state = normalizedStatus(status);
          rememberLanded(session, id, row.delivery.state);
          if (current && room.enabled) paintRow(row);
        }
      }
      const restore = !window.MemberChat.accepted(status) && !['unconfirmed', 'recalled'].includes(status);
      if (restore) {
        const message = status === 'owner-room-disabled'
          ? translation('off')
          : tr(window.MemberChat.deliveryNote(status));
        // 浮窗已有新稿且原房间仍可见时，旧话和拒发原因一起回到原聊天室。
        if (!external || !onExternalResult || onExternalResult(session.key, status, row.text, message, true, id) === false) {
          restoreDraft(drafts, session.key, row.text, current ? view.box : null);
          session.notice = status === 'owner-room-disabled' ? 'off' : status;
        }
      } else if (external && onExternalResult) {
        onExternalResult(session.key, status, row.text, '', false, id);
      }
      if (current) { paintHeader(); poll(); }
      return true;
    }

    function fileResult({id, missing}) {
      const attachment = openings.get(id);
      openings.delete(id);
      if (attachment && missing) {
        attachment.missing = true;
        paintFile(attachment);
      }
    }

    return {sync, move, visibility, receipt, fileResult, repaintRows, setFlagSide,
      scrollToLatest() {
        if (!room) return;
        room.snapToBottom = true;
        room.follow = true;
        scrollToLatest(true, false);
      },
      prefersRoom(member) { return capable(member) && preferences.get(member.key) !== 'conversation'; },
      observeSession,
      sendExternal(text, key = room?.key) {
        if (!room || room.key !== key) return {ok: false, message: translation('off')};
        if (room.enabled === false) {
          room.notice = 'off';
          paintHeader();
          return {ok: false, message: translation('off')};
        }
        const notice = !text.trim() ? 'blank' : new TextEncoder().encode(text).length > maxMessageBytes ? 'large' : '';
        if (notice) {
          room.notice = notice;
          paintHeader();
          return {ok: false, message: translation(notice, {n: maxMessageBytes})};
        }
        room.notice = '';
        const id = send(text, true);
        paintHeader();
        return {ok: true, id, message: ''};
      },
      focus() { view?.box?.focus({preventScroll: true}); },
      retry(item) { if (room?.key === item.recipientKey && room.enabled && visible()) send(item.originalText); },
      get open() { return Boolean(room); },
    };
  }

  window.FleetOwnerRoom = {connect, capable, waitingMinutes, validPage, deliveryUnsettled, revisitSince};
})();
