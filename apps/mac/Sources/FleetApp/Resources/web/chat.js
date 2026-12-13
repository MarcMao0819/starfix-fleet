import './time-dividers.js';

const strings = {
  zh: { empty: '还没有对话', copy: '复制', copied: '已复制', copyError: '复制失败', code: '代码',
    working: '干活中', thinking: '思考', fresh: '有新消息', pending: '待结果', ok: '成功', failed: '失败',
    actions: {
      thinking: '思考中…', replying: '写回复…', shell: '跑命令…', reading: '读文件…',
      editing: '改文件…', searching: '搜代码…', web: '查网页…', delegating: '派子代理…',
      waiting: '等待中…', planning: '列清单…', tool: '用工具…',
    },
    elapsed: (m, s) => m ? `${m}分${s}秒` : `${s}秒`,
    tokens: n => `↓ ${n >= 10000 ? `${(n / 10000).toFixed(1)}万` : n} 词元`,
    steps: n => `做了 ${n} 步`, historyError: '较早消息加载失败，向上滚动可重试',
    historyMissing: '更早的记录找不到了',
    segment: '从这里起是新的一段对话', queued: '排队中', delivered: '已送达',
    untracked: '已不在排队，没核到送达',
    flagNav: 'Agent 回复导航', flagToc: n => `Agent 回复目录（${n}）`, flagJumpHint: '点击跳转',
    flagTop: '↑ 开头', flagStickyTitle: '点击回到本条回复开头' },
  en: { empty: 'No messages yet', copy: 'Copy', copied: 'Copied', copyError: 'Copy failed', code: 'Code',
    working: 'Working', thinking: 'Thinking', fresh: 'New messages', pending: 'Pending', ok: 'Succeeded', failed: 'Failed',
    actions: {
      thinking: 'Thinking…', replying: 'Writing a reply…', shell: 'Running a command…',
      reading: 'Reading files…', editing: 'Editing files…', searching: 'Searching code…',
      web: 'Browsing the web…', delegating: 'Delegating…', waiting: 'Waiting…',
      planning: 'Planning…', tool: 'Using a tool…',
    },
    elapsed: (m, s) => m ? `${m}m ${s}s` : `${s}s`,
    tokens: n => `↓ ${n >= 1000 ? `${(n / 1000).toFixed(1)}k` : n} tokens`,
    steps: n => `${n} steps`, historyError: 'Could not load earlier messages. Scroll up to retry.',
    historyMissing: 'Earlier history could not be found',
    segment: 'A new conversation starts here', queued: 'Queued', delivered: 'Delivered',
    untracked: 'No longer queued, and delivery was not confirmed',
    flagNav: 'Agent reply navigation', flagToc: n => `Agent Replies (${n})`, flagJumpHint: 'Jump to',
    flagTop: '↑ Top', flagStickyTitle: 'Click to jump to the start of this reply' },
};

export const { TIME_DIVIDER_GAP_MS, parseTimeMs, shouldInsertTimeDivider, formatTimeDivider } = globalThis.FleetTime;

function stripPastedContent(text) {
  if (typeof window !== 'undefined' && window.MemberChat?.stripPastedContent) {
    return window.MemberChat.stripPastedContent(text);
  }
  const raw = typeof text === 'string' ? text : '';
  if (!/<\/?(?:pasted_content|timestamp|user_query)(?:\s|>)/i.test(raw)) return raw;
  const trim = (s) => s.replace(/^(?:[ \t]*\r?\n)+/, '').replace(/(?:\r?\n[ \t]*)+$/, '');
  return trim(raw
    .replace(/<timestamp(?:\s[^>]*)?>[\s\S]*?<\/timestamp(?:\s[^>]*)?>/gi, '')
    .replace(/<user_query(?:\s[^>]*)?>([\s\S]*?)<\/user_query(?:\s[^>]*)?>/gi, (_, body) => trim(body))
    .replace(/<pasted_content(?:\s[^>]*)?>([\s\S]*?)<\/pasted_content(?:\s[^>]*)?>/gi, (_, body) => trim(body))
    .replace(/<\/?(?:pasted_content|timestamp|user_query)(?:\s[^>]*)?>/gi, ''));
}

const EN_ACTIVITY_ACTIONS = {
  thinking: 'Thinking', replying: 'Writing a reply', shell: 'Running a command',
  reading: 'Reading files', editing: 'Editing files', searching: 'Searching code',
  web: 'Browsing the web', delegating: 'Delegating', waiting: 'Waiting',
  planning: 'Planning', tool: 'Using a tool',
};
const EN_ACTIVITY_VERBS = {
  '思考中': 'Thinking', '写回复': 'Writing a reply', '跑命令': 'Running a command',
  '读文件': 'Reading files', '改文件': 'Editing files', '搜代码': 'Searching code',
  '查网页': 'Browsing the web', '派子代理': 'Delegating', '等待中': 'Waiting',
  '列清单': 'Planning', '用工具': 'Using a tool', '干活中': 'Working',
};
const EN_TOOL_PREFIXES = [
  ['跑命令 ', 'Run '], ['读文件 ', 'Read '], ['改文件 ', 'Edit '],
  ['搜代码 ', 'Search '], ['提问 ', 'Ask '],
];

function localizeVerb(verb, action, lang) {
  if (lang !== 'en') return verb;
  if (typeof action === 'string' && Object.hasOwn(EN_ACTIVITY_ACTIONS, action)) {
    return EN_ACTIVITY_ACTIONS[action];
  }
  const bare = typeof verb === 'string' ? verb.trim().replace(/\u2026+$/, '') : '';
  if (bare && Object.hasOwn(EN_ACTIVITY_VERBS, bare)) return EN_ACTIVITY_VERBS[bare];
  return verb;
}

function localizeToolSummary(summary, lang) {
  if (lang !== 'en' || typeof summary !== 'string') return summary;
  for (const [zh, en] of EN_TOOL_PREFIXES) {
    if (summary.startsWith(zh)) return en + summary.slice(zh.length);
  }
  return summary;
}

