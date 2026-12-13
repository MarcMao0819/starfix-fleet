// 聊天室性质测试的夹具：真前端 + 真后端。
// node:vm 里照 client.html 的顺序真加载 member-chat.js、member-rules.js、board-request.js、
// peer-chat.js、owner-room.js；window.webkit.messageHandlers.boardRequest 打到
// owner-room-board-fixture.py 起的真看板（server.Handler 的 /api/owner-room/*）。
import {spawn} from 'node:child_process';
import {readFileSync} from 'node:fs';
import {fileURLToPath} from 'node:url';
import {runInNewContext} from 'node:vm';
import {Doc, El} from './fake-dom.mjs';

const web = new URL('../Sources/FleetApp/Resources/web/', import.meta.url);
export const ROOM_ID = /^room-[a-f0-9]{32}$/;
export const DELIVERY_ID = /^[A-Za-z0-9._-]{1,80}$/;
export const MEMBER_KEY = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/;

const immediate = () => new Promise(resolve => setImmediate(resolve));

export async function startBoard() {
  const script = new URL('./owner-room-board-fixture.py', import.meta.url);
  const child = spawn('python3', [fileURLToPath(script)], {stdio: ['pipe', 'pipe', 'pipe'], env: process.env});
  let stderr = '';
  child.stderr.on('data', chunk => { stderr += chunk; });
  const lines = [];
  const ready = new Promise((resolve, reject) => {
    let buffer = '';
    const onChunk = chunk => {
      buffer += chunk;
      let end = buffer.indexOf('\n');
      while (end >= 0) {
        const line = buffer.slice(0, end);
        buffer = buffer.slice(end + 1);
        if (line) lines.push(JSON.parse(line));
        end = buffer.indexOf('\n');
      }
    };
    const first = chunk => {
      buffer += chunk;
      const end = buffer.indexOf('\n');
      if (end < 0) return;
      const line = buffer.slice(0, end);
      buffer = buffer.slice(end + 1);
      child.stdout.removeListener('data', first);
      child.stdout.on('data', onChunk);
      try { resolve(JSON.parse(line)); } catch (error) { reject(error); }
    };
    child.stdout.on('data', first);
    child.on('exit', code => reject(new Error(`board fixture exited ${code}: ${stderr}`)));
  });
  const info = await ready;
  // 前 200 拍照旧只让事件循环（应答一般几拍就到）；还没到就按钟等，最多 10 秒，每 2 毫秒看一眼。
  // 原来只等 200 拍、不看钟：负载高时 Python 夹具来不及应答，就误报 never answered（1 分钟负载 17～21 那次 500 组里红过 1 组）。
  const waitFor = async predicate => {
    const deadline = Date.now() + 10 * 1000;
    for (let i = 0; ; i += 1) {
      const at = lines.findIndex(predicate);
      if (at >= 0) return lines.splice(at, 1)[0];
      if (Date.now() > deadline) break;
      if (i < 200) await immediate();
      else await new Promise(resolve => setTimeout(resolve, 2));
    }
    throw new Error(`board fixture never answered: ${JSON.stringify(lines)} ${stderr}`);
  };
  return {
    ...info,
    url: `http://127.0.0.1:${info.port}/api/board`,
    async setRoot(root) {
      child.stdin.write(JSON.stringify({root}) + '\n');
      return waitFor(() => true);
    },
    stop() { child.stdin.end(JSON.stringify({stop: true}) + '\n'); },
  };
}

// 种子随机数挪到 seed-random.mjs（纸飞机的性质测试也用它），这里转出去，上面那条 import 不用改。
export {rng} from './seed-random.mjs';

export function hex(random, length) {
  let out = '';
  for (let i = 0; i < length; i += 1) out += '0123456789abcdef'[Math.floor(random.next() * 16)];
  return out;
}

