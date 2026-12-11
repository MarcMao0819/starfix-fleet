'use strict';

// 动效的算式都放这里：只算数、不碰画面，方便单测。
(function () {
  const clamp = (value, lo, hi) => Math.min(hi, Math.max(lo, value));
  const lerp = (from, to, t) => from + (to - from) * t;

  // 程序坞的鱼眼放大：离鼠标越远越不动。distance 是隔了几个位置。
  function dockScale(distance, opts) {
    const o = opts || {};
    const radius = o.radius == null ? 2.2 : o.radius;
    const max = o.max == null ? 1.24 : o.max;
    if (!(distance >= 0) || distance >= radius || radius <= 0) return 1;
    const t = 1 - distance / radius;
    return 1 + (max - 1) * t * t;
  }

  // 一列成员各自的放大倍数。hover 为 -1 表示没停在谁身上。
  function dockScales(count, hover, opts) {
    const total = Math.max(0, Math.floor(Number(count) || 0));
    const hovered = Number.isInteger(hover) ? hover : -1;
    const out = new Array(total);
    for (let i = 0; i < total; i += 1) {
      out[i] = hovered < 0 ? 1 : dockScale(Math.abs(i - hovered), opts);
    }
    return out;
  }

  // 竖着的程序坞：鼠标到每个头像中心各有多远，近的大、远的小，出了半径就不动。
  // 曲线取余弦：正中间最大，到半径边上平着落回 1，不会在那里突然一跳。
  function dockWave(centers, pointer, opts) {
    const o = opts || {};
    const radius = o.radius == null ? 96 : o.radius;
    const max = o.max == null ? 1.5 : o.max;
    const list = (Array.isArray(centers) ? centers : []).map(Number);
    if (!Number.isFinite(pointer) || !(radius > 0) || !(max > 1)) return list.map(() => 1);
    return list.map((center) => {
      const distance = Math.abs((Number.isFinite(center) ? center : 0) - pointer);
      if (distance >= radius) return 1;
      return Math.round((1 + (max - 1) * Math.max(0, Math.cos((Math.PI / 2) * (distance / radius)))) * 1e6) / 1e6;
    });
  }

  // 放大时上下怎么让位（排版位置不动，只在原位上挪）：鼠标停的那个头像中心不动，
  // 上面的往上、下面的往下。相邻两个头像错开它们长出来的之和的一半，
  // 所以不管停在哪，两个头像的盒子之间始终留着原来的间距。
  function dockShifts(scales, base, centers, pointer) {
    const list = Array.isArray(scales) ? scales : [];
    const size = Math.max(0, Number(base) || 0);
    const spots = Array.isArray(centers) ? centers : [];
    const at = Number(pointer);
    let hovered = -1;
    let nearest = Infinity;
    spots.forEach((center, index) => {
      const distance = Math.abs((Number(center) || 0) - at);
      if (distance < nearest) { nearest = distance; hovered = index; }
    });
    const grown = list.map((scale) => size * (scale - 1));
    const lead = hovered >= 0 ? grown[hovered] : 0;
    const out = list.map(() => 0);
    let sum = 0;
    for (let index = hovered - 1; index >= 0; index -= 1) {
      out[index] = -Math.round(((lead + grown[index]) / 2 + sum) * 100) / 100;
      sum += grown[index];
    }
    sum = 0;
    for (let index = hovered + 1; index < list.length; index += 1) {
      out[index] = Math.round(((lead + grown[index]) / 2 + sum) * 100) / 100;
      sum += grown[index];
    }
    return out;
  }

  // 放大时两头最多顶出列表多少像素。列表上下要留出这么多，不然贴边那个头像放大时会被滚动框裁掉。
  function dockEndOverflow(count, base, gap, opts) {
    const size = Math.max(0, Number(base) || 0);
    const step = Math.max(0, Number(gap) || 0);
    const total = Math.max(0, Math.floor(Number(count) || 0));
    const centers = [];
    for (let index = 0; index < total; index += 1) centers.push(index * (size + step) + size / 2);
    if (!centers.length) return 0;
    const first = centers[0] - size / 2;
    const last = centers[centers.length - 1] + size / 2;
    let worst = 0;
    for (let pointer = first; pointer <= last + 0.001; pointer += 2) {
      const scales = dockWave(centers, pointer, opts);
      const shifts = dockShifts(scales, size, centers, pointer);
      for (let index = 0; index < total; index += 1) {
        const half = (size * scales[index]) / 2;
        const middle = centers[index] + shifts[index];
        worst = Math.max(worst, half - middle, middle + half - last);
      }
    }
    return Math.round(worst * 100) / 100;
  }

  // 0→1 的弹簧响应：先冲过头一点，再落回来。
  function spring(t, opts) {
    const x = clamp(Number(t) || 0, 0, 1);
    const freq = (opts && opts.freq) || 8.5;
    const damp = (opts && opts.damp) || 5.5;
    return 1 - Math.exp(-damp * x) * Math.cos(freq * x);
  }

  // 排队入场：一个比一个晚，但最多晚到 cap。
  function stagger(index, step, cap) {
    const s = step == null ? 28 : step;
    const c = cap == null ? 220 : cap;
    return Math.min(Math.max(0, index | 0) * s, c);
  }

  // 同一个人连着说的几条并成一组，头像只出一次。间隔超过 gapSec 就另起一组。
  function groupTimeline(items, gapSec, startsSegment) {
    const gap = gapSec == null ? 300 : gapSec;
    const groups = [];
    for (const item of (Array.isArray(items) ? items : [])) {
      if (!item) continue;
      const last = groups[groups.length - 1];
      if (last && last.from === item.from && Math.abs((item.at || 0) - (last.at || 0)) <= gap &&
          !startsSegment?.(last.items[last.items.length - 1], item)) {
        last.items.push(item);
        last.at = item.at || last.at;
      } else {
        groups.push({ from: item.from, at: item.at || 0, items: [item] });
      }
    }
    for (const g of groups) {
      g.key = `${g.from}:${(g.items[0] && g.items[0].id) || ''}`;
    }
    return groups;
  }

  // 新消息来了滚不滚：本来就在底下才跟着走，否则只亮一个「新消息」。
  function scrollPlan(nearBottom, added) {
    const count = Math.max(0, Math.floor(Number(added) || 0));
    return { stick: Boolean(nearBottom) && count > 0, pill: !nearBottom && count > 0 };
  }

  // 一条消息从头像飞到气泡的路线：先起一个小弧，再落到气泡上。
  function signalKeyframes(from, to, opts) {
    const o = opts || {};
    const arc = o.arc == null ? 26 : o.arc;
    const dx = to.x - from.x;
    const dy = to.y - from.y;
    const midX = from.x + dx * 0.55;
    const midY = from.y + dy * 0.1 - Math.min(arc, Math.abs(dx) * 0.3);
    // 坐标留两位小数，别让 400 × .55 这种浮点尾巴进样式串。
    const px = (v) => Math.round(v * 100) / 100;
    return [
      { transform: `translate(${px(from.x)}px, ${px(from.y)}px) scale(.35)`, opacity: 0, offset: 0 },
      { transform: `translate(${px(midX)}px, ${px(midY)}px) scale(1)`, opacity: 1, offset: 0.35 },
      { transform: `translate(${px(to.x)}px, ${px(to.y)}px) scale(.5)`, opacity: 0, offset: 1 },
    ];
  }

  // 数字往上滚：先快后慢，三次方。
  function countUp(elapsed, duration, from, to) {
    const d = duration > 0 ? duration : 1;
    const t = clamp((Number(elapsed) || 0) / d, 0, 1);
    const eased = 1 - Math.pow(1 - t, 3);
    return lerp(from, to, eased);
  }

  // 折线的点：给紧凑的小火花图用。
  function sparkPoints(values, width, height, opts) {
    const list = (Array.isArray(values) ? values : [])
      .map((value) => (Number.isFinite(value) && value >= 0 ? value : 0));
    const w = Math.max(0, Number(width) || 0);
    const h = Math.max(0, Number(height) || 0);
    if (!list.length || w <= 0 || h <= 0) return '';
    const floor = (opts && opts.min) || 1;
    const peak = Math.max(floor, ...list);
    const step = list.length > 1 ? w / (list.length - 1) : 0;
    return list
      .map((value, index) => `${(index * step).toFixed(2)},${(h - (value / peak) * h).toFixed(2)}`)
      .join(' ');
  }

  const FleetMotion = {
    clamp, lerp, dockScale, dockScales, dockWave, dockShifts, dockEndOverflow, spring, stagger,
    groupTimeline, scrollPlan, signalKeyframes, countUp, sparkPoints,
  };

  if (typeof exports === 'object' && typeof module !== 'undefined') {
    Object.assign(exports, FleetMotion);
    exports.FleetMotion = FleetMotion;
  }
  if (typeof window !== 'undefined') window.FleetMotion = FleetMotion;
})();