function element(document, tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

// Mask verified ranges while parsing Markdown, so punctuation inside a filename stays literal.
function deliveryText(text, files) {
  if (!files?.length) return { text };
  const chars = Array.from(text); // server positions are Unicode code points
  let marker = '\uE000';
  while (text.includes(marker)) marker += '\uE000';
  const links = new Map();
  let end = 0;
  let masked = '';
  for (const file of files) {
    if (!Number.isInteger(file.start) || !Number.isInteger(file.end) || file.start < end ||
        file.end <= file.start || file.end > chars.length || typeof file.path !== 'string') continue;
    const key = marker + links.size + marker;
    links.set(key, { ...file, source: chars.slice(file.start, file.end).join('') });
    masked += chars.slice(end, file.start).join('') + key;
    end = file.end;
  }
  return { text: masked + chars.slice(end).join(''), links, pattern: new RegExp('(' + marker + '[0-9]+' + marker + ')', 'g') };
}

function appendText(node, text, delivery) {
  if (!delivery?.links) { node.append(text); return; }
  for (const part of text.split(delivery.pattern)) {
    const file = delivery.links.get(part);
    if (!file) { node.append(part); continue; }
    const link = element(node.ownerDocument, 'a', 'chat-file', file.label);
    link.setAttribute('href', 'fleet-delivery:' + encodeURIComponent(file.path));
    link.setAttribute('title', file.path);
    node.append(link);
  }
}

function inline(parent, text, delivery, allowLinks = true) {
  const document = parent.ownerDocument;
  const tokens = /(`+)([^\n]+?)\1|\[([^\]\n]+)\]\((?:<([^<>\n]+)>|((?:[^\s()]|\([^\s()]*\))+))\)|\*\*([^*\n]+)\*\*|\*([^*\n]+)\*/g;
  let end = 0;
  for (const match of text.matchAll(tokens)) {
    appendText(parent, text.slice(end, match.index), delivery);
    const [all, , code, label, angleUrl, bareUrl, strong, emphasis] = match;
    if (code !== undefined) {
      const node = element(document, 'code');
      appendText(node, code, delivery);
      parent.append(node);
    } else if (label !== undefined) {
      const url = angleUrl ?? bareUrl;
      if (allowLinks && /^(?:https?:\/\/|mailto:|#)[^\s]*$/i.test(url)) {
        const link = element(document, 'a');
        link.setAttribute('href', url);
        link.setAttribute('rel', 'noopener noreferrer');
        inline(link, label, undefined, false);
        parent.append(link);
      } else if (allowLinks && /^(?:\/(?!\/)|~\/|\.\.?\/|file:\/\/\/)[^\r\n]*$/i.test(url)) {
        const note = element(document, 'span');
        note.setAttribute('title', url);
        inline(note, label, undefined, false);
        parent.append(note);
      } else {
        parent.append(all);
      }
    } else {
      const node = element(document, strong ? 'strong' : 'em');
      appendText(node, strong || emphasis, delivery);
      parent.append(node);
    }
    end = match.index + all.length;
  }
  appendText(parent, text.slice(end), delivery);
}

function codeBlock(document, language, lines, words, delivery) {
  const block = element(document, 'div', 'chat-code');
  const bar = element(document, 'div', 'chat-code-bar');
  const copy = element(document, 'button', 'chat-copy', words.copy);
  copy.type = 'button';
  const code = lines.join('\n');
  const original = delivery?.links ? code.replace(delivery.pattern, token => delivery.links.get(token)?.source ?? token) : code;
  copy.addEventListener('click', async () => {
    try {
      await document.defaultView.navigator.clipboard.writeText(original);
      copy.textContent = words.copied;
    } catch {
      copy.textContent = words.copyError;
    }
  });
  bar.append(element(document, 'span', '', language || words.code), copy);
  const pre = element(document, 'pre');
  const content = element(document, 'code');
  appendText(content, code, delivery);
  pre.append(content);
  block.append(bar, pre);
  return block;
}

function cells(line) {
  return line.trim().replace(/^\||\|$/g, '').split(/(?<!\\)\|/).map(part => part.trim().replace(/\\\|/g, '|'));
}

const fence = /^\s*(`{3,}|~{3,})\s*([\w.+#-]*)\s*$/;
const heading = /^\s*(#{1,6})\s+(.+)$/;
const listItem = /^\s*([-+*]|\d+\.)\s+(.+)$/;
const quote = /^\s*>\s?(.*)$/;

function isTable(lines, i) {
  return lines[i].includes('|') && !!lines[i + 1] && lines[i + 1].includes('|') &&
    cells(lines[i + 1]).every(cell => /^:?-{3,}:?$/.test(cell));
}

function markdown(parent, text, words, delivery, depth = 0) {
  const document = parent.ownerDocument;
  if (depth > 8) {
    const node = element(document, 'p');
    appendText(node, text, delivery);
    parent.append(node);
    return;
  }
  const lines = text.split(/\r\n?|\n/);
  for (let i = 0; i < lines.length;) {
    const line = lines[i++];
    if (!line.trim()) continue;
    const start = line.match(fence);
    const title = line.match(heading);
    const item = line.match(listItem);
    const quoted = line.match(quote);
    if (start) {
      const body = [];
      const closing = new RegExp(`^\\s*${start[1][0]}{${start[1].length},}\\s*$`);
      while (i < lines.length && !closing.test(lines[i])) body.push(lines[i++]);
      if (i < lines.length) i++;
      parent.append(codeBlock(document, start[2], body, words, delivery));
    } else if (title) {
      const node = element(document, `h${title[1].length}`);
      inline(node, title[2], delivery);
      parent.append(node);
    } else if (item) {
      const ordered = item[1].endsWith('.');
      const list = element(document, ordered ? 'ol' : 'ul');
      if (ordered) list.setAttribute('start', item[1].slice(0, -1));
      let next = item;
      do {
        const row = element(document, 'li');
        inline(row, next[2], delivery);
        list.append(row);
        next = lines[i]?.match(listItem);
        if (next && next[1].endsWith('.') === ordered) i++;
        else break;
      } while (next);
      parent.append(list);
    } else if (quoted) {
      const nested = [quoted[1]];
      while (i < lines.length && quote.test(lines[i])) nested.push(lines[i++].match(quote)[1]);
      const node = element(document, 'blockquote');
      markdown(node, nested.join('\n'), words, delivery, depth + 1);
      parent.append(node);
    } else if (isTable(lines, i - 1)) {
      const wrapper = element(document, 'div', 'chat-table');
      const table = element(document, 'table');
      const columns = cells(line);
      const head = element(document, 'thead');
      const body = element(document, 'tbody');
      const addRow = (section, tag, values) => {
        const row = element(document, 'tr');
        for (let column = 0; column < columns.length; column++) {
          const cell = element(document, tag);
          inline(cell, values[column] || '', delivery);
          row.append(cell);
        }
        section.append(row);
      };
      addRow(head, 'th', columns);
      i++;
      while (i < lines.length && lines[i].includes('|') && lines[i].trim()) {
        addRow(body, 'td', cells(lines[i++]));
      }
      table.append(head, body);
      wrapper.append(table);
      parent.append(wrapper);
    } else {
      const body = [line];
      while (i < lines.length && lines[i].trim() &&
             ![fence, heading, listItem, quote].some(pattern => pattern.test(lines[i])) && !isTable(lines, i)) {
        body.push(lines[i++]);
      }
      const paragraph = element(document, 'p');
      inline(paragraph, body.join('\n'), delivery);
      parent.append(paragraph);
    }
  }
}

const views = new WeakMap();
const activeViews = new Set();
const bottom = el => el.scrollHeight - el.clientHeight - el.scrollTop <= 32;

const SESSION_FLAG_MIN_LONG = 140;
let currentSessionFlagSide = 'right';
const asyncSummaryCache = new Map();
const asyncSummaryInFlight = new Set();

export function normalizeSessionFlagSide(value) {
  return value === 'left' || value === 'off' ? value : 'right';
}

function cleanSummaryLine(raw) {
  return String(raw || '')
    .replace(/\[([^\]\n]+)\]\([^)\n]+\)/g, '$1')
    .replace(/`([^`\n]+)`/g, '$1')
    .replace(/[*_~]+/g, '')
    .replace(/^\s*(?:#{1,6}\s+|[-+*>]\s+|\d+\.\s+)/, '')
    .replace(/\s+/g, ' ')
    .trim();
}

function clipSummary(text, limit) {
  const cleaned = String(text || '').replace(/\s+/g, ' ').trim().replace(/[,.;:，。；：、-]+$/, '');
  if (cleaned.length <= limit) return cleaned;
  let cut = cleaned.slice(0, limit);
  if (limit > 36) {
    const space = cut.lastIndexOf(' ');
    if (space >= limit - 14) cut = cut.slice(0, space);
  }
  return cut.replace(/[ ,.;:，。；：、-]+$/, '') + '…';
}

/** Tier 1 client-side summary extraction: Markdown headings & bold lead-ins in 0ms; long headingless replies flag needsAsync. */
export function extractReplySummary(text, lang = 'zh') {
  const isEn = lang === 'en';
  const limit = isEn ? 60 : 34;
  const raw = String(text || '');
  const lines = raw.split(/\r\n?|\n/);
  let inFence = false;
  let fenceChar = '';
  let fenceLen = 0;
  const proseLines = [];
  let firstBoldLead = '';

  for (const line of lines) {
    const trimmed = line.trim();
    if (!inFence) {
      const open = line.match(fence);
      if (open) {
        inFence = true;
        fenceChar = open[1][0];
        fenceLen = open[1].length;
        continue;
      }
      const h = line.match(/^\s*(#{1,3})\s+(.+)$/);
      if (h) {
        const cleanedHeading = cleanSummaryLine(h[2]);
        if (cleanedHeading) {
          return { text: clipSummary(cleanedHeading, limit), source: 'heading', needsAsync: false };
        }
      }
      if (trimmed) {
        if (!firstBoldLead && !proseLines.length) {
          const lead = trimmed.match(/^\*\*([^*\n]{2,60})\*\*/);
          if (lead) firstBoldLead = cleanSummaryLine(lead[1]);
        }
        proseLines.push(cleanSummaryLine(trimmed));
      }
    } else if (new RegExp(`^\\s*${fenceChar}{${fenceLen},}\\s*$`).test(line)) {
      inFence = false;
    }
  }
  if (firstBoldLead) {
    return { text: clipSummary(firstBoldLead, limit), source: 'lead', needsAsync: false };
  }
  const joined = proseLines.filter(Boolean).join(' ').replace(/\s+/g, ' ').trim();
  if (!joined) return { text: '', source: 'short', needsAsync: false };
  const firstSent = isEn
    ? (joined.split(/(?<=[.!?])\s+/)[0] || joined)
    : (joined.split(/[。！？!?；;]/)[0] || joined);
  const fallback = clipSummary(firstSent || joined, limit);
  return {
    text: fallback,
    source: joined.length >= SESSION_FLAG_MIN_LONG ? 'fallback' : 'short',
    needsAsync: joined.length >= SESSION_FLAG_MIN_LONG,
  };
}

function summaryCacheKey(text, lang) {
  const normalized = String(text || '').replace(/\s+/g, ' ').trim().slice(0, 8000);
  return `${lang === 'en' ? 'en' : 'zh'}\0${normalized}`;
}

function summaryEndpointUrl() {
  const base = typeof window !== 'undefined' ? window.Fleet?.state?.boardUrl : '';
  if (!base || typeof base !== 'string') return '';
  try {
    const url = new URL(base);
    url.pathname = '/api/reply-summaries';
    url.search = '';
    return url.href;
  } catch {
    return '';
  }
}

export function setSessionFlagSide(side) {
  currentSessionFlagSide = normalizeSessionFlagSide(side);
  for (const el of activeViews) {
    const state = views.get(el);
    if (!state || state.disposed) { activeViews.delete(el); continue; }
    if (el.dataset) el.dataset.flagSide = currentSessionFlagSide;
    if (state.stickyAnchor?.dataset) state.stickyAnchor.dataset.flagSide = currentSessionFlagSide;
    if (state.flagAnchor?.dataset) state.flagAnchor.dataset.flagSide = currentSessionFlagSide;
    syncSessionFlag(el, state);
  }
}

function formatSegmentTime(raw) {
  const ms = parseTimeMs(raw);
  if (ms == null) return '';
  try {
    const parts = new Intl.DateTimeFormat('en-GB', {
      timeZone: 'Asia/Singapore', hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
    }).formatToParts(new Date(ms));
    const hh = parts.find(part => part.type === 'hour')?.value;
    const mm = parts.find(part => part.type === 'minute')?.value;
    if (hh && mm) return `${hh === '24' ? '00' : hh}:${mm}`;
  } catch {}
  const d = new Date(ms + 8 * 60 * 60 * 1000);
  const pad = n => String(n).padStart(2, '0');
  return `${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())}`;
}

function paintNotice(state, row, message) {
  const kind = typeof message?.kind === 'string' ? message.kind : '';
  if (kind === 'segment') {
    const labelText = (state.lang === 'zh' && message.text && message.text !== strings.en.segment)
      ? message.text : state.words.segment;
    const stamp = formatSegmentTime(message.at);
    const body = element(state.document, 'span', 'chat-notice-body');
    body.append(element(state.document, 'span', 'chat-notice-text', labelText));
    if (stamp) body.append(element(state.document, 'span', 'chat-notice-time', stamp));
    row.replaceChildren(body);
    return;
  }
  if (kind === 'history-missing') {
    const labelText = (state.lang === 'zh' && message.text && message.text !== strings.en.historyMissing)
      ? message.text : state.words.historyMissing;
    row.textContent = labelText;
    return;
  }
  row.textContent = (state.lang === 'en' && message.text === strings.zh.segment) ? strings.en.segment : message.text;
}

function label(el, state, lang) {
  state.lang = lang;
  state.words = strings[lang] || strings.zh;
  state.empty.textContent = state.reason || state.words.empty;
  state.jump.textContent = state.words.fresh;
  for (const entry of state.entries || []) {
    if (entry.kind === 'detail') {
      const title = typeof entry.node.querySelector === 'function'
        ? entry.node.querySelector('.chat-thinking-title')
        : entry.node.children?.find((child) => child.className === 'chat-thinking-title');
      if (title) title.textContent = state.words.thinking;
    } else if (entry.notice) {
      paintNotice(state, entry.node, entry.notice);
    }
  }
  syncTimeDividers(state);
  if (state.pendingText && state.activity) paintActivity(el, state);
  syncSessionFlag(el, state);
}

function toggleClass(node, name, force) {
  if (!node) return;
  const cl = node.classList;
  if (cl && typeof cl.toggle === 'function') {
    cl.toggle(name, force);
    return;
  }
  const parts = typeof node.className === 'string' ? node.className.split(/\s+/).filter(Boolean) : [];
  const has = parts.includes(name);
  const want = force === undefined ? !has : Boolean(force);
  if (want && !has) node.className = [...parts, name].join(' ');
  else if (!want && has) node.className = parts.filter(part => part !== name).join(' ');
}

function nodeTopInScroll(el, node) {
  if (typeof el.getBoundingClientRect === 'function' && typeof node.getBoundingClientRect === 'function') {
    const elRect = el.getBoundingClientRect();
    const nodeRect = node.getBoundingClientRect();
    if (elRect && nodeRect && Number.isFinite(elRect.top) && Number.isFinite(nodeRect.top)) {
      return (el.scrollTop || 0) + (nodeRect.top - elRect.top);
    }
  }
  return node.offsetParent === el
    ? (node.offsetTop || 0)
    : (node.offsetTop || 0) - (el.offsetTop || 0);
}

function transcriptBoxInHost(el, host) {
  if (!el || !host) return null;
  if (typeof el.getBoundingClientRect === 'function' && typeof host.getBoundingClientRect === 'function') {
    const er = el.getBoundingClientRect();
    const hr = host.getBoundingClientRect();
    if (er && hr && Number.isFinite(er.top) && Number.isFinite(hr.top) && Number.isFinite(er.height) && er.height > 0) {
      return { top: Math.max(0, er.top - hr.top), height: er.height };
    }
  }
  const top = Math.max(0, (el.offsetTop || 0) - (host.offsetTop || 0));
  const height = el.clientHeight || el.offsetHeight || 0;
  return { top, height };
}

function syncFlagPosition(el, state) {
  const host = state.flagHost;
  if (!host) return;
  const box = transcriptBoxInHost(el, host);
  if (!box) return;
  if (state.stickyAnchor?.style) state.stickyAnchor.style.top = `${Math.round(box.top)}px`;
  if (state.flagAnchor?.style && box.height > 0) {
    state.flagAnchor.style.top = `${Math.round(box.top + box.height / 2)}px`;
  }
}

function stickyClearance(state) {
  if (currentSessionFlagSide === 'off' || !state.flagHost || !state.stickyBar) return 0;
  const bar = state.stickyBar;
  const rectH = typeof bar?.getBoundingClientRect === 'function' ? bar.getBoundingClientRect()?.height : 0;
  const barH = (Number.isFinite(rectH) && rectH > 0) ? rectH : ((bar?.offsetHeight > 0) ? bar.offsetHeight : 32);
  return barH + 14;
}

function jumpToFlagReply(el, state, idx) {
  const list = state.flagItems || [];
  if (!list.length) return;
  const clamped = Math.max(0, Math.min(list.length - 1, idx));
  const item = list[clamped];
  if (!item?.node) return;
  syncFlagPosition(el, state);
  const top = Math.max(0, nodeTopInScroll(el, item.node) - stickyClearance(state));
  if (typeof el.scrollTo === 'function') {
    const reduced = state.document.defaultView?.matchMedia?.('(prefers-reduced-motion: reduce)')?.matches;
    el.scrollTo({ top, behavior: reduced ? 'auto' : 'smooth' });
  } else {
    el.scrollTop = top;
  }
  state.activeFlagIdx = clamped;
  updateStickyAndActiveFlag(el, state);
  toggleClass(item.node, 'chat-flag-flash', false);
  void item.node.offsetWidth;
  toggleClass(item.node, 'chat-flag-flash', true);
  const win = state.document.defaultView;
  win?.setTimeout?.(() => toggleClass(item.node, 'chat-flag-flash', false), 900);
}

function updateStickyAndActiveFlag(el, state) {
  const list = state.flagItems || [];
  if (!state.stickyBar || !state.flagAnchor) return;
  syncFlagPosition(el, state);
  if (currentSessionFlagSide === 'off' || !list.length) {
    toggleClass(state.stickyAnchor, 'is-visible', false);
    toggleClass(state.stickyBar, 'is-hidden', true);
    state.flagAnchor.hidden = true;
    return;
  }
  state.flagAnchor.hidden = false;
  let chosen = 0;
  let shouldStick = false;
  const clearance = stickyClearance(state);
  const hasRect = typeof el.getBoundingClientRect === 'function' && typeof list[0].node.getBoundingClientRect === 'function';
  const elRect = hasRect ? el.getBoundingClientRect() : null;
  if (elRect && elRect.height > 0) {
    const focalLine = elRect.top + clearance + 6;
    const firstRect = list[0].node.getBoundingClientRect();
    shouldStick = firstRect.top < elRect.top + 22;
    for (let i = 0; i < list.length; i++) {
      if (list[i].node.getBoundingClientRect().top <= focalLine) chosen = i;
      else break;
    }
  } else if (el.scrollTop > 0) {
    const focalTop = el.scrollTop + clearance + 6;
    shouldStick = nodeTopInScroll(el, list[0].node) < el.scrollTop + 22;
    for (let i = 0; i < list.length; i++) {
      if (nodeTopInScroll(el, list[i].node) <= focalTop) chosen = i;
      else break;
    }
  }
  state.activeFlagIdx = chosen;
  const active = list[chosen];
  toggleClass(state.stickyAnchor, 'is-visible', shouldStick);
  toggleClass(state.stickyBar, 'is-hidden', !shouldStick);
  if (state.stickyTurn) state.stickyTurn.textContent = `#${active.num}`;
  if (state.stickyText) state.stickyText.textContent = active.summary;
  if (state.stickyTime) {
    state.stickyTime.textContent = active.timeText;
    state.stickyTime.hidden = !active.timeText;
  }
  if (state.stickyJump) state.stickyJump.textContent = state.words.flagTop;
  state.stickyBar.setAttribute?.('title', state.words.flagStickyTitle);

  const tickChildren = state.flagTicks?.children || [];
  for (let i = 0; i < tickChildren.length; i++) {
    toggleClass(tickChildren[i], 'is-active', i === chosen);
  }
  const popChildren = state.flagList?.children || [];
  for (let i = 0; i < popChildren.length; i++) {
    toggleClass(popChildren[i], 'is-active', i === chosen);
  }
}

function scheduleAsyncSummaries(el, state, missing, attempt = 0) {
  if (!missing.length || state.disposed || attempt > 3) return;
  const endpoint = summaryEndpointUrl();
  const fetcher = (typeof window !== 'undefined' && window.BoardRequest?.fetch) || (typeof fetch === 'function' ? fetch : null);
  if (!endpoint || !fetcher) return;
  const win = state.document.defaultView;
  if (state.summaryTimer) win?.clearTimeout?.(state.summaryTimer);
  const delay = attempt === 0 ? 400 : 750;
  const run = async () => {
    state.summaryTimer = 0;
    if (state.disposed) return;
    const batch = [];
    for (const item of missing) {
      if (asyncSummaryCache.has(item.cacheKey) || asyncSummaryInFlight.has(item.cacheKey)) continue;
      asyncSummaryInFlight.add(item.cacheKey);
      batch.push(item);
      if (batch.length >= 24) break;
    }
    if (!batch.length) return;
    try {
      const response = await fetcher(endpoint, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          lang: state.lang,
          items: batch.map(item => ({ id: item.cacheKey, text: item.text.slice(0, 8000) })),
        }),
      });
      if (!response.ok) return;
      const data = await response.json();
      let updated = false;
      const resolved = data?.summaries || {};
      for (const [k, v] of Object.entries(resolved)) {
        if (typeof v === 'string' && v.trim()) {
          asyncSummaryCache.set(k, v.trim());
          updated = true;
        }
      }
      if (updated && !state.disposed) syncSessionFlag(el, state);
      const pendingSet = new Set(Array.isArray(data?.pending) ? data.pending : []);
      if (pendingSet.size && !state.disposed && attempt < 3) {
        const nextMissing = batch.filter(item => pendingSet.has(item.cacheKey) && !asyncSummaryCache.has(item.cacheKey));
        for (const item of nextMissing) asyncSummaryInFlight.delete(item.cacheKey);
        if (nextMissing.length) scheduleAsyncSummaries(el, state, nextMissing, attempt + 1);
      }
    } catch {
      /* Keep Tier 1 first-sentence fallback silently when offline or in demo read-only mode. */
    } finally {
      for (const item of batch) asyncSummaryInFlight.delete(item.cacheKey);
    }
  };
  if (typeof win?.setTimeout === 'function') state.summaryTimer = win.setTimeout(run, delay);
}