class RoomEl extends El {
  constructor(doc, name, text = '') {
    super(doc, name, text);
    this.hidden = false;
    this._scrollTop = 0;
    this.clientHeight = 100;
  }
  // 跟浏览器一样按内容算高度、把 scrollTop 夹在范围内，否则 atBottom 永远为真。
  get scrollHeight() {
    const walk = node => node.children.length ? node.children.reduce((sum, child) => sum + walk(child), 0) : 40;
    return walk(this);
  }
  get scrollTop() { return this._scrollTop; }
  set scrollTop(value) {
    const most = Math.max(0, this.scrollHeight - this.clientHeight);
    this._scrollTop = Math.max(0, Math.min(Number(value) || 0, most));
  }
  focus() { this.ownerDocument.activeElement = this; }
  after(node) {
    const parent = this.parentNode;
    if (!parent) return;
    parent.insertBefore(node, parent.children[parent.children.indexOf(this) + 1] || null);
  }
  removeEventListener(type, fn) {
    if (!this.listeners[type]) return;
    this.listeners[type] = this.listeners[type].filter(item => item !== fn);
  }
}

class RoomDoc extends Doc {
  constructor() {
    super();
    this.hidden = false;
    this.activeElement = null;
    this.listeners = {};
  }
  createElement(tag) { return new RoomEl(this, tag); }
  createElementNS(_ns, tag) { return new RoomEl(this, tag); }
  createTextNode(text) { return new RoomEl(this, '#text', text); }
  addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
  removeEventListener(type, fn) {
    if (!this.listeners[type]) return;
    this.listeners[type] = this.listeners[type].filter(item => item !== fn);
  }
}

const EN = {'有新消息': 'New messages', '发送': 'Send'};
// 投递号全进程只增不减：整页刷新是新 connect，号不能从头再来撞上旧气泡。
let requestIds = 0;

