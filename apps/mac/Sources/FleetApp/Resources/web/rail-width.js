'use strict';

// 左栏宽度：拖分隔线调，记在本机，下次打开还是这个宽度。双击分隔线回到默认。
// 宽度写在外壳的 --rail-w 上，窗口太窄时怎么让位由样式表管。
(function (root) {
  const KEY = 'fleet.railWidth';
  const DEFAULT = 288;
  const MIN = 232;
  const MAX = 460;
  const KEEP_CHAT = 420;  // 右边聊天区至少留这么宽
  const STEP = 16;

  function clamp(width, shellWidth) {
    const n = Number(width);
    if (!Number.isFinite(n)) return DEFAULT;
    const room = Number.isFinite(shellWidth) && shellWidth > 0 ? Math.max(MIN, shellWidth - KEEP_CHAT) : MAX;
    return Math.round(Math.min(Math.max(n, MIN), Math.min(MAX, room)));
  }

  function load(storage) {
    try {
      const raw = storage && storage.getItem(KEY);
      if (raw == null || raw === '') return DEFAULT;
      const n = Number(raw);
      return Number.isFinite(n) ? clamp(n) : DEFAULT;
    } catch (_) {
      return DEFAULT;
    }
  }

  function save(storage, width) {
    try {
      if (storage) storage.setItem(KEY, String(clamp(width)));
    } catch (_) { /* 记不下就算了，这一次照样能用 */ }
  }

  // 键盘：左右键一次挪一小步，Home / End 到最窄、最宽。别的键不管。
  function keyWidth(key, width) {
    if (key === 'ArrowLeft') return width - STEP;
    if (key === 'ArrowRight') return width + STEP;
    if (key === 'Home') return MIN;
    if (key === 'End') return MAX;
    return null;
  }

  function attach({ shell, handle, storage }) {
    if (!shell || !handle) return null;
    const store = storage === undefined ? (root && root.localStorage) : storage;
    let width = load(store);
    let drag = null;

    const shellWidth = () => (typeof shell.getBoundingClientRect === 'function' ? shell.getBoundingClientRect().width : 0);

    // 拖和按键时按窗口此刻的宽度收住；刚打开时只按上下限收，窗口窄了由样式表让位，记下的宽度不丢。
    function apply(next, keep, room) {
      width = clamp(next, room);
      shell.style.setProperty('--rail-w', `${width}px`);
      handle.setAttribute('aria-valuemin', String(MIN));
      handle.setAttribute('aria-valuemax', String(MAX));
      handle.setAttribute('aria-valuenow', String(width));
      if (keep) save(store, width);
    }

    function stop(ev) {
      if (!drag) return;
      drag = null;
      shell.classList.remove('is-resizing');
      if (ev && handle.releasePointerCapture) {
        try { handle.releasePointerCapture(ev.pointerId); } catch (_) { /* 已经放开了 */ }
      }
      save(store, width);
    }

    handle.addEventListener('pointerdown', (ev) => {
      if (ev.button) return;
      ev.preventDefault();
      drag = { x: ev.clientX, width };
      shell.classList.add('is-resizing');
      if (handle.setPointerCapture) {
        try { handle.setPointerCapture(ev.pointerId); } catch (_) { /* 抓不住指针也能拖，只是出了分隔线会断 */ }
      }
    });
    handle.addEventListener('pointermove', (ev) => {
      if (drag) apply(drag.width + (ev.clientX - drag.x), false, shellWidth());
    });
    handle.addEventListener('pointerup', stop);
    handle.addEventListener('pointercancel', stop);
    const reset = () => apply(DEFAULT, true);
    handle.addEventListener('dblclick', reset);
    handle.addEventListener('keydown', (ev) => {
      const next = keyWidth(ev.key, width);
      if (next === null) return;
      ev.preventDefault();
      apply(next, true, shellWidth());
    });

    apply(width, false);
    return { reset, width: () => width, set: (next) => apply(next, true, shellWidth()) };
  }

  const api = { KEY, DEFAULT, MIN, MAX, KEEP_CHAT, STEP, clamp, load, save, keyWidth, attach };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  if (root) root.FleetRailWidth = api;
})(typeof window !== 'undefined' ? window : null);
