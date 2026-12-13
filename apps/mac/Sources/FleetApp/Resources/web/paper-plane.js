'use strict';

// 纸飞机：一句话发出去以后，排队、送达、追回都画出来给人看。
// 这里只管画，不碰真实的排队：飞机被导弹打中只是抖一下，消息一条不丢、顺序不变。
// 算式和名册在 paper-plane-core.js（先加载它）。没有飞机的时候不留计时器、不留动画、不留图层。
(function (root) {
  const core = typeof module !== 'undefined' && module.exports ? require('./paper-plane-core.js') : root.PaperPlaneCore;
  const { GAP, AIRBORNE, clamp, px, phaseFor, roam, flightFrames, pickDuel, duelDelay, landed, createLedger } = core;
  const ROAM_MAX = 44;   // 绕飞时离输入框最远多少点
  const CLICK_SLOP = 4;  // 按下去到松手挪了没超过这么多点，算「点一下」
  const TIP_GRACE = 400; // 鼠标离开飞机以后，提示牌留多久给人挪到牌上点「撤回」

  function create(options) {
    const o = options || {};
    const doc = o.document || (root && root.document);
    const win = doc.defaultView;
    const ledger = createLedger(o.max);
    const views = new Map();    // 画出来的飞机
    const seats = new Map();    // 每架飞机绕哪个输入框、从哪起飞
    const tracks = new Map();   // 每个输入框的航线
    const say = (zh) => (o.label ? o.label(zh) : zh);
    const random = o.random || Math.random;
    let layer = null, more = null, tip = null, dropBox = null;
    let tipView = null, tipAt = null;   // 提示牌说的是哪架、停在它当时在哪
    let tipKind = '', tipDuration = 0;  // 提示牌这会儿是 'pill'（一句结果）还是 'card'（排队飞机的牌）
    let tipTimer = 0, duelTimer = 0, sweepTimer = 0, restTimer = 0, loose = 0;
    // 省电：发送中绕够可停到输入框右上角。排队用同一个图标停住，不绕、不转。0 是不限发送中的绕飞时长。
    const ORBIT_MS = o.orbitMs == null ? 20000 : o.orbitMs;
    const tired = (view) => ORBIT_MS > 0 && win.performance.now() - view.since >= ORBIT_MS;
    const orbitCap = (plane) => plane.phase !== 'queued';
    let covered = false, watching = false, motionQuery = null;

    const prefs = () => ({ planes: true, missiles: true, ...(o.settings ? o.settings() : null) });
    const still = () => Boolean(o.reduced
      ? o.reduced()
      : win.matchMedia && win.matchMedia('(prefers-reduced-motion: reduce)').matches);
    const unseen = () => covered || Boolean(doc.hidden);
    // 三样永远都写全（挪、转、缩）：前后两帧写法一致，系统的合成器才肯接手。k 是侧倾：只压扁机翼那个方向。
    const pose = (p) => {
      const s = p.s == null ? 1 : p.s;
      return `translate(${px(p.x)}px, ${px(p.y)}px) rotate(${px(p.a || 0)}deg) scale(${s}, ${px(s * (p.k == null ? 1 : p.k))})`;
    };
    const seedOf = (id) => { let h = 2166136261; for (const ch of String(id)) h = Math.imul(h ^ ch.codePointAt(0), 16777619) >>> 0; return h; };
    const middle = (rect) => ({ x: rect.left + rect.width / 2, y: rect.top + rect.height / 2 });
    const done = (anim) => new Promise((resolve) => { anim.onfinish = resolve; anim.oncancel = resolve; });
    const wait = (ms) => new Promise((resolve) => win.setTimeout(resolve, ms));
    const clock = () => (o.now ? o.now() : Date.now());
    const describe = (plane) => core.describe(plane, { name: o.name, label: say, now: clock() });

    function ensureLayer() {
      if (layer && layer.isConnected) return layer;
      layer = doc.createElement('div');
      layer.className = 'pp-layer';
      layer.setAttribute('aria-hidden', 'true');
      doc.body.appendChild(layer);
      if (o.onActive) o.onActive(true);      // 有飞机了；sweep() 里都走了再说一声
      return layer;
    }

    // 飞机都走了、零碎也散了，就把图层和监听一起撤掉。
    function sweep() {
      win.clearTimeout(sweepTimer);
      sweepTimer = 0;
      if (ledger.size > 0 || loose > 0) return;
      watch(false);
      win.clearTimeout(duelTimer);
      win.clearTimeout(restTimer);
      duelTimer = restTimer = 0;
      hideTip();
      for (const [anchor, t] of tracks) { if (t.observer) t.observer.disconnect(); tracks.delete(anchor); }
      if (layer) { layer.remove(); if (o.onActive) o.onActive(false); }
      layer = more = tip = dropBox = null;
    }

    function releaseHoverAll() {
      if (tipKind !== 'pill') hideTip();
      else if (tip && !tip.hidden && !tipTimer && tipDuration > 0) {
        tipTimer = win.setTimeout(hideTip, tipDuration);
      }
      for (const view of views.values()) {
        if (view.mode === 'hover') { resume(view); scheduleDuel(); }
      }
    }

    function containsNode(parent, node) {
      return Boolean(parent && node && (typeof parent.contains === 'function' ? parent.contains(node) : parent === node));
    }

    function checkStuckHover(event) {
      let hasHover = Boolean(tipView);
      if (!hasHover) {
        for (const view of views.values()) {
          if (view.mode === 'hover') { hasHover = true; break; }
        }
      }
      if (!hasHover) return;
      const target = event && event.target;
      const inTip = Boolean(tip && !tip.hidden && containsNode(tip, target));
      for (const view of views.values()) {
        if (view.mode !== 'hover') continue;
        const inView = containsNode(view.el, target);
        if (inView || (inTip && tipView === view)) continue;
        if (tipView === view) {
          if (tipKind !== 'pill' && !tipTimer) hideTip(TIP_GRACE);
        } else {
          resume(view);
          scheduleDuel();
        }
      }
      if (tipView && tipKind !== 'pill' && !inTip && !containsNode(tipView.el, target) && !tipTimer) {
        hideTip(TIP_GRACE);
      }
    }

    function watch(on) {
      if (on === watching) return;
      watching = on;
      const call = on ? 'addEventListener' : 'removeEventListener';
      doc[call]('visibilitychange', syncRunning);
      doc[call]('pointermove', checkStuckHover, true);
      if (doc.documentElement) doc.documentElement[call]('mouseleave', releaseHoverAll);
      win[call]('blur', releaseHoverAll);
      win[call]('resize', retrackAll);
      if (win.matchMedia) {
        motionQuery = motionQuery || win.matchMedia('(prefers-reduced-motion: reduce)');
        if (motionQuery[call]) motionQuery[call]('change', refresh);
      }
    }

    // ---------- 航线 ----------

    // 锚点得真在页面上、量出来有面积：折起来的格子、藏起来的输入框、脱了 DOM 的元素量出来是 {0,0,0,0}，
    // 拿它当圈心或起飞点，飞机就钉在窗口左上角。
    function live(el) {
      if (!el || !el.isConnected || typeof el.getBoundingClientRect !== 'function') return null;
      const rect = el.getBoundingClientRect();
      return rect.width > 0 && rect.height > 0 ? rect : null;
    }

    function measure(anchor) {
      const rect = live(anchor);
      if (!rect) return null;
      const radius = parseFloat(win.getComputedStyle(anchor).borderTopLeftRadius) || 0;
      return { x: rect.left, y: rect.top, w: rect.width, h: rect.height, r: radius };
    }

    // 输入框在哪、四边各能飞出去多远。宿主可以给个范围（比如只在对话那一栏里），不给就是整个窗口。
    function build(t, anchor) {
      const box = measure(anchor);
      if (!box) return false;
      const edge = (o.bounds && o.bounds(anchor)) || { left: 0, top: 0, right: win.innerWidth, bottom: win.innerHeight };
      const minX = edge.left + 16, maxRight = edge.right - 16;
      if (maxRight - minX >= 36 && (box.x < minX || box.x + box.w > maxRight)) {
        const left = Math.max(box.x, minX);
        const right = Math.min(box.x + box.w, maxRight);
        if (right - left >= 36) { box.x = left; box.w = right - left; }
      }
      t.box = box;
      const far = (space, most) => clamp(space - 6, 0, most);
      // 上面是往来记录，地方大，让飞机往高处多甩一点；另外三边紧。
      t.room = { top: far(t.box.y - edge.top, ROAM_MAX * 2), right: far(edge.right - t.box.x - t.box.w, ROAM_MAX),
        bottom: far(edge.bottom - t.box.y - t.box.h, ROAM_MAX), left: far(t.box.x - edge.left, ROAM_MAX) };
      t.stamp = JSON.stringify([t.box, t.room]);
      return true;
    }

    function trackFor(anchor) {
      let t = tracks.get(anchor);
      if (!t) {
        t = { observer: null };
        if (!build(t, anchor)) return null;    // 锚点看不见就不建航线
        tracks.set(anchor, t);
        if (win.ResizeObserver) {
          t.observer = new win.ResizeObserver(() => retrack(anchor));
          t.observer.observe(anchor);
        }
      }
      return t;
    }

    // 这架飞机自己的那条圈：按它的编号定，所以每架都不一样，重算也还是它那条。
    function chart(view) {
      const t = trackFor(view.anchor);
      if (!t) return false;
      view.path = roam(t.box, t.room, view.seed);
      view.keys = view.path.frames.map((f) => ({ offset: f.offset, transform: pose(f) }));
      return true;
    }

    // 输入框变高、挪了位置：各自的圈重算，飞机接着原来那一段飞。
    function retrack(anchor) {
      const t = tracks.get(anchor);
      if (!t) return;
      const was = t.stamp;
      // 锚点这会儿看不见（格子合上了、输入框折起来了）：圈先照旧，别按 {0,0,0,0} 重算把飞机挪到窗口角上。
      if (!build(t, anchor)) return;
      if (was === t.stamp) return;
      for (const view of views.values()) {
        if (view.anchor !== anchor || !view.path) continue;
        const lap = view.mode === 'orbit' && view.anim ? lapProgress(view) : null;
        chart(view);
        if (lap != null) orbit(view, lap);
        else if (view.mode === 'hover' || view.mode === 'frozen') put(view, view.path.at(view.rest));
      }
      settle();
    }

    function syncSeats() {
      if (!o.resolveAnchor) return;
      for (const [id, seat] of seats.entries()) {
        const plane = ledger.get(id);
        if (!plane || !AIRBORNE.includes(plane.phase)) continue;
        const nextAnchor = o.resolveAnchor(plane, seat.anchor);
        if (!nextAnchor || nextAnchor === seat.anchor || !live(nextAnchor)) continue;
        const oldAnchor = seat.anchor;
        seat.anchor = nextAnchor;
        const view = views.get(id);
        if (view && view.mode !== 'held') {
          const lap = view.mode === 'orbit' && view.anim ? lapProgress(view) : null;
          view.anchor = nextAnchor;
          if (chart(view)) {
            if (lap != null) orbit(view, lap);
            else if (view.mode === 'hover' || view.mode === 'frozen') put(view, view.path.at(view.rest));
          }
        }
        if (![...seats.values()].some((s) => s.anchor === oldAnchor)) {
          const oldTrack = tracks.get(oldAnchor);
          if (oldTrack && oldTrack.observer) oldTrack.observer.disconnect();
          tracks.delete(oldAnchor);
        }
      }
    }

    function retrackAll() {
      syncSeats();
      for (const anchor of [...tracks.keys()]) retrack(anchor);
    }

    // ---------- 一架飞机 ----------

    // 一张白纸折出来的飞镖，从上往下看，机头朝右：两片机翼、各压着一片折进来的角、中间是往下折的机身（一道凹槽）。
    // 光从左上来：上面那片翼最亮，凹槽最暗。折痕和纸边用细线勾出来。
    function glyph() {
      const NS = 'http://www.w3.org/2000/svg';
      const svg = doc.createElementNS(NS, 'svg');
      svg.setAttribute('viewBox', '0 0 40 40');
      svg.setAttribute('class', 'pp-glyph');
      const shapes = [
        ['pp-wing-a', 'M38.6 20 2.6 5 4.2 12Z'],                 // 上翼外片
        ['pp-flap-a', 'M38.6 20 4.2 12 5 17.4Z'],                // 上翼压着的折角
        ['pp-keel', 'M38.6 20 5 17.4 7.2 20 5 22.6Z'],           // 往下折的机身（尾巴上是个小豁口）
        ['pp-flap-b', 'M38.6 20 5 22.6 4.2 28Z'],                // 下翼压着的折角
        ['pp-wing-b', 'M38.6 20 4.2 28 2.6 35Z'],                // 下翼外片
        ['pp-rim', 'M38.6 20 2.6 5 4.2 12 5 17.4 7.2 20 5 22.6 4.2 28 2.6 35Z'],   // 纸边
        ['pp-fold', 'M38.6 20 4.2 12M38.6 20 4.2 28'],           // 两道折痕
        ['pp-spine', 'M38.6 20 7.2 20'],                          // 机身中线
      ];
      for (const [name, d] of shapes) {
        const path = doc.createElementNS(NS, 'path');
        path.setAttribute('class', name);
        path.setAttribute('d', d);
        svg.appendChild(path);
      }
      return svg;
    }

    function makeView(plane) {
      const el = doc.createElement('div');
      el.className = 'pp-plane';
      el.dataset.id = plane.id;
      el.dataset.phase = plane.phase;
      const body = doc.createElement('div');
      body.className = 'pp-body';
      body.appendChild(glyph());
      el.appendChild(body);
      const view = { id: plane.id, el, body, anchor: seats.get(plane.id).anchor, seed: seedOf(plane.id), path: null, keys: null,
        anim: null, mode: 'new', at: { x: 0, y: 0, a: 0 }, turn: 0, ready: Promise.resolve(), since: win.performance.now() };
      el.addEventListener('pointerdown', (event) => grab(view, event));
      el.addEventListener('pointerenter', () => hover(view, true));
      el.addEventListener('pointerleave', () => hover(view, false));
      ensureLayer().appendChild(el);
      views.set(plane.id, view);
      return view;
    }

    function put(view, p) {
      view.at = { x: p.x, y: p.y, a: p.a || 0, s: p.s == null ? 1 : p.s, k: p.k == null ? 1 : p.k };
      view.el.style.transform = pose(view.at);
    }

    function halt(view) {
      view.turn += 1;
      if (view.anim) { const anim = view.anim; view.anim = null; anim.cancel(); }
      return view.turn;
    }

    function lapProgress(view) {
      const timing = view.anim.effect.getComputedTiming();
      return typeof timing.progress === 'number' ? timing.progress : 0;
    }

    // 这架飞机现在在哪。later 是往后推多少毫秒（导弹要打提前量）。
    function spot(view, later) {
      if (view.mode === 'orbit' && view.anim) return view.path.at(lapProgress(view) + (later || 0) / view.path.duration);
      if (view.joining) return view.path.at(view.joining.lap + (win.performance.now() + (later || 0) - view.joining.at) / view.path.duration);
      return view.at;
    }

    // 绕飞交给系统的合成器去跑，网页这边不用每帧算。要它一直留在合成器里，这段动画建好就不能再碰：
    // 改播放速度会让它掉回逐帧重画，而且回不去（在 Starfix 里实测过）。所以快慢都事先算进路线里；要停就撤掉，要走就重建。
    function orbit(view, lap) {
      halt(view);
      put(view, view.path.at(lap));
      if (unseen()) { view.mode = 'frozen'; view.rest = lap; return; }
      view.mode = 'orbit';
      view.anim = view.el.animate(view.keys, { duration: view.path.duration, iterations: Infinity, delay: -lap * view.path.duration });
    }

    // 停在原地（窗口看不见、鼠标指着）：记下停在自己那条圈的几分之几，回头从这里接着飞。
    function rest(view, mode) {
      if (view.mode !== 'orbit' || !view.anim) return;
      const lap = lapProgress(view);
      halt(view);
      view.mode = mode;
      view.rest = lap;
      put(view, view.path.at(lap));
    }

    function resume(view) {
      const plane = ledger.get(view.id);
      if (plane?.phase === 'queued') {
        halt(view);
        view.mode = 'parked';
        view.el.classList.add('is-parked');
        return;
      }
      orbit(view, view.rest);
    }

    function fly(view, frames, ms, easing) {
      const turn = halt(view);
      view.mode = 'flight';
      const keys = frames.map((f) => ({ offset: f.offset, transform: pose(f), opacity: f.o == null ? 1 : f.o }));
      const end = frames[frames.length - 1];
      put(view, end);
      if (end.o === 0) view.el.style.opacity = '0';
      const anim = view.el.animate(keys, { duration: ms, easing: easing || 'cubic-bezier(.4, .1, .3, 1)' });
      view.anim = anim;
      return done(anim).then(() => {
        if (view.anim === anim) view.anim = null;
        return view.turn === turn && views.get(view.id) === view;
      });
    }

    // 从哪里并进自己的那条圈：输入框右上角外面。到的时候那里正好有别的飞机，就往前让一段。
    function entry(view, later) {
      const t = trackFor(view.anchor);
      if (!t) return 0;
      let lap = view.path.nearest({ x: t.box.x + t.box.w + 6, y: t.box.y - 6 });
      const others = [...views.values()].filter((v) => v !== view && v.anchor === view.anchor && v.path && v.mode !== 'held').map((v) => spot(v, later));
      for (let tries = 0; tries < 8; tries += 1) {
        const here = view.path.at(lap);
        if (!others.some((p) => Math.hypot(p.x - here.x, p.y - here.y) < 72)) break;
        lap = (lap + 0.035) % 1;
      }
      return lap;
    }

    // The detached conversation can reserve a slot beside the queued bubble. Other planes park at the editor.
    // 没有气泡落点时，从输入框右上角排开。给每架留出点击范围，窄框按行停放。
    function parkingSlot(box, index) {
      const pitch = 48;
      const columns = Math.max(1, 1 + Math.floor((box.w - 32) / pitch));
      const row = Math.floor(index / columns);
      const x = box.x + box.w - 16 - (index % columns) * pitch;
      const top = box.y - GAP;
      const above = Math.max(1, 1 + Math.floor((top - 16) / pitch));
      const y = row < above ? top - row * pitch : box.y + box.h + GAP + (row - above) * pitch;
      return { x, y };
    }

    function park(view, index, glide, position) {
      const t = trackFor(view.anchor);
      if (!t) return;
      const to = { ...(position || parkingSlot(t.box, index)), a: -24 };
      const stop = () => {
        if (view.mode !== 'parked') {
          halt(view);
          view.mode = 'parked';
          view.el.classList.add('is-parked');
        }
        put(view, to);
      };
      if (position) { view.slot = index; stop(); return; }
      if (view.mode === 'parking' && view.slot === index) return;      // 正往这个位置滑
      view.slot = index;
      if (!glide || unseen() || !['orbit', 'hover', 'frozen'].includes(view.mode)) { stop(); return; }
      const from = spot(view);
      fly(view, flightFrames(from, to, { endAngle: to.a, steps: 8 }), 460, 'cubic-bezier(.3, .7, .3, 1)').then((ok) => { if (ok) stop(); });
      view.mode = 'parking';
    }

    function takeoff(view) {
      const seat = seats.get(view.id);
      retrack(view.anchor);
      if (!chart(view)) return Promise.resolve(false);   // 锚点看不见：不飞，settle() 这轮不会画它
      if (still()) return Promise.resolve(true);   // settle() 会把它停到位
      const preparing = o.prepareTakeoff?.(ledger.get(view.id), seat.from);
      if (preparing) {
        view.el.style.visibility = 'hidden';
        return preparing.then(point => {
          view.el.style.visibility = '';
          if (views.get(view.id) !== view || view.mode !== 'new') return false;
          retrack(view.anchor);
          return depart(view, seat.from, point);
        });
      }
      return depart(view, seat.from);
    }

    function depart(view, source, point) {
      // 窗口这会儿看不见：不演起飞（动画时钟不走，会一直停在第一帧看不见），直接停在入圈的地方，回来再飞。
      if (unseen()) { orbit(view, entry(view, 0)); return Promise.resolve(true); }
      // 起飞点得看得见：发送钮藏起来就从输入框本身起飞，都不看得见就不飞（不从窗口左上角出发）。
      const rect = point ? null : ((source && source.ownerDocument === doc && live(source)) || live(view.anchor));
      if (!point && !rect) return Promise.resolve(false);
      const from = { ...(point || middle(rect)), a: -90 };
      // 从发送钮往上钻出去，压个弯，并进自己那条圈。
      let ms = 520, lap = entry(view, ms);
      const first = view.path.at(lap);
      ms = clamp(Math.hypot(first.x - from.x, first.y - from.y) * 2.2, 480, 900);
      lap = entry(view, ms);
      const to = view.path.at(lap);
      view.joining = { lap, at: win.performance.now() + ms };
      const frames = flightFrames(from, to, { endAngle: to.a, steps: 14, startScale: 0.35, endScale: to.s, fadeIn: true });
      frames.forEach((f, i) => { f.k = 1 + (to.k - 1) * (i / (frames.length - 1)) ** 2; });
      return fly(view, frames, ms, 'cubic-bezier(.3, .6, .4, 1)').then((ok) => {
        view.joining = null;
        if (ok) { orbit(view, lap); settle(); }
        return ok;
      });
    }

    function place(view, plane, quiet, index) {
      const position = plane.phase === 'queued' && o.queueParking?.(plane, ledger.queued(plane.to));
      const arriving = view.mode === 'new' || view.mode === 'flight';
      if (position && !quiet && arriving) return false;
      const holdQueue = plane.phase === 'queued' && !arriving && view.mode !== 'held' && view.mode !== 'pending' && view.mode !== 'hover';
      if (holdQueue || position || quiet || (orbitCap(plane) && tired(view) && !arriving)) {
        park(view, index, !quiet && !holdQueue, position);
        return true;
      } else if (view.mode === 'parked') {
        view.el.classList.remove('is-parked');
        view.slot = null;
        orbit(view, view.path.nearest(view.at));
      }
      return false;
    }

    // A transcript change can move a queued bubble without changing any flight or duel timer.
    function refreshQueueParking() {
      const quiet = still();
      for (const view of views.values()) {
        const plane = ledger.get(view.id);
        if (plane?.phase !== 'queued' || view.mode === 'held') continue;
        const wasParked = view.mode === 'parked';
        place(view, plane, quiet, view.slot ?? 0);
        if (wasParked && view.mode === 'orbit' && !duelTimer) scheduleDuel();
      }
    }

    // 名册变了：该画的画出来，该停的停好，「+N」和互射跟着更新。
    function settle() {
      // 牌说的是哪架、那架已经不排队了（送达、失败）：牌收掉，别让人去点一句已经送到了的话。
      const tipped = tipView && ledger.get(tipView.id);
      if (tipped && tipped.phase !== 'queued') hideTip();
      const { shown, more: extra } = ledger.view();
      for (const id of shown) {
        if (views.has(id)) continue;
        // 锚点看不见（输入框折起来、成员行合起来）：这架先不画，等它看得见了下一轮再起飞；
        // 拿 {0,0,0,0} 当圈心，飞机就钉在窗口左上角。名册里照旧记着它，送达、失败走没画出来那架的路。
        if (!live(seats.get(id)?.anchor)) continue;
        const view = makeView(ledger.get(id));
        view.ready = takeoff(view);
      }
      const quiet = still();
      const parked = new Map();
      let wake = Infinity;      // 还在绕的里面，最早哪一架该歇了
      for (const view of views.values()) {
        const plane = ledger.get(view.id);
        if (!plane || !AIRBORNE.includes(plane.phase) || view.mode === 'held') continue;
        view.el.dataset.phase = plane.phase;
        view.el.dataset.grab = plane.phase === 'queued' ? (verdict(plane).ok ? 'yes' : 'no') : '';
        const index = parked.get(view.anchor) || 0;
        if (place(view, plane, quiet, index)) parked.set(view.anchor, index + 1);
        if (!quiet && orbitCap(plane) && ORBIT_MS > 0 && !tired(view)) wake = Math.min(wake, view.since + ORBIT_MS);
      }
      // 窗口看不见时不留这个计时器；露出来的时候 syncRunning 会再摆一遍，到点的那时再停。
      win.clearTimeout(restTimer);
      restTimer = Number.isFinite(wake) && !unseen() ? win.setTimeout(settle, Math.max(30, wake - win.performance.now() + 10)) : 0;
      paintMore(extra);
      scheduleDuel();
    }

    function paintMore(extra) {
      if (!extra) { if (more) { more.remove(); more = null; } return; }
      const first = [...views.values()][0];
      if (!first) return;
      const t = trackFor(first.anchor);
      if (!t) return;
      if (!more) { more = doc.createElement('span'); more.className = 'pp-more'; ensureLayer().appendChild(more); }
      const box = t.box;
      more.textContent = '+' + extra;
      // 骑在输入框右上角的边上，像个角标；不盖住上面的往来。
      more.style.left = `${px(box.x + box.w - 52)}px`;
      more.style.top = `${px(box.y - 10)}px`;
    }

    function drop(id) {
      if (tipView && tipView.id === id) hideTip();
      const view = views.get(id);
      if (view) { halt(view); view.el.remove(); views.delete(id); }
      const seat = seats.get(id);
      seats.delete(id);
      ledger.remove(id);
      if (seat && ![...seats.values()].some((s) => s.anchor === seat.anchor)) {
        const t = tracks.get(seat.anchor);
        if (t && t.observer) t.observer.disconnect();
        tracks.delete(seat.anchor);
      }
      if (ledger.size > 0) settle();
      sweepTimer = sweepTimer || win.setTimeout(sweep, 0);
    }

    // ---------- 零碎：闪光、烟、导弹 ----------

    function scrap(className, point, life) {
      const el = doc.createElement('i');
      el.className = className;
      el.style.left = `${px(point.x)}px`;
      el.style.top = `${px(point.y)}px`;
      ensureLayer().appendChild(el);
      loose += 1;
      win.setTimeout(() => { el.remove(); loose -= 1; sweep(); }, life);
      return el;
    }

    // 头像在画面上才算数：成员行被收起来、左栏藏起来时给不出位置。
    function seen(target) {
      return live(target && target.el);
    }

    function bling(target, soft) {
      const rect = seen(target);
      if (!rect) return;
      const el = scrap('pp-bling' + (target.glass ? ' on-glass' : '') + (soft ? ' is-soft' : ''), middle(rect), 1100);
      el.style.setProperty('--pp-size', `${px(Math.max(rect.width, rect.height))}px`);
      for (const part of ['pp-glint', 'pp-ring', 'pp-star s1', 'pp-star s2', 'pp-star s3']) {
        const piece = doc.createElement('b');
        piece.className = part;
        el.appendChild(piece);
      }
      if (!soft && target.el.animate) {
        target.el.animate([{ scale: '1' }, { scale: '1.16', offset: 0.35 }, { scale: '1' }], { duration: 520, easing: 'cubic-bezier(.18, 1.24, .32, 1)' });
      }
    }

    function missile(from, to, ms, sam) {
      const el = scrap('pp-missile' + (sam ? ' is-sam' : ''), { x: 0, y: 0 }, ms + 80);
      const a = px((Math.atan2(to.y - from.y, to.x - from.x) * 180) / Math.PI);
      const at = (p) => `translate(${px(p.x)}px, ${px(p.y)}px) rotate(${a}deg)`;
      const anim = el.animate(
        [{ transform: at(from), opacity: 0 }, { opacity: 1, offset: 0.14 }, { transform: at(to), opacity: 1 }],
        { duration: ms, easing: 'cubic-bezier(.5, .05, .8, .45)', fill: 'forwards' },
      );
      return done(anim).then(() => { el.style.display = 'none'; });
    }

    // 被同伴打中：亮一下、抖一下、冒三口烟，接着飞。真实的排队一点不动。
    function hit(view) {
      if (views.get(view.id) !== view || view.mode !== 'orbit') return;
      scrap('pp-spark', spot(view), 420);
      view.body.animate(
        [{ transform: 'none' }, { transform: 'rotate(-17deg) translateY(-2px)' }, { transform: 'rotate(13deg) translateY(2px)' },
          { transform: 'rotate(-8deg)' }, { transform: 'rotate(4deg)' }, { transform: 'none' }],
        { duration: 540, easing: 'ease-out' },
      );
      for (const delay of [0, 120, 250]) {
        win.setTimeout(() => { if (views.get(view.id) === view) scrap('pp-smoke', spot(view), 900); }, delay);
      }
    }

    function duelists() {
      return [...views.values()].filter((v) => v.mode === 'orbit').map((v) => v.id);
    }

    function scheduleDuel() {
      win.clearTimeout(duelTimer);
      duelTimer = 0;
      if (unseen() || still() || !prefs().missiles || duelists().length < 2) return;
      duelTimer = win.setTimeout(() => {
        duelTimer = 0;
        const pair = pickDuel(duelists(), random);
        const shooter = pair && views.get(pair.from), victim = pair && views.get(pair.to);
        if (shooter && victim) {
          const from = spot(shooter);
          const reach = Math.hypot(spot(victim).x - from.x, spot(victim).y - from.y);
          const ms = clamp(reach * 1.5, 380, 900);
          missile(from, spot(victim, ms), ms, false).then(() => hit(victim));
        }
        scheduleDuel();
      }, duelDelay(random));
    }

    // ---------- 提示、落点 ----------

    // 一句短话的提示：只说一句，一会儿自己收。
    function showTip(point, text, ms) {
      if (!text) return;
      releaseTip();
      win.clearTimeout(tipTimer);
      tipTimer = 0;
      tipDuration = ms || 0;
      const pill = ensureTip(false);
      pill.textContent = text;
      pill.hidden = false;
      placeTip(point);
      if (ms) tipTimer = win.setTimeout(hideTip, ms);
    }

    // 排队飞机的提示牌：谁 → 谁 · 排了多久 / 话的前几个字 / 在对方输入框排队，可撤回［撤回］。
    // 撤不了的把原因写在最后一行。牌自己接鼠标，人从飞机挪到牌上点「撤回」。
    function showCard(view, answer) {
      const plane = ledger.get(view.id);
      if (!plane) return;
      if (tipView !== view) releaseTip();
      win.clearTimeout(tipTimer);
      tipTimer = tipDuration = 0;
      const card = ensureTip(true);
      card.replaceChildren();
      const d = describe(plane);
      const stageApi = (root && root.MemberChat) || globalThis.MemberChat;
      const staged = plane.stage ? stageApi?.stageNote?.(plane.stage, plane.evidence, plane.queue, answer.ok) : '';
      const stageWord = { queued: '排队', written: '已写入', delivered: '已送达', unconfirmed: '未确认' }[plane.stage] || '';
      const head = doc.createElement('span'); head.className = 'pp-tip-head';
      head.textContent = staged && stageWord ? `${d.from} → ${d.to} ${say(stageWord)}` : d.head;
      const body = doc.createElement('span'); body.className = 'pp-tip-text'; body.textContent = d.text;
      const foot = doc.createElement('span'); foot.className = 'pp-tip-foot';
      if (answer.ok) {
        const note = doc.createElement('span');
        note.textContent = staged
          ? say(staged)
          : say(plane.status === 'queued-local' ? '这句话还在你这台电脑上排着，没打进对方窗口；对方一空下来会自动送，也可以撤回' : '在对方输入框排队，可撤回');
        const button = doc.createElement('button');
        button.type = 'button'; button.className = 'pp-tip-btn'; button.textContent = say('撤回');
        button.addEventListener('click', (event) => { event.preventDefault(); event.stopPropagation(); recallNow(view); });
        foot.append(note, button);
      } else {
        foot.textContent = staged ? `${say(staged)} ${answer.reason}`.trim() : answer.reason;
      }
      card.append(head, body, foot);
      card.hidden = false;
      tipView = view;
      placeTip(spot(view));
    }

    function ensureTip(card) {
      if (!tip) {
        tip = doc.createElement('span');
        tip.className = 'pp-tip';
        ensureLayer().appendChild(tip);
        tip.addEventListener('pointerenter', () => { win.clearTimeout(tipTimer); tipTimer = 0; });
        tip.addEventListener('pointerleave', () => hideTip());
      }
      tip.classList.toggle('is-card', Boolean(card));
      tipKind = card ? 'card' : 'pill';
      return tip;
    }

    function placeTip(point) {
      const width = tip.offsetWidth, height = tip.offsetHeight;
      const clampX = (x) => clamp(x, 8, Math.max(8, win.innerWidth - width - 8));
      const clampY = (y) => clamp(y, 8, Math.max(8, win.innerHeight - height - 8));
      // 牌盖住了飞机，人就点不到飞机、也抓不着拖。飞机贴着窗口边、右下放不下会被挤回来压在飞机上，
      // 这时换到右上、左下、左上，挑第一个不盖住飞机的。
      const covers = (left, top) => point.x > left - 6 && point.x < left + width + 6 && point.y > top - 6 && point.y < top + height + 6;
      let left = clampX(point.x + 16), top = clampY(point.y + 18);
      if (covers(left, top)) {
        for (const [dx, dy] of [[16, -18], [-16, 18], [-16, -18]]) {
          const l = clampX(point.x + dx + (dx < 0 ? -width : 0)), t = clampY(point.y + dy + (dy < 0 ? -height : 0));
          if (!covers(l, t)) { left = l; top = t; break; }
        }
      }
      tip.style.left = `${px(left)}px`;
      tip.style.top = `${px(top)}px`;
      tipAt = { x: point.x, y: point.y };
    }

    // 收牌。delay 是留给人从飞机挪到牌上的那一下；到点还没挪上去就收，飞机接着飞。
    function hideTip(delay) {
      win.clearTimeout(tipTimer);
      tipTimer = 0;
      if (!tip || tip.hidden) { tipKind = ''; tipDuration = 0; releaseTip(); return; }
      const shut = () => { tipTimer = 0; tipKind = ''; tipDuration = 0; if (tip) tip.hidden = true; releaseTip(); };
      if (delay && tipView) tipTimer = win.setTimeout(shut, delay);
      else shut();
    }

    // 牌说的是哪架就放哪架接着飞（指着它停下的那一架）。
    function releaseTip() {
      const view = tipView;
      tipView = null;
      if (view && view.mode === 'hover') { resume(view); scheduleDuel(); }
    }

    function paintDrop(anchor, over) {
      if (!anchor) { if (dropBox) { dropBox.remove(); dropBox = null; } return; }
      if (!dropBox) { dropBox = doc.createElement('span'); dropBox.className = 'pp-drop'; ensureLayer().appendChild(dropBox); }
      const box = measure(anchor);
      Object.assign(dropBox.style, { left: `${box.x}px`, top: `${box.y}px`, width: `${box.w}px`, height: `${box.h}px`, borderRadius: `${box.r}px` });
      dropBox.classList.toggle('is-over', Boolean(over));
    }

    // ---------- 拽回来改 ----------

    function verdict(plane) {
      if (plane.phase !== 'queued') return { ok: false, reason: say('只有还在排队的话能撤回') };
      const answer = o.recallable ? o.recallable(plane, ledger.queued(plane.to)) : { ok: false, reason: '' };
      return { ok: Boolean(answer && answer.ok), reason: say((answer && answer.reason) || '这条撤不回') };
    }

    function hover(view, on) {
      const plane = ledger.get(view.id);
      if (!on && view.arm) view.arm({ type: 'pointercancel' });   // 指着撤不了的那架按下去又挪开了：不算点一下
      if (!plane || plane.phase !== 'queued' || view.mode === 'held') return;
      // 指着的时候原地悬停，好抓；挪开了从这里接着飞。牌还亮着时先不飞，好让人挪到牌上点「撤回」。
      if (on) rest(view, 'hover');
      else if (view.mode === 'hover' && tipView !== view) { resume(view); scheduleDuel(); }
      if (!on) { if (tipView === view) hideTip(TIP_GRACE); return; }   // 别的提示（没撤成那句）有自己的钟，不动它
      if (tipKind === 'pill') return;   // 正在说一句结果（没撤成、已经送到）：飞机从鼠标底下一过，别拿牌把它盖掉
      const answer = verdict(plane);
      showCard(view, answer);
    }

    function inside(anchor, event) {
      const rect = anchor.getBoundingClientRect();
      return event.clientX >= rect.left && event.clientX <= rect.right && event.clientY >= rect.top && event.clientY <= rect.bottom;
    }

    function grab(view, event) {
      const plane = ledger.get(view.id);
      if (event.button !== 0 || !plane || plane.phase !== 'queued' || view.mode === 'held') return;
      const answer = verdict(plane);
      const start = { x: event.clientX, y: event.clientY };
      // 按下去到松手没挪开，算「点一下」：切到收话人的聊天，不撤、不拽走。
      const moved = (ev) => Math.hypot(ev.clientX - start.x, ev.clientY - start.y) > CLICK_SLOP;
      const clicked = (ev) => ev.type === 'pointerup' && !moved(ev);
      if (!answer.ok) {
        // 牌上已经写了原因就留着牌；没牌可看（摸屏没有悬停）才给一句短的。
        if (!(tipView === view && tip && !tip.hidden)) showTip(spot(view), answer.reason, 2600);
        const up = (ev) => {
          view.arm = null;
          view.el.removeEventListener('pointerup', up);
          view.el.removeEventListener('pointercancel', up);
          if (clicked(ev)) openChat(view);
        };
        view.arm = up;
        view.el.addEventListener('pointerup', up);
        view.el.addEventListener('pointercancel', up);
        return;
      }
      event.preventDefault();
      hideTip();
      halt(view);
      view.mode = 'held';
      view.el.classList.remove('is-parked');
      view.el.classList.add('is-held');
      try { view.el.setPointerCapture(event.pointerId); } catch (_) { /* 抓不住指针也照样能拖 */ }
      let lastMoveEv = null;
      const follow = (ev) => {
        if (ev && ev === lastMoveEv) return;
        lastMoveEv = ev;
        if (!moved(ev)) return;      // 只是按一下：飞机不跳到手底下，输入框上也不闪落点框
        put(view, { x: ev.clientX, y: ev.clientY, a: -24 });
        paintDrop(view.anchor, inside(view.anchor, ev));
      };
      let finished = false;
      const finish = (ev) => {
        if (finished) return;
        finished = true;
        view.el.removeEventListener('pointermove', follow);
        view.el.removeEventListener('pointerup', finish);
        view.el.removeEventListener('pointercancel', finish);
        view.el.removeEventListener('lostpointercapture', finish);
        win.removeEventListener('pointermove', follow, true);
        win.removeEventListener('pointerup', finish, true);
        win.removeEventListener('pointercancel', finish, true);
        win.removeEventListener('blur', finish);
        view.el.classList.remove('is-held');
        paintDrop(null);
        if (ev && ev.type === 'pointerup' && inside(view.anchor, ev)) askRecall(view);
        else if (ev && clicked(ev)) { openChat(view); rejoin(view); }
        else rejoin(view);
      };
      view.el.addEventListener('pointermove', follow);
      view.el.addEventListener('pointerup', finish);
      view.el.addEventListener('pointercancel', finish);
      view.el.addEventListener('lostpointercapture', finish);
      win.addEventListener('pointermove', follow, true);
      win.addEventListener('pointerup', finish, true);
      win.addEventListener('pointercancel', finish, true);
      win.addEventListener('blur', finish);
      scheduleDuel();
    }

    // 点一下飞机：切到收话人的聊天（宿主去切，这里不管主窗口还是外置聊天窗）。
    function openChat(view) {
      const plane = ledger.get(view.id);
      hideTip();
      if (plane && o.openChat) o.openChat(plane);
    }

    // 牌上的「撤回」：跟拽回输入框走同一条路，只是不用拖。
    function recallNow(view) {
      const plane = ledger.get(view.id);
      if (!plane || plane.phase !== 'queued' || view.mode === 'held' || view.mode === 'pending') return;
      const answer = verdict(plane);
      if (!answer.ok) { showTip(spot(view), answer.reason, 2600); return; }
      hideTip();
      halt(view);
      askRecall(view);
    }

    // 松手没落进输入框，或者没撤成：飞回自己那条圈接着绕。
    function rejoin(view) {
      view.mode = 'flight';
      view.el.classList.remove('is-pending');
      if (still()) { settle(); return; }
      const lap = view.path.nearest(view.at);
      const to = view.path.at(lap);
      const frames = flightFrames(view.at, to, { endAngle: to.a, endScale: to.s, steps: 8 });
      fly(view, frames, 280, 'cubic-bezier(.2, 1, .3, 1)').then((ok) => { if (ok) { orbit(view, lap); settle(); } });
    }

    function askRecall(view) {
      const plane = ledger.get(view.id);
      view.mode = 'pending';
      view.el.classList.add('is-pending');
      ledger.set(plane.id, 'recalling');
      scheduleDuel();
      Promise.resolve(o.recall ? o.recall(plane) : { status: 'failed' })
        .catch(() => ({ status: 'failed' }))
        .then((answer) => {
          if (views.get(view.id) !== view) return;
          view.el.classList.remove('is-pending');
          const result = answer || { status: 'failed' };
          if (result.status === 'recalled') {
            intoComposer(view, 'recalled').then(() => {
              if (o.onRecalled) o.onRecalled(plane, result.text == null ? plane.text : result.text);
            });
          } else if (result.status === 'delivered') {
            showTip(view.at, say('已经送到，撤不回了'), 2600);
            land(plane.id);
          } else {
            ledger.set(plane.id, 'queued');
            showTip(view.at, say(result.reason || '没撤回来，还在排队'), 3200);
            rejoin(view);
          }
        });
    }

    // 飞回输入框里收起来：撤回成功、没送到，都走这一段。
    function intoComposer(view, phase) {
      view.el.dataset.phase = phase;
      view.el.dataset.grab = '';
      const seat = seats.get(view.id);
      // 飞回去的文本框看不见就退回输入框本身；都看不见就直接收走，不往窗口左上角 (0,0) 飞。
      const home = live(seat?.home) ? seat.home : view.anchor;
      const rect = live(home);
      if (!rect) { drop(view.id); return Promise.resolve(); }
      const to = middle(rect);
      const from = spot(view);
      if (still() || unseen()) { drop(view.id); return Promise.resolve(); }
      return fly(view, flightFrames(from, to, { endScale: 0.3, fadeOut: true, steps: 10 }), 520).then(() => drop(view.id));
    }

    // ---------- 对外的钩子 ----------

    // 发出：从输入框起飞一架。info: { anchor 输入框, from 发送钮, home 文本框, to 发给谁, text 原文, cursor 发话时对话记录的最后一条 }
    function launch(id, info) {
      if (!prefs().planes || !id || !info || !info.anchor || ledger.get(id)) return false;
      ledger.add(id, { to: info.to || '', sender: info.sender || '', text: info.text || '', cursor: info.cursor || '', guest: Boolean(info.guest) });
      seats.set(id, { anchor: info.anchor, from: info.from || null, home: info.home || null });
      watch(true);
      settle();
      return true;
    }

    // 送达：成员栏露出来，飞进那位成员的头像，闪一下；露出来的照原规则收回去。
    function land(id) {
      const plane = ledger.get(id);
      if (!plane || ['delivered', 'failed', 'shot', 'recalled'].includes(plane.phase)) return Promise.resolve();
      ledger.set(id, 'delivered');
      const view = views.get(id);
      const target = o.target ? o.target(plane.to, plane) : null;
      const release = () => { if (target && target.release) win.setTimeout(target.release, 1100); };
      if (!view) {   // 记在「+N」里没画出来的那架：只闪一下
        if (target && !unseen()) { Promise.resolve(target.reveal && target.reveal()).then(() => { bling(target, still()); release(); }); }
        drop(id);
        if (o.onLanded) o.onLanded(plane);   // 没画出来的也算到了：宿主好把它那边的草稿记号清掉
        return Promise.resolve();
      }
      view.el.dataset.phase = 'delivered';
      view.el.dataset.grab = '';
      view.el.classList.remove('is-parked');
      settle();
      return view.ready
        // 宿主可以把这架接走（飞到这个窗口外面的成员栏去）：接走了这里就不用再落。
        .then(() => (o.handoff && !still() && !unseen() && views.get(id) === view ? o.handoff(plane) : false))
        .then((gone) => (gone || !(target && target.reveal) ? null : target.reveal()))
        .then(() => {
          if (views.get(id) !== view) return null;
          const from = spot(view);
          if (still() || unseen()) return null;
          const rect = seen(target);
          if (!rect) return null;   // 看不到任何落点就不乱飞，直接收起
          const to = middle(rect);
          const ms = clamp(Math.hypot(to.x - from.x, to.y - from.y) * 1.5, 520, 980);
          return fly(view, flightFrames(from, to, { endScale: 0.42, fadeOut: true }), ms, 'cubic-bezier(.45, .05, .3, 1)');
        })
        .then(() => {
          if (views.get(id) !== view) return;
          drop(id);
          bling(target, still());
          release();
          if (o.onLanded) o.onLanded(plane);
        });
    }

    // 鼠标是不是就在哪架能点的飞机边上，或者正拽着一架。宿主的窗口平时不接鼠标（点击穿过去）时，靠它决定这会儿接不接。
    function near(point, reach) {
      for (const view of views.values()) {
        if (view.el.classList.contains('is-held')) return true;
        if (!view.el.dataset.grab) continue;
        const p = spot(view);
        if (Math.hypot(p.x - point.x, p.y - point.y) <= (reach || 24)) return true;
      }
      return overTip(point);
    }

    // 鼠标在提示牌上，或者在飞机到牌子的那一段上：浮窗那一层靠这个接着收鼠标，人才走得过去点「撤回」。
    function overTip(point) {
      if (!tip || tip.hidden || !tipView || !tipAt) return false;
      const r = tip.getBoundingClientRect();
      if (!(r.width > 0 && r.height > 0)) return false;
      if (point.x >= r.left && point.x <= r.right && point.y >= r.top && point.y <= r.bottom) return true;
      // 牌被窗口边挤开、不挨着飞机时：从飞机到牌最近那一点的一小段路也算，宽 3 点。
      const dx = clamp(tipAt.x, r.left, r.right) - tipAt.x, dy = clamp(tipAt.y, r.top, r.bottom) - tipAt.y;
      const length2 = dx * dx + dy * dy;
      const t = length2 > 0 ? clamp(((point.x - tipAt.x) * dx + (point.y - tipAt.y) * dy) / length2, 0, 1) : 0;
      return Math.hypot(point.x - (tipAt.x + dx * t), point.y - (tipAt.y + dy * t)) <= 3;
    }

    // 宿主把这架接走：当场撤掉，返回它此刻在哪、朝哪、多大，那边从同一个位置接着画。
    function leave(id) {
      const view = views.get(id);
      const plane = ledger.get(id);
      if (!view || !plane) return null;
      const p = spot(view);
      drop(id);
      if (o.onLanded) o.onLanded(plane);
      return { x: px(p.x), y: px(p.y), a: px(p.a || 0), s: p.s == null ? 1 : px(p.s) };
    }

    // 失败：掉头回输入框（原文由宿主放回框里）。
    function crash(id) {
      const plane = ledger.get(id);
      if (!plane) return Promise.resolve();
      ledger.set(id, 'failed');
      o.onFailed?.(plane);
      const view = views.get(id);
      if (!view) { drop(id); return Promise.resolve(); }
      settle();
      return view.ready.then(() => (views.get(id) === view ? intoComposer(view, 'failed') : null));
    }

    // 档的字。不改飞行阶段，也不新开提示。
    function noteStage(id, fields) {
      const plane = ledger.get(id);
      if (!plane || !fields || !fields.stage) return;
      const same = plane.stage === fields.stage && plane.evidence === (fields.evidence || '') && plane.queue === (fields.queue || '');
      plane.stage = fields.stage;
      plane.evidence = fields.evidence || '';
      plane.queue = fields.queue || '';
      if (!same && tipView?.id === id && tip && !tip.hidden && tipKind === 'card') showCard(tipView, verdict(plane));
    }

    // 投递结果来了：对上动画。
    function status(id, value) {
      const plane = ledger.get(id);
      if (!plane) return;
      const phase = phaseFor(value);
      const movedQueue = (plane.status === 'queued-local') !== (value === 'queued-local');
      plane.status = value;
      if (phase === 'queued') {
        if (plane.phase === 'holding' || movedQueue) {
          ledger.set(id, 'queued');
          plane.queuedAt = clock();
        }
        settle();
        if (tipView?.id === id) showCard(tipView, verdict(plane));
      } else if (phase === 'delivered') {
        land(id);
      } else if (phase === 'failed') {
        crash(id);
      }
    }

    // 成员的对话记录来了一页：排队的那句被收走了就飞进去。
    // 记录里对不上的，核对看板实时 pending 队列，或等对方连着两次都是闲着（排队必然已经清掉）也算送到。
    function observe(key, messages, idle, receipts, pending) {
      const now = clock();
      const hasPendingList = Array.isArray(pending);
      for (const plane of ledger.queued(key)) {
        if (landed(plane, messages, receipts)) { land(plane.id); continue; }
        if (hasPendingList && plane.status !== 'desktop-queued') {
          const row = pending.find((item) => item && item.id === plane.id);
          if (row) {
            plane.seenInPending = true;
            if (row.status === 'failed') { crash(plane.id); continue; }
            if (row.status === 'untracked') { land(plane.id); continue; }
          } else if (plane.seenInPending || (plane.guest && now - (plane.queuedAt || now) > 6000)) {
            land(plane.id);
            continue;
          }
        }
        if (plane.boardTracked || plane.status !== 'queued') continue;
        if (idle === true && now - (plane.queuedAt || now) > 6000) {
          plane.idleSeen = (plane.idleSeen || 0) + 1;
          if (plane.idleSeen >= 2) land(plane.id);
        } else if (idle === false) {
          plane.idleSeen = 0;
        }
      }
    }

    // 被打下来：一枚防空导弹从 from（书记的头像）飞过来，飞机翻着掉下去。
    function shootDown(id, info) {
      const plane = ledger.get(id);
      if (!plane) return Promise.resolve();
      ledger.set(id, 'shot');
      if (tipView && tipView.id === id) hideTip();
      const view = views.get(id);
      if (!view || still() || unseen()) { drop(id); return Promise.resolve(); }
      view.el.dataset.grab = '';
      scheduleDuel();
      return view.ready.then(() => {
        if (views.get(id) !== view) return null;
        const source = typeof info?.from === 'function' ? info.from() : info?.from;
        const rect = source?.ownerDocument === doc ? live(source) : null;   // 发起点藏起来就从屏幕边上发，不从 (0,0)
        const origin = rect ? middle(rect) : { x: -24, y: win.innerHeight * 0.72 };
        const here = spot(view);
        const ms = clamp(Math.hypot(here.x - origin.x, here.y - origin.y) * 1.25, 380, 820);
        return missile(origin, spot(view, ms), ms, true);
      }).then(() => {
        if (views.get(id) !== view) return null;
        const p = spot(view);
        scrap('pp-burst', p, 620);
        halt(view);
        view.mode = 'flight';
        view.el.dataset.phase = 'shot';
        put(view, p);
        const fall = view.el.animate(
          [{ transform: pose(p), opacity: 1 }, { transform: pose({ x: p.x + 22, y: p.y + 92, a: p.a + 300, s: 0.6 }), opacity: 0 }],
          { duration: 760, easing: 'cubic-bezier(.5, 0, .9, .55)', fill: 'forwards' },
        );
        view.anim = fall;
        return done(fall);
      }).then(() => { if (views.get(id) === view) drop(id); });
    }

    // 窗口看不见了：停在原地，动画撤掉；看得见了：从停的地方接着飞。
    function syncRunning() {
      const stop = unseen();
      if (stop) hideTip();
      for (const view of views.values()) {
        if (stop) rest(view, 'frozen');
        else if (view.mode === 'frozen') resume(view);
      }
      if (ledger.size > 0) settle(); else scheduleDuel();
    }

    // 开关、减弱动态效果变了：重新摆。发送动画关掉就全部收起。
    function refresh() {
      if (!prefs().planes) { clear(); return; }
      if (ledger.size > 0) { retrackAll(); settle(); }
    }

    function clear() {
      for (const view of views.values()) { halt(view); view.el.remove(); }
      views.clear();
      seats.clear();
      ledger.clear();
      loose = 0;
      sweep();
    }

    return {
      launch, status, noteStage, observe, land, leave, near, crash, shootDown, refresh, refreshQueueParking, clear,
      pointerLeft: releaseHoverAll,
      // 宿主知道窗口被盖住了（看不见）就告诉这里一声。
      setCovered(flag) { covered = Boolean(flag); syncRunning(); },
      has: (id) => Boolean(ledger.get(id)),
      queuedFor: (key) => ledger.queued(key).length > 0,
      settleDelivery(id, key, value) {
        const plane = ledger.get(id);
        if (!plane || (key && plane.to !== key) || !['holding', 'queued'].includes(plane.phase)) return;
        const changed = !plane.boardTracked || plane.status !== value;
        plane.boardTracked = true;
        if (changed) status(id, value);
      },
      recalling: (id) => ledger.get(id)?.phase === 'recalling',
      // 给测试和省电检查看的：现在有几架、画了几架、还有没有计时器和动画在跑。
      stats() {
        const live = [...views.values()].filter((v) => v.anim && v.anim.playState === 'running').length;
        return { planes: ledger.size, shown: views.size, more: ledger.view().more, running: live,
          timers: (duelTimer ? 1 : 0) + (tipTimer ? 1 : 0) + (restTimer ? 1 : 0), layer: Boolean(layer && layer.isConnected) };
      },
    };
  }

  const PaperPlane = { ...core, create };
  if (typeof module !== 'undefined' && module.exports) module.exports = PaperPlane;
  if (root) root.PaperPlane = PaperPlane;
})(typeof window !== 'undefined' ? window : null);
