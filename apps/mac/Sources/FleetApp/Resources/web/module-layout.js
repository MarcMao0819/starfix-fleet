(() => {
  'use strict';
  const clamp = (n, low, high) => Math.max(low, Math.min(high, n));
  function snapRect(rect, width, height, neighbors, resize, settings = { gap: 8, snap: 10, overlap: 12 }) {
    const result = { ...rect },
      guides = {},
      spans = {};
    for (const [axis, size, bound] of [
      ['x', 'width', width],
      ['y', 'height', height],
    ]) {
      const inset = settings.gap,
        threshold = settings.snap,
        far = rect[axis] + rect[size];
      const nearSide = typeof resize === 'string' && resize.includes(axis === 'x' ? 'w' : 'n');
      if (typeof resize === 'string' && resize && !nearSide && !resize.includes(axis === 'x' ? 'e' : 's'))
        continue;
      const candidates = [];
      let reference = rect;
      const compare = (edge, target, center = false) =>
        candidates.push({ delta: target - edge, target, center, reference });
      compare(resize && !nearSide ? far : rect[axis], resize && !nearSide ? bound - inset : inset);
      if (!resize) compare(far, bound - inset);
      for (const other of neighbors) {
        reference = other;
        const start = other[axis],
          end = start + other[size];
        if (nearSide) compare(rect[axis], start);
        else compare(far, end);
        if (!resize) {
          compare(rect[axis], start);
          compare(rect[axis] + rect[size] / 2, start + other[size] / 2, true);
          const cross = axis === 'x' ? 'y' : 'x',
            span = cross === 'x' ? 'width' : 'height';
          if (
            Math.min(rect[cross] + rect[span], other[cross] + other[span]) -
              Math.max(rect[cross], other[cross]) >=
            settings.overlap
          ) {
            compare(rect[axis], end + inset);
            compare(far, start - inset);
          }
        }
      }
      const best = candidates
        .filter((c) => Math.abs(c.delta) <= threshold)
        .sort((a, b) => Math.abs(a.delta) - Math.abs(b.delta))[0];
      if (best) {
        if (nearSide) {
          result[axis] += best.delta;
          result[size] -= best.delta;
        } else result[resize ? size : axis] += best.delta;
        guides[axis] = best.target;
        const cross = axis === 'x' ? 'y' : 'x',
          length = cross === 'x' ? 'width' : 'height';
        spans[axis] = [
          Math.min(rect[cross], best.reference[cross]) - 12,
          Math.max(rect[cross] + rect[length], best.reference[cross] + best.reference[length]) + 12,
        ];
        if (best.center) guides[axis + 'Center'] = true;
      }
      result[size] = clamp(result[size], Math.min(28, bound), bound);
      result[axis] = clamp(result[axis], 0, bound - result[size]);
    }
    return Object.keys(spans).length ? { rect: result, guides, spans } : { rect: result, guides };
  }
  const MEMBER_COLLAPSED_KEY = 'starfix.memberChatCollapsed';
  function createMemberDrawer(storage) {
    const read = () => {
      try {
        return storage?.getItem?.(MEMBER_COLLAPSED_KEY) === '1';
      } catch {
        return false;
      }
    };
    const write = (value) => {
      try {
        storage?.setItem?.(MEMBER_COLLAPSED_KEY, value ? '1' : '0');
      } catch {}
    };
    let joined = false;
    let collapsed = read();
    let edge = 'bottom';
    return {
      get joined() { return joined; },
      get collapsed() { return joined && collapsed; },
      get persistedCollapsed() { return collapsed; },
      get expanded() { return joined && !collapsed; },
      get edge() { return joined ? edge : ''; },
      get arrow() {
        if (edge === 'top') return collapsed ? 'down' : 'up';
        return collapsed ? 'up' : 'down';
      },
      get dividerVisible() { return joined && !collapsed && Boolean(edge); },
      sync({ joined: nextJoined, collapsed: nextCollapsed, edge: nextEdge } = {}) {
        if (typeof nextJoined === 'boolean') joined = nextJoined;
        if (typeof nextCollapsed === 'boolean') {
          collapsed = nextCollapsed;
          write(collapsed);
        } else if (joined) {
          collapsed = read();
        }
        if (typeof nextEdge === 'string' && nextEdge) edge = nextEdge;
        else if (!joined) edge = 'bottom';
      },
      toggle() {
        if (!joined) return false;
        collapsed = !collapsed;
        write(collapsed);
        return true;
      },
      setCollapsed(value) {
        collapsed = Boolean(value);
        write(collapsed);
      },
    };
  }
  if (typeof module !== 'undefined') module.exports = { snapRect, createMemberDrawer };
  if (typeof window === 'undefined') return;
  const memberDrawer = createMemberDrawer(typeof localStorage === 'undefined' ? null : localStorage);
  let catalog = {};
  function theme(tokens) {
    catalog = tokens.modules || {};
    window.FleetModuleTokens = tokens;
    const style = document.createElement('style');
    const sizes = Object.entries(tokens.size)
      .map(([key, value]) => '--module-' + key + ':' + value + 'px')
      .join(';');
    const colors = (palette) =>
      Object.entries(palette)
        .map(([key, value]) => '--module-' + key + ':' + value)
        .join(';');
    style.textContent =
      ':root{' +
      sizes +
      ';--module-stale:' +
      tokens.staleOpacity +
      ';--module-tint:' +
      tokens.editTintPercent +
      '%;' +
      Object.entries(tokens.css || {})
        .map(([k, v]) => '--module-' + k + ':' + v)
        .join(';') +
      ';' +
      Object.entries(tokens.motion || {})
        .map(([k, v]) => '--module-time-' + k + ':' + v + 'ms')
        .join(';') +
      ';' +
      colors(tokens.color.light) +
      '}' +
      '@media(prefers-color-scheme:dark){:root{' +
      colors(tokens.color.dark) +
      '}}' +
      'html[data-theme=dark]{' +
      colors(tokens.color.dark) +
      '}html[data-theme=light]{' +
      Object.entries(tokens.css || {})
        .map(([k, v]) => '--module-' + k + ':' + v)
        .join(';') +
      ';' +
      Object.entries(tokens.motion || {})
        .map(([k, v]) => '--module-time-' + k + ':' + v + 'ms')
        .join(';') +
      ';' +
      colors(tokens.color.light) +
      '}';
    document.head.append(style);
  }
  if (window.FleetModuleTokens) theme(window.FleetModuleTokens);
  else
    fetch('module-tokens.json')
      .then((r) => r.json())
      .then(theme)
      .catch(() => {});
  const definitions = [
    ['title', 'Starfix', 'Starfix', '#clientTitle'],
    ['status', '全队状态', 'Fleet status', '#pulse'],
    ['tokens', 'Token 走势', 'Token usage', '#tokenModule'],
    ['quota', '各家额度', 'Quotas', '#quotaModule'],
    ['move', '移动模式', 'Move Mode', '#moveModeBtn'],
    ['language', '语言', 'Language', '#langBtn'],
    ['warning', '终端状态', 'Terminal status', '#itermWarning'],
    ['tree', '成员树', 'Members', '#membersCol'],
    ['team', '全队交接线', 'Fleet handoff line', '#teamLine'],
    ['captain', '新建舰长', 'New captain', '#newCaptainBtn'],
    ['import', '导入舰队', 'Import fleet', '#importFleetBtn'],
    ['remote', '远程主机', 'Remote hosts', '#remoteHosts'],
    ['board', '总览往来', 'Overview', '#boardContent'],
    ['member', '成员对话', 'Conversation', '#memberContent'],
    ['matters', '事项', 'Matters', '#matterContent'],
    ['report', '日报', 'Report', '#reportContent'],
    ['terminal', '原生终端', 'Terminal', '#terminalProxy'],
    ['modelRow', '模型与推理强度', 'Model and reasoning', '#memberModelRow'],
    ['handoffRow', '自动交接', 'Auto handoff', '#memberHandoffRow'],
    ['composer', '输入框', 'Message', '#sayComposer', '#memberComposer', '#reportComposer'],
  ];
  // Smaller controls normally travel with their module. Option exposes their own handles.
  const parts = [
    ['terminalButton', '看终端', 'View terminal', '#viewTerminal'],
    ['separateTerminal', '单独窗口', 'Separate window', '#terminalWindow'],
    ['importMatters', '导入事项', 'Import matters', '#importMatters'],
    ['readDaily', '书记日报', 'Read report', '#readDaily'],
  ];
  const contextual = new Set(['composer']);
  const blocks = new Map();
  let detail = false;
  let editing = false,
    lang = 'zh',
    selection = 'board',
    recipient = '',
    recipientKey = '',
    tools,
    drag,
    tick,
    z = 0;
  let saved = {};
  let selected;
  const piece = (b) => catalog[b.id.startsWith('quota-') ? 'quota-cell' : b.id] || {};
  const tr = (zh, en) => (lang === 'en' ? en : zh);
  function skin(b, el) {
    const spec = piece(b);
    el.style.setProperty('--piece-radius', (spec.radius || 8) + 'px');
    el.dataset.pieceSurface = spec.surface || '';
  }
  const name = (b) => (lang === 'en' ? b.en : b.zh);
  const post = (command, id, fields = {}, win = window) =>
    win.webkit?.messageHandlers?.fleet?.postMessage({ type: 'moduleLayout', command, id, ...fields });
  const box = (el) => {
    const { x, y, width, height } = el.getBoundingClientRect();
    return { x, y, width, height };
  };
  function current(b) {
    const index = contextual.has(b.id) ? ['board', 'member', 'report'].indexOf(selection) : 0;
    return b.nodes[Math.max(0, index)] || b.nodes[0];
  }
  function format(el, r) {
    for (const [prop, key] of [
      ['left', 'x'],
      ['top', 'y'],
      ['width', 'width'],
      ['height', 'height'],
    ])
      el.style[prop] = r[key] + 'px';
  }
  function resetStyle(el) {
    if (!el.classList.contains('module-surface')) return;
    el.classList.remove('module-surface');
    for (const key of ['left', 'top', 'width', 'height', 'z-index']) el.style.removeProperty(key);
  }
  function restorePlaceholder(b) {
    if (!b.prompt) return;
    const { input, placeholder, aria, note, marker, ctx, ctxMarker } = b.prompt;
    if (marker && note) {
      marker.replaceWith(note);
      note.removeAttribute('data-module-feedback');
    }
    if (ctxMarker && ctx) ctxMarker.replaceWith(ctx);
    input.closest('.composer')?.removeAttribute('inert');
    input.placeholder = placeholder;
    if (aria === null) input.removeAttribute('aria-label');
    else input.setAttribute('aria-label', aria);
    b.prompt = null;
  }
  function mountLiveNode(b, node, doc, content = node) {
    const parents = [];
    let parent = b.markers.get(node).parentElement;
    while (parent && parent !== parent.ownerDocument.body && !parent.classList.contains('module-slot')) {
      parents.unshift(parent);
      parent = parent.parentElement;
    }
    const slot = doc.querySelector('.module-slot');
    slot.replaceChildren();
    let container = slot;
    for (const original of parents) {
      const context = doc.createElement('div');
      context.className = original.className + ' module-context';
      container.append(context);
      container = context;
    }
    content.classList.add('module-root');
    container.append(content);
  }
  function unmount(b) {
    if (!b.popup) return;
    const popup = b.popup;
    b.removeHomeComposer?.();
    b.removeHomeComposer = null;
    if (b.id === 'status') window.FleetClient?.closeWorkingPop?.();
    for (const [node, marker] of b.markers) {
      if (node.ownerDocument !== document) marker.after(node);
    }
    if (b.toggle) {
      current(b).append(b.toggle);
      b.toggle = null;
    }
    restorePlaceholder(b);
    if (Array.isArray(b.cleanups)) {
      while (b.cleanups.length) {
        try { b.cleanups.pop()(); } catch {}
      }
      b.cleanups = null;
    }
    b.observer?.disconnect();
    b.observer = null;
    b.silhouetteMutation?.disconnect();
    b.silhouetteMutation = null;
    b.updateSilhouette = null;
    b.visibility?.disconnect();
    b.visibility = null;
    b.textObserver?.disconnect();
    b.textObserver = null;
    b.animation?.cancel();
    b.animation = null;
    b.naturalWidth = b.naturalHeight = 0;
    b.nodes.forEach((node) => node.classList.remove('module-root'));
    b.popup = null;
    b.active = null;
    post('retire', b.id);
    if (b.id === "composer") window.FleetClient?.dockDetached(false);
    if (b.id === 'status') {
      window.FleetFloating?.ensurePin?.();
      window.FleetClient?.syncPulseTooltip?.();
    }
    if (b.id === 'member') window.FleetClient?.setDesktopTranscript(null);
    if (b.id === 'remote') window.FleetRemote?.syncLayout?.();
    try { popup.document?.body?.replaceChildren?.(); } catch {}
    popup.close();
    if (b.id === 'member' || b.id === 'composer') {
      memberDrawer.sync({ joined: false });
      paintMemberDock();
    }
  }
  const dockDocuments=new Set();
  function releaseDockPopup(popup) {
    if (popup) dockDocuments.delete(popup);
  }
  function dockPalette() {
    const popup=blocks.get('composer')?.popup;
    if (!popup || popup.closed) return;
    const css=popup.getComputedStyle(popup.document.body);
    const read=key=>css.getPropertyValue(key).trim();
    post('dockRail','composer',{palette:{surface:read('--card'),ink:read('--ink'),accent:read('--acc'),line:read('--line'),dark:css.colorScheme==='dark'}});
  }
  function mirrorTheme(doc) {
    for (const [from, to] of [
      [document.documentElement, doc.documentElement],
      [document.body, doc.body],
    ]) {
      if (from.hasAttribute('data-theme')) to.dataset.theme = from.dataset.theme;
      else to.removeAttribute('data-theme');
    }
  }
  function intrinsicSize(b) {
    if (!b.popup || piece(b).resize) return;
    if (b.id === 'quota' && quotaJoined) return;
    const el = current(b);
    if (el.hidden) return;
    // Measure in the actual document with its font, language, icon and localized text.
    const previous = el.style.cssText;
    try {
      el.style.setProperty('width', 'max-content', 'important');
      el.style.setProperty('height', 'max-content', 'important');
      el.style.setProperty('flex', 'none', 'important');
      el.style.setProperty('align-self', 'flex-start', 'important');
      const r = el.getBoundingClientRect(),
        w = Math.ceil(r.width),
        h = Math.ceil(r.height);
      if (w > 0 && h > 0 && (w !== b.naturalWidth || h !== b.naturalHeight)) {
        b.naturalWidth = w;
        b.naturalHeight = h;
        post('fitNatural', b.id, { width: w, height: h });
      }
    } finally {
      el.style.cssText = previous;
    }
  }
  function syncPresentation(b) {
    const node = current(b);
    const visible = !node.hidden && (b.id === 'composer' || !contextual.has(b.id) || Boolean(recipient));
    const label = name(b);
    if (b.shown !== visible || b.nativeLabel !== label) {
      b.shown = visible;
      b.nativeLabel = label;
      post('presentation', b.id, { visible, name: label });
    }
  }
  const recipientStates = new WeakMap();
  function paintRecipient(node) {
    const input = node.querySelector('textarea'),
      doc = node.ownerDocument;
    if (!input) return;
    let state = recipientStates.get(input);
    if (!state) {
      state = {refresh: () => paintRecipient(node)};
      recipientStates.set(input, state);
    }
    if (state.key !== recipientKey) {
      clearTimeout(state.timer);
      state.delivered = false;
      state.key = recipientKey;
    }
    if (!state.chip) {
      const chip = doc.createElement('span');
      chip.className = 'module-to-chip';
      const bar = node.querySelector('.cright');
      if (bar) bar.insertBefore(chip, bar.querySelector('.send-btn'));
      const updateChip = () => {
        const hideChip = (!input.value && !state.delivered) || !recipient;
        if (chip.hidden !== hideChip) chip.hidden = hideChip;
        const isDeliv = Boolean(state.delivered);
        if (chip.classList.contains('delivered') !== isDeliv) chip.classList.toggle('delivered', isDeliv);
      };
      input.addEventListener('input', updateChip);
      state.chip = chip;
      state.listener = updateChip;
    }
    const chip = state.chip;
    if (
      chip.dataset.recipient !== (recipientKey || '') ||
      chip.dataset.name !== (recipient || '') ||
      chip.dataset.sent !== String(!!state.delivered) ||
      chip.dataset.lang !== lang
    ) {
      chip.dataset.recipient = recipientKey || '';
      chip.dataset.name = recipient || '';
      chip.dataset.sent = String(!!state.delivered);
      chip.dataset.lang = lang;
      chip.replaceChildren();
      const fleet = window.Fleet;
      const member = fleet
        ?.memberView?.(fleet.state.board, fleet.state.members)
        ?.find((row) => row.key === recipientKey);
      if (!state.delivered && member && fleet.miniAvatarSvg)
        chip.append(fleet.miniAvatarSvg(doc, member, 16, lang));
      const label = doc.createElement('span');
      label.className = 'module-to-text';
      label.textContent = state.delivered ? tr('已送达', 'Delivered') : recipient || '';
      chip.append(label);
      chip.title = state.delivered ? '' : (recipient || '');
      if (!matchMedia('(prefers-reduced-motion: reduce)').matches)
        chip.animate([{ background: 'var(--acc-soft)' }, { background: 'transparent' }], { duration: 700 });
    }
    if (chip.parentElement === node.querySelector('.cright')) {
      const send = node.querySelector('.cright > .send-btn');
      if (send && chip.nextElementSibling !== send) send.before(chip);
    }
    state.listener();
    const target =
      recipient
        ? (lang === 'en' ? 'To ' : '发给 ') + recipient + '…'
        : selection === 'report'
          ? tr('还没认书记', 'No secretary yet')
          : tr('先选择收件人', 'Select a recipient');
    const nextPlaceholder = input.dataset.supplementPrompt || target;
    if (input.placeholder === nextPlaceholder && input.getAttribute('aria-label') === nextPlaceholder) return;
    if (window.Fleet.afterComposition(input, state.refresh)) return;
    if (input.placeholder !== nextPlaceholder) input.placeholder = nextPlaceholder;
    if (input.getAttribute('aria-label') !== nextPlaceholder) input.setAttribute('aria-label', nextPlaceholder);
  }
  function delivery(input, status) {
    const state = recipientStates.get(input);
    const node = input.closest('.composer');
    if (!state || current(blocks.get('composer')) !== node) return;
    if (status !== 'delivered' && !state.delivered) return;
    clearTimeout(state.timer);
    state.delivered = status === 'delivered';
    paintRecipient(node);
    if (!state.delivered) return;
    state.timer = setTimeout(() => {
      state.delivered = false;
      if (current(blocks.get('composer')) === node) paintRecipient(node);
    }, 1600);
  }
  function contents(b) {
    if (!b.popup) return;
    const doc = b.popup.document,
      node = current(b);
    doc.body.classList.toggle(
      'module-unavailable',
      contextual.has(b.id) &&
        (!recipient || selection === 'none' || (selection === 'report' && b.nodes.length < 3)),
    );
    if (b.active !== node) {
      if (b.active) {
        b.removeHomeComposer?.();
        b.removeHomeComposer = null;
        restorePlaceholder(b);
        b.active.classList.remove('module-root');
        b.markers.get(b.active).after(b.active);
      }
      if (b.id === 'member') {
        const template = document.getElementById('desktopMemberView');
        const content = doc.importNode(template.content, true).firstElementChild;
        b.toggle = document.getElementById('memberDrawerToggle');
        content.append(b.toggle);
        mountLiveNode(b, node, doc, content);
        window.FleetClient.setDesktopTranscript(content);
      } else {
        mountLiveNode(b, node, doc);
      }
      b.active = node;
      if (b.id === 'remote') window.FleetRemote?.syncLayout?.();
    }
    if (b.id === 'composer') {
      const input = node.querySelector('textarea');
      if (!b.prompt) {
        const note = find(node.id.replace('Composer', 'Note'));
        const holder = node.querySelector('.cright');
        let marker;
        if (note && holder && !note.closest('.composer-extra')) {
          marker = document.createComment(note.id);
          note.before(marker);
          holder.prepend(note);
          note.setAttribute('data-module-feedback', '');
        }
        let ctx, ctxMarker;
        if (node.id === 'memberComposer') {
          ctx = node.querySelector('#memberContext');
          const row = node.querySelector('#memberModelRow');
          if (ctx && row && ctx.parentElement !== row) {
            ctxMarker = document.createComment('memberContext');
            ctx.before(ctxMarker);
            const menuBtn = row.querySelector('.composer-menu-btn');
            if (menuBtn) menuBtn.before(ctx);
            else row.append(ctx);
          }
        }
        b.prompt = {
          input,
          placeholder: input.placeholder,
          aria: input.getAttribute('aria-label'),
          marker,
          note,
          ctx,
          ctxMarker,
        };
      }
      if (node.inert) node.inert = false;
      paintRecipient(node);
      b.removeHomeComposer ??= window.FleetClient.mountHomeComposer(node, b.markers.get(node));
    }
    doc.documentElement.lang = document.documentElement.lang;
    mirrorTheme(doc);
  }
  function copyStyles(doc) {
    const css = [...document.styleSheets].flatMap((sheet) => {
      try {
        return [...sheet.cssRules].map((rule) => rule.cssText);
      } catch {
        return [];
      }
    });
    const style = doc.createElement('style');
    style.textContent = css.join('\n');
    doc.head.append(style);
  }
  let usageWindow;
  function closeUsage(target) {
    if (!usageWindow || (target && usageWindow.node !== target)) return;
    const { popup, marker, node, onKeyDown, onPageHide, observer, mutation } = usageWindow;
    usageWindow = null;
    observer?.disconnect();
    mutation?.disconnect();
    if (onKeyDown) popup.removeEventListener?.('keydown', onKeyDown);
    if (onPageHide) popup.removeEventListener?.('pagehide', onPageHide);
    const wasOpen = Boolean(node?.open && typeof node.close === 'function');
    if (wasOpen) node.close();
    if (wasOpen && !node.parentElement) marker.remove?.();
    else if (marker.parentNode || marker.parentElement) marker.replaceWith(node);
    if (node?.id === 'docModal' && !node.hidden) window.FleetClient?.closeDocModal?.();
    try { popup.document?.body?.replaceChildren?.(); } catch {}
    if (!popup.closed) popup.close();
    if (!target && node?.id === 'workingPop') window.FleetClient?.closeWorkingPop?.();
    if (!target && node?.id === 'usagePop') window.FleetModules?.dismissUsage?.();
  }
  function openUsage(anchor, node, dialog = false) {
    closeUsage();
    const parent = [...blocks.values()].find((b) => b.popup?.document === anchor.ownerDocument);
    if (!parent) return;
    const popup = window.open('', '_blank');
    if (!popup) return;
    const doc = popup.document;
    copyStyles(doc);
    doc.documentElement.classList.add('module-document');
    doc.body.className =
      'client-page module-pop ' + (dialog ? 'module-dialog-detail' : 'module-usage-detail');
    mirrorTheme(doc);
    const marker = document.createComment(dialog ? 'captain dialog' : 'usage detail');
    node.before(marker);
    doc.body.append(node);
    const onKeyDown = (e) => {
      if (e.key !== 'Escape' || e.isComposing || e.keyCode === 229) return;
      if (dialog) {
        if (typeof node.close === 'function') {
          if (node.dispatchEvent(new Event('cancel', { cancelable: true }))) node.close();
        }
        else if (node.id === 'docModal') window.FleetClient?.closeDocModal?.();
        else closeUsage(node);
      } else window.FleetModules.dismissUsage?.();
    };
    const onPageHide = () => closeUsage();
    popup.addEventListener('keydown', onKeyDown);
    popup.addEventListener?.('pagehide', onPageHide);
    if (dialog) {
      // The native panel is already the dialog's presentation surface. A second
      // WebKit modal top layer can leave only its backdrop in this window.
      node.show?.();
      if (node.id === 'newCaptainDialog') window.FleetModules.paintCaptain?.();
    }
    const isWorkingRoster = node.id === 'workingPop';
    const isDocModal = node.id === 'docModal' || node.id === 'remoteRead';
    const isMemberOps = Boolean(node.classList?.contains?.('member-ops-dialog'));
    const isCloudConfirm = node.id === 'cloudSendDialog';
    const minHeight = isWorkingRoster ? 88 : isMemberOps ? 200 : 180;
    const pad = dialog ? 4 : (isWorkingRoster ? 4 : 32);
    const measureHeight = () => {
      const openInner = !dialog ? doc.body.querySelector('dialog[open]') : null;
      const innerHeight = openInner ? openInner.scrollHeight + 24 : 0;
      return Math.min(540, Math.max(minHeight, node.scrollHeight + pad, innerHeight));
    };
    const detail = {
      dialog,
      minHeight,
      height: measureHeight(),
    };
    if (isWorkingRoster) {
      detail.width = 280;
    } else if (isDocModal) {
      detail.width = 560;
    } else if (isMemberOps || isCloudConfirm) {
      detail.width = 460;
    }
    let lastHeight = detail.height;
    const syncDetailHeight = () => {
      if (!usageWindow || usageWindow.popup !== popup || popup.closed) return;
      const nextHeight = measureHeight();
      if (Math.abs(nextHeight - lastHeight) < 2) return;
      lastHeight = nextHeight;
      post('resizeDetail', parent.id, { ...detail, height: nextHeight }, popup);
    };
    const observer = typeof popup.ResizeObserver === 'function' ? new popup.ResizeObserver(syncDetailHeight) : null;
    observer?.observe(node);
    const mutation = typeof popup.MutationObserver === 'function'
      ? new popup.MutationObserver(() => queueMicrotask(syncDetailHeight))
      : null;
    mutation?.observe(doc.body, { childList: true, subtree: true, attributes: true, attributeFilter: ['open', 'hidden'] });
    usageWindow = { popup, marker, node, onKeyDown, onPageHide, observer, mutation };
    post('usageDetail', parent.id, detail, popup);
    return true;
  }
  function detach(b, r) {
    if (window.Fleet?.state.features?.modules === false ||
        (b.id === 'composer' && window.Fleet?.state.features?.floatingComposer === false)) return false;
    captureHome(b);
    if (b.id === 'terminal') {
      post('nativeOutside', b.id, { ...r, name: name(b) });
      current(b).hidden = true;
      return true;
    }
    if (b.popup) return true;
    const popup = window.open('', '_blank');
    if (!popup) return false;
    try {
      const doc = popup.document;
      // Use the live controls, preserving listeners, draft/attachment state and delivery receipts.
      copyStyles(doc);
      doc.title = name(b);
      doc.body.className = 'client-page module-pop';
      doc.body.dataset.module = b.id;
      doc.documentElement.classList.add('module-document');
      const slot = doc.createElement('div');
      slot.className = 'module-slot';
      doc.body.replaceChildren(slot);
      b.popup = popup;
      b.cleanups = [];
      skin(b, doc.body);
      b.nodes.forEach(resetStyle);
      contents(b);
      if (b.id === 'composer') {
        const onClose = () => { if (b.popup === popup) bringHome([b.id]); };
        popup.addEventListener('pagehide', onClose);
        b.cleanups.push(() => popup.removeEventListener('pagehide', onClose));
        b.measureComposer = (report = true) => {
          const root = current(b);
          const style = b.popup.getComputedStyle(root);
          const children = [...root.children].filter(el => el.getClientRects().length);
          const height = children.reduce((sum,el) => {
            const css = b.popup.getComputedStyle(el);
            return sum + el.getBoundingClientRect().height + parseFloat(css.marginTop) + parseFloat(css.marginBottom);
          },0) + (parseFloat(style.rowGap) || 0)*Math.max(0,children.length-1) +
            parseFloat(style.paddingTop) + parseFloat(style.paddingBottom);
          const input = root.querySelector('textarea');
          if (!input || !height) return;
          const controlsHeight = height - input.getBoundingClientRect().height;
          doc.body.style.setProperty('--composer-controls-height', controlsHeight + 'px');
          const minimumHeight = Math.ceil(controlsHeight + parseFloat(popup.getComputedStyle(input).minHeight));
          if (!report) return Math.ceil(height);
          const parts={};
          for (const id of ['modelRow']) {
            const row=blocks.get(id);
            if (!row || row.popup) continue;
            const child=row.nodes.find(el=>el.ownerDocument===doc);
            if (child && child.offsetWidth && child.offsetHeight) parts[id]=box(child);
          }
          post('partRegions','composer',{parts});
          if (height > 2) post('fitHeight', b.id, { height: Math.ceil(height), minimumHeight, measuredWidth: popup.innerWidth });
        };
        b.observer = new ResizeObserver(b.measureComposer);
        popup.addEventListener('resize', b.measureComposer);
        b.cleanups.push(
          () => popup.removeEventListener('resize', b.measureComposer),
          () => { b.measureComposer = null; },
        );
        b.observer.observe(doc.documentElement);
        for (const el of b.nodes.flatMap((node) => [...node.children])) b.observer.observe(el);
      }
      const focus = () => {
        if (b.popup === popup) post('moduleFocus', b.id, {typing: doc.activeElement?.matches('input:read-write, textarea:read-write') || false});
      };
      const onFocusOut = () => queueMicrotask(focus);
      const onPopupPointerDown = (e) => {
        window.FleetModules.dismissMainPopups?.();
        window.FleetModules.dismissMenusInDoc?.(doc, e.target, false);
      };
      const onPopupKeyDown = (e) => {
        if (e.key !== 'Escape' || e.isComposing || e.keyCode === 229) return;
        if (window.FleetModules.dismissMenusInDoc?.(doc, null, true)) e.stopPropagation();
      };
      doc.addEventListener('focusin', focus);
      doc.addEventListener('focusout', onFocusOut);
      doc.addEventListener('pointerdown', onPopupPointerDown);
      doc.addEventListener('keydown', onPopupKeyDown);
      b.cleanups.push(() => {
        doc.removeEventListener('focusin', focus);
        doc.removeEventListener('focusout', onFocusOut);
        doc.removeEventListener('pointerdown', onPopupPointerDown);
        doc.removeEventListener('keydown', onPopupKeyDown);
      });
      if (b.id === 'quota') {
        const onContextMenu = (e) => { e.preventDefault(); post('composerMenu', 'composer'); };
        popup.addEventListener('contextmenu', onContextMenu);
        popup.addEventListener('resize', paintQuota);
        b.cleanups.push(
          () => popup.removeEventListener('contextmenu', onContextMenu),
          () => popup.removeEventListener('resize', paintQuota),
        );
        paintQuota();
      }
      // Present a newly detached editor at its content height on its first interactive frame.
      const initialHeight = !saved[b.id]?.desktop && b.measureComposer?.(false);
      post('attach', b.id, { ...r, height: initialHeight > 2 ? initialHeight : r.height, name: name(b) }, popup);
      if (b.id === 'composer') { window.FleetClient?.dockDetached(true);dockPalette(); b.measureComposer(); }
      if (b.id === 'member' || b.id === 'composer') paintMemberDock();
      b.animation?.cancel();
      b.shown = undefined;
      syncPresentation(b);
      b.visibility = new MutationObserver(() => syncPresentation(b));
      for (const node of b.nodes)
        b.visibility.observe(node, { attributes: true, attributeFilter: ['hidden'] });
      if (!piece(b).resize) {
        // The opener may be minimized, and a closed popup never runs its
        // pending animation frame. Scope measurement to this attachment.
        let scheduled = false;
        const schedule = () => {
          if (scheduled || b.popup !== popup) return;
          scheduled = true;
          queueMicrotask(() => {
            scheduled = false;
            if (b.popup === popup) intrinsicSize(b);
          });
        };
        popup.addEventListener('resize', schedule);
        b.cleanups.push(() => popup.removeEventListener('resize', schedule));
        b.textObserver = new MutationObserver(schedule);
        b.textObserver.observe(current(b), { subtree: true, childList: true, characterData: true });
        schedule();
      }
      if (b.id === 'status') {
        let silhouettePending = false;
        const flushSilhouette = () => {
          silhouettePending = false;
          if (b.popup !== popup || popup.closed) return;
          post('silhouette', b.id, {
            rects: [...current(b).children].map(box).filter((r) => r.width && r.height),
          });
        };
        const scheduleSilhouette = () => {
          if (silhouettePending || b.popup !== popup || popup.closed) return;
          silhouettePending = true;
          queueMicrotask(flushSilhouette);
        };
        b.updateSilhouette = scheduleSilhouette;
        b.observer = new ResizeObserver(scheduleSilhouette);
        b.observer.observe(current(b));
        b.silhouetteMutation = new MutationObserver(scheduleSilhouette);
        b.silhouetteMutation.observe(current(b), {
          childList: true,
          subtree: true,
          attributes: true,
          attributeFilter: ['hidden', 'class', 'aria-pressed'],
        });
        flushSilhouette();
        window.FleetClient?.syncPulseTooltip?.();
      }
      return true;
    } catch (error) {
      if (b.popup) unmount(b);
      else popup.close();
      console.error('Cannot open module', b.id, error);
      return false;
    }
  }
  function apply(b) {
    const p = saved[b.id];
    if (!b.home && !b.popup) {
      const r = box(current(b));
      if (r.width && r.height)
        b.home = {
          x: r.x / innerWidth,
          y: r.y / innerHeight,
          width: r.width / innerWidth,
          height: r.height / innerHeight,
        };
    }
    if (p?.desktop) {
      if (b.id === 'terminal') {
        current(b).hidden = true;
        return;
      }
      if (!b.popup) detach(b, p.rect);
      contents(b);
      return;
    }
    unmount(b);
    for (const el of b.nodes) {
      if (!p) {
        resetStyle(el);
        if (b.part && el.parentElement === document.body) b.markers.get(el).after(el);
        el.classList.remove('module-inactive');
        continue;
      }
      if (b.part) {
        if (el.parentElement !== document.body) document.body.append(el);
        el.classList.toggle(
          'module-inactive',
          contextual.has(b.id) &&
            (!recipient ||
              selection === 'none' ||
              el !== current(b) ||
              (selection === 'report' && b.nodes.length < 3)),
        );
      }
      const r = p.rect;
      const width = clamp(r.width * innerWidth, Math.min(28, innerWidth), innerWidth);
      const height = clamp(r.height * innerHeight, Math.min(28, innerHeight), innerHeight);
      skin(b, el);
      el.classList.add('module-surface');
      format(el, {
        x: clamp(r.x * innerWidth, 0, innerWidth - width),
        y: clamp(r.y * innerHeight, 0, innerHeight - height),
        width,
        height,
      });
      el.style.zIndex = String(10 + p.layer);
    }
  }
  // Derive in-window positions from the saved short layout, so deleting text restores it.
  let composerFitFrame;
  function fitInsideComposer() {
    composerFitFrame = 0;
    const b = blocks.get('composer'), base = saved.composer;
    if (!b || b.popup || !base || base.desktop) return;
    const node = current(b), baseline = base.rect;
    if (!node.offsetWidth) return;
    const height = Math.ceil([...node.children].reduce((n, el) => n + el.offsetHeight, 0)) + 2;
    const start = baseline.y * innerHeight, bottom = start + baseline.height * innerHeight;
    const under = Object.entries(saved).filter(([id,p]) => id !== 'composer' && !p.desktop &&
      p.rect.y * innerHeight >= bottom - 2 && p.rect.x < baseline.x + baseline.width &&
      p.rect.x + p.rect.width > baseline.x);
    const lowest = Math.max(bottom, ...under.map(([,p]) => (p.rect.y + p.rect.height) * innerHeight));
    const delta = height - baseline.height * innerHeight;
    const top = Math.max(0, start - Math.max(0, lowest + delta - innerHeight));
    node.style.height = height + 'px'; node.style.top = top + 'px';
    for (const [id,p] of under) {
      const block = blocks.get(id);
      if (block && !block.popup) current(block).style.top = (p.rect.y * innerHeight + delta + top - start) + 'px';
    }
  }
  function composerSizeChanged() {
    if (!composerFitFrame) composerFitFrame = requestAnimationFrame(fitInsideComposer);
  }
  function restore(map) {
    saved = map || {};
    z = Math.max(0, ...Object.values(saved).map((p) => p.layer || 0));
    for (const b of blocks.values()) apply(b);
    fuseWindowRows();
    const moved = saved.move;
    if (moved && !moved.desktop && hitsComposer('move', (moved.rect.x + moved.rect.width / 2) * innerWidth,
        (moved.rect.y + moved.rect.height / 2) * innerHeight)) bringHome(['move']);
    updateEmpty();
    composerSizeChanged();
    if (editing) measure(); else requestMeasure();
  }
  function settle(b, from, kind) {
    if (window.Fleet?.state.features?.joinMotion === false || matchMedia('(prefers-reduced-motion: reduce)').matches) return;
    const node = current(b),
      r = box(node);
    if (!r.width || !r.height) return;
    b.animation?.cancel();
    const dx = from ? from.x - r.x : 0,
      dy = from ? from.y - r.y : 0;
    const frames = from
      ? [{ translate: dx + 'px ' + dy + 'px' }, { translate: '0px 0px' }]
      : [{ opacity: 0.3 }, { opacity: 1 }];
    b.animation = node.animate(frames, {
      duration: window.FleetModuleTokens?.motion?.[kind] || 0,
      easing: 'cubic-bezier(.2,1,.3,1)',
    });
  }
  function inside(b, r) {
    const normalized = {
      x: r.x / innerWidth,
      y: r.y / innerHeight,
      width: r.width / innerWidth,
      height: r.height / innerHeight,
    };
    saved[b.id] = { desktop: false, rect: normalized, layer: ++z };
    post('inside', b.id, { ...normalized, layer: z });
    apply(b);fuseWindowRows();
  }
  function hitsComposer(id, x, y) {
    const composer = blocks.get('composer');
    if (id === 'composer' || !composer || composer.popup) return false;
    const r = current(composer).getBoundingClientRect();
    return r.width > 0 && r.height > 0 && x >= r.left && x <= r.right && y >= r.top && y <= r.bottom;
  }
  function rejectedDrop() {
    let note = document.getElementById('moduleDropNotice');
    if (!note) {
      note = document.createElement('div');
      note.id = 'moduleDropNotice'; note.setAttribute('role', 'status'); document.body.append(note);
    }
    note.textContent = tr('输入框里只放文字，组件已回到原处', 'The composer is for text. The component returned to its position.');
    note.hidden = false;
    clearTimeout(note.hideTimer); note.hideTimer = setTimeout(() => { note.hidden = true; }, 2000);
  }
  let liquid;
  function stopJoinMotion() {
    liquid = null;
    for (const node of tools?.querySelectorAll('.module-liquid') || []) {
      node.getAnimations().forEach(animation => animation.cancel());
      node.remove();
    }
    for (const block of blocks.values()) block.animation?.cancel();
  }
  function drawBridge(rect, neighbors) {
    if (window.Fleet?.state.features?.joinMotion === false) return;
    const corridors = [];
    for (const other of neighbors) {
      const x = Math.min(rect.x+rect.width,other.x+other.width), y = Math.min(rect.y+rect.height,other.y+other.height);
      const left = Math.max(rect.x,other.x), top = Math.max(rect.y,other.y);
      const dx=left-x, dy=top-y;
      if (dx>=0 && dx<=36 && -dy>=12) corridors.push({x:x-1,y:(top+y)/2-Math.min(42,-dy)/2,length:dx+2,span:Math.min(42,-dy),vertical:false});
      if (dy>=0 && dy<=36 && -dx>=12) corridors.push({x:(left+x)/2-Math.min(42,-dx)/2,y:y-1,length:dy+2,span:Math.min(42,-dx),vertical:true});
    }
    const best=corridors.sort((a,b)=>a.length-b.length)[0];
    if (!best) { releaseBridge(); return; }
    if (!liquid) {
      const ns='http://www.w3.org/2000/svg';
      liquid=document.createElementNS(ns,'svg');
      liquid.classList.add('module-liquid');
      liquid.append(document.createElementNS(ns,'path'));tools.append(liquid);
    }
    const {x,y,length,span,vertical}=best;
    const neck=matchMedia('(prefers-reduced-motion: reduce)').matches?0:Math.min(.62,length/60);
    const xy=(t,u)=>vertical?[u*span,t*length].join(' '):[t*length,u*span].join(' ');
    format(liquid,{x,y,width:vertical?span:length,height:vertical?length:span});
    liquid.firstChild.setAttribute('d',`M ${xy(0,0)} C ${xy(.3,neck)} ${xy(.7,neck)} ${xy(1,0)} L ${xy(1,1)} C ${xy(.7,1-neck)} ${xy(.3,1-neck)} ${xy(0,1)} Z`);
  }
  function releaseBridge() {
    if (!liquid) return;
    const node=liquid;liquid=null;
    const reduced=matchMedia('(prefers-reduced-motion: reduce)').matches;
    const effect=node.animate([{opacity:1},{opacity:0,transform:reduced?'none':'scale(.42)'}],{duration:320,easing:'cubic-bezier(.2,.9,.3,1)',fill:'forwards'});
    effect.onfinish=()=>node.remove();
  }
  function finish(event, cancel = false) {
    if (!drag || event.pointerId !== drag.pointer) return;
    releaseBridge();
    const { b, original, resize } = drag;
    const r = drag.landing || box(current(b));
    const outside =
      event.clientX < 0 || event.clientY < 0 || event.clientX >= innerWidth || event.clientY >= innerHeight;
    const moved = drag.moved;
    const external = drag.external,
      previous = drag.previous;
    b.handle.style.removeProperty('opacity');
    drag = null;
    if (external) {
      if (cancel) {
        if (previous) {
          saved[b.id] = previous;
          apply(b);
          post('inside', b.id, { ...previous.rect, layer: previous.layer });
        } else bringHome([b.id]);
      } else post('pointerTrack', b.id, { x: event.clientX, y: event.clientY, end: true });
    } else if (cancel || !moved) {
      apply(b);
      if (!cancel && !moved && b.id === 'move') current(b).click();
    } else if (!resize && outside) {
      const target = { ...original, x: event.clientX - 20, y: event.clientY - 10 };
      if (detach(b, target)) saved[b.id] = { desktop: true, rect: target, layer: ++z };
      else apply(b);
    } else if (!resize && hitsComposer(b.id, event.clientX, event.clientY)) {
      apply(b);
      rejectedDrop();
    } else if (!resize && saved[b.id]?.desktop === false && overHome(b, event.clientX, event.clientY))
      bringHome([b.id]);
    else {
      const from = box(current(b));
      inside(b, r);
      settle(b, from, 'snap');
    }
    if(b.popup || saved[b.id]?.desktop) b.handle.hidden=true;
    drawDrop(null, 0, 0);
    updateEmpty();
    tools.querySelectorAll('.module-line').forEach((line) => line.remove());
    requestMeasure();
  }
  function begin(event, b) {
    if (!editing || event.button !== 0 || drag) return;
    event.preventDefault();
    selected?.handle.classList.remove('is-selected');
    selected = b;
    b.handle.classList.add('is-selected');
    b.handle.focus({ preventScroll: true });
    captureHome(b);
    const original = box(current(b));
    drag = {
      b,
      original,
      pointer: event.pointerId,
      previous: saved[b.id],
      startX: event.clientX,
      startY: event.clientY,
      resize: event.target.dataset.edge || '',
      moved: false,
      neighbors: [...blocks.values()]
        .filter((v) => v !== b && !v.popup && current(v).ownerDocument === document)
        .map((v) => box(current(v)))
        .filter((r) => r.width && r.height),
    };
    if (b.handle.setPointerCapture && event.isTrusted) b.handle.setPointerCapture(event.pointerId);
  }
  function update(event) {
    if (!drag || event.pointerId !== drag.pointer) return;
    const { b, original, resize, startX, startY, neighbors } = drag;
    const dx = event.clientX - startX,
      dy = event.clientY - startY;
    if (!drag.moved && Math.hypot(dx, dy) < 3) return;
    drag.moved = true;
    const r = { ...original };
    if (resize) {
      if (resize.includes('e')) r.width += dx;
      if (resize.includes('s')) r.height += dy;
      if (resize.includes('w')) {
        r.x += dx;
        r.width -= dx;
      }
      if (resize.includes('n')) {
        r.y += dy;
        r.height -= dy;
      }
      const rule = piece(b);
      if (r.width < rule.minWidth) {
        if (resize.includes('w')) r.x -= rule.minWidth - r.width;
        r.width = rule.minWidth;
      }
      if (r.height < rule.minHeight && rule.resize === 'xy') {
        if (resize.includes('n')) r.y -= rule.minHeight - r.height;
        r.height = rule.minHeight;
      }
    } else {
      r.x += dx;
      r.y += dy;
    }
    if (
      !resize &&
      (drag.external ||
        event.clientX < 0 ||
        event.clientY < 0 ||
        event.clientX >= innerWidth ||
        event.clientY >= innerHeight)
    ) {
      if (!drag.external) {
        // The source handle retains pointer capture while the live node changes document.
        if (!detach(b, r)) return;
        drag.external = true;
        b.handle.style.opacity = '0';
        saved[b.id] = { desktop: true, rect: r, layer: ++z };
        updateEmpty();
      }
      post('pointerTrack', b.id, { x: event.clientX, y: event.clientY, end: false });
      drawDrop(b, event.clientX, event.clientY);
      return;
    }
    const aligned = snapRect(r, innerWidth, innerHeight, neighbors, resize, window.FleetModuleTokens?.size);
    if (!resize) drawBridge(r,neighbors);
    drag.landing = aligned.rect;
    drawDrop(b, event.clientX, event.clientY);
    const inView =
      event.clientX >= 0 && event.clientX <= innerWidth && event.clientY >= 0 && event.clientY <= innerHeight;
    if (inView && Object.keys(aligned.guides).length && !tools.querySelector('.module-ghost')) {
      const ghost = document.createElement('i');
      ghost.className = 'module-ghost';
      skin(b, ghost);
      format(ghost, aligned.rect);
      tools.append(ghost);
    }
    const el = current(b);
    skin(b, el);
    el.classList.add('module-surface');
    el.style.zIndex = String(11 + z);
    format(el, r);
    format(b.handle, r);
    tools.querySelectorAll('.module-line').forEach((line) => line.remove());
    for (const [axis, n] of Object.entries(aligned.guides).filter(([key]) => key.length === 1)) {
      const line = document.createElement('i');
      line.className = 'module-line' + (aligned.guides[axis + 'Center'] ? ' center-' + axis : '');
      const [start, end] = aligned.spans[axis];
      format(
        line,
        axis === 'x'
          ? { x: n, y: start, width: 1, height: end - start }
          : { x: start, y: n, width: end - start, height: 1 },
      );
      tools.append(line);
    }
  }
  function requestMeasure() {
    if (editing && tools && !tick) tick = requestAnimationFrame(measure);
  }
  function measure() {
    tick = 0;
    if (!editing || !tools) return;
    for (const b of blocks.values()) {
      const r = box(current(b)),
        handle = b.handle;
      if (drag?.external && drag.b === b) continue;
      handle.hidden =
        (b.id === 'composer' && window.Fleet?.state.features?.floatingComposer === false) ||
        !!b.popup ||
        current(b).ownerDocument !== document ||
        (b.part && !detail && !saved[b.id]) ||
        r.width < 2 ||
        r.height < 2;
      if (handle.hidden) continue;
      format(handle, r);
      handle.style.zIndex = String(
        drag?.b === b ? z + 4 : detail && b.part ? z + 2 : 1 + (saved[b.id]?.layer || 0),
      );
      if (['modelRow','handoffRow'].includes(b.id)) handle.style.zIndex=String(z+3);
      skin(b, handle);
      handle.firstChild.textContent = name(b);
      handle.classList.toggle('is-small', r.height < 44 || r.width < handle.firstChild.scrollWidth + 16);
      handle.classList.toggle('label-above', r.y + r.height + 30 > innerHeight);
      handle.classList.toggle('is-floating', !!saved[b.id] && !saved[b.id].desktop);
      for (const grip of handle.querySelectorAll('.module-resize')) {
        const axis = piece(b).resize;
        grip.hidden = !(axis === 'xy'
          ? grip.dataset.edge.length === 2
          : axis === 'x' && grip.dataset.edge.length === 1);
      }
      handle.firstChild.textContent = name(b);
    }
  }
  // The saved positions describe edit mode, where joints have room for handles.
  // Close those same seams for display, without changing the saved coordinates.
  function fuseWindowRows() {
    const pieces=[];
    for (const [id,b] of blocks) {
      const node=current(b);
      if (b.popup || node.ownerDocument!==document) continue;
      if (node.dataset.windowJoint!==undefined) {
        delete node.dataset.windowJoint;
        node.style.removeProperty('--joint-offset');
        node.style.removeProperty('--joint-corners');
      }
      if (saved[id] && !saved[id].desktop && node.offsetWidth && node.offsetHeight)
        pieces.push({node,rect:node.getBoundingClientRect(),offset:0,top:false,bottom:false});
    }
    if (editing) return;
    pieces.sort((a,b)=>a.rect.top-b.rect.top);
    const gap=window.FleetModuleTokens?.size?.gap || 8;
    for (const [index,p] of pieces.entries()) {
      for (const q of pieces.slice(index+1)) {
        const dy=q.rect.top-p.rect.bottom;
        if (dy>gap+1) break;
        if (Math.abs(dy-gap)>1 && Math.abs(dy)>1) continue;
        if (Math.abs(q.rect.left-p.rect.left)>1 || Math.abs(q.rect.right-p.rect.right)>1) continue;
        q.offset=p.offset-dy;p.bottom=true;q.top=true;
      }
      if (p.top || p.bottom) {
        p.node.dataset.windowJoint='';
        p.node.style.setProperty('--joint-offset',p.offset+'px');
        p.node.style.setProperty('--joint-corners',(p.top?'0 0':'14px 14px')+' '+(p.bottom?'0 0':'14px 14px'));
      }
    }
  }
  let shellResizeObserver, shellMutationObserver;
  function syncEditObservers() {
    const shell = document.getElementById('shell');
    if (!shell) return;
    if (editing) {
      shellResizeObserver?.observe(shell);
      shellMutationObserver?.observe(shell, { subtree: true, attributes: true, childList: true });
    } else {
      shellResizeObserver?.disconnect();
      shellMutationObserver?.disconnect();
    }
  }
  function setEditing(value) {
    const leavingEdit = editing && !value;
    editing = !!value;
    syncEditObservers();
    fuseWindowRows();
    if (!tools) return;
    document.body.classList.toggle('editing-modules', editing);
    for (const b of blocks.values()) b.popup?.document.body.classList.toggle('module-editing',editing);
    if (leavingEdit) blocks.get('composer')?.measureComposer?.();
    tools.hidden = !editing;
    cancelAnimationFrame(tick);
    tick = 0;
    if (!editing && selected) {
      selected.handle.classList.remove('is-selected');
      selected = null;
    }
    updateEmpty();
    composerSizeChanged();
    if (editing) measure();
    else if (drag) finish({ pointerId: drag.pointer }, true);
  }
  function register(id, zh, en, nodes, part) {
    const handle = document.createElement('div');
    handle.className = 'module-outline';
    handle.dataset.module = id;
    const label = document.createElement('span');
    label.className = 'module-label';
    label.title = tr('拖动挪位置 · 双击放回原位', 'Drag to move · Double click to return');
    handle.append(label);
    for (const edge of ['nw', 'ne', 'sw', 'w', 'e', 'se']) {
      const grip = document.createElement('i');
      grip.className = 'module-resize';
      grip.dataset.edge = edge;
      handle.append(grip);
    }
    handle.tabIndex = 0;
    handle.setAttribute('role', 'button');
    handle.setAttribute('aria-label', zh);
    tools.append(handle);
    const markers = new Map();
    for (const node of nodes) {
      const marker = document.createComment(id);
      node.before(marker);
      markers.set(node, marker);
    }
    const b = { id, zh, en, nodes, markers, handle, part };
    blocks.set(id, b);
    handle.addEventListener('pointerdown', (e) => begin(e, b));
    label.addEventListener('dblclick', () => bringHome([id]));
    handle.addEventListener('keydown', (e) => {
      const d = e.shiftKey ? 10 : 1;
      const dir = { ArrowUp: [0, -d], ArrowDown: [0, d], ArrowLeft: [-d, 0], ArrowRight: [d, 0] }[e.key];
      if (!dir || !editing) return;
      e.preventDefault();
      const r = box(current(b));
      r.x = clamp(r.x + dir[0], 0, innerWidth - r.width);
      r.y = clamp(r.y + dir[1], 0, innerHeight - r.height);
      inside(b, r);
      requestMeasure();
    });
    return b;
  }
  function captureHome(b) {
    if (b.popup || saved[b.id] || current(b).ownerDocument !== document) return;
    const r = box(current(b));
    if (r.width && r.height)
      b.home = {
        x: r.x / innerWidth,
        y: r.y / innerHeight,
        width: r.width / innerWidth,
        height: r.height / innerHeight,
      };
  }
  function homeBox(b) {
    const r = b.home;
    return (
      r && {
        x: r.x * innerWidth,
        y: r.y * innerHeight,
        width: r.width * innerWidth,
        height: r.height * innerHeight,
      }
    );
  }
  function overHome(b, x, y) {
    const live = b.placeholder?.getBoundingClientRect();
    const r = live?.width && live?.height ? live : homeBox(b);
    return r && x >= r.x - 24 && x <= r.x + r.width + 24 && y >= r.y - 24 && y <= r.y + r.height + 24;
  }
  function bringHome(ids, origins = {}) {
    for (const id of ids) {
      const b = blocks.get(id);
      const previous = origins[id] || (b && !b.popup && saved[id] ? box(current(b)) : null);
      delete saved[id];
      if (b) {
        apply(b);
        if (id === 'composer') paintRecipient(current(b));
        settle(b, previous, 'return');
      }
    }
    post('home', 'layout', { ids });
    updateEmpty();
    requestMeasure();
  }
  function drawDrop(b, x, y, ids = []) {
    tools.querySelectorAll('.module-ghost,.module-drag-hint,.module-edge').forEach((el) => el.remove());
    const entering = Boolean(
      b &&
      editing &&
      (b.popup || saved[b.id]?.desktop) &&
      x >= 0 &&
      x < innerWidth &&
      y >= 0 &&
      y < innerHeight,
    );
    const group = ids.length > 1;
    const returning = entering ? (group ? ids : [b.id]) : [];
    for (const block of blocks.values()) {
      if (block.placeholder && !returning.includes(block.id)) {
        block.placeholder.remove();
        block.placeholder = null;
      }
    }
    tools.classList.toggle('return-target', entering);
    if (!editing || !b) return;
    for (const id of returning) {
      const block = blocks.get(id);
      if (!block || block.placeholder) continue;
      const marker = block.markers.get(current(block)),
        home = homeBox(block);
      if (!home || marker?.ownerDocument !== document || !marker.parentElement) continue;
      const slot = document.createElement('span');
      slot.className = 'module-return-slot';
      slot.setAttribute('aria-hidden', 'true');
      skin(block, slot);
      slot.style.width = home.width + 'px';
      slot.style.height = home.height + 'px';
      marker.after(slot);
      block.placeholder = slot;
    }
    const home = homeBox(b),
      back = home && overHome(b, x, y) && (b.popup || saved[b.id]);
    if (!entering && !b.popup && !saved[b.id]?.desktop && drag?.b === b && home) {
      const ghost = document.createElement('i');
      ghost.className = 'module-ghost';
      skin(b, ghost);
      format(ghost, home);
      tools.append(ghost);
    }
    const zone = 24,
      edge = x < zone || y < zone || x > innerWidth - zone || y > innerHeight - zone;
    if (edge) {
      const edgeMark = document.createElement('i');
      edgeMark.className = 'module-edge';
      const distances = [x, y, innerWidth - x, innerHeight - y],
        side = distances.indexOf(Math.min(...distances));
      format(
        edgeMark,
        side % 2 === 0
          ? {
              x: side === 0 ? 0 : innerWidth - 2,
              y: clamp(y - 80, 0, innerHeight - 160),
              width: 2,
              height: 160,
            }
          : {
              x: clamp(x - 80, 0, innerWidth - 160),
              y: side === 1 ? 0 : innerHeight - 2,
              width: 160,
              height: 2,
            },
      );
      tools.append(edgeMark);
    }
    if (!group && !back && !edge && !b.popup) return;
    const hint = document.createElement('span');
    hint.className = 'module-drag-hint';
    hint.textContent = group
      ? tr('松手全部放回原位', 'Release to return all pieces')
      : back
        ? tr('松手放回原位', 'Release to put back')
        : b.popup
          ? tr('松手放在窗口里', 'Release to place here')
          : tr('松手放到桌面上', 'Release to float');
    tools.append(hint);
    hint.style.left = clamp(x + 12, 8, innerWidth - hint.offsetWidth - 8) + 'px';
    hint.style.top = clamp(y + 14, 8, innerHeight - 36) + 'px';
  }
  const bars = ['title', 'status', 'tokens', 'quota', 'move', 'language'];
  const rails = ['tree', 'team', 'captain', 'import', 'remote'];
  function updateEmpty() {
    if (!tools) return;
    const out = (id) => Boolean(saved[id]?.desktop || blocks.get(id)?.popup);
    const win = document.getElementById('shell');
    const content = selection === 'none' ? 'matters' : selection;
    const top = bars.filter((id) => blocks.has(id)).every(out),
      side =
        rails.filter((id) => blocks.has(id)).every(out) &&
        (!find('itermWarning') || find('itermWarning').hidden || out('warning'));
    const column = selection === 'none' && out(content);
    win.classList.toggle('modules-top-empty', top);
    win.classList.toggle('modules-side-empty', side);
    const empty = top && side && column && (find('terminalProxy')?.hidden !== false || out('terminal'));
    let message = document.getElementById('moduleEmpty');
    if (!message) {
      message = document.createElement('section');
      message.id = 'moduleEmpty';
      win.append(message);
    }
    const signature = [
      empty,
      column,
      editing,
      lang,
      Object.values(saved).filter((p) => p.desktop).length,
      content,
    ].join('/');
    if (message.dataset.state === signature) return;
    message.dataset.state = signature;
    message.hidden = !column;
    message.classList.toggle('whole', empty);
    if (!column) return;
    message.replaceChildren();
    const line = document.createElement('strong');
    line.textContent = empty
      ? tr('东西都在外面', 'Everything is out on the desktop')
      : tr('这一栏都在桌面上', 'This column is on the desktop');
    const button = document.createElement('button');
    button.type = 'button';
    button.className = empty ? 'btn primary' : 'return-link';
    button.textContent = empty ? tr('全部收回', 'Bring all back') : tr('收回', 'Bring back');
    button.onclick = () => bringHome(empty ? Object.keys(saved) : [content, 'composer']);
    const icon = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    icon.setAttribute('viewBox', '0 0 32 32');
    icon.setAttribute('aria-hidden', 'true');
    const outline = document.createElementNS(icon.namespaceURI, 'path');
    outline.setAttribute('d', 'M3 6h21v17H3z M9 26h19V11 M3 11h21');
    icon.append(outline);
    message.append(icon, line);
    if (empty) {
      const count = document.createElement('span');
      count.textContent = tr(
        Object.values(saved).filter((p) => p.desktop).length + ' 块在桌面上',
        Object.values(saved).filter((p) => p.desktop).length + ' pieces on the desktop',
      );
      message.append(count);
    }
    message.append(button);
    if (empty && !editing) {
      const open = document.createElement('button');
      open.type = 'button';
      const hint = document.createElement('span');
      hint.textContent = tr('或者开移动模式，把块拖回来 · ', 'Or turn on Move mode and drag them back · ');
      open.textContent = tr('开移动模式', 'Turn on Move mode');
      open.onclick = () => find('moveModeBtn')?.click();
      hint.append(open);
      message.append(hint);
    }
  }
  function provider(node) {
    if (!tools) return;
    const key = node.dataset.provider,
      id = 'quota-' + key;
    let b = blocks.get(id);
    if (b) {
      const old = b.nodes[0];
      if (node === old) return;
      const marker = b.markers.get(old);
      const badge = old.querySelector?.('.quota-provider-icon');
      const incoming = [...node.childNodes];
      old.replaceChildren(...(badge ? [badge, ...incoming] : incoming));
      old.title = node.title;
      node.replaceWith(marker);
      if (!saved[id]) marker.after(old);
    } else {
      b = register(id, key, key, [node], true);
      node.addEventListener('click', () => {
        if (!node.closest('#quotaModule')) window.FleetModules.toggleUsage?.(node);
      });
    }
    apply(b);
  }
  let quotaJoined = false, hiddenProviders = [], pinnedProviders = [], knownProviders = '';
  let quotaSeat = '';
  const failedQuotaIcons = new Set();
  const quotaMeasure = document.createElement('canvas');
  function markQuotaSeat(cell) {
    const selected = Boolean(quotaSeat && cell.dataset.provider?.toLowerCase() === quotaSeat.toLowerCase());
    if (selected) { if (cell.getAttribute('aria-current') !== 'true') cell.setAttribute('aria-current', 'true'); }
    else if (cell.hasAttribute('aria-current')) cell.removeAttribute('aria-current');
  }
  function paintQuota() {
    const b = blocks.get('quota'), popup = b?.popup;
    if (!popup || popup.closed) return;
    const body = popup.document.body, cells = [...current(b).querySelectorAll('.uc-meter')];
    if (body.classList.contains('quota-joined') !== quotaJoined) body.classList.toggle('quota-joined', quotaJoined);
    const compactLabel = (providerName, fullLabel) => {
      if (!quotaJoined) return fullLabel;
      if (providerName === 'Claude') return 'Claude';
      if (providerName === 'Claude 2' || providerName === 'Claude 第二个账号') return 'Claude 2';
      return fullLabel;
    };
    const quotaCtx = quotaMeasure.getContext('2d');
    if (quotaCtx) quotaCtx.font = '500 10px -apple-system, sans-serif';
    const raw = cells.map(cell => {
      const name = cell.dataset.provider, face = window.Fleet.providerFace(name);
      const labelNode = cell.querySelector(':scope > span > span');
      if (labelNode && !labelNode.dataset.fullLabel) labelNode.dataset.fullLabel = labelNode.textContent || name;
      const fullLabel = labelNode?.dataset.fullLabel || name;
      const label = compactLabel(name, fullLabel);
      if (labelNode && labelNode.textContent !== label) labelNode.textContent = label;
      const hasBadge = Boolean(face.icon || face.mark);
      const labelBudget = Math.min(44, Math.ceil(quotaCtx ? quotaCtx.measureText(label).width : label.length * 6));
      const minWidth = Math.min(89, Math.max(70, labelBudget + (hasBadge ? 15 : 0) + 14 + 24 + 8));
      return {name, value:parseFloat(cell.querySelector('b')?.textContent), icon:face.icon, face, minWidth};
    });
    const rootEl = current(b);
    const extraWidth = quotaJoined
      ? [...rootEl.querySelectorAll(':scope > .uc-alert, :scope > .uc-stale')]
          .filter(el => !el.hidden)
          .reduce((sum, el) => sum + Math.ceil((typeof el.getBoundingClientRect === 'function' ? el.getBoundingClientRect().width : 0) || el.offsetWidth || 0) + 8, 0)
      : 0;
    const fit=window.DockRail.quotaFit(raw,Math.max(0,popup.innerWidth-extraWidth),hiddenProviders,pinnedProviders,quotaSeat);
    for (const [i,cell] of cells.entries()) {
      const face = raw[i].face, index=fit.shown.indexOf(raw[i].name);
      const show=!quotaJoined || index>=0;
      if (cell.hidden !== !show) cell.hidden = !show;
      const nextOrder = quotaJoined ? String(index) : '';
      if (cell.style.order !== nextOrder) cell.style.order = nextOrder;
      const iconKey = face.icon ? String(face.icon) : '';
      const useImage = Boolean(iconKey && !failedQuotaIcons.has(iconKey));
      if ((face.icon || face.mark) && !cell.querySelector('.quota-provider-icon')) {
        const providerName = String(cell.dataset.provider || '');
        const fallbackMark = face.mark || providerName.trim().slice(0, 1).toUpperCase() || '?';
        const makeFallbackBadge = () => {
          const mark = popup.document.createElement('i');
          mark.className = 'quota-provider-icon';
          mark.textContent = fallbackMark;
          mark.setAttribute('aria-label', providerName);
          return mark;
        };
        if (useImage) {
          const badge = popup.document.createElement('img');
          badge.className = 'quota-provider-icon';
          badge.src = new URL('quota-icons/' + iconKey, document.baseURI).href;
          badge.setAttribute('aria-label', providerName);
          badge.addEventListener?.('error', () => {
            failedQuotaIcons.add(iconKey);
            badge.replaceWith?.(makeFallbackBadge());
          }, { once: true });
          cell.prepend(badge);
        } else {
          cell.prepend(makeFallbackBadge());
        }
      }
      markQuotaSeat(cell);
      const bar = cell.querySelector('.uc-bar');
      const nextFill = bar?.style.width || '0%';
      if (cell.style.getPropertyValue('--quota-fill') !== nextFill) cell.style.setProperty('--quota-fill', nextFill);
      const nextColor = bar?.classList.contains('t-hot') ? 'var(--hot)' : bar?.classList.contains('t-warn') ? 'var(--block)' : 'var(--acc)';
      if (cell.style.getPropertyValue('--quota-bar-color') !== nextColor) cell.style.setProperty('--quota-bar-color', nextColor);
    }
    const meters=current(b).querySelector('.uc-meters');
    if (!meters) return;
    let more=meters.querySelector('.quota-more');
    if (quotaJoined && fit.overflow) {
      if (!more) {
        more=popup.document.createElement('button'); more.className='quota-more'; more.type='button';
        more.onclick=event=>{event.stopPropagation(); window.FleetClient.openQuotaGrid();};
        meters.append(more);
      }
      const label='+'+fit.overflow;
      if (more.textContent!==label) more.textContent=label;
      more.setAttribute('aria-label',tr('查看全部额度','Show all quotas'));
      meters.classList.add('has-overflow');
    } else { more?.remove(); meters.classList.remove('has-overflow'); }
    meters.style.setProperty('--quota-columns',Math.max(1,fit.shown.length));
  }
  function usageState(available, stale) {
    const names = new Set(available.filter(name => typeof name === 'string' && name));
    const next = JSON.stringify([...names]);
    if (next !== knownProviders) { knownProviders = next; post('quotaCatalog', 'quota', {names:[...names]}); }
    for (const [id, b] of blocks) {
      if (id === 'quota' || id === 'tokens' || id.startsWith('quota-')) {
        const node = current(b);
        if (id.startsWith('quota-')) node.hidden = window.Fleet?.state.features?.quota === false;
        node.classList.toggle('module-stale', stale);
        if (id.startsWith('quota-')) markQuotaSeat(node);
        if (id.startsWith('quota-') && !names.has(node.dataset.provider) && saved[id]) {
          node.replaceChildren(node.dataset.provider + ' —');
        }
      }
    }
    paintQuota();
  }
  function mount() {
    if (tools) return;
    tools = document.createElement('div');
    tools.className = 'module-tools';
    document.body.append(tools);
    function registerDefinition(row, part) {
      const [id, zh, en, ...selectors] = row;
      const nodes = selectors.map((s) => document.querySelector(s)).filter(Boolean);
      if (nodes.length) register(id, zh, en, nodes, part);
    }
    for (const row of definitions) registerDefinition(row, false);
    for (const row of parts) registerDefinition(row, true);
    for (const node of document.querySelectorAll('[data-provider]')) provider(node);
    const memberToggle = find('memberDrawerToggle');
    if (memberToggle) {
      memberToggle.addEventListener('click', (event) => {
        event.stopPropagation();
        if (!memberDrawer.toggle()) return;
        paintMemberDock();
        post('memberCollapsed', 'member', { collapsed: memberDrawer.persistedCollapsed });
      });
    }
    function modifiers(e) {
      if (e.altKey !== detail) {
        detail = e.altKey;
        requestMeasure();
      }
    }
    window.addEventListener('keydown', modifiers);
    window.addEventListener('keyup', modifiers);
    window.addEventListener('keydown', (e) => {
      if (editing && e.key === 'Escape' && !e.isComposing && e.keyCode !== 229) {
        if (drag) finish({ pointerId: drag.pointer }, true);
        e.preventDefault();
        find('moveModeBtn')?.click();
      }
    });
    window.addEventListener('blur', () => {
      detail = false;
      requestMeasure();
    });
    function refreshTheme() {
      for (const block of blocks.values()) if (block.popup) mirrorTheme(block.popup.document);
      for (const popup of dockDocuments) { if (popup.closed) dockDocuments.delete(popup); else mirrorTheme(popup.document); }
      if (usageWindow) mirrorTheme(usageWindow.popup.document);
      dockPalette();
    }
    const themes=new MutationObserver(refreshTheme);
    window.matchMedia('(prefers-color-scheme: dark)').addEventListener('change',refreshTheme);
    for (const target of [document.documentElement, document.body])
      themes.observe(target, { attributes: true, attributeFilter: ['data-theme'] });
    window.addEventListener('scroll', requestMeasure, true);
    shellResizeObserver = new ResizeObserver(requestMeasure);
    shellMutationObserver = new MutationObserver(requestMeasure);
    new MutationObserver((entries) => {
      if (!window.FleetModules.hasPanels()) return;
      if (
        entries.some(
          (e) =>
            e.target.ownerDocument === document &&
            e.target.isConnected &&
            (e.target.matches('dialog[open]') || (e.target.id === 'docModal' && !e.target.hidden)),
        )
      )
        post('present', 'dialog');
    }).observe(document.body, { attributes: true, subtree: true, attributeFilter: ['open', 'hidden'] });
    window.addEventListener('pointermove', update);
    window.addEventListener('pointerup', (e) => finish(e));
    window.addEventListener('pointercancel', (e) => finish(e, true));
    window.addEventListener('resize', () => {
      for (const b of blocks.values()) if (!b.popup && drag?.b !== b) apply(b);
      requestMeasure();
    });
    restore(saved);
    setEditing(editing);
  }
  function find(id) {
    const node = document.getElementById(id);
    if (node) return node;
    for (const b of blocks.values()) {
      const found = b.popup?.document.getElementById(id);
      if (found) return found;
    }
    return null;
  }
  function all(selector) {
    const documents = [document, ...[...blocks.values()].filter((b) => b.popup).map((b) => b.popup.document)];
    return documents.flatMap((doc) => [...doc.querySelectorAll(selector)]);
  }
  let lastFusedEdges = {};
  function applyFusedBody(body, sides) {
    body.dataset.joined = sides.join(' ');
    const radius = (side, corner) => sides.includes(side) || sides.includes(corner) ? '0px' : 'var(--piece-radius)';
    body.style.setProperty('--joined-corners', [radius('top', 'left'), radius('top', 'right'), radius('bottom', 'right'), radius('bottom', 'left')].join(' '));
    body.classList.toggle('module-editing', editing);
  }
  function paintMemberDock() {
    const memberPopup = blocks.get('member')?.popup;
    const composerPopup = blocks.get('composer')?.popup;
    const onDesktop = Boolean(memberPopup && !memberPopup.closed && composerPopup && !composerPopup.closed);
    const joined = onDesktop && memberDrawer.joined;
    const collapsed = joined && memberDrawer.collapsed;
    const edge = joined ? memberDrawer.edge : '';
    if (memberPopup && !memberPopup.closed) {
      const body = memberPopup.document.body;
      body.classList.toggle('member-joined', joined);
      body.classList.toggle('member-collapsed', collapsed);
      if (edge) body.dataset.composerEdge = edge;
      else delete body.dataset.composerEdge;
    }
    const toggle = find('memberDrawerToggle');
    if (toggle) {
      toggle.hidden = !joined;
      toggle.setAttribute('aria-expanded', collapsed ? 'false' : 'true');
      toggle.dataset.arrow = memberDrawer.arrow;
      const label = collapsed
        ? tr('展开聊天框', 'Expand chat')
        : tr('收起聊天框', 'Collapse chat');
      toggle.setAttribute('aria-label', label);
      toggle.title = label;
    }
    window.FleetClient?.memberDockChanged?.();
  }
  window.FleetModules = {
    composerPanelLimit(height) {
      blocks.get('composer')?.popup?.document.body.style.setProperty('--composer-panel-limit', height + 'px');
    },
    remeasureComposer(targetWidth) {
      const b = blocks.get('composer');
      if (!b?.popup || b.popup.closed) return;
      const ready = () => !(Number(targetWidth) > 0) || Math.abs(b.popup.innerWidth - Number(targetWidth)) <= 1;
      if (ready()) {
        b.measureComposer?.();
        return;
      }
      clearTimeout(b.remeasureTimer);
      b.remeasureTimer = setTimeout(() => {
        b.remeasureTimer = 0;
        if (b.popup && !b.popup.closed && ready()) b.measureComposer?.();
      }, 50);
    },
    refreshSilhouette(id) {
      const b = blocks.get(id);
      if (b?.popup && !b.popup.closed) b.updateSilhouette?.();
    },
    fusedEdges(edges) {
      lastFusedEdges = edges || {};
      for (const [id, b] of blocks) if (b.popup) {
        applyFusedBody(b.popup.document.body, lastFusedEdges[id] || []);
      }
      for (const popup of dockDocuments) {
        if (popup.closed) { dockDocuments.delete(popup); continue; }
        if (popup.document.body.classList.contains('sidebar-dock')) {
          applyFusedBody(popup.document.body, lastFusedEdges.members || []);
        }
      }
    },
    selectQuotaSeat(seat) {
      if (seat === quotaSeat) return;
      quotaSeat = seat;
      for (const [id, block] of blocks) if (id.startsWith('quota-')) markQuotaSeat(current(block));
      paintQuota();
    },
    quotaDock({joined,hidden,pinned}) {
      quotaJoined=joined; hiddenProviders=hidden || []; pinnedProviders=pinned || []; paintQuota();
      const b=blocks.get('quota');
      if (b?.popup && !joined) { b.naturalWidth=0; intrinsicSize(b); }
    },
    memberDock(state) {
      memberDrawer.sync(state || {});
      paintMemberDock();
    },
    pullPart({id,rect}) {
      const row=blocks.get(id);
      if (!editing || !row || row.popup || !detach(row,rect)) return;
      saved[id]={desktop:true,rect,layer:++z};
      requestMeasure();
    },
    stopJoinMotion, composerSizeChanged,
    activeComposerAnchor() {
      if (document.hasFocus?.() && document.activeElement?.closest?.('[id^="home-"]')) {
        return document.activeElement;
      }
      const b = blocks.get('composer');
      if (b?.popup && !b.popup.closed) return b.active || current(b);
      for (const mod of ['member', 'board', 'report']) {
        const panel = blocks.get(mod);
        if (panel?.popup && !panel.popup.closed && panel.popup.document?.hasFocus?.()) {
          return current(panel);
        }
      }
      return document.activeElement;
    },
    composerOnDesktop: () => Boolean(blocks.get('composer')?.popup),
    memberOnDesktop: () => Boolean(blocks.get('member')?.popup),
    mattersOnDesktop: () => Boolean(blocks.get('matters')?.popup),
    memberJoined: () => Boolean(blocks.get('member')?.popup && blocks.get('composer')?.popup && memberDrawer.joined),
    memberChatExpanded: () => Boolean(blocks.get('member')?.popup && blocks.get('composer')?.popup && memberDrawer.expanded),
    prepareFilePick: (input) => {
      const accept = String(input?.accept || '');
      const targetWin = input?.ownerDocument?.defaultView || window;
      post('prepareFilePick', 'composer', {
        imagesOnly: accept.includes('image/'),
        inputId: String(input?.id || ''),
      }, targetWin);
    },
    focusModule: (id) => {
      const popup = blocks.get(id)?.popup;
      if (!popup || popup.closed) return;
      post('focusPanel', id);
    },
    revealModule: (id) => {
      const popup = blocks.get(id)?.popup;
      if (!popup || popup.closed) return;
      post('revealPanel', id);
    },
    dockMessage: fields => post('dockRail', 'composer', fields),
    composerWidth:()=>blocks.get('composer')?.popup?.innerWidth || innerWidth,
    dockPopup(kind) {
      if (!blocks.get('composer')?.popup) return null;
      const popup = window.open('', '_blank');
      if (!popup) return null;
      copyStyles(popup.document);
      mirrorTheme(popup.document);
      dockDocuments.add(popup);
      popup.addEventListener?.('pagehide', () => dockDocuments.delete(popup), { once: true });
      popup.document.body.className = kind==='members'?'client-page sidebar-dock':kind==='bubbles'?'client-page dock-bubbles':kind==='planes'?'client-page dock-planes':'client-page dock-detail';
      if (kind === 'members') {
        skin(blocks.get('composer'), popup.document.body);
        applyFusedBody(popup.document.body, lastFusedEdges.members || []);
      }
      post('dockContent', 'composer', {kind:kind || 'detail'}, popup);
      return popup;
    },
    releaseDockPopup,
    all,
    delivery,
    openDialog(anchor, node) {
      return openUsage(anchor, node, true);
    },
    closeDialog(node) {
      if (usageWindow?.node === node) closeUsage();
    },
    openUsage,
    closeUsage,
    provider,
    usageState,
    shutdown() {
      closeUsage();
      for (const b of blocks.values()) unmount(b);
    },
    terminal({ visible }) {
      const node = document.getElementById('terminalProxy');
      if (node && node.hidden === visible) {
        node.hidden = !visible;
        if (editing) measure();
      }
    },
    activity({ active, key }) {
      for (const b of blocks.values())
        if (b.popup) b.popup.document.body.classList.toggle('module-app-inactive', !active && key !== b.id);
    },
    exit() {
      if (editing) find('moveModeBtn')?.click();
    },
    desktopClear() {
      drawDrop(null, 0, 0);
    },
    desktopHover({ id, ids, x, y }) {
      drawDrop(blocks.get(id), x * innerWidth, y * innerHeight, ids);
    },
    desktopDrop({ id, ids, x, y, rects }) {
      if (!ids.includes('composer') && hitsComposer(id, x * innerWidth, y * innerHeight)) {
        drawDrop(null, 0, 0); post('rejectDrop', id); rejectedDrop(); return;
      }
      const home = overHome(blocks.get(id), x * innerWidth, y * innerHeight);
      drawDrop(null, 0, 0);
      const origins = {};
      for (const [key, r] of Object.entries(rects))
        origins[key] = { x: r.x * innerWidth, y: r.y * innerHeight };
      if (ids.length > 1 || home) bringHome(ids, origins);
      else post('insideMany', id, { rects });
    },
    mount,
    restore,
    setEditing,
    find,
    hasPanels: () => [...blocks.values()].some((b) => b.popup),
    context(mode, target, language, key) {
      const langChanged = lang !== language;
      recipientKey = key;
      selection = mode;
      recipient = target;
      lang = language;
      updateEmpty();
      for (const block of blocks.values()) if (block.popup) syncPresentation(block);
      for (const id of contextual) {
        const b = blocks.get(id);
        if (id === 'composer' && b && !b.popup && (mode === 'member' || mode === 'board' || mode === 'report'))
          paintRecipient(current(b));
        if (b?.popup) contents(b);
        else if (b && saved[id]) apply(b);
      }
      if (langChanged) paintMemberDock();
      if (editing && langChanged) requestMeasure();
    },
  };
})();
