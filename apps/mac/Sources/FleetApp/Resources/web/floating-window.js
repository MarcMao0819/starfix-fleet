(() => {
  'use strict';
  const PIN_OFF = '保持在前台',
    PIN_ON = '点一下缩回';
  function pinLabel(pinned, lang) {
    if (lang === 'en') return pinned ? 'Click to tuck back in' : 'Keep in front';
    return pinned ? PIN_ON : PIN_OFF;
  }
  // 空白处才能拖：交互控件、消息/代码/图片等内容块、直接文字节点都不拖。
  const INTERACTIVE =
    'button,a,input,textarea,select,option,label,summary,details,[contenteditable]:not([contenteditable="false"]),[draggable="true"],[role="button"],[role="link"],[role="textbox"],[role="menuitem"],[role="tab"],[role="option"],[role="checkbox"],[role="radio"],[role="switch"],[data-float-drag="off"]';
  const CONTENT =
    'article,.chat-message,.chat-notice,.chat-tool,.chat-thinking,.log-time-sep,.msg-group,.bubble,.peer-chat-message,.chat-bubble,.owner-room-files,.owner-room-waiting,.member-task-strip,.report,.rp-sec,.rp-row,.rp-q,.matter-item,.matter-alert,.mrow,.seat-member,.seat-panel,.member-rules,dialog,.doc-sheet,pre,code,img,svg,video,canvas,blockquote,table,ul,ol,li,.attach-tray,.attach-chip,[class^="pp-"],[class*=" pp-"]';
  function isBlankDragTarget(node) {
    const el = node && node.nodeType === 1 ? node : node?.parentElement;
    if (!el || el.closest(INTERACTIVE) || el.closest(CONTENT)) return false;
    for (const child of el.childNodes) if (child.nodeType === 3 && child.textContent.trim()) return false;
    return true;
  }
  function attachDrag(popup) {
    const doc = popup.document;
    const id = doc.body?.dataset?.module;
    if (!id || doc.floatDragAttached) return;
    doc.floatDragAttached = true;
    const post = (phase) =>
      popup.webkit?.messageHandlers?.fleet?.postMessage({ type: 'moduleLayout', command: 'floatDrag', id, phase });
    let track = null;
    const finish = () => {
      const moved = track?.moved;
      track = null;
      if (moved) post('end');
    };
    const down = (event) => {
      if (event.button !== 0 || !isBlankDragTarget(event.target)) return;
      if (track) finish();
      event.preventDefault();
      try {
        event.target.setPointerCapture?.(event.pointerId);
      } catch {}
      track = { pointer: event.pointerId, x: event.screenX, y: event.screenY, moved: false };
    };
    const move = (event) => {
      if (!track || event.pointerId !== track.pointer) return;
      if (!track.moved) {
        if (Math.hypot(event.screenX - track.x, event.screenY - track.y) < 3) return;
        track.moved = true;
        post('start');
      }
      post('move');
    };
    const up = (event) => {
      if (!track || event.pointerId !== track.pointer) return;
      finish();
    };
    popup.addEventListener?.('blur', finish);
    popup.addEventListener?.('pagehide', finish);
    doc.addEventListener('pointerdown', down, true);
    doc.addEventListener('mousedown', (event) => {
      if (track && isBlankDragTarget(event.target)) event.preventDefault();
    }, true);
    doc.addEventListener('dragstart', (event) => {
      if (track) event.preventDefault();
    });
    doc.addEventListener('pointermove', move);
    doc.addEventListener('pointerup', up);
    doc.addEventListener('pointercancel', up);
    doc.addEventListener('lostpointercapture', up, true);
    doc.addEventListener('visibilitychange', () => {
      if (doc.hidden) finish();
    });
  }
  if (typeof module !== 'undefined') module.exports = { pinLabel, isBlankDragTarget, attachDrag, INTERACTIVE, CONTENT };
  if (typeof window === 'undefined') return;
  const pulse = document.getElementById('pulse');
  if (!pulse) return;
  const state = { pinned: false };
  let pin = null;
  const lang = () => (document.documentElement.lang === 'en' ? 'en' : 'zh');
  // 状态条拆到弹窗后，消息从弹窗发；原生按弹窗认来源。
  const post = (command, id, fields) => {
    const win = pulse.ownerDocument?.defaultView || window;
    win.webkit?.messageHandlers?.fleet?.postMessage({ type: 'moduleLayout', command, id, ...fields });
  };
  function paint() {
    if (!pin) return;
    pin.setAttribute('aria-pressed', String(state.pinned));
    pin.title = pinLabel(state.pinned, lang());
    pin.setAttribute('aria-label', pin.title);
  }
  function ensurePin() {
    if (!pin) {
      pin = document.createElement('button');
      pin.type = 'button';
      pin.className = 'float-pin';
      const ns = 'http://www.w3.org/2000/svg';
      const svg = document.createElementNS(ns, 'svg');
      svg.setAttribute('viewBox', '0 0 16 16');
      svg.setAttribute('aria-hidden', 'true');
      const path = document.createElementNS(ns, 'path');
      path.setAttribute('fill', 'currentColor');
      path.setAttribute(
        'd',
        'M4.5 1.5h7a1 1 0 0 1 0 2h-.6l-.4 3.4 2.3 1.8v1.5H3.2V8.7l2.3-1.8-.4-3.4h-.6a1 1 0 0 1 0-2zM7.3 10.7h1.4V14l-.7 1.3-.7-1.3z',
      );
      svg.append(path);
      pin.append(svg);
      pin.addEventListener('click', (event) => {
        event.preventDefault();
        event.stopPropagation();
        post('floatPin', 'status', { pinned: !state.pinned });
      });
    }
    const prevParent = pin.parentElement;
    if (pulse.ownerDocument !== document) {
      if (pin.parentElement !== pulse) pulse.append(pin);
    } else if (pin.isConnected) pin.remove();
    paint();
    if (pin.parentElement !== prevParent) {
      window.FleetModules?.refreshSilhouette?.('status');
    }
  }
  // 状态胶囊重画会 replaceChildren 把图钉清掉，这里立刻补回；语言切换时同步刷新提示文案。
  new MutationObserver(ensurePin).observe(pulse, { childList: true });
  new MutationObserver(paint).observe(document.documentElement, { attributes: true, attributeFilter: ['lang'] });
  // 弹窗一开就补图钉（弹窗里没有脚本，逻辑都在主文档）。
  const open = window.open;
  window.open = function (...args) {
    const popup = open.apply(this, args);
    if (popup) queueMicrotask(() => {
      ensurePin();
      attachDrag(popup);
    });
    return popup;
  };
  window.FleetFloating = {
    sync(value) {
      state.pinned = Boolean(value && (typeof value === 'object' ? value.pinned : value));
      paint();
    },
    ensurePin,
  };
  ensurePin();
})();