function mountFlagChrome(el, state) {
  const host = el?.parentElement;
  if (!host || typeof host.append !== 'function') return;
  if (state.flagHost !== host) {
    state.flagHost = host;
    host.append(state.stickyAnchor, state.flagAnchor);
  }
  syncFlagPosition(el, state);
}

function syncSessionFlag(el, state) {
  if (!state?.flagTicks || !state.flagList || !state.stickyBar) return;
  mountFlagChrome(el, state);
  if (el.dataset) el.dataset.flagSide = currentSessionFlagSide;
  if (state.stickyAnchor?.dataset) state.stickyAnchor.dataset.flagSide = currentSessionFlagSide;
  if (state.flagAnchor?.dataset) state.flagAnchor.dataset.flagSide = currentSessionFlagSide;
  if (currentSessionFlagSide === 'off') {
    state.flagItems = [];
    updateStickyAndActiveFlag(el, state);
    return;
  }
  const items = [];
  const missing = [];
  let num = 0;
  for (const entry of state.entries || []) {
    const node = entry?.node;
    if (!node || entry.kind !== 'dialogue' || typeof node.className !== 'string' || !node.className.includes('chat-assistant')) continue;
    const text = node.dataset?.text || '';
    if (!text.trim()) continue;
    num += 1;
    const cacheKey = summaryCacheKey(text, state.lang);
    let summary = asyncSummaryCache.get(cacheKey);
    let needsAsync = false;
    if (!summary) {
      const extracted = extractReplySummary(text, state.lang);
      summary = extracted.text;
      needsAsync = extracted.needsAsync;
    }
    if (!summary) continue;
    const timeText = entry.timeMs != null ? formatSegmentTime(entry.timeMs) : '';
    const item = { index: items.length, num, node, text, timeText, summary, needsAsync, cacheKey };
    items.push(item);
  }
  // Never summarize the last assistant reply while it is still actively streaming.
  for (let i = 0; i < items.length; i++) {
    const isStreamingTail = Boolean(state.activity) && i === items.length - 1;
    if (items[i].needsAsync && !isStreamingTail && !asyncSummaryCache.has(items[i].cacheKey)) {
      missing.push(items[i]);
    }
  }
  state.flagItems = items;
  const sig = `${state.lang}|${items.map(item => `${item.num}:${item.summary}:${item.timeText}`).join('|')}`;
  if (state.flagSig !== sig) {
    state.flagSig = sig;
    const doc = state.document;
    state.flagRail?.setAttribute?.('aria-label', state.words.flagNav);
    if (state.flagPopTitle) state.flagPopTitle.textContent = state.words.flagToc(items.length);
    if (state.flagPopHint) state.flagPopHint.textContent = state.words.flagJumpHint;
    const tickNodes = items.map(item => {
      const btn = element(doc, 'button', 'chat-flag-tick');
      btn.type = 'button';
      if (btn.dataset) btn.dataset.flagIdx = String(item.index);
      btn.setAttribute?.('title', `#${item.num} ${item.summary}`);
      btn.setAttribute?.('aria-label', `#${item.num} ${item.summary}`);
      btn.append(element(doc, 'span', 'chat-flag-line'));
      return btn;
    });
    const popNodes = items.map(item => {
      const btn = element(doc, 'button', 'chat-flag-item');
      btn.type = 'button';
      if (btn.dataset) btn.dataset.flagIdx = String(item.index);
      btn.append(
        element(doc, 'span', 'chat-flag-item-idx', `#${item.num}`),
        element(doc, 'span', 'chat-flag-item-text', item.summary),
        element(doc, 'span', 'chat-flag-item-time', item.timeText),
      );
      return btn;
    });
    state.flagTicks.replaceChildren(...tickNodes);
    state.flagList.replaceChildren(...popNodes);
  }
  updateStickyAndActiveFlag(el, state);
  if (missing.length) scheduleAsyncSummaries(el, state, missing);
}

