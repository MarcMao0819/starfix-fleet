// Peer secretary block inside one remote host card. remote-view.js owns the card; this file only builds the block.
(() => {
  const COPY = {
    'peerChat.offlineQueue': ["排队中，对方上线后自动送到", "Queued — will be delivered when they're back online"],
    'peerChat.off': ["排队中：对方没开远程来话，开了就送", "Queued: they haven't turned on Remote messages yet"],
    'peerChat.not_authorized': ["排队中：对方还没把本机公钥加进 authorized_keys", "Queued: they haven't added this Mac's key yet"],
    'peerChat.not_paired_legacy': ["排队中：对方是旧版，要对方在设置里点同意", "Queued: they're on an older version and need to approve"],
    'peerChat.no_secretary': ["排队中：对方现在没有书记", "Queued: they have no secretary right now"],
    'peerChat.target_busy': ["排队中：对方书记这次没接上，过一会儿再试", "Queued: their secretary couldn't take it; retrying shortly"],
    'peerChat.host_key_unknown': ["排队中：对方电脑的主机指纹将在首次连接时自动记下", "Queued: their host key will be recorded on first connection"],
    'peerChat.host_key_changed': ["排队中：对方电脑的主机钥匙变了，先跟对方核对", "Queued: their host key changed — check with them first"],
    'peerChat.delivered': ["已送达", "Delivered"],
    'peerChat.queued_at_target': ["已送达，对方书记正忙，排在它手上", "Delivered — their secretary is busy and has it queued"],
    'peerChat.unconfirmed': ["已送到对方电脑，未确认对方书记收到", "Reached their computer; not confirmed their secretary got it"],
    'peerChat.dropped': ["未送出：排队太久已丢弃", "Not sent: expired in the queue"],
    'peerChat.revoked': ["发不进：对方已撤销配对", "Not sent: they revoked the pairing"],
    'peerChat.too_long': ["发不进：超过 4000 字节", "Not sent: over 4000 bytes"],
    'peerChat.invalid': ["发不进：这句话不能发", "Not sent: this message can't be sent"],
    'peerChat.owner': ["负责人", "Owner"],
    'peerChat.secretary': ["书记", "Secretary"],
    'peerChat.peer_secretary': ["外舰·{alias}", "{alias}"],
    'peerChat.peer_owner': ["外舰·{alias}·负责人", "{alias} · owner"],
    'peerChat.legacy': ["对方是旧版，收到的话不带负责人标记", "They're on an older version, so your messages won't show as from the owner"],
    'peerChat.legacyFailed': ["当时没送出（升级前的记录）", "Not sent at the time (from before the update)"],
    'peerChat.truncated': ["…（只留了前 80 字）", "… (first 80 characters only)"],
    'peerChat.droppedNote': ["有 {n} 条排队太久没送出，已丢弃", "{n} queued messages expired and were dropped"],
    'peerChat.auto_paired': ["对方第一次发话，已自动配上", "Paired automatically on their first message"],
    'peerChat.imported': ["以下是升级前的往来记录，只留了前 80 字", "Earlier history from before the update (first 80 characters only)"],
    'peerChat.group': ["外舰", "Other fleets"],
    'peerChat.badge': ["非本舰队", "Not in this fleet"],
    'peerChat.name': ["{alias} 的书记", "{alias}'s secretary"],
    'peerChat.upstream': ["{alias} 的上游书记", "{alias}'s upstream secretary"],
    'peerChat.avatar': ["外", "X"],
    'peerChat.added': ["我加的", "added by me"],
    'peerChat.adder': ["加我的", "added me"],
    'peerChat.mutual': ["两台互相都加了，这两行是两条通道", "You've added each other, so these are two separate links"],
    'peerChat.lastSeen': ["离线 · 上次在线 {time}", "Offline · last seen {time}"],
    'peerChat.never': ["还没连上过", "Never connected"],
    'peerChat.exited': ["对方书记没在跑", "Their secretary isn't running"],
    'peerChat.queuedCount': ["待送 {n}", "{n} queued"],
    'peerChat.busy': ["忙", "Busy"],
    'peerChat.idle': ["空闲", "Idle"],
    'peerChat.online': ["在线", "Online"],
    'peerChat.offline': ["离线", "Offline"],
    'peerChat.open': ["打开对话", "Open chat"],
    'peerChat.settings': ["远程主机设置", "Remote host settings"],
    'peerChat.incoming': ["来话设置", "Remote message settings"],
    'peerChat.notice': ["来话是对方 AI 写的，按同事来话处理", "Messages come from their AI — treat them as a colleague's note"],
    'peerChat.offlineHint': ["对方离线，发出的话会排队，上线后按顺序送到", "They're offline. Messages will queue and go out in order when they're back."],
    'peerChat.revokedHint': ["对方已撤销配对，发不进", "They revoked the pairing. Messages can't be sent."],
    'peerChat.excess': ["超出 {n} 字节", "{n} bytes over the limit"],
    'peerChat.send': ["发送", "Send"],
    'peerChat.write': ["给对方书记发话", "Message their secretary"],
    'peerChat.loading': ["正在读取…", "Loading…"],
    'peerChat.empty': ["还没有往来", "No messages yet"],
    'peerChat.readError': ["读不到对话记录，稍后重试", "Could not read this conversation. Retrying shortly."],
    'peerChat.timeout': ["暂未确认结果，请查看对话记录", "Result not yet confirmed. Check the conversation history."],
    'peerChat.sending': ["发话中…", "Sending…"],
    'peerChat.close': ["关闭对话", "Close chat"],
    'peerChat.unavailable': ["读不到这位外舰书记的信息", "Peer secretary details are unavailable"],
    'peerChat.addressUnreachable': ['离线：现在连不上这个地址', 'Offline: cannot reach this address'],
    remoteFp: ['对方主机指纹 {fp}', 'Remote host key {fp}'],
    noHostKey: ['主机指纹：首次连接时自动记下', 'Host key: recorded on first connection'],
    title: ['同事书记', 'Peer secretary'],
    connected: ['已连接', 'Connected'],
    connecting: ['连接中…', 'Connecting…'],
    retry: ['已断开，{s} 秒后重连（第 {n} 次）', 'Disconnected. Reconnecting in {s}s (attempt {n})'],
    manualOff: ['已断开，自动重连已停', 'Disconnected. Automatic reconnect is paused'],
    notConnected: ['未连接', 'Not connected'],
    offline: ['离线', 'Offline'],
    online: ['在线', 'Online'],
    busy: ['忙', 'Busy'],
    idle: ['空闲', 'Idle'],
    waiting: ['等你确认', 'Waiting for you'],
    missing: ['不在对方名册里', 'Not on the remote roster'],
    connectFirst: ['连上以后可以登记同事书记', 'Connect to register a peer secretary'],
    oneFound: ['对方的书记是 {name}', 'The remote secretary is {name}'],
    manyFound: ['对方有 {n} 位书记，请挑一位', 'The remote roster has {n} secretaries. Choose one'],
    noneFound: ['对方 Starfix 里还没有书记，请对方先登记书记，再点刷新', 'The remote Starfix has no secretary yet. Ask them to register one, then refresh'],
    refresh: ['刷新', 'Refresh'],
    pick: ['选择同事书记', 'Choose a peer secretary'],
    register: ['登记为同事书记', 'Register as peer secretary'],
    reregister: ['重新登记', 'Register again'],
    gone: ['已登记的书记不在对方名册里', 'The registered secretary is no longer on the remote roster'],
    demoted: ['已登记的那位在对方名册里已不是书记', 'The registered member is no longer a secretary on the remote roster'],
    unregister: ['撤销登记', 'Unregister'],
    say: ['发话', 'Send'],
    push: ['推送更新（对方 {remote} → 本机发布 {release}）', 'Push update (remote {remote} → local release {release})'],
    pushShort: ['推送更新 {remote} → {release}', 'Push update {remote} → {release}'],
    unknown: ['未知', 'unknown'],
    noRelease: ['读不到本机发布版本，先出一版再推送', 'No local release build found. Publish a release first'],
    pushing: ['推送中…', 'Pushing…'],
    pushResult: ['推送：{text}', 'Update push: {text}'],
    pushHistory: ['推送记录', 'Update history'],
    releaseLabel: ['{version}（{build}）', '{version} ({build})'],
    pushHistoryBuild: ['版本 {build}：{text}', 'Build {build}: {text}'],
    pending: ['{n} 条汇报待投', '{n} reports waiting to be delivered'],
    pendingOne: ['1 条汇报待投', '1 report waiting to be delivered'],
    reportNotDelivered: ['汇报未送达：{text}', 'Report not delivered: {text}'],
    lastError: ['上次没投进：{text}', 'Last attempt: {text}'],
  };
  const LOCAL_REPORT_CAUSES = {
    NO_TARGET: ['本机书记没有能接收汇报的终端', 'The local secretary has no terminal available to receive reports.'],
    COMPOSER_BUSY_ABORT: ['本机书记的输入框正忙', 'The local secretary’s message box is busy.'],
    TARGET_INTERACTIVE: ['本机书记的终端正在等人确认或选择', 'The local secretary’s terminal is waiting for a confirmation or a choice.'],
    TARGET_STATE_UNKNOWN: ['看不出本机书记的终端现在是什么状态', 'The status of the local secretary’s terminal is unknown.'],
    TARGET_RATE_LIMITED: ['本机书记的 AI 用量到上限了', 'The local secretary has reached the AI usage limit.'],
    SESSION_GONE: ['找不到本机书记接收汇报的会话', 'The local secretary’s receiving session could not be found.'],
    SESSION_MISMATCH: ['本机书记的当前会话和登记的对不上', 'The local secretary’s current session does not match the registered one.'],
  };
  const REPORT_CAUSES = {
    NO_SECRETARY: ['本机名册里没有唯一的书记', 'The local roster does not have exactly one secretary.'],
    READ_ONLY: ['这把钥匙只能看，收不了汇报', 'This key only allows viewing. It cannot receive reports.'],
  };
  const CODES = {
    DELIVERED: ['已送到', 'Delivered'], ALREADY_DELIVERED: ['已送到', 'Delivered'],
    QUEUED: ['已排队，对方书记这一步做完就看到', 'Queued. The peer secretary sees it after the current step'],
    UNCONFIRMED: ['发出去了，没等到回音', 'Sent, but no confirmation came back'],
    NOT_PAIRED: ['那台电脑还没允许这台 Mac 发话', 'The remote computer has not allowed this Mac yet'],
    OFF: ['对方没开「远程来话」', 'Remote messages are turned off on the remote computer'],
    UNREACHABLE: ['连不上那台电脑', 'Cannot reach the remote computer'],
    NO_SECRETARY: ['对方没有书记', 'The remote computer has no secretary'],
    NOT_SECRETARY: ['这位在对方名册里不是书记，没有登记', 'This member is not a secretary on the remote roster and was not registered'],
    UNREGISTERED: ['同事书记的登记已变更，请核对登记', 'The peer secretary registration has changed. Check the registration.'],
    READ_ONLY: ['这把钥匙只能看，不能发话', 'This key only allows viewing. It cannot send messages.'],
    UNSUPPORTED: ['对方的 Starfix 版本太旧，取不到汇报，请对方升级', 'The remote Starfix version is too old to fetch reports. Ask them to update.'],
    INVALID: ['没发出去', 'Not sent'],
    NOT_INSTALLED: ['这台 Mac 上还没有同事通道程序', 'The peer helper is not installed on this Mac'],
    PROMPTED: ['已弹给对方，等对方确认', 'Shown on the remote computer, waiting for confirmation'],
    INSTALLING: ['对方正在安装', 'Installing on the remote computer'],
    UP_TO_DATE: ['对方已经是这一版或更新', 'The remote computer is already up to date'],
    FAILED: ['没成功', 'Failed'],
  };
  const PUSH_FAILURES = {
    upload_denied: ['对方看板拒收了安装包（没配对、凭据过期、对方正忙或包超过上限）', 'The remote board refused the update package (not paired, expired credentials, busy, or over the size limit)'],
    upload_timeout: ['传送安装包超时', 'The update upload timed out'],
    bad_release: ['本机安装包缺失或校验不通过', 'The local update package is missing or failed verification'],
    bad_package: ['对方没收到可核验的安装包', 'The remote computer could not verify the update package'],
  };
  // Exact reasons returned by fleet-peer.py, host_send.py or the local send validator.
  const INVALID_REASONS = new Set([
    '称呼里有不能用的字符', '没有要发的话', '这句话太长（超过 4000 字节），未发送',
    '这句话里有不能发的控制符，未发送', '收件人无效，未发送', '编号重复', '称呼不唯一',
    '没有这台同事', '正文读不了', '正文不是 UTF-8', '没有舰队目录', '没送到',
    '只接受给某位成员发一句话', '发话缺了该有的字段', '这句话里有不能发的控制符',
    '这句话太长', '钥匙对不上', '要写明发给谁、发什么', '这个请求号已经用过', '清单里没有这个人',
  ]);
  function releaseLabel(build, version) {
    if (!build) return t('unknown');
    return typeof version === 'string' && /^[0-9]+\.[0-9]+\.[0-9]+$/.test(version)
      ? t('releaseLabel', {version, build}) : build;
  }
  const lang = () => (window.Fleet?.state?.lang === 'en' ? 1 : 0);
  const t = (key, values = {}) => COPY[key][lang()].replace(/\{(\w+)\}/g, (_, name) => String(values[name] ?? ''));
  // Long hexadecimal runs look like fingerprints; show only the first 8 characters.
  const scrub = text => String(text || '').replace(/[0-9a-fA-F]{9,}/g, run => run.slice(0, 8) + '…').slice(0, 160);
  function codeText(code, reason, {report = false, causeOnly = false} = {}) {
    const [name, cause] = String(code || '').split(':');
    const head = name.toUpperCase();
    const localCause = (report && REPORT_CAUSES[head]) || LOCAL_REPORT_CAUSES[head];
    const known = localCause || CODES[head];
    let base = known ? known[lang()] : (lang() ? 'Unrecognized result' : '结果看不懂');
    if (localCause && !causeOnly) base = t('reportNotDelivered', {text: base});
    const failure = head === 'FAILED' && PUSH_FAILURES[cause]?.[lang()];
    if (failure) return base + (lang() ? ': ' : '：') + failure;
    if (lang() && head !== 'INVALID') return base;
    const detail = scrub(reason).trim();
    const extra = lang() && head === 'INVALID' && INVALID_REASONS.has(detail) ? window.Fleet.tr(detail, 'en') : detail;
    return extra && extra !== base ? base + (lang() ? ': ' : '：') + extra : base;
  }
  function liveText(data, peer, secretary) {
    if (!peer.online) return t('offline');
    const row = (data.members || []).find(m => m.key === secretary.key);
    if (!row) return t('missing');
    return t({busy: 'busy', idle: 'idle', waiting: 'waiting'}[row.live] || 'online');
  }
  function connectionText(data, peer) {
    if (peer.online) return t('connected');
    if (data.connecting) return t('connecting');
    if (peer.retry) return t('retry', {s: peer.retry.seconds, n: peer.retry.attempt});
    if (peer.manual_off) return t('manualOff');
    return t('notConnected');
  }

  function card(ctx) {
    const {host, data, el, button, send} = ctx;
    const peer = host.peer || {};
    const root = el('section');
    root.className = 'peer-card';
    const head = el('div');
    head.className = 'peer-head';
    head.append(el('strong', t('title')));
    const secretary = peer.secretary;
    if (secretary) {
      const state = el('span', connectionText(data, peer));
      state.className = 'peer-conn' + (peer.online ? ' on' : '');
      head.append(state);
    }
    root.append(head, el('small', /^[A-Za-z0-9+/]{8}$/.test(peer.fp8 || '') ? t('remoteFp', {fp:peer.fp8}) : t('noHostKey')));
    if (!secretary) {
      registerBlock(root, ctx, peer);
      return root;
    }
    const who = el('div');
    who.className = 'peer-who';
    const name = el('span', secretary.name);
    name.className = 'peer-name';
    name.title = secretary.name;
    const live = el('span', liveText(data, peer, secretary));
    const present = peer.online && (data.members || []).some(m => m.key === secretary.key);
    live.className = 'peer-live' + (present ? ' on' : '');
    who.append(name, live);
    root.append(who);
    // The receiver delivers only to a current secretary; a stale registration must be visible and replaceable.
    const roster = peer.online && Array.isArray(data.members) ? data.members : null;
    const current = roster?.find(m => m.key === secretary.key);
    const stale = roster && (!current ? 'gone' : typeof current.role === 'string' && current.role !== 'secretary' ? 'demoted' : '');
    if (stale) {
      const warn = note(el, t(stale));
      warn.className = 'peer-stale';
      root.append(warn);
      registerBlock(root, ctx, peer, secretary.key);
    }
    const acts = el('div');
    acts.className = 'peer-acts';
    const say = button(t('say'), () => window.Fleet.openPeerChat(host.id));
    say.className = 'peer-say';
    const release = peer.release || '';
    // The narrow rail must keep both build numbers; the full wording goes to the tooltip and the accessible name.
    const builds = {
      remote: releaseLabel(data.version, data.app_version),
      release: releaseLabel(release, peer.release_version)
    };
    const push = button(t('pushShort', builds), () => send('remotePeerPush', {host: host.id}));
    push.className = 'peer-push';
    push.title = t('push', builds);
    push.setAttribute('aria-label', push.title);
    push.disabled = !!peer.running || !release;
    const drop = button(t('unregister'), () => send('remotePeerUnregister', {host: host.id}));
    drop.className = 'peer-drop';
    // The Mac says whether this build offers pushing updates; when it does not, nothing about it is shown.
    const pushing = peer.push === true;
    acts.append(...(pushing ? [say, push, drop] : [say, drop]));
    root.append(acts);
    if (pushing && !release) root.append(note(el, t('noRelease')));
    const outbox = data.peer_outbox;
    if (outbox && Number(outbox.pending) > 0) {
      const n = Number(outbox.pending);
      const line = note(el, n === 1 ? t('pendingOne') : t('pending', {n}));
      line.className = 'peer-pending';
      root.append(line);
      if (outbox.last_error) root.append(note(el, t('lastError', {text: codeText(outbox.last_error, undefined, {report: true, causeOnly: true})})));
    }
    if (peer.running === 'push') root.append(note(el, t('pushing')));
    else if (peer.result?.action === 'push') {
      const text = codeText(peer.result.code, peer.result.text);
      root.append(note(el, t('pushResult', {text})));
    }
    const pushes = Array.isArray(peer.log) ? peer.log.filter(row => row?.dir === 'push') : [];
    if (pushes.length) {
      const log = el('details');
      log.className = 'peer-push-history';
      log.open = !!host.peerPushHistoryOpen;
      log.addEventListener('toggle', () => { host.peerPushHistoryOpen = log.open; });
      log.append(el('summary', t('pushHistory')));
      for (const row of pushes) {
        const text = codeText(row.code);
        const build = row.preview || '';
        log.append(note(el, /^[1-9][0-9]{0,8}$/.test(build) ? t('pushHistoryBuild', {build: releaseLabel(build, row.app_version), text}) : text));
      }
      root.append(log);
    }
    const history = button(t('peerChat.open'), () => window.Fleet.openPeerChat(host.id));
    history.className = 'peer-open-chat';
    root.append(history);
    return root;
  }
  function note(el, text) {
    const p = el('p', text);
    p.className = 'peer-note';
    return p;
  }
  function registerBlock(root, ctx, peer, replacing = '') {
    const {host, data, el, button, send} = ctx;
    const members = Array.isArray(data.members) ? data.members : null;
    if (!peer.online || !members) { root.append(note(el, t('connectFirst'))); return; }
    if (!members.length) return;
    // Only a current secretary can receive peer messages, so only secretaries are offered.
    const choices = members.filter(m => m.role === 'secretary' && m.key !== replacing);
    if (!choices.length) {
      root.append(note(el, t('noneFound')));
      const again = button(t('refresh'), () => ctx.refresh?.());
      again.className = 'peer-refresh';
      root.append(again);
      return;
    }
    if (!choices.some(m => m.key === host.peerPick)) host.peerPick = choices.length === 1 ? choices[0].key : '';
    if (choices.length === 1) root.append(note(el, t('oneFound', {name: choices[0].name})));
    else {
      root.append(note(el, t('manyFound', {n: choices.length})));
      const select = el('select');
      select.className = 'peer-pick';
      select.setAttribute('aria-label', t('pick'));
      const blank = el('option', t('pick'));
      blank.value = '';
      select.append(blank);
      for (const m of choices) {
        const option = el('option', m.name);
        option.value = m.key;
        select.append(option);
      }
      select.value = host.peerPick || '';
      root.append(select);
      select.addEventListener('change', () => { host.peerPick = select.value; confirm.disabled = !select.value; });
    }
    if (peer.result?.action === 'register') {
      const refused = note(el, codeText(peer.result.code));
      refused.className = 'peer-stale';
      root.append(refused);
    }
    const confirm = button(t(replacing ? 'reregister' : 'register'), () => host.peerPick && send('remotePeerRegister', {host: host.id, member: host.peerPick}));
    confirm.className = 'peer-register';
    confirm.disabled = !host.peerPick;
    root.append(confirm);
  }
  window.FleetRemotePeer = {card, codeText, chatText:(key, values) => t('peerChat.' + key, values)};
})();
