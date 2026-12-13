'use strict';

(function (root) {
  const REASONS = {
    '演示模式没有本地会话记录': 'Demo mode has no local session record',
    '读取聊天记录超时，稍后会重试': 'Reading the chat timed out. Retrying shortly.',
    '聊天记录读取失败，稍后会重试': 'Could not read the chat. Retrying shortly.',
    '看板未返回这位成员的聊天记录': 'The board returned no chat record for this person.',
    '无法连接本机看板': 'Cannot connect to the local board.',
    '无法唯一核对这位成员登记的终端窗口': 'Could not identify the registered terminal window.',
    '没有可核对的终端登记。请在 Starfix 开的窗口或已登记的 iTerm2 标签中使用 Codex': 'No terminal binding was found. Use Codex in a Starfix window or a registered iTerm2 tab.',
    '有多个 Codex 进程可能使用这份聊天记录，无法确认属于这位成员': 'Several Codex processes could own this chat.',
    '找到多份可能的 Codex 聊天记录，无法确认哪份属于这位成员': 'Several Codex chats match this person.',
    'Codex 进程的工作目录与成员登记不一致': 'The Codex working directory differs from the registered one.',
    '读不到 Codex 进程的工作目录，无法核对聊天记录': 'Cannot verify the working directory of the Codex process.',
    '读不到 Codex 进程的启动时间，无法核对聊天记录': 'Cannot verify when the Codex process started.',
    '没有在登记的窗口找到正在运行的 Codex CLI': 'No running Codex CLI was found in the registered window.',
    'Codex 会话目录里没有找到与这位成员匹配的聊天记录': 'No matching chat was found in the Codex sessions folder.',
    '成员未登记': 'This person is not registered',
    '成员清单不可读': 'The member list cannot be read',
    '暂不支持这种会话记录格式': 'This session record format is not supported yet',
    '没有找到成员的会话记录': 'No session record was found for this person',
    '成员的会话记录暂时不可读': 'This person\'s session record cannot be read right now',
    '会话尚无可显示的消息': 'Nothing to show in this session yet',
  };

  // 只认这几句现成的按键提示。对不上就当普通消息，不推测。
  const PROMPTS = [
    /do you trust the files in this folder/i,
    /yes, i trust this folder/i,
    /do you trust the contents of (?:this|the) directory/i,
    /press (?:enter|return|any key) to (?:log ?in|continue|confirm)/i,
    /\bdo you want to (?:allow|proceed)\b/i,
  ];

  const LEAK = /tmux|iterm|transcript/i;
  const WRAPPER_HINT = /<\/?(?:pasted_content|timestamp|user_query)(?:\s|>)/i;
  const TIMESTAMP_TAG = /<timestamp(?:\s[^>]*)?>[\s\S]*?<\/timestamp(?:\s[^>]*)?>/gi;
  const USER_QUERY_TAG = /<user_query(?:\s[^>]*)?>([\s\S]*?)<\/user_query(?:\s[^>]*)?>/gi;
  const PASTED_TAG = /<pasted_content(?:\s[^>]*)?>([\s\S]*?)<\/pasted_content(?:\s[^>]*)?>/gi;
  const STRAY_WRAPPER_TAG = /<\/?(?:pasted_content|timestamp|user_query)(?:\s[^>]*)?>/gi;
  const trimOuterBlankLines = (s) => s.replace(/^(?:[ \t]*\r?\n)+/, '').replace(/(?:\r?\n[ \t]*)+$/, '');

  // Claude 记录粘贴的长文时会包 <pasted_content id="…">…</pasted_content id="…"> 且顶上空两行，
  // Cursor 会包 <timestamp>…</timestamp> 与 <user_query>…</user_query>；
  // 展示层只剥掉这几类工具包装标记与首尾空行，不动普通消息。
  function stripPastedContent(text) {
    const raw = typeof text === 'string' ? text : '';
    if (!WRAPPER_HINT.test(raw)) return raw;
    const unwrapped = raw
      .replace(TIMESTAMP_TAG, '')
      .replace(USER_QUERY_TAG, (_, body) => trimOuterBlankLines(body))
      .replace(PASTED_TAG, (_, body) => trimOuterBlankLines(body))
      .replace(STRAY_WRAPPER_TAG, '');
    return trimOuterBlankLines(unwrapped);
  }

  function needsKeypress(messages) {
    const list = Array.isArray(messages) ? messages : [];
    let last = '';
    for (const message of list) {
      if (message && message.type === 'text' && typeof message.text === 'string' && message.text.trim()) {
        last = message.text.trim();
      }
    }
    if (!last || last.length > 280) return false;
    return PROMPTS.some((pattern) => pattern.test(last));
  }

  function accepted(status) {
    return ['delivered', 'pending-local', 'queued', 'queued-local', 'queued-wait', 'desktop-queued', 'desktop-delivered', 'untracked', 'answer-saved'].includes(status);
  }

  function deliveryNote(status, tracked = false) {
    if (tracked && ['queued', 'queued-wait'].includes(status)) return '已进对方排队';
    switch (status) {
      case 'pending-local': return '对方正忙，等它空下来自动送';
      case 'queue-failed': return '没送到，点重发';
      case 'sending': return '发送中…';
      case 'desktop-queued': return '已排队，这轮做完再给他';
      case 'desktop-delivered': return '已送到会话';
      case 'desktop-readonly': return 'Cursor 桌面版只能看，不能从 Starfix 开对话或发话（会抢前台）';
      case 'desktop-failed': return '送不进';
      case 'delivered': return '已送达';
      case 'draft-present': return '没送到，对方框里有没发出的字';
      case 'slash-rejected': return '对方不认这个斜杠命令，没发出去';
      case 'queued-local': return '排队中';
      case 'queued': return '已排队，对方这一步做完就看到';
      case 'untracked': return '已不在排队，没核到送达';
      case 'queued-wait': return '这家不支持插话，做完这一步才看到';
      case 'session-gone': return '对方已经退出（会话不在了）';
      case 'session-mismatch': return '清单里的窗口号对不上，找不到会话';
      case 'cursor-turn': return '对方这一轮还没跑完，跑完才读得到';
      case 'recalled': return '已撤回，没发出去';
      case 'target-state-unknown': return '看不出对方现在的状态，没敢发';
      case 'target-interactive': return '对方正在确认或选择，未发送';
      case 'busy': return '没送到，对方正忙，可以再点一次发送';
      case 'folded-draft': return '对方框里有折叠的粘贴内容，无法确认是谁留下的，已保留原样';
      case 'paste-not-verified': return '没送到，无法在对方输入框里核对完整原文';
      case 'message-too-large': return '没送到，正文超过本机终端可接收的长度，请分段发送';
      case 'unconfirmed': return '暂未确认送达，请先查看对话再重发';
      case 'answer-saved': return '未找到直属舰长，答复仅保存在 Fleet';
      case 'answer-save-failed': return '没答上，请再试';
      default: return '发送失败';
    }
  }

  // 账里有 stage 才走四档。没有 stage 的老行仍用 deliveryNote，一字不改。
  function stageNote(stage, evidence, queue, canWithdraw = true) {
    const word = { queued: '排队', written: '已写入', delivered: '已送达', unconfirmed: '未确认' }[stage];
    if (!word) return '';
    let text = word;
    if (evidence === 'screen') text += '（读屏）';
    if (stage === 'queued' && queue === 'deferred') {
      text += ' 这句话还在你这台电脑上排着，没打进对方窗口；对方一空下来会自动送';
      if (canWithdraw) text += '，也可以撤回';
    } else if (stage === 'queued' && queue === 'cli') {
      text += ' 已排队，对方这一步做完就看到';
    } else if (stage === 'unconfirmed') {
      text += '，请先查看对话再重发';
    }
    return text;
  }

  let transcriptRetries;
  function mayResend(item) {
    return item.originalText?.trim() && root?.webkit?.messageHandlers?.fleet?.postMessage &&
      root.Fleet?.state.members?.some(member => member.key === item.recipientKey && member.backend !== 'cursor-desktop');
  }

  function createRetryActions(send, storage) {
    const storeKey = 'fleet.resent-deliveries.v1';
    const limit = 200;
    const claimed = new Map();
    let lastStored = null;
    function remember(pair) {
      claimed.set(JSON.stringify(pair), pair);
      if (claimed.size > limit) claimed.delete(claimed.keys().next().value);
    }
    function read() {
      try {
        const raw = storage?.()?.getItem(storeKey);
        if (!raw || raw === lastStored) return;
        lastStored = raw;
        const pairs = JSON.parse(raw);
        if (!Array.isArray(pairs)) return;
        for (const pair of pairs.slice(-limit)) {
          if (Array.isArray(pair) && pair.length === 2 && pair.every(part => typeof part === 'string' && part)) remember(pair);
        }
      } catch (_) { /* The current page still remembers its claims. */ }
    }
    read();
    const used = item => claimed.has(JSON.stringify([item.recipientKey, item.deliveryId]));
    const actions = {
      used,
      run(item) {
        if (!item.recipientKey || !item.deliveryId || used(item)) return false;
        if (item.deliveryStatus !== 'queue-failed' && !(item.deliveryStatus === 'untracked' && mayResend(item))) return false;
        read();
        if (used(item)) return false;
        remember([item.recipientKey, item.deliveryId]);
        try {
          const value = JSON.stringify([...claimed.values()]);
          storage?.()?.setItem(storeKey, value);
          lastStored = value;
        } catch (_) { /* The in-memory claim still prevents a second click. */ }
        send(item);
        return true;
      },
    };
    transcriptRetries = actions;
    return actions;
  }

  function createQueueActions(post) {
    const receipts = new Map();
    function add(id, target, text) {
      if (!target || !id) return;
      if (receipts.size >= 100) receipts.delete(receipts.keys().next().value);
      receipts.set(id, { target, text, at: Date.now() / 1000, state: 'queued' });
    }
    function click(id) {
      const row = receipts.get(id);
      if (!row) return;
      if (row.state === 'queued') row.state = 'confirm';
      else if (row.state === 'confirm') {
        row.state = 'requesting';
        if (!post({ type: 'sendQueuedNow', id })) row.state = 'queue-changed';
      }
    }
    function finish(id, status) {
      const row = receipts.get(id);
      if (row && (status === 'queue-updated' || row.state === 'requesting')) row.state = status;
    }
    // The board replaces optimistic messages with timestamped chat records.
    // Associate only a unique, recent matching receipt with a persisted row.
    function bindTimeline(items) {
      for (const [id, receipt] of receipts) {
        if (!receipt.text) continue;
        const matches = items.filter(item => !item.deliveryId && item.deliveryStatus === 'queued' && item.text === receipt.text
          && item.to === receipt.target && Math.abs(item.at - receipt.at) <= 2);
        if (matches.length === 1) matches[0].queueId = matches[0].queueId === undefined ? id : null;
      }
    }
    // 撤回来的那句不再挂「马上插话」。
    return { add, click, finish, bindTimeline, forget: id => receipts.delete(id), state: id => receipts.get(id)?.state };
  }

  function reasonText(reason, lang) {
    const raw = String(reason || '').trim();
    if (!raw) return lang === 'en' ? 'Loading…' : '正在读取…';
    const known = REASONS[raw];
    if (lang === 'en') return known || 'Nothing to show for this person';
    if (known) return raw;
    if (LEAK.test(raw)) return '没有可显示的内容';
    return raw;
  }

  function transcriptUrl(boardUrl, member, extra) {
    const raw = String(boardUrl || '');
    const who = String(member || '');
    if (!raw.endsWith('/api/board') || !who) return '';
    let url;
    try {
      url = new URL('/api/transcript', raw.replace(/\/api\/board$/, '/'));
    } catch (_) {
      return '';
    }
    if (url.protocol !== 'http:' || (url.hostname !== '127.0.0.1' && url.hostname !== 'localhost')) return '';
    url.searchParams.set('member', who);
    if (extra && typeof extra === 'object') {
      for (const key of ['before', 'after']) {
        if (extra[key]) url.searchParams.set(key, String(extra[key]));
      }
    }
    return url.toString();
  }

  function clickTarget(key) {
    return key ? 'chat' : 'ignore';
  }

  function isSegmentNotice(message) {
    return Boolean(message && message.type === 'notice' && message.kind === 'segment');
  }

  function createSession() {
    let mode = 'board';
    let key = '';
    let name = '';
    let generation = 0;
    let after = '';
    let noteStatus = '';
    let banner = false;
    let rawReason = '';
    let hasMessages = false;
    const pending = new Map();
    const latest = new Map();

    function snapshot() {
      const last = latest.get(key);
      // 旧话只能回到成员草稿时，保留在途号用于结算，输入框只展示草稿的拒发原因。
      const status = last?.draftNotice ? '' : noteStatus;
      return {
        mode,
        key,
        name,
        generation,
        after,
        noteStatus: status,
        noteId: last?.draftNotice ? '' : last?.id || '',
        noteText: last?.draftNotice ? '' : last?.text || '',
        feedReceipt: last?.draftNotice ? undefined : last?.feedReceipt,
        roomNotice: last?.roomNotice || last?.draftNotice || '',
        note: status ? deliveryNote(status) : '',
        banner,
        rawReason,
        hasMessages: hasMessages || Boolean(key && root?.Fleet?.state.board?.chat?.some(row =>
          row.recipientKey === key && row.deliveryId && ['untracked', 'recalled'].includes(row.deliveryStatus))),
        showChat: mode === 'member',
        showTerminal: false,
      };
    }

    function open(nextKey, nextName) {
      if (!nextKey) return snapshot();
      if (key !== String(nextKey)) leaveRoom();
      mode = 'member';
      key = String(nextKey);
      name = nextName || key;
      generation += 1;
      after = '';
      banner = false;
      rawReason = '';
      hasMessages = false;
      noteStatus = latest.get(key)?.status || '';
      return snapshot();
    }

    function board() {
      leaveRoom();
      mode = 'board';
      key = '';
      name = '';
      generation += 1;
      banner = false;
      noteStatus = '';
      return snapshot();
    }

    function initialUrl(boardUrl) {
      if (mode !== 'member') return '';
      return transcriptUrl(boardUrl, key, null);
    }

    function pollUrl(boardUrl) {
      if (mode !== 'member' || !after) return '';
      return transcriptUrl(boardUrl, key, { after });
    }

    function beforeUrl(boardUrl, cursor) {
      if (mode !== 'member' || !cursor) return '';
      return transcriptUrl(boardUrl, key, { before: cursor });
    }

    function accept(page, gen, initial) {
      if (gen !== generation || mode !== 'member') return { ignored: true, reset: false, messages: [], initial: false };
      const messages = (page && Array.isArray(page.messages)) ? page.messages : [];
      let current = latest.get(key);
      if (!current && page?.desktop_receipts?.length) {
        const saved = page.desktop_receipts[page.desktop_receipts.length - 1];
        current = {id: saved.id, status: saved.status === 'delivered' ? 'desktop-delivered' : 'desktop-queued'};
        latest.set(key, current);
        noteStatus = current.status;
      }
      const receipt = page?.desktop_receipts?.find(item => item.id === current?.id);
      if (current?.status === 'desktop-queued' && receipt?.status === 'delivered') {
        current.status = noteStatus = 'desktop-delivered';
      }
      const switched = !initial && Boolean(page && page.switched);
      const appendSwitch = switched && messages.some(isSegmentNotice);
      const reset = switched && !appendSwitch;
      const asInitial = initial || reset;
      if (reset || appendSwitch) after = '';
      if (page && page.after) after = String(page.after);
      if (asInitial) {
        hasMessages = messages.length > 0;
        rawReason = hasMessages ? '' : (page?.reason?.trim() || '会话尚无可显示的消息');
        banner = needsKeypress(messages);
      } else if (messages.length) {
        hasMessages = true;
        rawReason = '';
        if (appendSwitch || messages.some((message) => message && message.type === 'text' && message.text)) {
          banner = needsKeypress(messages);
        }
      }
      if (!hasMessages && !asInitial) rawReason = page?.reason?.trim() || '会话尚无可显示的消息';
      return { ignored: false, reset, messages, initial: asInitial };
    }

    function fail(gen) {
      if (gen !== generation || mode !== 'member' || hasMessages) return snapshot();
      rawReason = '没有找到成员的会话记录';
      return snapshot();
    }

    function compose(text, id, draft, origin = key) {
      if (mode !== 'member') return null;
      return trackSend(key, text, id, draft, origin);
    }

    function trackSend(recipient, text, id, draft, origin = recipient) {
      const body = String(text || '');
      if (!body.trim() || !recipient) return null;
      pending.set(id, { key: recipient, text: body, draft, origin });
      latest.set(recipient, { id, status: 'sending' });
      if (key === recipient) noteStatus = 'sending';
      return { type: 'say', id, text: body, to: recipient };
    }

    // 浮窗提示与直投共用每人的最后一次操作，气泡和待结算投递仍按各自编号更新。
    function startRoom(recipient, id, roomNotice = '') {
      // null 表示仍在等原生回执。离开页面只清已结算的提示。
      latest.set(recipient, {id, status: '', roomNotice: id ? null : roomNotice});
      if (key === recipient) noteStatus = '';
    }

    function finishRoom(recipient, id, message) {
      const current = latest.get(recipient);
      if (!id || current?.id !== id || current.roomNotice !== null) return false;
      current.roomNotice = message;
      return true;
    }

    function leaveRoom() {
      const last = latest.get(key);
      if (last?.roomNotice !== null && last?.status !== 'sending') dismissRoom(key);
    }

    function recoveredRoom(recipient, message) {
      const last = latest.get(recipient);
      if (last?.roomNotice || last?.draftNotice) return;
      if (last?.status === 'sending' || last?.roomNotice === null) last.draftNotice = message;
      else startRoom(recipient, '', message);
    }

    function dismissRoom(recipient) {
      const last = latest.get(recipient);
      if (last?.roomNotice === undefined && !last?.draftNotice) return false;
      latest.set(recipient, {id: '', status: ''});
      if (key === recipient) noteStatus = '';
      return true;
    }

    function result(id, status) {
      const sent = pending.get(id);
      if (!sent) return { matched: false, restore: '', note: '', status: status || '' };
      const known = ['desktop-readonly', 'desktop-delivered', 'desktop-queued', 'desktop-failed', 'delivered', 'pending-local', 'queued', 'queued-local', 'queued-wait', 'untracked', 'session-gone', 'session-mismatch', 'cursor-turn', 'target-state-unknown', 'target-interactive', 'busy', 'draft-present', 'slash-rejected', 'folded-draft', 'paste-not-verified',
        'message-too-large', 'unconfirmed', 'queue-failed', 'answer-saved', 'answer-save-failed', 'failed'].includes(status) ? status : 'failed';
      pending.delete(id);
      const last = latest.get(sent.key);
      if (last?.id === id) {
        latest.set(sent.key, { ...last, status: known, text: sent.text });
        if (sent.key === key) noteStatus = known;
      }
      const restore = accepted(known) ? '' : sent.text;
      return { matched: true, key: sent.key, origin: sent.origin, text: sent.text, draft: sent.draft, restore, note: deliveryNote(known), status: known };
    }

    // 回执跟着各成员最近一次发送走。切换成员时保留，新发一句由 trackSend 整条替换。
    function receiveReceipt(item) {
      const { deliveryId, recipientKey, deliveryStatus: status } = item;
      let repaint = false;
      for (const [member, last] of latest) {
        // 聊天室由房间回执结算，同号事件不能把退稿原因换成普通投递状态。
        if (last.roomNotice !== undefined || last.id !== deliveryId || (recipientKey && recipientKey !== member)) continue;
        if (recipientKey && status !== 'recalled' && status !== 'failed') last.feedReceipt = item;
        else delete last.feedReceipt;
        if (status === 'delivered') {
          if (last.status === 'desktop-queued') last.status = 'desktop-delivered';
          else if (['pending-local', 'queued', 'queued-local', 'queued-wait', 'recalled', 'unconfirmed'].includes(last.status)) {
            last.status = 'delivered';
          }
        } else if (status === 'failed') last.status = 'queue-failed';
        else if (status === 'unconfirmed' || status === 'recalled') last.status = status;
        if (member === key) {
          noteStatus = last.status;
          repaint = true;
        }
      }
      return repaint;
    }

    function recalled(id) {
      receiveReceipt({ deliveryId: id, deliveryStatus: 'recalled' });
    }

    // 对方收走以后，输入框上的「已排队」和「马上插话」换成送达。
    function taken(id) {
      receiveReceipt({ deliveryId: id, deliveryStatus: 'delivered' });
    }

    function retain(keys, release) {
      for (const [id, sent] of pending) {
        if (keys.has(sent.key)) continue;
        if (sent.draft) release(sent.draft.files);
        pending.delete(id);
      }
      for (const member of latest.keys()) {
        if (!keys.has(member)) latest.delete(member);
      }
    }

    function viewTerminal() {
      if (mode !== 'member' || !key) return null;
      return { type: 'openTerminal', key, name };
    }

    return {
      startRoom, finishRoom, dismissRoom, recoveredRoom,
      snapshot, open, board, initialUrl, pollUrl, beforeUrl, accept, fail, compose, trackSend, result, receiveReceipt, recalled, taken, retain, viewTerminal,
    };
  }

  function amount(n, lang) {
    if (lang === 'en') return n >= 1000 ? `${(n / 1000).toFixed(1)}k` : String(n);
    return n >= 10000 ? `${(n / 10000).toFixed(1)} 万` : String(n);
  }

  // 上下文用了多少：知道窗口多大（Codex 记了）就给百分比，不知道（Claude 没记）只给用量。
  function contextText(context, lang = 'zh') {
    const used = context && Number.isInteger(context.used) && context.used > 0 ? context.used : 0;
    if (!used) return null;
    const window = Number.isInteger(context.window) && context.window > 0 ? context.window : 0;
    const percent = window ? Math.min(100, Math.round((used / window) * 100)) : null;
    const en = lang === 'en';
    if (percent === null) {
      return { text: en ? `Context ${amount(used, lang)} tokens used` : `上下文 已用 ${amount(used, lang)} 词元`, percent, detail: '' };
    }
    const detail = `${amount(used, lang)} / ${amount(window, lang)}${en ? ' tokens' : ' 词元'}`;
    return { text: en ? `Context ${percent}% used` : `上下文 已用 ${percent}%`, percent, detail };
  }

  function confirmCloud(dialog, name, text, anchor) {
    if (!dialog || dialog.open) return Promise.resolve(false);
    const tr = key => root?.Fleet?.tr(key, root.Fleet.state.lang) ?? key;
    for (const [selector, key] of [['h3', '这是云端对话，内容会发到厂商的云上'], ['[value="cancel"]', '取消'], ['[value="send"]', '确认发送']]) {
      const node = dialog.querySelector(selector);
      if (node) node.textContent = tr(key);
    }
    dialog.querySelector('[data-recipient]').textContent = tr('发送给「{name}」。附件留在本机。').replace('{name}', () => name);
    dialog.querySelector('[data-message]').textContent = text;
    dialog.returnValue = '';
    const floating = anchor && anchor.ownerDocument !== document && root.FleetModules?.openDialog(anchor,dialog);
    if (!floating) dialog.showModal();
    return new Promise(resolve => {
      dialog.addEventListener('close', () => { const yes = dialog.returnValue === 'send'; if (floating) root.FleetModules.closeDialog(dialog); resolve(yes); }, {once: true});
    });
  }

  const HANDOFF_PATTERNS = [
    /交接程序(?:催一次)?\s*[（(]\s*自动消息/i,
    /交接管家/i,
    /把交接卡手写段定稿|交接卡.*手写段|先完整读旧卡|续接读卡|请现在把交接卡/i,
    /上一会话上下文到线|本会话上下文已用.*(?:交接线|先交接)/i,
    /\b(?:HANDOFF[-_]?READY|TAKEOVER[-_]?DONE)\b/i,
    /^(?:【自动交接】|【交接】|自动交接|context\s+handoff|handoff\s+card)\b/i,
    /^\/(?:clear|compact|new|reset|status|handoff|model|effort|resume)(?:\s|$)/i,
  ];

  function isHandoffMessage(text) {
    const cleaned = stripPastedContent(text).trim();
    if (!cleaned) return true;
    return HANDOFF_PATTERNS.some((pattern) => pattern.test(cleaned));
  }

  function clipTaskLine(text, limit) {
    const collapsed = String(text || '').replace(/\s+/g, ' ').trim();
    if (collapsed.length <= limit) return collapsed;
    let cut = collapsed.slice(0, limit);
    if (limit > 48) {
      const space = cut.lastIndexOf(' ');
      if (space >= limit - 16) cut = cut.slice(0, space);
    }
    return cut.replace(/[ ,.;:，。；：、-]+$/, '') + '…';
  }

  function cleanTaskPrompt(text, lang) {
    let cleaned = stripPastedContent(text)
      .replace(/^【(?:负责人在 Starfix 里|同事书记·[^】]+)】\s*/u, '')
      .replace(/\[附件[^\]]*\]/g, '')
      .trim();
    const lines = cleaned.split(/\r\n?|\n/).map((line) => line.trim()).filter(Boolean);
    const first = (lines[0] || '')
      .replace(/^#+\s+/, '')
      .replace(/\[([^\]\n]+)\]\([^)\n]+\)/g, '$1')
      .replace(/[*_`~]+/g, '')
      .trim();
    const limit = lang === 'en' ? 84 : 52;
    return { text: clipTaskLine(first || cleaned, limit), fullText: cleaned };
  }

  function resolveCurrentTask({ key, name, board, messages, working = false, lang = 'zh' } = {}) {
    const en = lang === 'en';
    const isWorking = Boolean(working);
    const labelOf = (active) => active ? (en ? 'Current task' : '当前任务') : (en ? 'Last task' : '最近任务');
    const canon = (value) => (root?.Fleet?.canonRole ? root.Fleet.canonRole(value) : String(value || '').trim());
    const wantedRoles = new Set([canon(name), canon(key), String(name || '').trim(), String(key || '').trim()].filter(Boolean));

    // 1. Registered active task in board.crew (task-activator.json)
    const crewRows = Array.isArray(board?.crew) ? board.crew : [];
    for (const row of crewRows) {
      if (!row || row.status === '已完成') continue;
      const role = canon(row.role);
      if (!wantedRoles.has(role) && !wantedRoles.has(String(row.role || '').trim())) continue;
      const rawTitle = (en && row.task_title_en) ? row.task_title_en : (row.task_title || '');
      const title = String(rawTitle).trim();
      if (!title || isHandoffMessage(title)) continue;
      const active = isWorking || row.status === '施工中';
      return {
        label: labelOf(active),
        badge: String(row.task_id || '').trim(),
        text: clipTaskLine(title, en ? 84 : 52),
        fullText: title,
        source: 'board',
        active,
      };
    }

    // 2. Active matter assigned to this member in board.matters
    const matterGroups = [...(board?.matters?.lines || []), board?.matters?.secretary].filter(Boolean);
    const matterItems = matterGroups.flatMap((group) =>
      (group.items || []).filter((item) => item && item.member === key)
    );
    const pickedMatter = matterItems.find((item) => Boolean(item.active) && item.title && !isHandoffMessage(item.title));
    if (pickedMatter) {
      const title = String(pickedMatter.title).trim();
      const active = isWorking || Boolean(pickedMatter.active);
      return {
        label: labelOf(active),
        badge: String(pickedMatter.id || '').trim(),
        text: clipTaskLine(title, en ? 84 : 52),
        fullText: title,
        source: 'matter',
        active,
      };
    }

    // 3. Latest real non-handoff user instruction in transcript (scans backward across handoff segment notices)
    const list = Array.isArray(messages) ? messages : [];
    for (let i = list.length - 1; i >= 0; i -= 1) {
      const msg = list[i];
      if (!msg || msg.placeholder || msg.type !== 'text' || msg.role !== 'user') continue;
      if (isHandoffMessage(msg.text)) continue;
      const cleaned = cleanTaskPrompt(msg.text, lang);
      if (!cleaned.text) continue;
      return {
        label: labelOf(isWorking),
        badge: '',
        text: cleaned.text,
        fullText: cleaned.fullText,
        source: 'chat',
        active: isWorking,
      };
    }
    return null;
  }

  function dispatchResend(item, routes) {
    if (item?.room) {
      routes?.retryRoom?.(item);
      return 'room';
    }
    routes?.sendDirect?.(item);
    return 'direct';
  }

  const api = {
    confirmCloud, stripPastedContent, isHandoffMessage, resolveCurrentTask, dispatchResend,
    canResendUntracked: item => Boolean(transcriptRetries && mayResend(item) && !transcriptRetries.used(item)),
    resendUntracked: item => item.deliveryStatus === 'untracked' && transcriptRetries?.run(item),
    REASONS, needsKeypress, accepted, createQueueActions, createRetryActions, deliveryNote, stageNote, reasonText, transcriptUrl, clickTarget, createSession, contextText,
  };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  if (root) root.MemberChat = api;
})(typeof window !== 'undefined' ? window : null);