function scheduleFlagScrollSync(el, state) {
  if (state.flagRaf) return;
  const raf = state.document.defaultView?.requestAnimationFrame;
  if (typeof raf === 'function') {
    state.flagRaf = raf(() => {
      state.flagRaf = 0;
      if (!state.disposed) updateStickyAndActiveFlag(el, state);
    });
  } else {
    updateStickyAndActiveFlag(el, state);
  }
}

function view(el, lang) {
  let state = views.get(el);
  if (state) {
    state.document = el.ownerDocument;
    if (state.lang !== lang) label(el, state, lang);
    return state;
  }
  const document = el.ownerDocument;
  const stickyAnchor = element(document, 'div', 'chat-sticky-anchor');
  const stickyBar = element(document, 'div', 'chat-sticky-summary is-hidden');
  stickyBar.setAttribute('role', 'button');
  stickyBar.setAttribute('tabindex', '0');
  const stickyTurn = element(document, 'span', 'chat-sticky-turn');
  const stickyText = element(document, 'span', 'chat-sticky-text');
  const stickyTime = element(document, 'span', 'chat-sticky-time');
  const stickyJump = element(document, 'span', 'chat-sticky-jump');
  stickyBar.append(stickyTurn, stickyText, stickyTime, stickyJump);
  stickyAnchor.append(stickyBar);

  const flagAnchor = element(document, 'div', 'chat-flag-anchor');
  flagAnchor.hidden = true;
  const flagRail = element(document, 'nav', 'chat-session-flag');
  const flagTicks = element(document, 'div', 'chat-flag-ticks');
  const flagPopover = element(document, 'div', 'chat-flag-popover');
  flagPopover.setAttribute('role', 'menu');
  const flagPopHd = element(document, 'div', 'chat-flag-popover-hd');
  const flagPopTitle = element(document, 'span');
  const flagPopHint = element(document, 'span');
  flagPopHd.append(flagPopTitle, flagPopHint);
  const flagList = element(document, 'div', 'chat-flag-list');
  flagPopover.append(flagPopHd, flagList);
  flagRail.append(flagTicks, flagPopover);
  flagAnchor.append(flagRail);

  const items = element(document, 'div', 'chat-items');
  const empty = element(document, 'p', 'chat-empty');
  const pending = element(document, 'p', 'chat-working');
  const history = element(document, 'p', 'chat-history');
  const jump = element(document, 'button', 'chat-jump');
  jump.type = 'button';
  jump.hidden = pending.hidden = history.hidden = true;
  pending.id = 'chatWorking';
  pending.setAttribute('role', 'status');
  history.setAttribute('role', 'status');
  el.classList.add('chat-transcript');
  if (el.dataset) el.dataset.flagSide = currentSessionFlagSide;
  if (stickyAnchor.dataset) stickyAnchor.dataset.flagSide = currentSessionFlagSide;
  if (flagAnchor.dataset) flagAnchor.dataset.flagSide = currentSessionFlagSide;
  el.replaceChildren(history, empty, items, pending, jump);
  // follow: keep the newest message in view until the reader scrolls up, and again once they are back at the bottom.
  // raw: the message behind each shown row. older: rows trimmed off the top, oldest first; they sit between
  // the backend before cursor and the first shown row, so scrolling up shows them again before asking the board.
  state = { document, stickyAnchor, stickyBar, stickyTurn, stickyText, stickyTime, stickyJump,
    flagAnchor, flagRail, flagTicks, flagPopover, flagPopTitle, flagPopHint, flagList, flagHost: null,
    flagItems: [], flagSig: '', activeFlagIdx: 0, flagRaf: 0, summaryTimer: 0, suppressEarlierAt: null,
    items, empty, pending, jump, history, seen: new Map(), tools: new Map(), groups: new WeakMap(),
    raw: new Map(), older: [], entries: [], dialogueOnly: false, retainDetails: true, timerWin: null, follow: true };
  label(el, state, lang);
  views.set(el, state);
  activeViews.add(el);

  stickyBar.addEventListener('click', () => jumpToFlagReply(el, state, state.activeFlagIdx));
  stickyBar.addEventListener('keydown', event => {
    if (event.key === 'Enter' || event.key === ' ') {
      event.preventDefault?.();
      jumpToFlagReply(el, state, state.activeFlagIdx);
    }
  });
  flagRail.addEventListener('click', event => {
    const btn = event.target?.closest?.('[data-flag-idx]');
    if (!btn) return;
    const idx = parseInt(btn.dataset.flagIdx, 10);
    if (Number.isInteger(idx)) jumpToFlagReply(el, state, idx);
  });
  jump.addEventListener('click', () => {
    if (state.historyWindow) { state.latest(); return; }
    jump.hidden = true;
    state.follow = true;
    el.scrollTop = el.scrollHeight;
  });
  el.addEventListener('scroll', () => {
    if (!el.clientHeight) return;  // a hidden transcript loses its offset; that is not the reader leaving the bottom
    state.follow = bottom(el);
    if (state.follow && !state.historyWindow) jump.hidden = true;
    const skipEarlier = state.suppressEarlierAt !== null && el.scrollTop === state.suppressEarlierAt;
    state.suppressEarlierAt = null;
    if (!skipEarlier && el.scrollTop <= 20) void earlier(el, state);
    scheduleFlagScrollSync(el, state);
  });
  // Shown after being hidden, resized, or a block grew after layout: stay on the newest message.
  const Observer = document.defaultView?.ResizeObserver;
  if (typeof Observer === 'function') {
    const observer = new Observer(() => {
      if (state.follow && el.clientHeight) el.scrollTop = el.scrollHeight;
      scheduleFlagScrollSync(el, state);
    });
    observer.observe(el);
    observer.observe(items);
    state.observer = observer;
  }
  el.addEventListener('wheel', event => {
    state.suppressEarlierAt = null;
    if (event.deltaY < 0 && el.scrollTop <= 20) void earlier(el, state);
  }, { passive: true });
  el.addEventListener('keydown', event => {
    if (event.altKey && (event.key === 'ArrowUp' || event.key === 'ArrowDown')) {
      event.preventDefault?.();
      jumpToFlagReply(el, state, state.activeFlagIdx + (event.key === 'ArrowUp' ? -1 : 1));
      return;
    }
    state.suppressEarlierAt = null;
    if (el.scrollTop <= 20 && ['Home', 'PageUp', 'ArrowUp'].includes(event.key)) void earlier(el, state);
  });
  return state;
}

