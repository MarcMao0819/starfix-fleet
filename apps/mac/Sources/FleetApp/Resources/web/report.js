'use strict';

// 负责人点开以后的书记日报。数据形状跟看板 /api/report 对齐；取不到就当还没投。
(function (root) {
  const STATES = ['working', 'ask', 'block', 'done', 'idle'];
  const ARM_MS = 4000;
  const chat = root ? root.MemberChat : require('./member-chat.js');

  function text(value) {
    return typeof value === 'string' ? value : '';
  }

  function list(value) {
    return Array.isArray(value) ? value : [];
  }

  function dates(value) {
    return list(value).filter((item) => typeof item === 'string' && item);
  }

  function reportUrl(boardUrl, date) {
    const raw = String(boardUrl || '');
    if (!raw.endsWith('/api/board')) return '';
    let url;
    try { url = new URL(raw); } catch (_) { return ''; }
    url.pathname = url.pathname.replace(/\/api\/board$/, '/api/report');
    url.search = '';
    if (date) url.searchParams.set('date', date);
    if (root?.Fleet && !root.Fleet.state.board?.matters?.questions) url.searchParams.set('matters', '1');
    return url.toString();
  }

  function person(row) {
    if (!row || typeof row !== 'object') return null;
    const who = text(row.who);
    const what = text(row.what);
    if (!who && !what) return null;
    return {
      member: text(row.member),
      who,
      what,
      note: text(row.note),
    };
  }

  function flying(row) {
    const item = person(row);
    if (!item) return null;
    const state = text(row.state);
    item.state = STATES.includes(state) ? state : 'idle';
    return item;
  }

  function normalize(raw) {
    if (!raw || typeof raw !== 'object' || raw.available !== true) {
      return { available: false, earlier: raw && typeof raw === 'object' ? dates(raw.earlier) : [] };
    }
    return {
      available: true,
      date: text(raw.date),
      at: Number.isFinite(raw.at) ? raw.at : null,
      summary: text(raw.summary),
      scope: text(raw.answer_scope),
      historyReady: Array.isArray(raw.replies),
      asks: list(raw.asks).map((ask, index) => ({
        id: text(ask && ask.id) || `ask-${index + 1}`,
        question: text(ask && ask.question),
        from: text(ask && ask.from),
        options: list(ask && ask.options).filter((option) => typeof option === 'string' && option),
      })).filter((ask) => ask.question),
      done: list(raw.done).map(person).filter(Boolean),
      flying: list(raw.flying).map(flying).filter(Boolean),
      tomorrow: list(raw.tomorrow).filter((item) => typeof item === 'string' && item),
      earlier: dates(raw.earlier),
    };
  }

  function parseDay(iso) {
    const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso || '');
    if (!match) return null;
    const day = new Date(Number(match[1]), Number(match[2]) - 1, Number(match[3]));
    return Number.isNaN(day.getTime()) ? null : day;
  }

  const DAY_FORMATTERS = {
    en: new Intl.DateTimeFormat('en-GB', { month: 'long', day: 'numeric', weekday: 'short' }),
    zh: new Intl.DateTimeFormat('zh-CN', { month: 'long', day: 'numeric', weekday: 'short' }),
  };
  const AT_FORMATTERS = {
    en: new Intl.DateTimeFormat('en-GB', { hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }),
    zh: new Intl.DateTimeFormat('zh-CN', { hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }),
  };
  const STAMP_FORMATTERS = {
    en: new Intl.DateTimeFormat('en-GB', {
      year: 'numeric', month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
    }),
    zh: new Intl.DateTimeFormat('zh-CN', {
      year: 'numeric', month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
    }),
  };

  function formatDay(iso, lang) {
    const day = parseDay(iso);
    if (!day) return iso || '';
    return (lang === 'en' ? DAY_FORMATTERS.en : DAY_FORMATTERS.zh).format(day);
  }

  function formatAt(epoch, lang) {
    if (epoch == null || !Number.isFinite(epoch)) return '';
    const day = new Date(epoch * 1000);
    if (Number.isNaN(day.getTime())) return '';
    return (lang === 'en' ? AT_FORMATTERS.en : AT_FORMATTERS.zh).format(day);
  }

  function filedLine(time, lang) {
    if (lang === 'en') {
      const when = time ? `Filed by the secretary at ${time}.` : 'The secretary has not stamped a time.';
      return `${when} The next one arrives tomorrow evening. A reply below goes to the secretary.`;
    }
    const when = time ? `书记 ${time} 投来` : '书记还没写下时间';
    return `${when} · 下一份明晚这时候 · 底下回一句直接发到书记那里`;
  }

  function ownerHint(count, lang) {
    const n = Number(count) || 0;
    if (lang === 'en') return n ? `Secretary report · ${n} to decide` : 'Secretary report';
    return n ? `书记日报 · ${n} 题等你定` : '书记日报';
  }

  function answerText(date, question, option, change = false) {
    return `【负责人${change ? '改答案' : '答'} 日报 ${date}】${question} → ${option}`;
  }

  function readHistory(model, replies) {
    const result = new Map();
    if (!model.available) return result;
    const asks = [...model.asks].sort((a, b) => b.question.length - a.question.length);
    for (const row of list(replies)) {
      const match = /^(?:（([^）]+)）)?【负责人(答|改答案) 日报 ([^】]+)】([\s\S]+)$/.exec(text(row?.text));
      if (!match || match[3] !== model.date) continue;
      const ask = asks.find(item => match[4].startsWith(item.question + ' → '));
      const at = Date.parse(text(row.ts).replace(' ', 'T'));
      if (!ask || !Number.isFinite(at)) continue;
      const option = match[4].slice(ask.question.length + ' → '.length);
      if (!option) continue;
      let status = 'delivered';
      if (row.status === 'queued' || row.status === 'queued-wait' || match[1] === chat.deliveryNote('queued') || match[1] === chat.deliveryNote('queued-wait')) status = 'queued';
      else if ([chat.deliveryNote('target-state-unknown'), chat.deliveryNote('target-interactive')].includes(match[1])) status = 'failed';
      else if (row.status === 'unconfirmed' || (match[1] && !match[1].startsWith('没送到'))) status = 'unconfirmed';
      else if (match[1] || (row.status && !chat.accepted(row.status))) status = 'failed';
      if (!result.has(ask.id)) result.set(ask.id, []);
      result.get(ask.id).push({ option, at, change: match[2] === '改答案', status });
    }
    for (const entries of result.values()) entries.sort((a, b) => a.at - b.at);
    return result;
  }

  function answerKey(model, ask) {
    return JSON.stringify([model.scope, model.date, ask.id, ask.question]);
  }

  // Old writers also logged some failures as plain answer text. Match a
  // native receipt to its own log echo, leaving other decisions in order.
  function resolveAnswer(entries = [], receipts = []) {
    const remaining = new Set(entries);
    const events = [];
    for (const receipt of receipts) {
      const start = Math.floor(receipt.at / 1000) * 1000;
      const match = entries.find(entry => remaining.has(entry) && entry.option === receipt.option
        && entry.change === receipt.change && entry.at >= start
        && (!receipt.finished || entry.at <= receipt.finished)
        && (entry.status === receipt.status || entry.status === 'delivered' || !receipt.finished));
      if (match) remaining.delete(match);
      // A window closed in transit can recover the result subsequently logged by the sender.
      if (match && !receipt.finished && receipt.status === 'unconfirmed') events.push(match);
      else events.push({ ...receipt, order: receipt.finished || receipt.at });
    }
    // Stable sorting preserves append order for historical entries in the same second.
    for (const entry of remaining) events.push(entry);
    events.sort((a, b) => (a.order ?? a.at) - (b.order ?? b.at));
    let delivered = null;
    let attempt = null;
    for (const entry of events) {
      if (chat.accepted(entry.status)) {
        delivered = entry;
        attempt = null;
      } else if (!delivered || entry.change || entry.status === 'sending') {
        attempt = entry;
      }
    }
    return { delivered, attempt };
  }

  function receiptStore(storage) {
    const cache = new Map();
    const prefix = 'fleet.report.receipt.';
    function get(key) {
      if (!cache.has(key)) {
        let records = [];
        try { records = list(JSON.parse(storage().getItem(prefix + key))); } catch (_) { /* memory only */ }
        cache.set(key, records);
      }
      return cache.get(key);
    }
    function put(key, receipt) {
      const records = get(key).filter(entry => entry.id !== receipt.id);
      records.push(receipt);
      cache.set(key, records);
      const saved = records.map(entry => entry.status === 'sending' ? { ...entry, status: 'unconfirmed' } : entry);
      try { storage().setItem(prefix + key, JSON.stringify(saved)); } catch (_) { /* keep live receipt */ }
    }
    return { get, put };
  }

  // 点一次选中，4 秒内再点同一个才算发出；超时或换选项都回到「选中」。
  function armAsk(state, askId, option, now, waitMs) {
    const wait = Number.isFinite(waitMs) ? waitMs : ARM_MS;
    const current = Number.isFinite(now) ? now : 0;
    if (state && state.id === askId && state.option === option && current < state.until) {
      return { action: 'send', state: null };
    }
    return { action: 'arm', state: { id: askId, option, until: current + wait } };
  }

  function secretaryKey(members) {
    const list = Array.isArray(members) ? members : [];
    const found = list.find((member) => member && member.role === 'secretary' && member.key);
    return found ? String(found.key) : '';
  }

  function sayPayload(id, text, to) {
    const body = String(text || '').trim();
    const key = String(to || '');
    if (!body || !key) return null;
    return { type: 'say', id, text: body, to: key };
  }

  function askButton(hasSecretary, sent, armed, option) {
    if (!hasSecretary) return { disabled: true, title: '还没认书记', label: option, tone: '' };
    if (sent) return { disabled: true, title: '', label: option, tone: 'sent' };
    if (armed) return { disabled: false, title: '', label: `${option} · 再点一次确定`, tone: 'armed' };
    return { disabled: false, title: '', label: option, tone: '' };
  }

  function openAsks(model, sent) {
    if (!model || !model.available) return 0;
    const done = sent instanceof Set ? sent : new Set(sent || []);
    return model.asks.filter((ask) => !done.has(ask.id)).length;
  }

  function el(doc, parent, tag, className, text) {
    const node = doc.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    parent.appendChild(node);
    return node;
  }

  function section(doc, parent, title, count) {
    const box = el(doc, parent, 'section', 'rp-sec');
    const head = el(doc, box, 'h4', '', title);
    if (count != null) el(doc, head, 'span', 'n', String(count));
    return box;
  }

  function personRow(doc, parent, row, nodes, avatar, nodeByKey) {
    const line = el(doc, parent, 'div', 'rp-row');
    const node = row.member ? (nodeByKey ? (nodeByKey.get(row.member) || null) : (nodes ? nodes.find((item) => item && item.key === row.member) : null)) : null;
    if (node && avatar) avatar(node, line);
    else el(doc, line, 'span', 'rp-gap');
    const what = el(doc, line, 'span', 'what');
    if (row.who) el(doc, what, 'b', '', row.who);
    what.appendChild(doc.createTextNode(row.who ? ` · ${row.what}` : row.what));
    const note = el(doc, line, 'span', 'rp-note', row.note);
    if (row.state) note.dataset.state = row.state;
    return line;
  }

  function renderHead(parent, model, opts) {
    const doc = parent.ownerDocument;
    const t = opts.t || ((s) => s);
    const lang = opts.lang === 'en' ? 'en' : 'zh';
    parent.replaceChildren();
    const face = el(doc, parent, 'span', 'owner-face', lang === 'en' ? 'You' : '你');
    face.setAttribute('aria-hidden', 'true');
    const who = el(doc, parent, 'div', 'who');
    const nm = el(doc, who, 'div', 'nm');
    el(doc, nm, 'span', '', t('书记日报'));
    if (model && model.available && model.dayText) {
      el(doc, nm, 'span', 'state-pill', model.dayText);
    }
    el(doc, who, 'div', 'meta', model && model.available ? filedLine(model.atText, lang) : t('书记还没投日报。书记每晚投一份，投了这里就有。'));
    const acts = el(doc, parent, 'div', 'head-acts');
    const earlier = el(doc, acts, 'button', 'btn', t('往期'));
    earlier.type = 'button';
    earlier.id = 'reportEarlier';
    earlier.setAttribute('aria-haspopup', 'menu');
    earlier.setAttribute('aria-expanded', 'false');
  }

  function renderMenu(parent, model, opts) {
    const doc = parent.ownerDocument;
    const t = opts.t || ((s) => s);
    const lang = opts.lang === 'en' ? 'en' : 'zh';
    parent.replaceChildren();
    const today = el(doc, parent, 'button', 'opt', t('今天'));
    today.type = 'button';
    today.dataset.date = '';
    const earlier = model && model.earlier ? model.earlier : [];
    if (!earlier.length) el(doc, parent, 'p', 'small', t('没有更早的日报'));
    for (const iso of earlier) {
      const button = el(doc, parent, 'button', 'opt', formatDay(iso, lang) || iso);
      button.type = 'button';
      button.dataset.date = iso;
    }
  }

  function renderBody(parent, model, opts) {
    const doc = parent.ownerDocument;
    const t = opts.t || ((s) => s);
    const nodes = opts.nodes || [];
    const nodeByKey = new Map();
    for (const item of nodes) {
      if (item && item.key) nodeByKey.set(item.key, item);
    }
    parent.replaceChildren();
    if (!model || !model.available) {
      el(doc, parent, 'p', 'report-empty', t('书记还没投日报。书记每晚投一份，投了这里就有。'));
      return;
    }
    const root = el(doc, parent, 'div', 'report');
    el(doc, root, 'div', 'rp-sum', model.summary);
    if (opts.fallbackCards) {
      const {questions, reportNotes} = opts.fallbackCards;
      if (questions.length) {
        const box = section(doc, root, t('等你定'), questions.filter(q => !q.answer).length);
        box.classList.add('asks', 'matter-page');
        for (const q of questions) box.append(opts.questionCard(q));
      }
      for (const q of reportNotes) el(doc, root, 'p', 'from', q.title);
    } else if (model.asks.length) {
      const answers = opts.answers || new Map();
      const open = model.asks.filter(ask => !answers.get(ask.id)?.delivered).length;
      const box = section(doc, root, open ? t('等你定') : (opts.lang === 'en' ? 'Answered' : '已答'), open || model.asks.length);
      box.classList.add('asks');
      const en = opts.lang === 'en';
      for (const ask of model.asks) {
        const card = el(doc, box, 'div', 'rp-q');
        card.dataset.ask = ask.id;
        el(doc, card, 'div', 'q', ask.question);
        if (ask.from) el(doc, card, 'div', 'from', ask.from);
        const { delivered, attempt } = answers.get(ask.id) || {};
        function statusLine(entry) {
          const labels = {
            queued: t(chat.deliveryNote('queued')),
            delivered: en ? 'Delivered' : '已送到', sending: en ? 'Sending' : '发送中',
            failed: en ? 'Not delivered' : '没送到', unconfirmed: en ? 'Delivery unconfirmed' : '送达未确认',
          };
          const when = (en ? STAMP_FORMATTERS.en : STAMP_FORMATTERS.zh).format(entry.at);
          const note = el(doc, card, 'div', 'rp-answer', `${labels[entry.status]} · ${entry.option} · ${when}`);
          note.dataset.status = entry.status;
          note.setAttribute('role', 'status');
        }
        if (delivered) statusLine(delivered);
        if (attempt) statusLine(attempt);
        if (opts.awaitingMatterQuestions) {
          el(doc, card, 'div', 'from', en ? 'Waiting for the question record.' : '等待读取题目和提问人');
          continue;
        }
        if (opts.historyReady === false) {
          el(doc, card, 'div', 'from', en ? 'Answer history unavailable. Reopen the report to retry.' : '答题记录暂时读不到，请重新打开日报。');
          continue;
        }
        const options = el(doc, card, 'div', 'opts');
        function action(label, callback) {
          const button = el(doc, options, 'button', '', label);
          button.type = 'button';
          button.disabled = !opts.hasSecretary;
          if (button.disabled) button.title = t('还没认书记');
          button.addEventListener('click', () => callback(ask.id));
        }
        if (attempt) {
          if (attempt.status !== 'sending') action(en ? 'Send again' : '再发一次', opts.onRetry);
          continue;
        }
        if (delivered && opts.editing !== ask.id) {
          action(en ? 'Change answer' : '改答案', opts.onEdit);
          continue;
        }
        for (const option of ask.options) {
          const armed = opts.armed && opts.armed.id === ask.id && opts.armed.option === option;
          const state = askButton(Boolean(opts.hasSecretary), false, armed, option);
          const button = el(doc, options, 'button', state.tone);
          button.type = 'button';
          button.textContent = armed ? `${option} · ${t('再点一次确定')}` : option;
          button.disabled = state.disabled || option === delivered?.option;
          if (option === delivered?.option) button.className = 'sent';
          if (state.title) button.title = t(state.title);
          button.dataset.option = option;
          if (!button.disabled && opts.onOption) {
            button.addEventListener('click', () => opts.onOption(ask.id, option));
          }
        }
        if (delivered) action(en ? 'Cancel' : '取消', () => opts.onEdit(''));
      }
    }
    if (model.done.length) {
      const box = section(doc, root, t('今天做成的'), model.done.length);
      for (const row of model.done) personRow(doc, box, { ...row, state: 'done' }, nodes, opts.avatar, nodeByKey);
    }
    if (model.flying.length) {
      const box = section(doc, root, t('在飞的'), model.flying.length);
      for (const row of model.flying) personRow(doc, box, row, nodes, opts.avatar, nodeByKey);
    }
    if (model.tomorrow.length) {
      const box = section(doc, root, t('明天先做'));
      const items = el(doc, box, 'ol', 'rp-list');
      for (const item of model.tomorrow) el(doc, items, 'li', '', item);
    }
    el(doc, root, 'div', 'rp-foot', t('书记每晚写好投进来，这里只负责显示'));
  }

  function viewModel(raw, lang) {
    const data = normalize(raw);
    if (!data.available) return data;
    return {
      ...data,
      dayText: formatDay(data.date, lang),
      atText: formatAt(data.at, lang),
    };
  }

  const api = {
    ARM_MS, reportUrl, normalize, viewModel, formatDay, formatAt, filedLine, ownerHint,
    answerText, readHistory, answerKey, resolveAnswer, receiptStore, armAsk, secretaryKey, sayPayload, askButton, openAsks,
    renderHead, renderMenu, renderBody,
  };
  if (typeof exports === 'object' && typeof module !== 'undefined') {
    exports.ARM_MS = ARM_MS;
    exports.reportUrl = reportUrl;
    exports.normalize = normalize;
    exports.viewModel = viewModel;
    exports.formatDay = formatDay;
    exports.formatAt = formatAt;
    exports.filedLine = filedLine;
    exports.ownerHint = ownerHint;
    exports.answerText = answerText;
    exports.readHistory = readHistory;
    exports.answerKey = answerKey;
    exports.resolveAnswer = resolveAnswer;
    exports.receiptStore = receiptStore;
    exports.armAsk = armAsk;
    exports.secretaryKey = secretaryKey;
    exports.sayPayload = sayPayload;
    exports.askButton = askButton;
    exports.openAsks = openAsks;
    exports.renderHead = renderHead;
    exports.renderMenu = renderMenu;
    exports.renderBody = renderBody;
  }
  if (root) root.FleetReport = api;
})(typeof window !== 'undefined' ? window : null);
