'use strict';

// 成员抽屉和顶部灵动岛的状态规则。只放纯函数，计时和画面在各自的页面里。
(function () {
  // 鼠标在拉手上停多久算「想拉出来」。
  const HOVER_DWELL_MS = 500;
  // 拉手上要慢慢闪的状态：卡住、等负责人定。
  const BLINK_STATES = new Set(['blocked', 'asking']);

  function normSide(side) {
    return side === 'left' ? 'left' : 'right';
  }

  function drawerInitial(saved) {
    return { collapsed: Boolean(saved && saved.collapsed), side: normSide(saved && saved.side) };
  }

  // 抽屉开合：点拉手来回切；鼠标停够时间只负责拉出来，不会把开着的收回去。
  function drawerReduce(s, ev) {
    const cur = s || drawerInitial();
    switch (ev && ev.type) {
      case 'init':
        return drawerInitial(ev);
      case 'tabClick':
        return { ...cur, collapsed: !cur.collapsed };
      case 'hoverDwell':
        return cur.collapsed ? { ...cur, collapsed: false } : cur;
      case 'side':
        return { ...cur, side: normSide(ev.side) };
      default:
        return cur;
    }
  }

  // 拉手上的小圆点：一个成员一个，颜色跟状态，卡住和等负责人定的会闪。
  function drawerDots(nodes) {
    return (Array.isArray(nodes) ? nodes : [])
      .filter(Boolean)
      .map((n) => {
        const state = n.state || 'idle';
        return { id: n.id || '', state, blink: BLINK_STATES.has(state) };
      });
  }

  // 灵动岛弹一下停多久、鼠标离开多久后收回、展开成卡片的弹簧时长。
  const BUMP_MS = 4000;
  const LEAVE_DWELL_MS = 1000;
  const OPEN_SPRING_MS = 350;
  // 弹一下时胶囊至少比收着时宽这么多：岛只会往外弹，不会往里缩。
  const BUMP_GROW_PX = 24;

  const FOCUS_RANK = { blocked: 0, asking: 1, waiting: 2, working: 3, done: 4, idle: 5 };

  function islandInitial() {
    return { phase: 'rest', confirming: false, answered: false, notice: null, qid: null };
  }

  // 收着 / 弹一下 / 展开。正在两步确认、或刚答完亮勾的这一下，鼠标离开也不收回，等这一下演完再说。
  function islandReduce(s, ev) {
    const cur = s && s.phase ? s : islandInitial();
    switch (ev && ev.type) {
      case 'pointerEnter':
      case 'click':
        return { ...cur, phase: 'open', notice: null, answered: false };
      case 'pointerLeave':
        if (cur.confirming || cur.answered) return cur;
        if (cur.phase === 'open') return { ...cur, phase: 'rest', notice: null };
        return cur;
      case 'notice':
        if (cur.phase === 'open') return cur;
        return { ...cur, phase: 'bump', notice: ev.notice || null, answered: false };
      case 'noticeDone':
        if (cur.phase !== 'bump') return cur;
        return { ...cur, phase: 'rest', notice: null };
      case 'choose':
        return { ...cur, phase: 'open', confirming: true, answered: false };
      case 'back':
        return { ...cur, confirming: false };
      case 'answered':
        return { ...cur, confirming: false, answered: true };
      case 'answeredDone':
        return cur.answered ? { ...cur, answered: false } : cur;
      case 'collapse':
        if (cur.confirming || cur.answered) return cur;
        if (cur.phase === 'rest') return cur;
        return { ...cur, phase: 'rest', notice: null };
      case 'select':
        return { ...cur, phase: 'open', qid: ev.qid || null, confirming: false, answered: false };
      default:
        return cur;
    }
  }

  // 弹一下那一帧胶囊的最小宽度：刚从别的状态进来才量，已经在弹着就不再改。
  function bumpMinWidth(prevPhase, phase, beforeWidth) {
    if (phase !== 'bump' || prevPhase === 'bump') return 0;
    const width = Number(beforeWidth);
    return Number.isFinite(width) && width > 0 ? Math.ceil(width) + BUMP_GROW_PX : 0;
  }

  // 有刘海的机器上，岛贴着刘海长。网页量好「刘海中心离窗口左边缘多远」（锚点）报给原生，原生照这个摆窗口。
  // 没刘海、收着时什么都不画（窗口就是刘海那么大）、或者展开成卡片时，锚点就是窗口正中。
  function islandAnchor(width, gapCenter, hasNotch, capsuleDrawn) {
    const w = Number(width) || 0;
    if (!hasNotch || !capsuleDrawn || !Number.isFinite(gapCenter)) return w / 2;
    return gapCenter;
  }

  // 原生改窗口大小是一帧帧长的，窗口的位置和宽窄走同一条时间曲线，所以看视口宽度就知道演到哪了。
  // 就算弹簧把窗口冲得比两头都远，照着往外推也是对的。视口离两头都远了：动画早演完了
  // （或者根本不是这次动画），返回 null。
  function notchProgress(fromWidth, toWidth, viewportWidth) {
    const w0 = Number(fromWidth);
    const w1 = Number(toWidth);
    const v = Number(viewportWidth);
    if (![w0, w1, v].every(Number.isFinite)) return null;
    const span = w1 - w0;
    if (Math.abs(span) < 0.5) return null;
    const progress = (v - w0) / span;
    // 两头各留三成余量：弹簧最多冲过百分之几，够用；再远就不是这次动画了。
    const slack = Math.max(6, Math.abs(span) * 0.3) / Math.abs(span);
    if (progress < -slack || progress > 1 + slack) return null;
    return progress;
  }

  // 这一刻刘海中心在窗口里的横坐标：从起点的锚点按进度走到终点的锚点。
  // 进度可以略大于 1（弹簧冲过头），所以不夹。
  function notchViewX(fromAnchor, toAnchor, progress) {
    const a0 = Number(fromAnchor);
    const a1 = Number(toAnchor);
    const p = Number(progress);
    if (![a0, a1, p].every(Number.isFinite)) return a1;
    return a0 + (a1 - a0) * p;
  }

  // 最该看的那个人：卡住优先，其次等负责人定，再是待验收、施工中。
  function focusMember(nodes) {
    const list = (Array.isArray(nodes) ? nodes : []).filter(Boolean);
    let best = null;
    let rank = 99;
    for (const n of list) {
      const r = FOCUS_RANK[n.state] ?? 9;
      if (r < rank) { best = n; rank = r; }
    }
    return best;
  }

  function pendingQuestions(board, answeredIds) {
    const skip = answeredIds instanceof Set ? answeredIds : new Set(answeredIds || []);
    return (Array.isArray(board?.questions) ? board.questions : [])
      .filter((q) => q && q.unanswered && !q.answer && q.qid && !skip.has(q.qid));
  }

  // 新的待答题、舰员交回执、有人卡住。第一次拿到看板（没有上一份）不报。
  function islandNotices(prev, next) {
    if (!prev || !next) return [];
    const out = [];
    const seen = new Set();
    const push = (item) => {
      const key = `${item.kind}:${item.ref}:${item.who}`;
      if (seen.has(key)) return;
      seen.add(key);
      out.push(item);
    };

    const prevEx = new Map();
    for (const ex of (prev.exchanges || [])) {
      if (ex && ex.id) prevEx.set(ex.id, ex);
    }
    for (const ex of (next.exchanges || [])) {
      if (!ex || !ex.id) continue;
      const old = prevEx.get(ex.id);
      if (ex.kind === 'receipt' && (!old || old.conclusion !== ex.conclusion)) {
        push({ kind: 'receipt', who: ex.who || '舰员', what: '交回执', ref: ex.ref || ex.id });
      }
      if (ex.kind === 'question' && !old) {
        push({ kind: 'ask', who: ex.who || '舰长', what: ex.ref || '', ref: ex.ref || ex.id });
      }
    }

    const prevQ = new Set();
    for (const q of (prev.questions || [])) {
      if (q && q.qid) prevQ.add(q.qid);
    }
    for (const q of (next.questions || [])) {
      if (q && q.qid && q.unanswered && !q.answer && !prevQ.has(q.qid)) {
        push({ kind: 'ask', who: '舰长', what: q.qid, ref: q.qid });
      }
    }

    const prevCrew = new Map();
    for (const c of (prev.crew || [])) {
      if (c && c.role) prevCrew.set(c.role, c.status || '');
    }
    for (const c of (next.crew || [])) {
      if (c && c.role && c.status === '卡住' && prevCrew.get(c.role) !== '卡住') {
        push({ kind: 'blocked', who: c.role, what: '卡住', ref: c.role });
      }
    }
    return out;
  }

  function noticeText(notice, translate) {
    if (!notice) return '';
    const t = typeof translate === 'function' ? translate : ((s) => s);
    const who = t(notice.who || '');
    let what = notice.what || '';
    if (notice.kind === 'ask') what = `${t('问题')}${notice.ref ? ` ${notice.ref}` : ''}`.trim();
    else if (notice.kind === 'receipt') what = t('交回执');
    else what = t(what);
    return `${who} · ${what}`;
  }

  const FleetPanels = {
    HOVER_DWELL_MS, drawerInitial, drawerReduce, drawerDots,
    BUMP_MS, LEAVE_DWELL_MS, OPEN_SPRING_MS,
    BUMP_GROW_PX, bumpMinWidth,
    islandAnchor, notchProgress, notchViewX,
    islandInitial, islandReduce, focusMember, pendingQuestions, islandNotices, noticeText,
  };

  if (typeof exports === 'object' && typeof module !== 'undefined') {
    exports.HOVER_DWELL_MS = HOVER_DWELL_MS;
    exports.drawerInitial = drawerInitial;
    exports.drawerReduce = drawerReduce;
    exports.drawerDots = drawerDots;
    exports.BUMP_MS = BUMP_MS;
    exports.LEAVE_DWELL_MS = LEAVE_DWELL_MS;
    exports.OPEN_SPRING_MS = OPEN_SPRING_MS;
    exports.BUMP_GROW_PX = BUMP_GROW_PX;
    exports.bumpMinWidth = bumpMinWidth;
    exports.islandAnchor = islandAnchor;
    exports.notchProgress = notchProgress;
    exports.notchViewX = notchViewX;
    exports.islandInitial = islandInitial;
    exports.islandReduce = islandReduce;
    exports.focusMember = focusMember;
    exports.pendingQuestions = pendingQuestions;
    exports.islandNotices = islandNotices;
    exports.noticeText = noticeText;
    exports.FleetPanels = FleetPanels;
  }
  if (typeof window !== 'undefined') window.FleetPanels = FleetPanels;
})();