function isLessSpecificSummary(existing, incoming, toolName) {
  if (!existing || existing === toolName) return false;
  if (!incoming || incoming === toolName) return true;
  return existing.startsWith(incoming + ' ') && existing.length > incoming.length;
}

function updateTool(card, tool, state) {
  const incoming = tool.summary || '';
  const toolName = tool.name || '';
  if (!isLessSpecificSummary(card.rawSummary, incoming, toolName)) {
    card.rawSummary = incoming || toolName || state.words.code;
  }
  card.caption.textContent = localizeToolSummary(card.rawSummary, state.lang);
  const status = tool.status || 'pending';
  card.status.className = `chat-tool-status status-${['ok', 'failed'].includes(status) ? status : 'pending'}`;
  card.status.textContent = state.words[status] || state.words.pending;
  card.preview.textContent = tool.preview || '';
  card.preview.hidden = !tool.preview;
}

function toolGroup(state) {
  const node = element(state.document, 'details', 'chat-tool-group');
  const title = element(state.document, 'summary', 'chat-group-title');
  title.hidden = true;
  node.open = true;
  node.append(title);
  const group = { node, title, count: 0 };
  state.groups.set(node, group);
  return group;
}

export const MAX_ENTRIES = 240;
// Trimmed messages kept for scrolling back. Past this the oldest go and paging stops there, since only the
// board can issue a cursor and it never issued one for a trimmed row.
const MAX_OLDER = MAX_ENTRIES * 4;
const OLDER_PAGE = 80;

export function disposeTranscript(el) {
  const state = el && views.get(el);
  if (!state) return;
  state.disposed = true;
  if (state.summaryTimer) state.document?.defaultView?.clearTimeout?.(state.summaryTimer);
  state.summaryTimer = 0;
  if (state.flagRaf) state.document?.defaultView?.cancelAnimationFrame?.(state.flagRaf);
  state.flagRaf = 0;
  state.observer?.disconnect?.();
  state.observer = null;
  pauseTranscript(el);
  state.seen.clear();
  state.tools.clear();
  state.raw.clear();
  state.older.length = 0;
  state.entries.length = 0;
  state.flagItems = [];
  state.loadBefore = null;
  state.latest = null;
  state.activity = null;
  if (state.flagHost) {
    detach(state.stickyAnchor, state.flagHost);
    detach(state.flagAnchor, state.flagHost);
    state.flagHost = null;
  }
  activeViews.delete(el);
  views.delete(el);
  if (typeof el.replaceChildren === 'function') el.replaceChildren();
}

function addTool(state, message, list) {
  const tool = message.tool || {};
  const key = tool.call_id;
  const timeMs = parseTimeMs(message.time ?? message.at ?? message.ts);
  const last = list.at(-1);
  const existing = key && state.tools.get(key);
  if (existing) {
    if (existing.entry && message.id) existing.entry.ids.push(message.id);
    if (message.type === 'tool_result') {
      updateTool(existing, tool, state);
      if (existing.entry === last && timeMs != null) last.lastTimeMs = timeMs;
    }
    return null;
  }
  const { document } = state;
  let group = state.groups.get(last?.node);
  if (group && shouldInsertTimeDivider(last.lastTimeMs ?? last.timeMs, timeMs)) group = null;
  let created = null;
  if (!group) {
    group = toolGroup(state);
    created = { kind: 'detail', node: group.node, ids: [], toolKeys: [], timeMs };
    group.entry = created;
    list.push(created);
  }
  if (group.entry) {
    if (timeMs != null) group.entry.lastTimeMs = timeMs;
    if (message.id) group.entry.ids.push(message.id);
    if (key) group.entry.toolKeys.push(key);
  }
  const node = element(document, 'details', 'chat-tool');
  const title = element(document, 'summary');
  const icon = element(document, 'span', 'chat-tool-icon', '⌘');
  icon.setAttribute('aria-hidden', 'true');
  const caption = element(document, 'span', 'chat-tool-caption');
  const status = element(document, 'span', 'chat-tool-status');
  const preview = element(document, 'pre', 'chat-tool-preview');
  title.append(icon, caption, status);
  node.append(title, preview);
  const card = { caption, status, preview, entry: group.entry };
  if (key) state.tools.set(key, card);
  updateTool(card, tool, state);
  group.node.append(node);
  group.count++;
  if (group.count > 1) {
    group.title.hidden = false;
    group.title.textContent = state.words.steps(group.count);
    if (group.count === 2 && !group.node.children[1].open) group.node.open = false;
  }
  return created;
}

function addThinking(state, message, list) {
  const { document } = state;
  const node = element(document, 'details', 'chat-thinking');
  node.open = false;
  node.dataset.messageId = message.id;
  const title = element(document, 'summary', 'chat-thinking-title', state.words.thinking);
  const body = element(document, 'div', 'chat-thinking-body');
  markdown(body, message.text || '', state.words);
  node.append(title, body);
  const entry = { kind: 'detail', node, ids: [message.id], toolKeys: [], timeMs: parseTimeMs(message.time ?? message.at ?? message.ts) };
  list.push(entry);
  return entry;
}

function pendingTextKey(text) {
  const raw = String(text || '');
  // Compare the body of a single Claude paste envelope. Keep the raw text for rendering and room attribution.
  const paste = /^(?:[ \t]*\r?\n)*<pasted_content id="([0-9a-fA-F]{4})">\r?\n([\s\S]*?)\r?\n<\/pasted_content id="\1">(?:\r?\n[ \t]*)*$/.exec(raw);
  return (paste ? paste[2] : raw).replace(/\s+/g, ' ').trim();
}

function tagNamed(state, row, className) {
  return [...row.children].find((child) => child.className === className);
}

function queuedTag(state, row) {
  const tag = tagNamed(state, row, 'chat-queued');
  if (tag) return tag;
  const node = element(state.document, 'span', 'chat-queued', state.words.queued);
  row.append(node);
  return node;
}

function deliveredTag(state, row) {
  const tag = tagNamed(state, row, 'chat-delivered');
  if (tag) return tag;
  const node = element(state.document, 'span', 'chat-delivered', state.words.delivered);
  row.append(node);
  return node;
}

function untrackedTag(state, row) {
  const tag = tagNamed(state, row, 'chat-untracked');
  if (tag) return tag;
  const node = element(state.document, 'span', 'chat-untracked', state.words.untracked);
  row.append(node);
  return node;
}

function detach(node, fallbackParent) {
  if (typeof node.remove === 'function') node.remove();
  const parent = node.parentElement || node.parentNode || fallbackParent;
  if (parent && Array.isArray(parent.children)) {
    const index = parent.children.indexOf(node);
    if (index >= 0) parent.children.splice(index, 1);
  }
}

function dropClass(state, row, className) {
  const tag = tagNamed(state, row, className);
  if (tag) detach(tag, row);
}

function dropQueued(state, row) {
  dropClass(state, row, 'chat-queued');
}

function dropUntracked(state, row) {
  dropClass(state, row, 'chat-untracked');
}

function isSegmentNode(node) {
  if (!node || typeof node.className !== 'string' || !node.className.includes('chat-notice')) return false;
  if (node.dataset?.noticeKind === 'segment') return true;
  return !node.dataset?.noticeKind && (node.textContent === strings.zh.segment || node.textContent === strings.en.segment);
}

function currentSegmentChildren(state) {
  const children = [...state.items.children];
  let start = 0;
  for (let i = children.length - 1; i >= 0; i--) {
    if (isSegmentNode(children[i])) {
      start = i + 1;
      break;
    }
  }
  return children.slice(start);
}

function messageRows(state) {
  return currentSegmentChildren(state).filter((node) => typeof node.className === 'string' && node.className.includes('chat-message'));
}

const DELIVERY_MARKS = ['chat-queued', 'chat-untracked', 'chat-delivered', 'delivery-tag'];

function dropDeliveryMarks(row) {
  for (const child of [...row.children]) {
    const names = typeof child.className === 'string' ? child.className.split(' ') : [];
    if (DELIVERY_MARKS.some(name => names.includes(name))) detach(child, row);
  }
}

function clearOldSegmentPending(state) {
  let cut = -1;
  for (let i = state.entries.length - 1; i >= 0; i--) {
    if (isSegmentNode(state.entries[i]?.node)) {
      cut = i;
      break;
    }
  }
  if (cut <= 0) return;
  for (let i = cut - 1; i >= 0; i--) {
    const entry = state.entries[i];
    const row = entry?.node;
    if (!row || typeof row.className !== 'string' || !row.className.includes('chat-message')) continue;
    if (row.dataset?.placeholder === '1') {
      detach(row, state.items);
      state.entries.splice(i, 1);
      for (const id of entry.ids || []) state.seen.delete(id);
    } else {
      dropDeliveryMarks(row);
    }
  }
}

function dropEntry(state, node) {
  const index = state.entries.findIndex((entry) => entry.node === node);
  if (index >= 0) state.entries.splice(index, 1);
}

function placeEntryChronologically(state, entry, minIndex) {
  if (!entry || entry.timeMs == null) return false;
  const currentIdx = state.entries.indexOf(entry);
  if (currentIdx >= 0) state.entries.splice(currentIdx, 1);
  const start = Math.max(0, minIndex);
  let targetIdx = state.entries.length;
  for (let i = start; i < state.entries.length; i++) {
    const other = state.entries[i];
    if (other && other.timeMs != null && other.timeMs > entry.timeMs) {
      targetIdx = i;
      break;
    }
  }
  state.entries.splice(targetIdx, 0, entry);
  return targetIdx !== currentIdx;
}

