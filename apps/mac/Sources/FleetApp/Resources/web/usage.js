'use strict';

(function () {
  const SVG = 'http://www.w3.org/2000/svg';
  const COPY = {
    zh: {
      quota: '额度', noQuota: '没有额度数据', quotaUnavailable: '额度暂不可用',
      quotaHint: '可设置 FLEET_QUOTA_URL、FLEET_QUOTA_CMD，或添加 quota.json 接入额度。',
      week: '本周', short: '5 小时', reset: '重置', unread: '读不到',
      tokens: '今日词元', unavailable: '词元数据暂不可用', perMin: '过去一分钟',
      spark: '过去 30 分钟词元趋势', active: '正在工作的会话', idle: '暂无活跃会话',
      agent: '会话', age: (s) => s < 60 ? s + ' 秒前' : Math.floor(s / 60) + ' 分钟前',
      turn: '本轮词元',
      alertCount: (n) => '额度告警 ' + n, near: '临近上限', full: '已触顶',
      resetAt: (t) => t + ' 重置', weekReset: '周重置', shortReset: (t) => '五小时 ' + t + ' 重置',
      seated: (n) => '坐了 ' + n + ' 位成员', alertTitle: (line) => '额度告警：' + line,
      stripAmber: (pct, reset) => '额度 ' + pct + '%' + (reset ? '·' + reset + ' 重置' : ''),
      stripOrange: '额度高危', stripRed: '这个座位快满了，回复可能变慢或中断',
      swap: '换顶班',
    },
    en: {
      quota: 'Quota', noQuota: 'No quota data', quotaUnavailable: 'Quota data unavailable',
      quotaHint: 'Set FLEET_QUOTA_URL, FLEET_QUOTA_CMD, or add quota.json to connect a quota feed.',
      week: 'Week', short: '5 hours', reset: 'Resets', unread: 'Unreadable',
      tokens: 'Tokens today', unavailable: 'Token data unavailable', perMin: 'Last minute',
      spark: 'Token usage over the last 30 minutes', active: 'Active sessions', idle: 'No active sessions',
      agent: 'Session', age: (s) => s < 60 ? s + 's ago' : Math.floor(s / 60) + 'm ago',
      turn: 'Tokens this turn',
      alertCount: (n) => 'Quota alert ' + n, near: 'Near limit', full: 'At limit',
      resetAt: (t) => 'resets ' + t, weekReset: 'Week resets', shortReset: (t) => '5-hour resets ' + t,
      seated: (n) => n + (n === 1 ? ' member' : ' members') + ' on this seat',
      alertTitle: (line) => 'Quota alert: ' + line,
      stripAmber: (pct, reset) => 'Quota ' + pct + '%' + (reset ? ' · resets ' + reset : ''),
      stripOrange: 'Quota critical', stripRed: 'This seat is nearly out of quota. Replies may slow down or stop.',
      swap: 'Swap in a stand-in',
    },
  };
  const ACTIONS = {
    thinking: ['思考中…', 'Thinking…'], replying: ['写回复…', 'Writing a reply…'],
    shell: ['跑命令…', 'Running a command…'], reading: ['读文件…', 'Reading files…'],
    editing: ['改文件…', 'Editing files…'], searching: ['搜代码…', 'Searching code…'],
    web: ['查网页…', 'Browsing the web…'], delegating: ['派子代理…', 'Delegating…'],
    waiting: ['等待中…', 'Waiting…'], planning: ['列清单…', 'Planning…'],
    tool: ['用工具…', 'Using a tool…'],
  };
  const KINDS = {
    claude: 'Claude Code', codex: 'Codex', sub: 'Claude Code',
    opencode: 'opencode', agy: 'agy', 'cursor-agent': 'Cursor', cursor: 'Cursor',
    gemini: 'Gemini', glm: 'GLM', minimax: 'MiniMax', kimi: 'Kimi', zcode: 'ZCode',
  };

  // fleet.js 在页面里先于本文件载入；node 测试里直接 require。
  function fleetApi() {
    return (typeof window !== 'undefined' && window.Fleet) || require('./fleet.js').Fleet;
  }

  function lookup(values, key) {
    return typeof key === 'string' && Object.prototype.hasOwnProperty.call(values, key)
      ? values[key] : undefined;
  }

  function string(value) {
    return typeof value === 'string' ? value.trim() : '';
  }

  function number(value) {
    return Number.isFinite(value) && value >= 0 ? value : null;
  }

  const ACCOUNT_NAMES = {
    zh: { Claude: 'Claude 主号', 'Claude 2': 'Claude 第二号' },
    en: {
      Claude: 'Claude primary', 'Claude 2': 'Claude second',
      'Claude 主号': 'Claude primary', 'Claude 第二号': 'Claude second', 'Claude 第二个账号': 'Claude second',
    },
  };
  const PULSE_HOLD = 96;
  const BAR_GAP = 24;

  function providerLabel(name, lang) {
    const raw = string(name);
    const table = ACCOUNT_NAMES[locale(lang)] || ACCOUNT_NAMES.zh;
    return lookup(table, raw) || raw;
  }

  function noteText(value) {
    const text = string(value);
    if (!text || text.length > 80 || text.includes('/') || text.includes('\\')) return '';
    return text;
  }

  function quotaUnread(row) {
    return number(row && row.week) === null && number(row && row.short) === null;
  }

  function locale(lang) {
    return lang === 'en' ? 'en' : 'zh';
  }

  function compact(value, lang) {
    const count = number(value);
    if (count === null) return '—';
    const units = lang === 'en' ? [[1e6, 'M'], [1e3, 'K']] : [[1e8, '亿'], [1e4, '万']];
    const [scale, unit] = units.find(([size]) => count >= size) || [1, ''];
    return (count / scale).toLocaleString(lang, { maximumFractionDigits: 1 }) + unit;
  }

  function element(parent, tag, className, text) {
    const child = parent.ownerDocument.createElement(tag);
    if (className) child.className = className;
    if (text !== undefined) child.textContent = text;
    parent.appendChild(child);
    return child;
  }

  function card(el, title) {
    el.replaceChildren();
    const section = element(el, 'section', 'usage-card');
    element(section, 'h2', 'usage-heading', title);
    return section;
  }

  function levelWord(pct, copy) {
    return pct >= 95 ? copy.full : pct >= 90 ? copy.near : '';
  }

  function percentage(parent, label, raw, copy) {
    const value = number(raw);
    const pct = value === null ? null : Math.min(value, 100);
    const cell = element(parent, 'div', 'usage-percent');
    const caption = element(cell, 'div', 'usage-percent-caption');
    element(caption, 'span', '', label);
    element(caption, 'strong', '', pct === null ? '—' : pct + '%');
    if (pct === null) {
      element(cell, 'div', 'usage-meter usage-meter-empty').setAttribute('aria-hidden', 'true');
      return;
    }
    const tone = pct >= 95 ? 'hot' : pct >= 80 ? 'warn' : 'normal';
    const bar = element(cell, 'progress', 'usage-meter usage-meter-' + tone);
    bar.max = 100;
    bar.value = pct;
    bar.setAttribute('aria-label', label);
    const word = levelWord(pct, copy);
    if (word) element(cell, 'span', 'usage-level ' + (pct >= 95 ? 't-red' : 't-orange'), word);
  }

  // ---------- 额度告警：enabled=false 或 active 空时一律当没有 ----------
  function alertList(data) {
    const alerts = data && data.quota_alerts;
    if (!alerts || typeof alerts !== 'object' || alerts.enabled === false || !Array.isArray(alerts.active)) return [];
    return alerts.active.filter((alert) => alert && typeof alert === 'object'
      && string(alert.account) && number(alert.level) !== null);
  }

  function alertTone(alert) {
    const level = number(alert && alert.level);
    return level >= 95 ? 'red' : level >= 90 ? 'orange' : 'amber';
  }

  function alertPct(alert) {
    return number(alert.pct) ?? number(alert.level);
  }

  function alertMembers(alert) {
    return Array.isArray(alert.members) ? alert.members.filter((key) => typeof key === 'string' && key) : [];
  }

  function alertLine(alert, lang) {
    const copy = COPY[locale(lang)];
    const bits = [providerLabel(alert.account, lang), alert.window === 'week' ? copy.week : copy.short, alertPct(alert) + '%'];
    const reset = string(alert.reset);
    if (reset) bits.push(copy.resetAt(reset));
    const seated = alertMembers(alert).length;
    if (seated) bits.push(copy.seated(seated));
    return bits.join(' · ');
  }

  // 同一成员多条取最高档；同档取百分比高的。
  function memberQuotaAlert(data, key) {
    if (!string(key)) return null;
    let best = null;
    for (const alert of alertList(data)) {
      if (!alertMembers(alert).includes(key)) continue;
      if (!best || alert.level > best.level || (alert.level === best.level && alertPct(alert) > alertPct(best))) best = alert;
    }
    return best;
  }

  function quotaAlertTitle(alert, lang) {
    return COPY[locale(lang)].alertTitle(alertLine(alert, lang));
  }

  // 成员卡强警示。member 是 /api/board 上这位成员；没有 swap 键＝换顶班还没上线，不出按钮。
  // 顶班中（swap.active）显示告警文字和顶班条，隐藏顶班按钮。
  function renderMemberQuota(host, data, member, lang) {
    if (!host) return;
    const key = string(member && member.key);
    const alert = memberQuotaAlert(data, key);
    const swap = member && Object.prototype.hasOwnProperty.call(member, 'swap')
      && member.swap && typeof member.swap === 'object' ? member.swap : null;
    const tone = alert ? alertTone(alert) : '';
    const offer = tone === 'red' && swap && swap.active !== true;
    const stamp = JSON.stringify([lang, key, alert && [tone, alertPct(alert), string(alert.reset), alertLine(alert, lang)],
      offer && [swap.available === true, string(swap.reason_code), string(swap.reason)]]);
    if (host.__quotaStamp === stamp) return;
    host.__quotaStamp = stamp;
    host.replaceChildren();
    host.hidden = !alert;
    if (!alert) {
      delete host.dataset.tone;
      host.title = '';
      return;
    }
    const copy = COPY[locale(lang)];
    host.dataset.tone = tone;
    host.title = quotaAlertTitle(alert, lang);
    const text = tone === 'red' ? copy.stripRed
      : tone === 'orange' ? copy.stripOrange : copy.stripAmber(alertPct(alert), string(alert.reset));
    element(host, 'span', 'quota-strip-text', text);
    if (!offer) return;
    const button = element(host, 'button', 'btn quota-swap', copy.swap);
    button.type = 'button';
    button.dataset.swapKey = key;
    button.disabled = swap.available !== true;
    // 原因措辞和 ⋯ 菜单共用 fleet.js 的一张表（Fleet.swapReason）。
    if (button.disabled) button.title = fleetApi().swapReason(swap, lang);
    // 顶班模块负责确认和提交操作。模块未加载时忽略点击。
    // 第二个参数可省：把按钮交过去，确认框开在按钮所在的窗口（主窗口或桌面成员窗）。
    button.addEventListener('click', () => {
      const root = typeof window !== 'undefined' ? window : globalThis;
      if (root.FleetSwap) root.FleetSwap.requestSwap(key, button);
    });
  }

  function alertChip(parent, alerts, lang) {
    const copy = COPY[locale(lang)];
    const chip = element(parent, 'span', 'uc-alert t-' + (alerts.some((alert) => alert.level >= 95) ? 'red' : 'amber'));
    chip.title = alerts.map((alert) => alertLine(alert, lang)).join('\n');
    element(chip, 'i', 'uc-alert-dot').setAttribute('aria-hidden', 'true');
    element(chip, 'span', '', copy.alertCount(alerts.length));
  }

  function alertSection(section, alerts, lang) {
    const copy = COPY[locale(lang)];
    const box = element(section, 'div', 'usage-alerts');
    element(box, 'h3', 'usage-alerts-heading', copy.alertCount(alerts.length));
    const list = element(box, 'ul', 'usage-alert-list');
    for (const alert of alerts) {
      const pct = alertPct(alert);
      const item = element(list, 'li', 'usage-alert t-' + alertTone(alert));
      element(item, 'strong', '', providerLabel(alert.account, lang));
      element(item, 'span', '', alert.window === 'week' ? copy.week : copy.short);
      element(item, 'b', '', pct + '%');
      const word = levelWord(pct, copy);
      if (word) element(item, 'span', 'usage-level ' + (pct >= 95 ? 't-red' : 't-orange'), word);
      const reset = string(alert.reset);
      if (reset) element(item, 'span', '', copy.resetAt(reset));
      element(item, 'span', '', copy.seated(alertMembers(alert).length));
    }
  }

  function renderQuota(el, rows, lang, alerts = []) {
    const copy = COPY[locale(lang)];
    const section = card(el, copy.quota);
    const entries = Array.isArray(rows) ? rows.filter((row) => string(row?.name)) : [];
    if (!entries.length) {
      element(section, 'p', 'usage-empty', rows === null ? copy.quotaUnavailable : copy.noQuota);
      element(section, 'p', 'usage-hint', copy.quotaHint);
      return;
    }
    if (alerts.length) alertSection(section, alerts, lang);
    const list = element(section, 'ul', 'usage-quota-list');
    for (const row of entries) {
      const item = element(list, 'li', 'usage-quota-row');
      const name = element(item, 'strong', 'usage-provider', providerLabel(row.name, lang));
      if (string(row.note)) name.title = row.note;
      if (quotaUnread(row)) element(item, 'span', 'usage-unread', copy.unread);
      else {
        percentage(item, copy.week, row.week, copy);
        percentage(item, copy.short, row.short, copy);
      }
      // 有五小时重置时间就两行：周重置＋五小时；没有就照旧一行。
      const shortReset = string(row.short_reset);
      const reset = element(item, 'div', 'usage-reset');
      element(reset, 'span', '', shortReset ? copy.weekReset : copy.reset);
      element(reset, 'span', '', string(row.reset) || '—');
      if (shortReset) element(reset, 'span', 'usage-short-reset', copy.shortReset(shortReset));
    }
  }

  function svgElement(parent, tag, attrs) {
    const child = parent.ownerDocument.createElementNS(SVG, tag);
    for (const [key, value] of Object.entries(attrs)) child.setAttribute(key, value);
    parent.appendChild(child);
    return child;
  }

  function trend(parent, spark, label) {
    if (!Array.isArray(spark) || !spark.length) return;
    const values = spark.slice(-30).map((value) => number(value) ?? 0);
    while (values.length < 30) values.unshift(0);
    const peak = Math.max(1, ...values);
    const points = values.map((value, index) => [index * 10, 44 - value / peak * 40]);
    const coords = points.map(([x, y]) => x + ',' + y.toFixed(2)).join(' ');
    const chart = svgElement(parent, 'svg', {
      class: 'usage-spark', viewBox: '0 0 290 48', preserveAspectRatio: 'none', role: 'img', 'aria-label': label,
    });
    svgElement(chart, 'polygon', { class: 'usage-spark-fill', points: '0,48 ' + coords + ' 290,48' });
    svgElement(chart, 'polyline', { class: 'usage-spark-line', points: coords, 'vector-effect': 'non-scaling-stroke' });
  }

  function seconds(value) {
    if (value instanceof Date) return number(value.getTime() / 1000);
    const n = number(value);
    return n !== null && n >= 1e12 ? n / 1000 : n;
  }

  function agentName(agent, lang, fallback) {
    const provider = lookup(KINDS, agent.kind) || lookup(KINDS, string(agent.kind).toLowerCase()) || string(agent.kind);
    const pretty = typeof window !== 'undefined' && window.FleetSwitches && window.FleetSwitches.modelLabel;
    const model = pretty ? pretty(string(agent.model)) : string(agent.model);
    const agentLabel = (provider.toLowerCase() === model.toLowerCase() ? provider
      : [provider, model].filter(Boolean).join(' · ')) || fallback;
    return (lang === 'en' && string(agent.member_name_en)) || string(agent.member_name) ||
      string(agent.role) || string(agent.member) || agentLabel;
  }

  function activity(agent, lang) {
    const text = string(agent.verb);
    const words = lookup(ACTIONS, agent.action) || Object.values(ACTIONS).find(([zh]) => zh === text);
    return words ? words[lang === 'en' ? 1 : 0] : text || '—';
  }

  function renderTokens(el, data, lang, now) {
    lang = locale(lang);
    const copy = COPY[lang];
    const section = card(el, copy.tokens);
    if (!data || typeof data !== 'object') {
      element(section, 'p', 'usage-empty', copy.unavailable);
      return;
    }
    const metrics = element(section, 'div', 'usage-metrics');
    const count = element(metrics, 'strong', 'usage-total', compact(data.total?.all, lang));
    if (number(data.total?.all) !== null) count.title = data.total.all.toLocaleString(lang);
    const rate = element(metrics, 'div', 'usage-rate');
    element(rate, 'span', '', copy.perMin);
    element(rate, 'strong', '', compact(data.per_min, lang));
    trend(section, data.spark, copy.spark);

    element(section, 'h3', 'usage-active-heading', copy.active);
    const agents = Array.isArray(data.live) ? data.live.filter((row) => row && typeof row === 'object') : [];
    if (!agents.length) {
      element(section, 'p', 'usage-empty', copy.idle);
      return;
    }
    const clock = seconds(now) ?? seconds(data.now);
    const list = element(section, 'ul', 'usage-live-list');
    for (const agent of agents) {
      const last = seconds(agent.last);
      const age = (clock === null || last === null) ? null : Math.max(0, Math.floor(clock - last));
      const item = element(list, 'li', age >= 60 ? 'usage-live-row usage-stale' : 'usage-live-row');
      const summary = element(item, 'div', 'usage-agent');
      element(summary, 'strong', '', agentName(agent, lang, copy.agent));
      element(summary, 'span', '', activity(agent, lang));
      const numbers = element(item, 'div', 'usage-live-numbers');
      const turn = element(numbers, 'strong', '', compact(agent.turn_all, lang));
      turn.title = copy.turn;
      element(numbers, 'span', '', age === null ? '—' : copy.age(age));
    }
  }

  // 紧凑簇：放在客户端顶栏，一眼看到现在烧得多快、额度还剩多少。
  function quotaTone(row) {
    const week = number(row && row.week);
    const short = number(row && row.short);
    const worst = Math.max(week == null ? -1 : week, short == null ? -1 : short);
    if (worst < 0) return 'none';
    if (worst >= 85) return 'hot';
    if (worst >= 60) return 'warn';
    return 'normal';
  }

  function quotaTip(row, lang) {
    const copy = COPY[locale(lang)];
    const pct = (value) => {
      const n = number(value);
      return n === null ? '—' : n + '%';
    };
    const bits = [
      providerLabel(row.name, lang),
      copy.week + ' ' + pct(row.week),
      copy.short + ' ' + pct(row.short),
    ];
    const reset = string(row.reset);
    if (reset) bits.push(copy.reset + ' ' + reset);
    const note = noteText(row.note);
    if (note) bits.push(note);
    return bits.join(' · ');
  }

  function quotaFit(providers, width, hidden = [], pinned = [], selected = '', options = {}) {
    const {
      preserveOrder = false,
      equalWidth = true,
      pad = 24,
      gap = 12,
      moreWidth = 40,
    } = options;
    const rank = (p) => (selected && p.name === selected ? 2 : Number(pinned.includes(p.name)));
    const filtered = (providers || []).filter((p) => p && !hidden.includes(p.name));
    const active = preserveOrder
      ? filtered
      : [...filtered].sort((a, b) => rank(b) - rank(a) || (b.value || 0) - (a.value || 0));
    const space = Math.max(0, width - pad);
    let widest = 0;
    let used = 0;
    let count = 0;
    for (const p of active) {
      const cellWidth = p.minWidth || 120;
      const slots = count + 1;
      const more = slots < providers.length ? moreWidth : 0;
      if (equalWidth) {
        widest = Math.max(widest, cellWidth);
        if (slots * widest + (slots - 1) * gap + more > space) break;
      } else {
        const next = used + (count ? gap : 0) + cellWidth;
        if (next + more > space) break;
        used = next;
      }
      count = slots;
    }
    return { shown: active.slice(0, count).map((p) => p.name), overflow: providers.length - count };
  }

  function quotaRoom(box) {
    const pulseHold = typeof box.pulseWidth === 'number'
      ? box.pulseWidth
      : (box.pulseChildren ? PULSE_HOLD : 0);
    return box.bar - box.pad - box.title - (box.move || 0) - box.lang - pulseHold - box.rest - BAR_GAP;
  }

  function quotaFolded(metersWidth, room) {
    return metersWidth > room;
  }

  // 主窗口顶栏：额度簇的宽度是成员头让完之后剩的。先少显示几格，再收起走势，最后只留「额度」。
  function fitClientBar(cluster, cells, more) {
    cluster.classList.remove('is-folded', 'is-rate-hidden', 'is-spark-hidden');
    if (more) more.hidden = true;
    for (const cell of cells) cell.hidden = false;
    const fits = () => cluster.scrollWidth <= cluster.clientWidth + 1;
    if (!cluster.clientWidth || fits()) return;
    let hidden = 0;
    for (let index = cells.length - 1; index >= 0 && !fits(); index -= 1) {
      cells[index].hidden = true;
      hidden += 1;
      if (more) {
        more.hidden = false;
        more.textContent = '+' + hidden;
      }
    }
    if (fits()) return;
    cluster.classList.add('is-rate-hidden');
    if (fits()) return;
    cluster.classList.add('is-folded');
  }

  function fitQuota(cluster, mode) {
    if (!cluster || !cluster.classList || typeof cluster.querySelector !== 'function') return;
    const client = typeof document !== 'undefined' && document.body && document.body.classList.contains('client-page');
    const meters = cluster.querySelector('.uc-meters');
    const cells = meters
      ? (typeof meters.querySelectorAll === 'function'
        ? [...meters.querySelectorAll('.uc-meter')]
        : [...(meters.children || [])].filter((el) => (el.className || '').split(/\s+/).includes('uc-meter')))
      : [];
    if (!meters || !cells.length) {
      if (client && mode === 'rate') {
        cluster.classList.remove('is-folded', 'is-rate-hidden');
        cluster.classList.add('is-spark-hidden');
        return;
      }
      cluster.classList.remove('is-folded');
      if (client) cluster.classList.remove('is-rate-hidden', 'is-spark-hidden');
      return;
    }
    const bar = (typeof cluster.closest === 'function' && cluster.closest('.commandbar')) || cluster.parentElement;
    if (!bar || !bar.clientWidth) return;
    const more = typeof meters.querySelector === 'function' ? meters.querySelector('.uc-more') : null;
    if (typeof document !== 'undefined' && document.body && document.body.classList.contains('client-page')) {
      fitClientBar(cluster, cells, more);
      return;
    }
    cluster.classList.remove('is-folded');
    if (more) more.hidden = true;
    for (const cell of cells) cell.hidden = false;
    const metersWidth = meters.scrollWidth;
    const rest = Math.max(0, cluster.scrollWidth - metersWidth);
    const title = typeof bar.querySelector === 'function' ? bar.querySelector('.tb-title') : null;
    const moveBtn = typeof bar.querySelector === 'function' ? bar.querySelector('#moveModeBtn') : null;
    const langBtn = typeof bar.querySelector === 'function' ? bar.querySelector('#langBtn') : null;
    const pulse = typeof bar.querySelector === 'function' ? bar.querySelector('.pulse') : null;
    let pad = 0;
    let gap = 10;
    if (typeof window !== 'undefined' && window.getComputedStyle) {
      const styles = window.getComputedStyle(bar);
      pad = (parseFloat(styles.paddingLeft) || 0) + (parseFloat(styles.paddingRight) || 0);
      const meterStyle = window.getComputedStyle(meters);
      gap = parseFloat(meterStyle.columnGap || meterStyle.gap) || 10;
    }
    const pulseChildren = pulse && pulse.children ? [...pulse.children] : [];
    const pulseWidth = pulseChildren.length
      ? Math.max(
          PULSE_HOLD,
          pulseChildren.reduce((sum, btn) => sum + Math.ceil(btn.offsetWidth || 0), 0)
            + Math.max(0, pulseChildren.length - 1) * 6 + 12,
        )
      : 0;
    const room = quotaRoom({
      bar: bar.clientWidth,
      pad,
      title: title ? title.offsetWidth : 0,
      move: moveBtn ? moveBtn.offsetWidth : 0,
      lang: langBtn ? langBtn.offsetWidth : 0,
      pulseChildren: pulseChildren.length,
      pulseWidth,
      rest,
    });
    const items = cells.map((cell, index) => {
      const rectWidth = typeof cell.getBoundingClientRect === 'function' ? cell.getBoundingClientRect().width : 0;
      const measured = Math.ceil(rectWidth || cell.offsetWidth || cell.scrollWidth || 84);
      return { name: (cell.dataset && cell.dataset.provider) || String(index), minWidth: measured };
    });
    const fit = quotaFit(items, room, [], [], '', {
      preserveOrder: true,
      equalWidth: false,
      pad: 0,
      gap,
      moreWidth: 34 + gap,
    });
    if (!fit.shown.length) {
      cluster.classList.add('is-folded');
      return;
    }
    const shownSet = new Set(fit.shown);
    for (const [index, cell] of cells.entries()) {
      cell.hidden = !shownSet.has(items[index].name);
    }
    if (more) {
      more.hidden = !fit.overflow;
      if (fit.overflow) more.textContent = '+' + fit.overflow;
    }
  }

  function renderCluster(el, data, lang, tokenHost = el, quotaHost = el) {
    const copy = COPY[locale(lang)];
    el.classList.toggle('is-empty', !data);
    const tokens = data && data.tokens;
    const quota = Array.isArray(data && data.quota) ? data.quota.filter((row) => string(row?.name)) : [];
    const motion = typeof window === 'undefined' ? null : window.FleetMotion;
    const hasTokens = Boolean(tokens && number(tokens.per_min) !== null);
    const points = hasTokens && motion ? motion.sparkPoints((tokens.spark || []).slice(-24), 64, 16, { min: 1 }) : '';
    const rateText = hasTokens ? compact(tokens.per_min, lang) : '';
    const unitText = lang === 'en' ? '/min' : '/分';
    const tokenStamp = hasTokens ? `1|${lang}|${rateText}|${points}` : `0|${lang}`;
    const quotaKey = quota.map((row) => row.name).join('\0');
    const alerts = quota.length ? alertList(data) : [];
    const alertStamp = JSON.stringify(alerts.map((alert) => alertLine(alert, lang) + '|' + alert.level));
    const quotaStamp = JSON.stringify([lang, quota.map((row) => [
      row.name, number(row.week), number(row.short), row.reset || '', row.note || '',
    ]), alertStamp]);

    const separate = quotaHost !== tokenHost;
    if (!separate) {
      const combined = tokenStamp + '\x01' + quotaStamp;
      if (el.__clusterStamp === combined && el.children.length > 0) {
        const nextTitle = quota.length ? '' : (data ? copy.tokens : copy.unavailable);
        if (el.title !== nextTitle) el.title = nextTitle;
        return;
      }
      el.__clusterStamp = combined;
      tokenHost.replaceChildren();
    }

    if (!separate || tokenHost.__tokenStamp !== tokenStamp || tokenHost.children.length === 0) {
      if (separate && hasTokens && tokenHost.__tokenParts && tokenHost.__tokenParts.lang === lang && tokenHost.children.length > 0) {
        const parts = tokenHost.__tokenParts;
        if (parts.strong.textContent !== rateText) parts.strong.textContent = rateText;
        if (points) {
          if (!parts.line) {
            parts.line = svgElement(parts.spark, 'polyline', {
              class: 'uc-spark-line', points, 'vector-effect': 'non-scaling-stroke',
            });
          } else if (parts.line.getAttribute('points') !== points) {
            parts.line.setAttribute('points', points);
          }
        } else if (parts.line) {
          parts.line.remove?.();
          parts.line = null;
        }
        tokenHost.__tokenStamp = tokenStamp;
      } else {
        if (separate) tokenHost.replaceChildren();
        if (hasTokens) {
          const spark = svgElement(tokenHost, 'svg', {
            class: 'uc-spark', viewBox: '0 0 64 16', preserveAspectRatio: 'none',
            role: 'img', 'aria-label': copy.perMin,
          });
          const line = points
            ? svgElement(spark, 'polyline', { class: 'uc-spark-line', points, 'vector-effect': 'non-scaling-stroke' })
            : null;
          const rate = element(tokenHost, 'span', 'uc-rate');
          const strong = element(rate, 'strong', '', rateText);
          element(rate, 'span', '', unitText);
          tokenHost.__tokenParts = separate ? { lang, spark, line, strong } : null;
        } else {
          element(tokenHost, 'span', 'uc-rate is-empty', lang === 'en' ? 'no token feed' : '未接入词元数据');
          tokenHost.__tokenParts = null;
        }
        tokenHost.__tokenStamp = tokenStamp;
      }
    }

    if (!separate || quotaHost.__quotaStamp !== quotaStamp || (quota.length > 0 && quotaHost.children.length === 0)) {
      const reusable = separate && quota.length > 0 && quotaHost.__quotaParts
        && quotaHost.__quotaParts.key === quotaKey && quotaHost.__quotaParts.lang === lang
        && quotaHost.__quotaParts.alerts === alertStamp
        && quotaHost.children.length > 0
        && quotaHost.__quotaParts.rows.every((item) => item.caption.parentElement);
      if (reusable) {
        for (let i = 0; i < quota.length; i++) {
          const row = quota[i];
          const item = quotaHost.__quotaParts.rows[i];
          const liveCell = item.caption.parentElement;
          const nextTitle = quotaTip(row, lang);
          if (liveCell.title !== nextTitle) liveCell.title = nextTitle;
          const fullLabel = providerLabel(row.name, lang);
          if (item.labelEl.dataset) {
            if (item.labelEl.dataset.fullLabel !== fullLabel) {
              item.labelEl.dataset.fullLabel = fullLabel;
              item.labelEl.textContent = fullLabel;
            }
          } else if (item.labelEl.textContent !== fullLabel) {
            item.labelEl.textContent = fullLabel;
          }
          const week = number(row.week);
          const figure = quotaUnread(row) ? copy.unread : (week == null ? '—' : week + '%');
          const figureClass = quotaUnread(row) ? 'is-unread' : '';
          if (item.figureEl.className !== figureClass) item.figureEl.className = figureClass;
          if (item.figureEl.textContent !== figure) item.figureEl.textContent = figure;
          const barClass = 'uc-bar t-' + quotaTone(row);
          if (item.barEl.className !== barClass) item.barEl.className = barClass;
          const width = (week == null ? 0 : Math.max(0, Math.min(100, week))) + '%';
          if (item.barEl.style.width !== width) item.barEl.style.width = width;
        }
        quotaHost.__quotaStamp = quotaStamp;
      } else {
        if (separate) quotaHost.replaceChildren();
        if (quota.length) {
          if (alerts.length) alertChip(quotaHost, alerts, lang);
          const meters = element(quotaHost, 'span', 'uc-meters');
          const rowsMeta = [];
          for (const row of quota) {
            const week = number(row.week);
            const cell = element(meters, 'span', 'uc-meter');
            cell.title = quotaTip(row, lang);
            const caption = element(cell, 'span', '');
            const labelEl = element(caption, 'span', '', providerLabel(row.name, lang));
            const figure = quotaUnread(row) ? copy.unread : (week == null ? '—' : week + '%');
            const figureEl = element(caption, 'b', quotaUnread(row) ? 'is-unread' : '', figure);
            const barEl = element(cell, 'i', 'uc-bar t-' + quotaTone(row));
            barEl.style.width = (week == null ? 0 : Math.max(0, Math.min(100, week))) + '%';
            if (cell.dataset && typeof window !== 'undefined') {
              cell.dataset.provider = row.name;
              window.FleetModules?.provider(cell);
            }
            rowsMeta.push({ caption, labelEl, figureEl, barEl });
          }
          const more = element(meters, 'span', 'uc-more');
          more.hidden = true;
          element(quotaHost, 'span', 'uc-fold', copy.quota);
          quotaHost.__quotaParts = separate ? { key: quotaKey, lang, alerts: alertStamp, rows: rowsMeta } : null;
        } else {
          quotaHost.__quotaParts = null;
        }
        quotaHost.__quotaStamp = quotaStamp;
      }
    }
    const nextTitle = quota.length ? '' : (data ? copy.tokens : copy.unavailable);
    if (el.title !== nextTitle) el.title = nextTitle;
  }

  // 详情面板：点顶栏那簇东西弹出来，左边额度、右边实时 token。
  function renderDetail(el, data, lang, features = {}) {
    const copy = COPY[locale(lang)];
    el.replaceChildren();
    const grid = element(el, 'div', 'usage-detail-grid');
    if (features.quota !== false) renderQuota(element(grid, 'div', 'usage-detail-col'), data && data.quota, lang, alertList(data));
    if (features.tokens !== false) renderTokens(element(grid, 'div', 'usage-detail-col'), data && data.tokens, lang, data?.tokens?.now);
    const foot = element(el, 'div', 'usage-detail-foot');
    element(foot, 'span', '', lang === 'en' ? 'Refreshes every 5 seconds from this Mac.' : '每 5 秒从本机日志取一次。');
    if (features.tokens !== false) element(foot, 'span', '', copy.perMin);
  }

  if (typeof exports === 'object' && typeof module !== 'undefined') {
    exports.renderQuota = renderQuota;
    exports.renderTokens = renderTokens;
    exports.renderCluster = renderCluster;
    exports.renderDetail = renderDetail;
    exports.quotaTone = quotaTone;
    exports.quotaFit = quotaFit;
    exports.quotaRoom = quotaRoom;
    exports.quotaFolded = quotaFolded;
    exports.providerLabel = providerLabel;
    exports.fitQuota = fitQuota;
    exports.memberQuotaAlert = memberQuotaAlert;
    exports.quotaAlertTone = alertTone;
    exports.quotaAlertTitle = quotaAlertTitle;
    exports.renderMemberQuota = renderMemberQuota;
  }
  if (typeof window !== 'undefined') {
    window.FleetUsage = {
      renderQuota, renderTokens, renderCluster, renderDetail, quotaTone, quotaFit,
      quotaRoom, quotaFolded, providerLabel, fitQuota,
      memberQuotaAlert, quotaAlertTone: alertTone, quotaAlertTitle, renderMemberQuota,
    };
  }
})();
