'use strict';

(function (root) {
  // 开着的人照旧每秒。干活的几秒一次，闲着的十几二十秒一次。窗口藏起来再放慢。
  const PACE_MS = {
    open: 1000,
    working: 4000,
    idle: 18000,
    coveredOpen: 8000,
    coveredWorking: 20000,
    coveredIdle: 45000,
  };
  const BATCH = 32;
  const KEEP = 240;
  const RECENT = 80;
  // Messages trimmed past KEEP stay here so a rebuilt view can scroll back through them; past this the
  // oldest go and paging stops there, because the board never issued a cursor for a trimmed message.
  const OLDER = KEEP * 4;

  function isSegmentNotice(message) {
    return Boolean(message && message.type === 'notice' && message.kind === 'segment');
  }

  // older and messages read oldest first; before points just above older (or above messages when older is empty).
  function keep(row, list) {
    const cut = Math.max(0, list.length - KEEP);
    row.messages = list.slice(cut);
    if (!cut) return;
    row.older = row.older.concat(list.slice(0, cut));
    if (row.older.length > OLDER) {
      row.older = row.older.slice(-OLDER);
      row.before = null;
    }
  }

  function paceMs(role, covered) {
    if (covered) {
      if (role === 'open') return PACE_MS.coveredOpen;
      if (role === 'working') return PACE_MS.coveredWorking;
      return PACE_MS.coveredIdle;
    }
    if (role === 'open') return PACE_MS.open;
    if (role === 'working') return PACE_MS.working;
    return PACE_MS.idle;
  }

  function roleOf(member, openKey) {
    if (member && member.key && member.key === openKey) return 'open';
    if (member && member.working) return 'working';
    return 'idle';
  }

  function batchUrl(boardUrl, items, viewing) {
    const raw = String(boardUrl || '');
    if (!raw.endsWith('/api/board') || !items || !items.length) return '';
    let url;
    try {
      url = new URL('/api/transcripts', raw.replace(/\/api\/board$/, '/'));
    } catch (_) {
      return '';
    }
    if (url.protocol !== 'http:' || (url.hostname !== '127.0.0.1' && url.hostname !== 'localhost')) return '';
    const body = [];
    for (const item of items) {
      if (!item || !item.member) continue;
      const row = { member: item.member, limit: item.limit || RECENT };
      if (item.after) row.after = item.after;
      body.push(row);
    }
    if (!body.length) return '';
    if (viewing && body.some(row => row.member === viewing)) url.searchParams.set('viewing', viewing);
    url.searchParams.set('batch', JSON.stringify(body));
    return url.toString();
  }

  function createStore(now) {
    const clock = now || (() => Date.now());
    const slots = new Map();

    function slot(key) {
      let row = slots.get(key);
      if (!row) {
        row = {
          messages: [], older: [], after: '', before: null, pending: [], reason: '',
          activity: null, context: null, settings: null, recordCreated: null, pulledAt: 0, ready: false,
        };
        slots.set(key, row);
      }
      return row;
    }

    function selectDue(members, openKey, covered) {
      const t = clock();
      const due = [];
      for (const member of members || []) {
        if (!member || !member.key) continue;
        const role = roleOf(member, openKey);
        const row = slots.get(member.key);
        const pulled = row ? row.pulledAt : 0;
        if (t - pulled >= paceMs(role, covered)) {
          due.push({
            member: member.key,
            after: row && row.after ? row.after : '',
            role,
            limit: RECENT,
          });
        }
      }
      due.sort((a, b) => Number(b.role === 'open') - Number(a.role === 'open')
        || Number(b.role === 'working') - Number(a.role === 'working'));
      return due.slice(0, BATCH);
    }

    function nextDelay(members, openKey, covered) {
      const t = clock();
      let wait = null;
      for (const member of members || []) {
        if (!member || !member.key) continue;
        const row = slots.get(member.key);
        const pulled = row ? row.pulledAt : 0;
        const remain = paceMs(roleOf(member, openKey), covered) - (t - pulled);
        if (wait === null || remain < wait) wait = remain;
      }
      if (wait === null) return covered ? PACE_MS.coveredIdle : PACE_MS.working;
      return wait > 0 ? wait : 0;
    }

    function touch(items) {
      const t = clock();
      for (const item of items || []) {
        if (item && item.member) slot(item.member).pulledAt = t;
      }
    }

    function absorb(key, page, requestedAfter) {
      const row = slot(key);
      const messages = (page && Array.isArray(page.messages)) ? page.messages : [];
      const switched = Boolean(page && page.switched);
      // A normal handoff starts with a segment divider and continues below the old session; the old
      // messages and the old before cursor stay. A switch without one (ambiguous record) replaces both.
      const replace = (switched && !messages.some(isSegmentNotice)) || !requestedAfter;
      if (!replace && requestedAfter !== row.after) return { stale: true, replace: false, row };
      if (replace) {
        row.older = [];
        row.before = page?.before || null;
        row.recordCreated = null;
        keep(row, messages);
      } else if (messages.length) {
        const positions = new Map(row.messages.map((message, index) => [message?.id, index]));
        let merged = row.messages;
        for (const message of messages) {
          if (!message?.id) continue;
          const index = positions.get(message.id);
          if (index !== undefined) {
            const old = merged[index];
            if (message.role !== 'assistant' || message.type !== 'text' ||
                old.role !== message.role || old.type !== message.type || old.text === message.text) continue;
          }
          if (merged === row.messages) merged = row.messages.slice();
          if (index === undefined) {
            positions.set(message.id, merged.length);
            merged.push(message);
          } else {
            merged[index] = message;
          }
        }
        if (merged !== row.messages) keep(row, merged);
      }
      if (switched) row.after = '';
      if (page && page.after) row.after = String(page.after);
      row.pending = page && Array.isArray(page.pending) ? page.pending : [];
      row.reason = row.messages.length ? '' : (page?.reason?.trim() || '会话尚无可显示的消息');
      row.activity = (page && page.activity && typeof page.activity === 'object') ? page.activity : null;
      row.context = (page && page.context && typeof page.context === 'object') ? page.context : null;
      if (page && page.settings && typeof page.settings === 'object') row.settings = page.settings;
      if (page && typeof page.record_created === 'number' && page.record_created > 0) row.recordCreated = page.record_created;
      row.pulledAt = clock();
      row.ready = true;
      return { stale: false, replace, row };
    }

    function rememberEarlier(key, page, cursor) {
      const row = slots.get(key);
      if (!row || !page || cursor !== row.before) return row;
      const incoming = Array.isArray(page.messages) ? page.messages : [];
      const seen = new Set(row.older.concat(row.messages).map((message) => message && message.id).filter(Boolean));
      const older = [];
      for (const message of incoming) {
        if (!message || !message.id || seen.has(message.id)) continue;
        seen.add(message.id);
        older.push(message);
      }
      const merged = older.concat(row.older, row.messages);
      // Full: the view already shows this page; the cache keeps its own cursor rather than drop messages.
      if (merged.length - KEEP > OLDER) return row;
      row.older = [];
      keep(row, merged);
      row.before = page.before && page.before !== cursor ? page.before : null;
      return row;
    }

    function rewind(key, after) {
      const row = slots.get(key);
      if (!row) return;
      row.after = after || '';
    }

    function apply(requested, payload) {
      const members = payload && payload.members;
      const applied = [];
      if (!members || typeof members !== 'object') return applied;
      for (const item of requested || []) {
        const page = members[item.member];
        if (!page || typeof page !== 'object') continue;
        const outcome = absorb(item.member, page, item.after || '');
        applied.push({ key: item.member, page, outcome });
      }
      return applied;
    }

    function asPage(key) {
      const row = slots.get(key);
      if (!row || !row.ready) return null;
      return {
        messages: row.messages.slice(),
        older: row.older.slice(),
        after: row.after,
        before: row.before,
        pending: row.pending || [],
        reason: row.reason,
        activity: row.activity,
        context: row.context,
        settings: row.settings,
        ...(row.recordCreated ? { record_created: row.recordCreated } : {}),
        switched: false,
      };
    }

    function messagesOf(key) {
      const row = slots.get(key);
      return (row && row.ready) ? row.messages : null;
    }

    function retain(keys) {
      const keep = keys instanceof Set ? keys : new Set(keys || []);
      for (const key of slots.keys()) {
        if (!keep.has(key)) slots.delete(key);
      }
    }

    function openFromCache(session, key, name) {
      const opened = session.open(key, name);
      const page = asPage(key);
      if (!page) return { opened, page: null, result: null };
      const result = session.accept(page, opened.generation, true);
      return { opened, page, result };
    }

    return {
      selectDue, nextDelay, touch, absorb, rememberEarlier, apply, rewind, asPage, messagesOf, retain, openFromCache, slot,
    };
  }

  function createPuller(options) {
    const store = options.store;
    let timer = 0;
    let inflight = false;
    let stopped = false;

    function arm(delay) {
      if (stopped) return;
      if (timer) clearTimeout(timer);
      const wait = delay > 0 ? delay : 0;
      timer = setTimeout(run, wait);
    }

    function run() {
      timer = 0;
      if (stopped) return;
      if (inflight) {
        arm(200);
        return;
      }
      const members = options.roster ? options.roster() : [];
      const openKey = options.openKey ? options.openKey() : '';
      const covered = options.covered ? Boolean(options.covered()) : false;
      const due = store.selectDue(members, openKey, covered);
      const url = options.batchUrl ? options.batchUrl(due, covered ? null : openKey) : '';
      function failed(items, reason) {
        store.touch(items);
        for (const item of items) {
          const row = store.slot(item.member);
          if (row.messages.length || row.pending.length || (item.after || '') !== row.after) continue;
          row.reason = reason;
          row.ready = true;
          options.onApplied?.([{key: item.member, page: store.asPage(item.member), outcome: {stale: false}}]);
        }
      }
      if (!due.length || !url) {
        if (due.length) failed(due, '无法连接本机看板');
        arm(store.nextDelay(members, openKey, covered));
        return;
      }
      inflight = true;
      Promise.resolve()
        .then(() => options.ask(url))
        .then((payload) => {
          for (const item of due) {
            if (!Array.isArray(payload?.members?.[item.member]?.messages)) {
              failed([item], payload?.reason || '看板未返回这位成员的聊天记录');
              continue;
            }
            const previous = store.slot(item.member).after;
            const applied = store.apply([item], payload);
            try {
              if (options.onApplied) options.onApplied(applied);
            } catch (error) {
              store.rewind(item.member, previous);
              console.error('实时记录没画上', error);
            }
          }
        })
        .catch(error => failed(due, error.message === 'timeout' ? '读取聊天记录超时，稍后会重试' : '聊天记录读取失败，稍后会重试'))
        .finally(() => {
          inflight = false;
          if (stopped) return;
          const again = options.roster ? options.roster() : [];
          const who = options.openKey ? options.openKey() : '';
          const hide = options.covered ? Boolean(options.covered()) : false;
          arm(store.nextDelay(again, who, hide));
        });
    }

    return {
      start() {
        stopped = false;
        arm(0);
      },
      kick() { arm(0); },
      stop() {
        stopped = true;
        if (timer) clearTimeout(timer);
        timer = 0;
      },
      get inflight() { return inflight; },
    };
  }

  const api = {
    PACE_MS, BATCH, KEEP, RECENT, paceMs, batchUrl, createStore, createPuller,
  };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  if (root) root.MemberLive = api;
})(typeof window !== 'undefined' ? window : null);
