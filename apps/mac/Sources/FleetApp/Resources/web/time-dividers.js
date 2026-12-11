'use strict';

(function () {
  const TIME_DIVIDER_GAP_MS = 5 * 60 * 1000;
  const EN_MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

  function parseTimeMs(raw) {
    if (Object.prototype.toString.call(raw) === '[object Date]') {
      const ms = raw.getTime();
      return ms > 0 ? ms : null;
    }
    let value = raw;
    if (typeof raw === 'string') {
      const stamp = raw.trim();
      if (/^\d+(?:\.\d+)?$/.test(stamp)) {
        // Keep the millisecond boundary when JSON carries the nanoseconds as digits.
        const whole = stamp.split('.')[0].replace(/^0+/, '');
        if (whole.length >= 17) {
          const ms = Number(whole.slice(0, -6));
          return Number.isFinite(new Date(ms).getTime()) ? ms : null;
        }
        value = Number(stamp);
      } else {
        const date = /^(\d{4})-(\d{2})-(\d{2})(?=$|[T ])/i.exec(stamp);
        if (!date) return null;
        const [, year, month, day] = date.map(Number);
        if (month < 1 || month > 12 || day < 1 || day > new Date(year, month, 0).getDate()) return null;
        // Board stamps without a zone are local calendar times. Readers with a zone keep theirs.
        const iso = stamp === date[0] ? stamp + 'T00:00:00' : stamp.replace(' ', 'T');
        const ms = Date.parse(iso.replace(/(\.\d{3})\d+/, '$1'));
        return ms > 0 ? ms : null;
      }
    }
    if (typeof value !== 'number' || !Number.isFinite(value) || value <= 0) return null;
    let ms = value;
    if (value >= 1e16) ms = Math.floor(value / 1e6);
    else if (value < 1e11) ms = Math.round(value * 1000);
    return ms > 0 && Number.isFinite(new Date(ms).getTime()) ? ms : null;
  }

  function isSameLocalDay(a, b) {
    return a.getFullYear() === b.getFullYear() && a.getMonth() === b.getMonth() && a.getDate() === b.getDate();
  }

  function shouldInsertTimeDivider(prevMs, curMs, gapMs = TIME_DIVIDER_GAP_MS) {
    if (!(curMs > 0) || !Number.isFinite(new Date(curMs).getTime())) return false;
    if (prevMs == null || !Number.isFinite(prevMs)) return true;
    if (curMs - prevMs >= gapMs) return true;
    return !isSameLocalDay(new Date(prevMs), new Date(curMs));
  }

  function formatTimeDivider(raw, lang = 'zh', now = new Date()) {
    const ms = parseTimeMs(raw);
    if (ms == null) return '';
    const d = new Date(ms);
    if (Number.isNaN(d.getTime())) return '';
    const ref = now instanceof Date ? now : new Date(now);
    const pad = (n) => String(n).padStart(2, '0');
    const hhmm = `${pad(d.getHours())}:${pad(d.getMinutes())}`;
    const refDay = new Date(ref.getFullYear(), ref.getMonth(), ref.getDate());
    const targetDay = new Date(d.getFullYear(), d.getMonth(), d.getDate());
    const dayDiff = Math.round((refDay.getTime() - targetDay.getTime()) / 86400000);
    if (dayDiff === 0) return hhmm;
    if (dayDiff === 1) return lang === 'en' ? `Yesterday ${hhmm}` : `昨天 ${hhmm}`;
    const sameYear = d.getFullYear() === ref.getFullYear();
    if (lang === 'en') {
      const md = `${EN_MONTHS[d.getMonth()]} ${d.getDate()}`;
      return sameYear ? `${md} ${hhmm}` : `${md}, ${d.getFullYear()} ${hhmm}`;
    }
    const md = `${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
    return sameYear ? `${md} ${hhmm}` : `${d.getFullYear()}-${md} ${hhmm}`;
  }

  const time = { TIME_DIVIDER_GAP_MS, parseTimeMs, shouldInsertTimeDivider, formatTimeDivider };
  if (typeof module !== 'undefined' && module.exports) module.exports = time;
  globalThis.FleetTime = time;
})();