function buildDisplayNodes(state) {
  const visible = state.entries.filter((entry) => !state.dialogueOnly || entry.kind === 'dialogue');
  const nodes = [];
  let lastMs = null;
  for (const entry of visible) {
    if (entry.timeMs != null && shouldInsertTimeDivider(lastMs, entry.timeMs)) {
      const sep = element(state.document, 'div', 'chat-time-sep', formatTimeDivider(new Date(entry.timeMs), state.lang));
      sep.setAttribute('role', 'separator');
      if (sep.dataset) sep.dataset.timeMs = String(entry.timeMs);
      nodes.push(sep);
    }
    nodes.push(entry.node);
    lastMs = entry.lastTimeMs ?? entry.timeMs ?? lastMs;
  }
  return nodes;
}

function syncTimeDividers(state) {
  if (!state?.items) return;
  const timed = state.entries.some(entry => entry.timeMs != null);
  if (!timed && !state.hasTimeDividers) return;
  state.hasTimeDividers = timed;
  const next = buildDisplayNodes(state);
  const current = [...(state.items.children || [])];
  if (current.length === next.length && current.every((node, idx) => {
    if (node === next[idx]) return true;
    return node?.className === 'chat-time-sep' && next[idx]?.className === 'chat-time-sep'
      && node.dataset?.timeMs === next[idx].dataset?.timeMs
      && node.textContent === next[idx].textContent;
  })) return;
  state.items.replaceChildren(...next);
}

function syncItems(el, state) {
  const top = el.scrollTop;
  state.items.replaceChildren(...buildDisplayNodes(state));
  if (state.follow) el.scrollTop = el.scrollHeight;
  else el.scrollTop = top;
  syncSessionFlag(el, state);
}

function paintReply(state, row, message) {
  const text = message.text || '';
  const delivery = deliveryText(text, message.files);
  row.replaceChildren();
  markdown(row, delivery.text, state.words, delivery);
  row.dataset.text = text;
}

function addMessages(state, messages, container, list = state.entries) {
  let count = 0;
  for (const message of messages || []) {
    if (!message?.id) continue;
    if (state.seen.has(message.id)) {
      const row = state.seen.get(message.id);
      if (list === state.entries && row && message.role === 'assistant' && message.type === 'text' &&
          row.dataset.text !== message.text) {
        paintReply(state, row, message);
        if (state.raw.has(message.id)) state.raw.set(message.id, message);
        count++;
      }
      continue;
    }
    state.seen.set(message.id, null);
    if (message.type === 'tool_call' || message.type === 'tool_result') {
      if (state.dialogueOnly && !state.retainDetails) continue;
      state.raw.set(message.id, message);
      const created = addTool(state, message, list);
      if (!state.dialogueOnly) {
        if (created) container.append(created.node);
        count++;
      }
      continue;
    }
    if (message.type === 'thinking') {
      if (state.dialogueOnly && !state.retainDetails) continue;
      state.raw.set(message.id, message);
      const created = addThinking(state, message, list);
      if (!state.dialogueOnly) {
        container.append(created.node);
        count++;
      }
      continue;
    }
    count++;
    if (!message.placeholder) state.raw.set(message.id, message);
    const notice = message.type === 'notice';
    const role = message.role === 'user' ? 'user' : 'assistant';
    const noticeKind = notice && typeof message.kind === 'string' ? message.kind : '';
    const noticeClass = noticeKind === 'segment' ? 'chat-notice chat-notice-segment'
      : noticeKind === 'history-missing' ? 'chat-notice chat-notice-missing' : 'chat-notice';
    const row = element(state.document, 'article', notice ? noticeClass : `chat-message chat-${role}`);
    row.dataset.messageId = message.id;
    if (noticeKind) row.dataset.noticeKind = noticeKind;
    if (notice && message.at != null && String(message.at).trim()) row.dataset.noticeAt = String(message.at);
    if (!notice && role === 'user') row.dataset.text = message.text || '';
    if (message.placeholder) row.dataset.placeholder = '1';
    if (notice) {
      paintNotice(state, row, message);
    } else if (role === 'user') {
      row.append(element(state.document, 'div', 'chat-bubble', stripPastedContent(message.text || '')));
      if (message.untracked) untrackedTag(state, row);
      else if (message.delivered) deliveredTag(state, row);
      else if (message.queued || message.placeholder) queuedTag(state, row);
    } else {
      paintReply(state, row, message);
      state.seen.set(message.id, row);
    }
    list.push({
      kind: 'dialogue',
      node: row,
      ids: [message.id],
      toolKeys: [],
      timeMs: notice ? null : parseTimeMs(message.time ?? message.at ?? message.ts),
      notice: notice ? { kind: noticeKind, text: message.text, at: message.at } : null,
    });
    container.append(row);
  }
  state.empty.hidden = state.seen.size > 0;
  return count;
}

function trimEntries(state) {
  const limit = state.follow ? MAX_ENTRIES : MAX_ENTRIES * 2;
  if (state.entries.length <= limit) return;
  while (state.entries.length > limit) {
    const old = state.entries.shift();
    if (!old) break;
    detach(old.node, state.items);
    for (const id of old.ids || []) {
      state.seen.delete(id);
      const message = state.raw.get(id);
      if (!message) continue;
      state.raw.delete(id);
      state.older.push(message);
    }
    for (const key of old.toolKeys || []) state.tools.delete(key);
  }
  if (state.older.length > MAX_OLDER) {
    state.older.splice(0, state.older.length - MAX_OLDER);
    state.before = null;
  }
}

/** Mount a transcript, then reuse its existing DOM on repeated renders. */
export function renderTranscript(el, messages, lang = 'zh') {
  appendMessages(el, messages, lang);
}

// The receipt belongs to one delivery, even when two messages have identical text.
const dismissalStates = new Map();

function rememberDismissal(identity, result) {
  dismissalStates.delete(identity);
  dismissalStates.set(identity, result);
  if (dismissalStates.size > 200) {
    for (const [key, value] of dismissalStates) {
      if (!value.busy) { dismissalStates.delete(key); break; }
    }
  }
}

function paintUntracked(tag, item, lang) {
  const {deliveryId: id, recipientKey: key} = item;
  const identity = JSON.stringify([key, id]);
  const t = text => window.Fleet.tr(text, lang);
  const refresh = () => {
    for (const el of window.FleetModules.all('[data-untracked-id]')) {
      if (el.dataset.untrackedId === identity) el.repaintUntracked?.();
    }
  };
  function render() {
    const current = dismissalStates.get(identity) || {};
    const retryable = window.MemberChat.canResendUntracked(item);
    const stamp = JSON.stringify([identity, lang, retryable, current]);
    if (tag.dataset.untrackedState === stamp) return;
    tag.dataset.untrackedState = stamp;
    tag.dataset.untrackedId = identity;
    tag.dataset.deliveryStatus = current.recalled ? 'recalled' : 'untracked';
    if (current.recalled) {
      tag.textContent = t('已撤回，没发出去');
      return;
    }
    const doc = tag.ownerDocument;
    if (current.status && current.status !== 'untracked') {
      tag.dataset.deliveryStatus = current.status;
      const label = ['deferred','submitting'].includes(current.status) ? window.MemberChat.deliveryNote('pending-local')
        : window.MemberChat.deliveryNote(current.status, true);
      const shown = label === '发送失败' && current.status !== 'failed' ? current.status : t(label);
      const message = element(doc, 'span', 'untracked-feedback', t(current.error) + ' ' + shown);
      message.setAttribute('role', 'status');
      tag.replaceChildren(message);
      return;
    }
    const actions = element(doc, 'span', 'untracked-actions');
    function action(label, explanation, disabled, perform) {
      const group = element(doc, 'span', 'untracked-choice');
      const button = element(doc, 'button', 'queue-now', t(label));
      button.type = 'button';
      button.disabled = disabled;
      button.addEventListener('click', event => { event.stopPropagation(); perform(); });
      group.append(button, element(doc, 'span', '', t(explanation)));
      actions.append(group);
    }
    action('重发', '话没送到，再发一次。', current.busy || !retryable, () => {
      if (!dismissalStates.get(identity)?.busy) window.MemberChat.resendUntracked(item);
      refresh();
    });
    const management = window.webkit?.messageHandlers?.boardRequest;
    action('不要了', '已在对方那边撤掉，或不需要这句话了。', current.busy || !management?.postMessage, async () => {
      if (!management?.postMessage || dismissalStates.get(identity)?.busy || dismissalStates.get(identity)?.recalled) return;
      rememberDismissal(identity, {busy:true});
      refresh();
      let next = {error:'未能确认结果，请刷新看板。'};
      try {
        const url = new URL('/api/delivery-dismiss', window.Fleet.state.boardUrl);
        const response = await window.BoardRequest.fetch(url.href, {method:'POST', body:JSON.stringify({id, key})});
        const result = await response.json();
        if ((response.status === 200 && result.id === id && result.status === 'recalled') ||
            (response.status === 409 && result.error === 'not_untracked' && result.status === 'recalled')) {
          next = {recalled:true};
        } else if (response.status === 409 && result.error === 'not_untracked') {
          next = {error:'投递状态已变化：'};
        } else if (response.status === 403) {
          next = {error:result.error === 'demo_read_only' ? '演示模式只读，不能更改投递状态。'
            : result.error === 'not_board_owner' ? '请在起看板的那个窗口操作。' : '没有本机管理权限。'};
        } else if (response.status === 404) next = {error:'找不到这位成员的投递记录。'};
        else if (response.status === 503) next = {error:'看板正忙，请稍后再点。'};
        else if (response.status === 400) next = {error:'投递号或成员不正确。'};
        if (next.error && typeof result.status === 'string' && /^[a-z][a-z_-]{0,40}$/.test(result.status)) {
          next.status = result.status;
        }
      } catch { /* Keep the row actionable after a transport error. */ }
      rememberDismissal(identity, next);
      refresh();
      window.Fleet.refreshBoard();
    });
    const feedback = element(doc, 'span', 'untracked-feedback');
    feedback.setAttribute('role', 'status');
    if (current.error) {
      feedback.textContent = t(current.error) + (current.status ? t(window.MemberChat.deliveryNote(current.status, true)) : '');
    }
    tag.replaceChildren(current.status ? '' : t('已不在排队，没核到送达'), actions, feedback);
  }
  tag.repaintUntracked = render;
  render();
}

