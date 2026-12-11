'use strict';

// 纸飞机的算式和名册：只算数、不碰画面，单测直接用。画面在 paper-plane.js。
// 这里定的规矩：飞机只是把真实的投递状态画出来，名册只跟着投递状态变，动效（互射、打中）不许改它。
(function (root) {
  const MAX_SHOWN = 8;   // 同时最多画几架，多的记进「+N」
  const GAP = 13;        // 航线离输入框的边多远
  const SPEED = 88;      // 绕飞每秒走多少点
  const STEP = 14;       // 航线每隔多少点取一个关键帧
  const ROAM_MIN = 10;   // 自由绕飞时离输入框最近多少点
  const PREVIEW = 20;    // 提示牌上给看话的前几个字
  const AIRBORNE = ['holding', 'queued'];

  const clamp = (value, lo, hi) => Math.min(hi, Math.max(lo, value));
  const px = (value) => Math.round(value * 100) / 100 || 0;   // 不留 -0
  const squash = (text) => String(text || '').replace(/\s+/g, ' ').trim();

  // 投递状态对上哪一段动画。认不得的状态一律当没送到。
  function phaseFor(status) {
    if (status === 'sending') return 'holding';
    if (status === 'queued-local' || status === 'queued' || status === 'queued-wait' || status === 'desktop-queued') return 'queued';
    if (status === 'delivered' || status === 'desktop-delivered' || status === 'untracked') return 'delivered';
    return 'failed';
  }

  // 这架在排队的飞机能不能拽回来。撤不了的要给一句人话，飞机上直接显示。
  function recallRule(info) {
    const i = info || {};
    if (i.status === 'queued-local') return { ok: true, reason: '' };
    if (i.status === 'desktop-queued') {
      return (i.backend === 'codex-desktop' || i.backend === 'gemini-desktop')
        ? { ok: true, reason: '' }
        : { ok: false, reason: '这种桌面版的排队撤不回' };
    }
    if (i.status !== 'queued' && i.status !== 'queued-wait') return { ok: false, reason: '只有还在排队的话能撤回' };
    if (i.vendor === 'Claude') return { ok: true, reason: '' };
    if (i.vendor === 'Codex') {
      return i.newest
        ? { ok: true, reason: '' }
        : { ok: false, reason: 'Codex 只能撤回最后排进去的那条，先撤后面的' };
    }
    return { ok: false, reason: '这家的排队撤不回' };
  }

  // 绕着输入框的那圈航线：圆角矩形往外扩 gap，顺时针，从上边左端起算。
  // at(走了多远) 给出位置和机头朝向（度，上边朝右是 0，一圈转到 360）。
  function track(box, gap) {
    const g = gap == null ? GAP : gap;
    const x = box.x - g, y = box.y - g, w = box.w + g * 2, h = box.h + g * 2;
    const r = clamp((box.r || 0) + g, 0, Math.min(w, h) / 2);
    const sx = w - r * 2, sy = h - r * 2, arc = (Math.PI * r) / 2;
    const parts = [sx, arc, sy, arc, sx, arc, sy, arc];
    const length = parts.reduce((sum, part) => sum + part, 0);
    function at(distance) {
      let d = length > 0 ? ((distance % length) + length) % length : 0;
      let i = 0;
      while (i < 7 && d > parts[i]) { d -= parts[i]; i += 1; }
      const t = parts[i] > 0 ? d / parts[i] : 0;
      const turn = (cx, cy, from) => {
        const q = from + (t * Math.PI) / 2;
        return { x: cx + Math.cos(q) * r, y: cy + Math.sin(q) * r };
      };
      switch (i) {
        case 0: return { x: x + r + d, y, a: 0 };
        case 1: return { ...turn(x + w - r, y + r, -Math.PI / 2), a: t * 90 };
        case 2: return { x: x + w, y: y + r + d, a: 90 };
        case 3: return { ...turn(x + w - r, y + h - r, 0), a: 90 + t * 90 };
        case 4: return { x: x + w - r - d, y: y + h, a: 180 };
        case 5: return { ...turn(x + r, y + h - r, Math.PI / 2), a: 180 + t * 90 };
        case 6: return { x, y: y + h - r - d, a: 270 };
        default: return { ...turn(x + r, y + r, Math.PI), a: 270 + t * 90 };
      }
    }
    // 离某个点最近的那段航线（拽出去又松手时，飞机从这里并回去）。
    function nearest(point) {
      let best = 0, bestGap = Infinity;
      for (let d = 0; d < length; d += 6) {
        const p = at(d);
        const far = (p.x - point.x) ** 2 + (p.y - point.y) ** 2;
        if (far < bestGap) { bestGap = far; best = d; }
      }
      return best;
    }
    return { length, at, nearest, corner: sx + arc / 2 };
  }

  // 自由绕飞：不走固定的框。每架飞机按自己的种子得到一条圈——离输入框忽远忽近、拐弯处甩开，两圈才重复一次。
  // room 是四边各能飞出去多远（上、右、下、左，到窗口边的余量），飞机不会飞出这个范围，也不会钻进输入框。
  // 返回 at(u)：u 从 0 到 1 走完这两圈，给出位置、机头朝向 a（度，连续）、大小 s、侧倾 k（拐弯时机翼收窄）。
  function roam(box, room, seed) {
    let state = ((Math.abs(Math.floor(seed)) * 48271 + 12345) % 2147483646) + 1;
    const rnd = () => { state = (state * 16807) % 2147483647; return (state - 1) / 2147483646; };
    for (let i = 0; i < 5; i += 1) rnd();           // 相邻的种子头几个数很像，先空转几下
    const phase1 = rnd() * Math.PI * 2, phase2 = rnd() * Math.PI * 2;
    const reach = 0.25 + rnd() * 0.75;             // 这架最远肯飞出去多少（占余量的几成）：有的贴着绕，有的甩得远
    const speed = SPEED * (0.74 + rnd() * 0.56);   // 各飞各的快慢，会互相超过
    const start = rnd();                            // 从这条圈的哪里算起
    const clockwise = rnd() > 0.34;                 // 大约三架里有一架反着绕，会迎面错过
    const side = (value) => Math.max(0, Number(value) || 0);
    const far = { top: side(room && room.top), right: side(room && room.right), bottom: side(room && room.bottom), left: side(room && room.left) };
    // 骨架不是贴着方框的四条直边，而是两头大圆弧的跑道形（飞机等待时绕的就是这种圈）：
    // 四边余量越宽，两头的弧越大；弧再大也得把输入框的四个角让出来（留 5 点）。
    const corner = clamp(box.r || 0, 0, Math.min(box.w, box.h) / 2);
    const gap = clamp(Math.min(far.top, far.right, far.bottom, far.left), ROAM_MIN, 26);
    const radius = clamp(corner + (gap - 5) / 0.414, corner, Math.min(box.w, box.h) / 2);
    const base = track({ x: box.x, y: box.y, w: box.w, h: box.h, r: radius }, gap);
    function point(u) {
      const lap = (((clockwise ? u : 1 - u) + start) * 2) % 2;   // 两圈为一个来回
      const p = base.at((lap % 1) * base.length);
      const q = (p.a * Math.PI) / 180;
      const nx = Math.sin(q), ny = -Math.cos(q);    // 朝外的方向
      // 这个方向上最多还能再往外多少：横竖两头都不许超过各自那一边的余量（拐角处两头一起管）。
      const cap = (limit, n) => (Math.abs(n) < 1e-6 ? Infinity : Math.max(0, (limit + radius) / Math.abs(n) - radius - gap));
      const cx = cap(nx > 0 ? far.right : far.left, nx), cy = cap(ny > 0 ? far.bottom : far.top, ny);
      const allowed = cx === Infinity ? cy : cy === Infinity ? cx : (cx <= 0 || cy <= 0 ? 0 : Math.pow(Math.pow(cx, -4) + Math.pow(cy, -4), -0.25));
      const swing = clamp(0.5 + 0.42 * Math.sin(Math.PI * 2 * 1.5 * lap + phase1) + 0.14 * Math.sin(Math.PI * 2 * 2.5 * lap + phase2), 0, 1);
      const out = allowed * reach * swing;
      const y = p.y + ny * out;
      // 上面那一程算远处（小一点），下面那一程算近处（大一点）：看着是绕着输入框在转，不是贴在一个平面上。
      const depth = clamp((y - (box.y + box.h / 2)) / (box.h / 2 + gap + 12), -1, 1);
      return { x: p.x + nx * out, y, w: depth };
    }
    const count = Math.max(48, Math.ceil((base.length * 2) / STEP));
    const raw = [];
    for (let i = 0; i <= count; i += 1) raw.push(point(i / count));
    let length = 0, last = null;
    const frames = raw.map((p, i) => {
      const before = raw[i === 0 ? count - 1 : i - 1], after = raw[i === count ? 1 : i + 1];
      let a = (Math.atan2(after.y - before.y, after.x - before.x) * 180) / Math.PI;
      if (last != null) { while (a - last > 180) a -= 360; while (a - last < -180) a += 360; }
      if (i > 0) length += Math.hypot(p.x - raw[i - 1].x, p.y - raw[i - 1].y);
      const turn = last == null ? 0 : Math.abs(a - last);
      last = a;
      return { offset: Math.round((i / count) * 1e5) / 1e5, x: px(p.x), y: px(p.y), a, s: px(1 + 0.13 * p.w), turn };
    });
    frames[0].turn = frames[count].turn;
    const full = frames[count].a - frames[0].a;     // 两圈转过 720 度；首尾对齐，接回开头不倒转
    const turns = frames.map((f) => f.turn);
    frames.forEach((f, i) => {
      const near = (turns[i === 0 ? count - 1 : i - 1] + turns[i] + turns[i === count ? 1 : i + 1]) / 3;
      f.k = px(1 - 0.34 * clamp(near / 9, 0, 1));   // 拐得越急，机翼收得越窄，像在侧倾
      f.a = px(f.a);
      delete f.turn;
    });
    frames[count] = { ...frames[0], offset: 1, a: px(frames[0].a + Math.round(full / 360) * 360) };
    function at(u) {
      const v = (((u % 1) + 1) % 1) * count;
      const i = Math.min(count - 1, Math.floor(v)), t = v - i;
      const f = frames[i], g = frames[i + 1];
      return { x: f.x + (g.x - f.x) * t, y: f.y + (g.y - f.y) * t, a: f.a + (g.a - f.a) * t, s: f.s + (g.s - f.s) * t, k: f.k + (g.k - f.k) * t };
    }
    // 离某个点最近的地方（拽出去又松手、起飞并进来时用）。
    function nearest(target) {
      let best = 0, gap = Infinity;
      frames.forEach((f, i) => {
        const d = (f.x - target.x) ** 2 + (f.y - target.y) ** 2;
        if (i < count && d < gap) { gap = d; best = i / count; }
      });
      return best;
    }
    return { frames, at, nearest, length, duration: (length / speed) * 1000 };
  }

  // 从一点飞到另一点的弧线。起飞方向接着现在的机头走；没指定落地方向就往上拱一点，像抛过去。
  function flightFrames(from, to, opts) {
    const o = opts || {};
    const dx = to.x - from.x, dy = to.y - from.y;
    const dist = Math.hypot(dx, dy) || 1;
    const reach = Math.min(160, dist * 0.45);
    const head = ((from.a || 0) * Math.PI) / 180;
    const c1 = { x: from.x + Math.cos(head) * reach, y: from.y + Math.sin(head) * reach };
    let c2;
    if (o.endAngle != null) {
      const tail = (o.endAngle * Math.PI) / 180;
      c2 = { x: to.x - Math.cos(tail) * reach, y: to.y - Math.sin(tail) * reach };
    } else {
      c2 = { x: to.x - dx * 0.3, y: to.y - dy * 0.3 - Math.min(90, dist * 0.22) };
    }
    const steps = o.steps || 16;
    const startScale = o.startScale == null ? 1 : o.startScale;
    const endScale = o.endScale == null ? 1 : o.endScale;
    const frames = [];
    let last = from.a || 0;
    for (let i = 0; i <= steps; i += 1) {
      const t = i / steps, u = 1 - t;
      const x = u * u * u * from.x + 3 * u * u * t * c1.x + 3 * u * t * t * c2.x + t * t * t * to.x;
      const y = u * u * u * from.y + 3 * u * u * t * c1.y + 3 * u * t * t * c2.y + t * t * t * to.y;
      const vx = 3 * u * u * (c1.x - from.x) + 6 * u * t * (c2.x - c1.x) + 3 * t * t * (to.x - c2.x);
      const vy = 3 * u * u * (c1.y - from.y) + 6 * u * t * (c2.y - c1.y) + 3 * t * t * (to.y - c2.y);
      let a = Math.abs(vx) + Math.abs(vy) > 1e-6 ? (Math.atan2(vy, vx) * 180) / Math.PI : last;
      while (a - last > 180) a -= 360;
      while (a - last < -180) a += 360;
      last = a;
      let s = 1;
      if (t < 0.35) s = startScale + (1 - startScale) * (t / 0.35);
      else if (t > 0.6) s = 1 + (endScale - 1) * ((t - 0.6) / 0.4);
      let fade = 1;
      if (o.fadeIn && t < 0.15) fade = t / 0.15;
      if (o.fadeOut && t > 0.82) fade = 1 - (t - 0.82) / 0.18;
      frames.push({ offset: Math.round(t * 1e5) / 1e5, x: px(x), y: px(y), a: px(a), s: px(s), o: px(fade) });
    }
    return frames;
  }

  // 互射：随机挑一架开火、另一架挨打。少于两架不打。只挑人，不改任何东西。
  function pickDuel(ids, random) {
    const list = Array.isArray(ids) ? ids : [];
    if (list.length < 2) return null;
    const rnd = random || Math.random;
    const from = Math.min(list.length - 1, Math.floor(rnd() * list.length));
    let to = Math.min(list.length - 2, Math.floor(rnd() * (list.length - 1)));
    if (to >= from) to += 1;
    return { from: list[from], to: list[to] };
  }

  // 两发导弹之间隔多久（毫秒）。打得稀一点：每一发都要网页自己动一下，是整套里唯一费电的地方。
  function duelDelay(random) {
    return 3500 + (random || Math.random)() * 5000;
  }

  // 提示牌上的三样：谁给谁、排了多久、话的前几个字。只算字，不碰画面。
  // 自己从输入框发的写「负责人」；书记、别的舰长用脚本发的写发话人的名字（sender 是他的成员键）。
  // name 把成员键翻成名字，label 翻语言，now 是这会儿（排了多久从排上那一刻算，按整分钟）。
  function describe(plane, opts) {
    const o = opts || {};
    const name = o.name || ((key) => key || '');
    const label = o.label || ((zh) => zh);
    const now = o.now == null ? Date.now() : o.now;
    const since = Number(plane && plane.queuedAt);
    const minutes = Number.isFinite(since) && since > 0 ? Math.max(0, Math.floor((now - since) / 60000)) : 0;
    const from = plane && plane.sender ? name(plane.sender) : label('负责人');
    const to = name(plane && plane.to) || (plane && plane.to) || '';
    let phase = minutes < 1 ? '刚排上' : '排队 {n} 分钟';
    if (plane?.status === 'queued-local') phase = minutes < 1 ? '对方正忙，等它空下来自动送' : '对方正忙，已等 {n} 分钟';
    else if (plane?.boardTracked) phase = minutes < 1 ? '已进对方排队' : '在对方队列 {n} 分钟';
    const head = `${from} → ${to} · ${label(phase).replace('{n}', minutes)}`;
    const max = o.preview == null ? PREVIEW : o.preview;
    const whole = squash(plane && plane.text);
    return { head, text: whole.length > max ? whole.slice(0, max) + '…' : whole, minutes, from, to };
  }

  // 看成员的对话记录，判断排队的那句是不是已经被对方收走了。
  // 还挂在对方队列里的那句（queued）不算收走，飞机继续绕。
  function landed(plane, messages, receipts) {
    if ((receipts || []).some((r) => r && r.id === plane.id && (r.status === 'delivered' || r.status === 'untracked'))) return true;
    if (plane.boardTracked || plane.status === 'queued-local') return false;  // Only the local worker can confirm this id.
    const list = Array.isArray(messages) ? messages : [];
    const cut = plane.cursor ? list.findIndex((m) => m && m.id === plane.cursor) : -1;
    if (plane.cursor && cut < 0) return false;   // 发话时看到的那页已经翻走了，认不准就不认
    const want = squash(plane.text);
    if (!want) return false;
    return list.slice(cut + 1).some((m) => m && m.role === 'user' && m.type === 'text' && !m.queued && squash(m.text) === want);
  }

  // 飞机名册：谁在天上、先后顺序、哪几架画出来。动效只读它，改它的只有真实的投递状态。
  function createLedger(max) {
    const cap = max > 0 ? max : MAX_SHOWN;
    const planes = new Map();
    let seq = 0;
    const airborne = () => [...planes.values()].filter((p) => AIRBORNE.includes(p.phase));
    return {
      add(id, info) {
        if (!id || planes.has(id)) return null;
        seq += 1;
        const plane = { id, seq, phase: 'holding', status: 'sending', to: '', sender: '', text: '', cursor: '', ...info };
        planes.set(id, plane);
        return plane;
      },
      get: (id) => planes.get(id) || null,
      set(id, phase) {
        const plane = planes.get(id);
        if (plane) plane.phase = phase;
        return plane || null;
      },
      remove: (id) => planes.delete(id),
      clear: () => planes.clear(),
      get size() { return planes.size; },
      airborne,
      // 某个成员名下还在排队的，按发出的先后。
      queued: (to) => [...planes.values()].filter((p) => p.phase === 'queued' && (to == null || p.to === to)),
      // 画出来的最多 cap 架（先发的先画），剩下的记个数。
      view() {
        const list = airborne();
        return { shown: list.slice(0, cap).map((p) => p.id), more: Math.max(0, list.length - cap) };
      },
    };
  }

  const PaperPlaneCore = {
    MAX_SHOWN, GAP, SPEED, AIRBORNE, clamp, px,
    phaseFor, recallRule, track, roam, flightFrames, pickDuel, duelDelay, landed, describe, createLedger,
  };
  if (typeof module !== 'undefined' && module.exports) module.exports = PaperPlaneCore;
  if (root) root.PaperPlaneCore = PaperPlaneCore;
})(typeof window !== 'undefined' ? window : null);