export function mountRoom({board, lang = 'zh', storage, overlap = 0, paintDelivery}) {
  const document = new RoomDoc();
  const host = document.createElement('div');
  host.id = 'memberContent';
  const transcript = document.createElement('div');
  transcript.id = 'memberTranscript';
  const tabsHost = document.createElement('div');
  host.appendChild(transcript);
  host.appendChild(tabsHost);
  const timers = new Map();
  const timeouts = new Map();
  const sent = [], paints = [], requestLog = [];
  let timerSeq = 0, inflight = 0, requestSeq = 0, overlaps = overlap, disposed = false;
  const F = {
    state: {lang, boardUrl: board.url, members: []},
    tr: (key, language) => language === 'en' ? (EN[key] || key) : key,
    postNative(payload) { sent.push(payload); return true; },
    bindEnterToSend(box, submit) {
      box.addEventListener('keydown', event => {
        if (event.key !== 'Enter' || event.shiftKey) return;
        submit();
      });
    },
  };
  const win = {
    Fleet: F,
    localStorage: {
      getItem: key => storage.get(key) ?? null,
      setItem: (key, value) => storage.set(key, String(value)),
    },
    webkit: {messageHandlers: {boardRequest: {postMessage(message) {
      inflight += 1;
      requestSeq += 1;
      const seq = requestSeq;
      const url = new URL(message.url);
      const entry = {seq, query: url.search};
      if (overlaps > 0 && url.searchParams.has('since')) {
        overlaps -= 1;
        const since = Number(url.searchParams.get('since'));
        url.searchParams.set('since', String(seq % 2 ? 0 : Math.max(0, since - 400)));
        entry.query = url.search;
      }
      requestLog.push(entry);
      return (async () => {
        try {
          const response = await fetch(url, {headers: {'X-Starfix-Owner': board.token}});
          const body = await response.json();
          entry.status = response.status;
          entry.rev = body.rev;
          entry.key = body.member_key;
          entry.reset = body.reset === true;
          entry.rows = Array.isArray(body.rows) ? body.rows.length : undefined;
          return {status: response.status, body};
        } finally {
          inflight -= 1;
        }
      })();
    }}}},
  };
  const ctx = {window: win, document, URL, URLSearchParams, AbortController, TextEncoder, Response, fetch,
    queueMicrotask, console,
    setTimeout(fn, ms = 0) {
      const id = ++timerSeq;
      if (!disposed) timeouts.set(id, {fn, ms: Number(ms) || 0});
      return id;
    },
    clearTimeout(id) { timeouts.delete(id); },
    setInterval(fn, ms) {
      const id = ++timerSeq;
      if (!disposed) timers.set(id, {fn, ms: Number(ms) || 0});
      return id;
    },
    clearInterval(id) { timers.delete(id); }};
  for (const file of ['member-chat.js', 'member-rules.js', 'board-request.js', 'peer-chat.js']) {
    runInNewContext(readFileSync(new URL(file, web), 'utf8'), ctx);
  }
  // 真的 putRow 外面包一层，只为了在节点上记下行号，断言时能从 DOM 读回是哪一行。
  const panel = win.FleetPeerChat.panel;
  const realPutRow = panel.putRow;
  panel.putRow = (items, rows, key, row, order, message = true) => {
    const entry = realPutRow(items, rows, key, row, order, message);
    if (entry) entry.node.dataset.rowId = key;
    return entry;
  };
  runInNewContext(readFileSync(new URL('owner-room.js', web), 'utf8'), ctx);
  const room = win.FleetOwnerRoom.connect({
    home: host,
    mount(destination, pane) {
      const anchor = destination.children.find(node => node.id === 'memberTranscript');
      anchor.after(pane);
    },
    tabsHost: () => tabsHost,
    change() {},
    requestID: () => 'say-' + (++requestIds),
    paintDelivery: paintDelivery || ((foot, item) => {
      foot.dataset.deliveryStatus = item.deliveryStatus;
      foot.textContent = String(item.deliveryStatus);
      paints.push({id: item.deliveryId, key: item.recipientKey, status: item.deliveryStatus});
    }),
    nextVisible: () => true,
    onExternalResult() {},
  });
  const pane = () => host.children.find(node => node.id === 'ownerRoomPane');
  const logPane = () => pane().children.find(node => node.cls === 'chat-transcript member-transcript');
  const items = () => logPane().children.find(node => node.cls === 'chat-items');
  const box = () => pane().children.find(node => node.cls === 'composer-wrap')
    .children.find(node => node.cls === 'composer').children.find(node => node.cls === 'composer-well')
    .children.find(node => node.name === 'textarea');
  const sendButton = () => pane().children.find(node => node.cls === 'composer-wrap')
    .children.find(node => node.cls === 'composer').children.find(node => node.cls === 'composer-well')
    .children.find(node => node.cls === 'cbar').children.find(node => node.cls === 'cright').children[0];
  const settle = async () => {
    for (let i = 0; i < 3; i += 1) await immediate();
    while (inflight > 0) await immediate();
    await immediate();
    await immediate();
  };
  return {
    room, win, F, document, host, timers, timeouts, sent, paints, requestLog, settle, box, sendButton,
    log: logPane,
    rendered: () => items().children.map(node => {
      const content = node.firstChild;
      const foot = content.children.find(node => node.cls === 'delivery-tag');
      return {id: node.dataset.rowId, seq: Number(node.dataset.seq), direction: node.dataset.direction,
        text: content.children[1].textContent,
        delivery: foot && !foot.hidden ? foot.dataset.deliveryStatus : null};
    }),
    overlap(count) { overlaps = count; },
    async tick(ms = 2000) {
      for (const [id, entry] of [...timeouts.entries()]) {
        if (!timeouts.has(id)) continue;
        if (entry.ms <= ms) {
          timeouts.delete(id);
          await entry.fn();
        }
      }
      for (const [id, {fn, ms: period}] of [...timers.entries()]) {
        if (!timers.has(id)) continue;
        if (period === ms) await fn();
      }
      await settle();
    },
    dispose() {
      disposed = true;
      timeouts.clear();
      timers.clear();
      try { room.sync(null, host); } catch { /* ignore during teardown */ }
    },
    type(text) {
      const input = box();
      input.value = text;
      for (const fn of input.listeners.input || []) fn();
    },
  };
}