function deliveryStillOpen(item) {
  if (['queued', 'written', 'unconfirmed'].includes(item?.deliveryStage)) return true;
  return ['pending-local', 'queued', 'queued-local', 'queued-wait', 'queue-failed', 'untracked', 'recalled'].includes(item?.deliveryStatus);
}

// 聊天室那句会原样出现在成员会话里，抬头是「【负责人·聊天室】」，末行带着这次的投递号。
// 按这个号配对。不按正文认：同文的直投（撤回、写入失败）必须照旧留在对话页。
function roomReplayId(text) {
  const raw = String(text || '');
  if (!raw.startsWith('【负责人·聊天室】\n')) return '';
  const lines = raw.split('\n');
  return ((lines[lines.length - 1] || '').match(/--re\s+(\S+)/) || [])[1] || '';
}

function roomEcho(item) {
  if (item?.room === true) return true;
  return String(item?.text || '').startsWith('【负责人·聊天室】\n');
}

/** 还在排队的话标成「排队中」；送到以后拿掉这几个字。对话记录里还没有的那句先补一行。 */
export function syncPending(el, pending, lang = 'zh', deliveries = [], paintDelivery, recipientKey) {
  const state = view(el, lang);
  const ordinary = new Map();
  const pendingCounts = new Map();
  const tracked = new Map();
  const staged = new Map();
  const known = new Set();
  const livePendingIds = new Set();
  const roomIds = new Set();
  for (const item of pending || []) {
    if (!item?.id) continue;
    if (roomEcho(item)) roomIds.add(String(item.id));
    else if (pendingTextKey(item.text)) livePendingIds.add(String(item.id));
  }
  const replayIds = new Set();
  for (const entry of state.entries) {
    const node = entry?.node;
    if (!node || node.dataset?.placeholder === '1') continue;
    const id = roomReplayId(node.dataset?.text || '');
    if (id) replayIds.add(id);
  }
  const echoed = (item) => {
    if (roomEcho(item)) return true;
    const id = String(item?.deliveryId || item?.id || '');
    return roomIds.has(id) || replayIds.has(id);
  };
  let lastSegIndex = -1;
  for (let i = state.entries.length - 1; i >= 0; i--) {
    if (isSegmentNode(state.entries[i]?.node)) { lastSegIndex = i; break; }
  }
  const minIndex = lastSegIndex + 1;
  const segNoticeMs = lastSegIndex >= 0 ? parseTimeMs(state.entries[lastSegIndex]?.notice?.at) : null;
  const segmentStartMs = segNoticeMs != null && state.recordCreatedMs != null
    ? Math.max(segNoticeMs, state.recordCreatedMs)
    : (segNoticeMs ?? state.recordCreatedMs ?? null);
  let earliestRealMs = null;
  for (let i = minIndex; i < state.entries.length; i++) {
    const entry = state.entries[i];
    if (!entry || entry.node?.dataset?.placeholder === '1' || entry.timeMs == null) continue;
    if (earliestRealMs == null || entry.timeMs < earliestRealMs) earliestRealMs = entry.timeMs;
  }
  const hasUnloadedEarlier = lastSegIndex < 0 && (Boolean(state.before) || state.older.length > 0);
  function shouldSkipHistoricalTracked(item) {
    const itemMs = parseTimeMs(item.at ?? item.time ?? item.ts);
    if (itemMs == null || livePendingIds.has(String(item.deliveryId))) return false;
    if (item.deliveryStatus === 'untracked' && dismissalStates.has(JSON.stringify([item.recipientKey, item.deliveryId]))) return false;
    if (segmentStartMs != null && itemMs < segmentStartMs - 2000) return true;
    return (lastSegIndex >= 0 || hasUnloadedEarlier) && earliestRealMs != null && itemMs < earliestRealMs - 2000;
  }
  for (const item of deliveries) {
    if (!item?.deliveryId || echoed(item) || shouldSkipHistoricalTracked(item)) continue;
    known.add(item.deliveryId);
    if (item.deliveryStage) staged.set(item.deliveryId, item);
    if (deliveryStillOpen(item)) tracked.set(item.deliveryId, item);
  }
  function overrideQueueStatus(id, row, deliveryStatus) {
    const { deliveryStage, deliveryEvidence, deliveryQueue, ...rest } = row;
    staged.delete(id);
    tracked.set(id, { ...rest, deliveryStatus });
  }
  for (const item of pending || []) {
    if (roomEcho(item)) continue;
    const text = String(item?.text || '');
    const key = pendingTextKey(text);
    if (!key || !item.id) continue;
    if (recipientKey && item.status === 'untracked' &&
        (!known.has(item.id) || ['pending-local','queued','queued-wait','untracked'].includes(tracked.get(item.id)?.deliveryStatus))) {
      const prev = tracked.get(item.id);
      overrideQueueStatus(item.id, { ...prev, deliveryId: item.id, recipientKey, text, originalText: text }, 'untracked');
      continue;
    }
    if (known.has(item.id)) {
      const row = tracked.get(item.id);
      if (row && item.status === 'failed') overrideQueueStatus(item.id, row, 'queue-failed');
      continue;
    }
    if (item.status === 'failed') {
      tracked.set(item.id, { deliveryId: item.id, recipientKey, text, originalText: text, deliveryStatus: 'queue-failed' });
      continue;
    }
    ordinary.set(String(item.id), { text, key, at: item.at, untracked: item.status === 'untracked' });
  }
  for (const { key } of ordinary.values()) pendingCounts.set(key, (pendingCounts.get(key) || 0) + 1);
  // 已送达只参与直投脚注的唯一性判断，不挤占普通排队的名额。
  const deliveredCounts = new Map();
  const stageKeys = new Map();
  for (const [id, item] of staged) {
    const key = pendingTextKey(item.text);
    if (!key) continue;
    const counts = item.deliveryStage === 'delivered' ? deliveredCounts : pendingCounts;
    counts.set(key, (counts.get(key) || 0) + 1);
    if (item.deliveryStage !== 'queued') stageKeys.set(id, key);
  }
  const rows = messageRows(state);
  const native = new Map();
  const latestInput = new Map();
  const placeholders = new Set();
  for (const row of rows) {
    if (row.dataset.placeholder) { placeholders.add(row.dataset.messageId); continue; }
    if (!row.className.split(' ').includes('chat-user')) continue;
    const key = pendingTextKey(row.dataset.text);
    if (!pendingCounts.has(key) && !deliveredCounts.has(key)) continue;
    native.set(key, native.has(key) ? null : row);
    const message = state.raw.get(row.dataset.messageId);
    const inputMs = parseTimeMs(message?.time ?? message?.at ?? message?.ts);
    latestInput.set(key, Math.max(latestInput.get(key) || 0, inputMs || 0));
  }
  const attached = new Map();
  for (const [id, item] of ordinary) {
    const row = native.get(item.key);
    if (!row || pendingCounts.get(item.key) !== 1) continue;
    attached.set(row, item);
    ordinary.delete(id);
  }
  const nativeStages = new Map();
  for (const [id, key] of stageKeys) {
    const item = staged.get(id);
    const sentMs = parseTimeMs(item.at ?? item.time ?? item.ts);
    const inputMs = latestInput.get(key);
    const earlier = inputMs > 0 && sentMs != null && inputMs < sentMs - 2000;
    // 送达先于落盘时只留已有占位。同文多行不能认领，但有一行时间相符就要撤占位。
    if (item.deliveryStage === 'delivered' && placeholders.has(id) && (!native.has(key) || earlier)) {
      tracked.set(id, item);
    }
    const row = native.get(key);
    const count = (pendingCounts.get(key) || 0) + (deliveredCounts.get(key) || 0);
    if (!row || count !== 1 || tagNamed(state, row, 'chat-delivered')) continue;
    if (earlier || (inputMs > 0 && sentMs == null)) continue;
    nativeStages.set(row, item);
    // 原生行接过脚注后，下面照常清掉同号占位。原生行本身始终由会话记录管理。
    tracked.delete(id);
    staged.delete(id);
  }

  let reordered = false;
  let timeChanged = false;
  for (const row of rows) {
    const id = row.dataset.messageId;
    if (nativeStages.has(row)) {
      paintTracked(row, nativeStages.get(row));
      continue;
    }
    if (!row.dataset.placeholder && row.dataset.deliveryId) {
      delete row.dataset.deliveryId;
      dropClass(state, row, 'delivery-tag');
    }
    if (row.dataset.placeholder && (row.dataset.deliveryId || tracked.has(id))) {
      const item = tracked.get(id);
      const itemMs = item ? parseTimeMs(item.at ?? item.time ?? item.ts) : null;
      if (item) {
        paintTracked(row, item);
        const entry = state.entries.find((e) => e.node === row);
        if (entry && itemMs != null) {
          if (entry.timeMs == null) { entry.timeMs = itemMs; timeChanged = true; }
          if (placeEntryChronologically(state, entry, minIndex)) reordered = true;
        }
        tracked.delete(id);
      } else {
        detach(row, state.items);
        dropEntry(state, row);
        state.seen.delete(id);
        timeChanged = true;
      }
      continue;
    }
    const placeholder = row.dataset.placeholder === '1';
    const item = placeholder ? ordinary.get(id) : attached.get(row);
    if (placeholder) {
      if (!item) {
        detach(row, state.items);
        dropEntry(state, row);
        state.seen.delete(id);
        timeChanged = true;
        continue;
      }
      ordinary.delete(id);
      const entry = state.entries.find(e => e.node === row);
      const timeMs = parseTimeMs(item.at);
      if (entry && timeMs != null && entry.timeMs !== timeMs) {
        entry.timeMs = timeMs;
        timeChanged = true;
        if (placeEntryChronologically(state, entry, minIndex)) reordered = true;
      }
    }
    if (item && !item.untracked) {
      dropUntracked(state, row);
      queuedTag(state, row);
    } else if (item?.untracked) {
      dropQueued(state, row);
      untrackedTag(state, row);
    } else {
      dropQueued(state, row);
      dropUntracked(state, row);
    }
  }
  function paintTracked(row, item) {
    row.dataset.deliveryId = item.deliveryId;
    dropQueued(state, row);
    dropUntracked(state, row);
    if (!recipientKey || !paintDelivery) {
      dropClass(state, row, 'delivery-tag');
      return;
    }
    let tag = tagNamed(state, row, 'delivery-tag');
    if (!tag) {
      tag = element(state.document, 'span', 'delivery-tag');
      row.append(tag);
    }
    if (item.deliveryStatus === 'untracked') {
      paintUntracked(tag, item, lang);
    } else {
      dismissalStates.delete(JSON.stringify([item.recipientKey, item.deliveryId]));
      delete tag.dataset.untrackedState;
      delete tag.dataset.untrackedId;
      delete tag.repaintUntracked;
      paintDelivery(tag, item, lang);
    }
  }

  function addPlaceholder(id, text, at, untracked = false) {
    addMessages(state, [{ id, role: 'user', type: 'text', text, at, untracked, placeholder: true }], state.items);
    const entry = state.entries.at(-1);
    if (entry.timeMs != null) {
      timeChanged = true;
      if (placeEntryChronologically(state, entry, minIndex)) reordered = true;
    }
    return entry.node;
  }

  for (const item of tracked.values()) {
    if (state.seen.has(item.deliveryId)) continue;
    const itemTime = item.at ?? item.time ?? item.ts;
    paintTracked(addPlaceholder(item.deliveryId, item.text, itemTime), item);
  }
  for (const [id, item] of ordinary) {
    if (!state.seen.has(id)) addPlaceholder(id, item.text, item.at, item.untracked);
  }
  if (reordered) syncItems(el, state);
  else if (timeChanged) syncTimeDividers(state);
  state.empty.hidden = state.seen.size > 0;
}

export function appendMessages(el, messages, lang = 'zh') {
  const state = view(el, lang);
  const top = el.scrollTop;
  const added = addMessages(state, messages, state.items);
  clearOldSegmentPending(state);
  trimEntries(state);
  if (!added) return;
  syncTimeDividers(state);
  if (state.follow) el.scrollTop = el.scrollHeight;
  else {
    state.jump.hidden = false;
    el.scrollTop = top;
  }
  syncSessionFlag(el, state);
}

/** Set the optional history loader, display detail mode and the cursor returned by the latest tail page. */
export function configureTranscript(el, { before, older, recordCreated, loadBefore, reason, dialogueOnly, retainDetails, limit, latest } = {}, lang = 'zh') {
  const state = view(el, lang);
  if (retainDetails !== undefined) state.retainDetails = retainDetails;
  if (limit !== undefined) state.limit = limit;
  if (latest !== undefined) state.latest = latest;
  if (before !== undefined) state.before = before;
  if (older !== undefined) state.older = Array.isArray(older) ? older.slice() : [];
  if (recordCreated !== undefined) state.recordCreatedMs = parseTimeMs(recordCreated);
  if (loadBefore !== undefined) state.loadBefore = loadBefore;
  if (reason !== undefined) {
    state.reason = reason;
    state.empty.textContent = reason || state.words.empty;
  }
  if (dialogueOnly !== undefined) {
    const next = Boolean(dialogueOnly);
    if (state.dialogueOnly !== next) {
      state.dialogueOnly = next;
      syncItems(el, state);
    }
  }
  syncTicker(el, state);
}

async function earlier(el, state) {
  const local = state.older.length > 0;
  if (state.loading || (!local && (!state.before || !state.loadBefore))) return;
  const cursor = state.before;
  state.loading = true;
  try {
    const page = local ? { messages: state.older.splice(-OLDER_PAGE) } : await state.loadBefore(cursor);
    if (state.before !== cursor || state.disposed) return;
    // A long manual scroll can page back indefinitely without retaining every DOM row.
    if (state.limit && state.seen.size + page.messages.length > state.limit) {
      state.entries.length = 0;
      state.seen.clear();
      state.tools.clear();
      state.raw.clear();
      state.items.replaceChildren();
      state.historyWindow = true;
      state.jump.hidden = false;
    }
    const start = el.scrollTop;
    const height = el.scrollHeight;
    const batch = [];
    const fragment = state.document.createDocumentFragment();
    addMessages(state, page.messages, fragment, batch);
    if (batch.length) state.entries.unshift(...batch);
    if (state.entries.some((entry) => entry.timeMs != null)) {
      syncTimeDividers(state);
    } else {
      state.items.prepend(fragment);
    }
    clearOldSegmentPending(state);
    if (!local) state.before = (page.before && page.before !== cursor) ? page.before : null;
    state.history.hidden = true;
    const prevTop = el.scrollTop;
    el.scrollTop = start + el.scrollHeight - height;
    state.suppressEarlierAt = (el.scrollTop !== prevTop && el.scrollTop <= 20) ? el.scrollTop : null;
    syncSessionFlag(el, state);
  } catch {
    state.history.textContent = state.words.historyError;
    state.history.hidden = false;
  } finally {
    state.loading = false;
  }
}

/** The working line: "✽ Working… (6m 40s · ↓ 12.0k tokens)". since is epoch seconds; now is epoch milliseconds. */
export function activityLine(words, { verb, action: actionKey, since, tokens } = {}, now = Date.now()) {
  const facts = [];
  if (typeof since === 'number' && Number.isFinite(since)) {
    const seconds = Math.max(0, Math.floor(now / 1000 - since));
    facts.push(words.elapsed(Math.floor(seconds / 60), seconds % 60));
  }
  if (typeof tokens === 'number' && tokens > 0) facts.push(words.tokens(tokens));
  const lang = words === strings.en || words?.working === 'Working' ? 'en' : 'zh';
  const translated = localizeVerb(verb, actionKey, lang);
  const action = String(translated || words.working).replace(/\u2026+$/, '');
  return `${action}…${facts.length ? ` (${facts.join(' · ')})` : ''}`;
}

function paintActivity(el, state) {
  const line = state.activity ? activityLine(state.words, state.activity) : '';
  const cut = line.indexOf('…');
  const verb = cut >= 0 ? line.slice(0, cut + 1) : line;
  const facts = cut >= 0 ? line.slice(cut + 1) : '';
  if (!state.verbEl) {
    state.verbEl = element(state.document, 'span', 'verb');
    state.factEl = element(state.document, 'span', 'facts');
    state.pendingText.replaceChildren(state.verbEl, state.factEl);
  }
  if (state.verbEl.textContent !== verb) state.verbEl.textContent = verb;
  if (state.factEl.textContent !== facts) state.factEl.textContent = facts;
  if (state.pending.hidden === !state.activity) return;
  state.pending.hidden = !state.activity;
  if (state.follow) el.scrollTop = el.scrollHeight;
}

function syncTicker(el, state) {
  const busy = Boolean(state.activity);
  const timers = state.document.defaultView;
  if (state.ticker && (!busy || state.timerWin !== timers)) {
    state.timerWin?.clearInterval?.(state.ticker);
    state.ticker = 0;
    state.timerWin = null;
  }
  if (busy && !state.ticker && typeof timers?.setInterval === 'function') {
    state.timerWin = timers;
    state.ticker = timers.setInterval(() => {
      if (!el.isConnected) {
        timers.clearInterval(state.ticker);
        state.ticker = 0;
        state.timerWin = null;
        return;
      }
      paintActivity(el, state);
    }, 1000);
  }
}

/**
 * Show or clear the working line. activity (from /api/transcript) carries since and tokens;
 * without it, the board's working state and the matching /api/usage row decide.
 */
export function setTranscriptActivity(el, { member, working, usage, activity } = {}, lang = 'zh') {
  const state = view(el, lang);
  if (!state.pendingText) {
    const glyph = element(state.document, 'span', 'chat-working-glyph', '✽');
    glyph.setAttribute('aria-hidden', 'true');
    state.pendingText = element(state.document, 'span', 'chat-working-text');
    state.pending.replaceChildren(glyph, state.pendingText);
  }
  const agent = usage?.tokens?.live?.find(row => row.member === member);
  const busy = activity ? Boolean(activity.working) : Boolean(working);
  const actionVerb = activity?.action && state.words.actions?.[activity.action];
  const verb = agent?.verb || actionVerb || activity?.verb;
  const wasBusy = Boolean(state.activity);
  state.activity = busy ? { verb, action: agent?.action || activity?.action, since: activity?.since, tokens: activity?.tokens } : null;
  syncTicker(el, state);
  paintActivity(el, state);
  if (wasBusy && !busy) syncSessionFlag(el, state);
}

function pauseTranscript(el) {
  const state = views.get(el);
  if (!state?.ticker) return;
  state.timerWin.clearInterval(state.ticker);
  state.timerWin = null;
  state.ticker = 0;
}

if (typeof window !== 'undefined') {
  window.FleetChat = {
    MAX_ENTRIES, TIME_DIVIDER_GAP_MS, parseTimeMs, shouldInsertTimeDivider, formatTimeDivider,
    disposeTranscript, pauseTranscript, paintUntracked,
    recordCount: el => views.get(el)?.seen.size || 0,
    viewingHistory: el => Boolean(views.get(el)?.historyWindow),
    renderTranscript, appendMessages, configureTranscript, setTranscriptActivity, activityLine, syncPending,
    extractReplySummary, normalizeSessionFlagSide, setSessionFlagSide,
  };
}

export { paintUntracked };
