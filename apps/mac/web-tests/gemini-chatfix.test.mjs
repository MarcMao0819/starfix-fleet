import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import test from 'node:test';
import { runInNewContext } from 'node:vm';
import { appendMessages } from '../Sources/FleetApp/Resources/web/chat.js';

const require = createRequire(import.meta.url);
const { batchUrl, createPuller, createStore } = require('../Sources/FleetApp/Resources/web/live-pull.js');

const board = 'http://127.0.0.1:8793/api/board';
const clientHtml = readFileSync(new URL('../Sources/FleetApp/Resources/web/client.html', import.meta.url), 'utf8');
const askTranscriptSource = clientHtml.match(/function askTranscript\(url, timeoutMs\) \{[\s\S]*?\n  \}/);

class Node {
  constructor(document, tag) {
    this.ownerDocument = document;
    this.tag = tag;
    this.children = [];
    this.attributes = {};
    this.dataset = {};
    this.style = {};
    this.events = {};
    this.hidden = false;
    this.scrollTop = 0;
    this.clientHeight = 70;
    this.classList = { add: name => { this.className = name; } };
  }

  append(...children) { this.children.push(...children); }
  prepend(node) { this.children.unshift(...node.children); }
  replaceChildren(...children) { this.children = children; }
  get lastElementChild() { return this.children.at(-1); }
  set textContent(text) { this.children = [text]; }
  get textContent() { return this.children.map(child => typeof child === 'string' ? child : child.textContent).join(''); }
  get scrollHeight() { return this.all(node => node.tag === 'article').length * 48; }
  setAttribute(key, value) { this.attributes[key] = value; }
  addEventListener(event, handler) { this.events[event] = handler; }
  all(predicate) {
    const found = predicate(this) ? [this] : [];
    for (const child of this.children) {
      if (child instanceof Node) found.push(...child.all(predicate));
    }
    return found;
  }
  find(tag) { return this.all(node => node.tag === tag)[0]; }
  class(name) { return this.all(node => node.className?.split(' ').includes(name))[0]; }
}

function fixture() {
  const document = {
    createElement: tag => new Node(document, tag),
    createDocumentFragment: () => new Node(document, 'fragment'),
    defaultView: { navigator: { clipboard: { writeText: async () => {} } } },
  };
  const el = document.createElement('section');
  Object.defineProperty(el, 'scrollTop', {
    get: () => el.top || 0,
    set: value => { el.top = Math.max(0, Math.min(value, el.scrollHeight - el.clientHeight)); },
  });
  return el;
}

const message = (id, text, role = 'assistant') => ({ id, type: 'text', role, text });
const at = (id, time, text) => ({ ...message(id, text), time });
const cardTool = (id, type, status, summary, name = 'Read') => ({
  id, role: 'tool', type, text: '',
  tool: { call_id: 'call-1', name, summary, status, preview: status === 'ok' ? 'out' : '' },
});

function askTranscript(response) {
  assert.ok(askTranscriptSource, 'askTranscript must exist in client.html');
  const out = {};
  runInNewContext(askTranscriptSource[0] + '; out.askTranscript = askTranscript;', {
    Date, Math, Error, Promise, JSON, String,
    location: { protocol: 'http:' },
    AbortController: class { constructor() { this.signal = {}; } abort() {} },
    setTimeout: () => 1,
    clearTimeout: () => {},
    fetch: () => Promise.resolve({
      ok: response.ok,
      status: response.status,
      json: response.json || (async () => response.body),
    }),
    transcriptSeq: 0,
    transcriptWaits: new Map(),
    F: { postNative() { return true; } },
    out,
  });
  return out.askTranscript('http://127.0.0.1:8793/api/transcripts?batch=%5B%5D', 4000);
}

function memberPullCovered() {
  const line = clientHtml.split('\n').find(row =>
    /covered:\s*\(\)\s*=>\s*\(windowCovered \|\| document\.hidden\)/.test(row) && row.includes('FleetModules'));
  assert.ok(line, 'member pull covered gate must stay in client.html');
  const expression = line.trim().replace(/^covered:\s*/, '').replace(/,\s*$/, '');
  return new Function('windowCovered', 'document', 'window', `return (${expression});`);
}

test('GEMINI-CHATFIX A: streaming a code block keeps its text', () => {
  const el = fixture();
  const partial = '```python\nprint(1)\n';
  const full = '```python\nprint(1)\nprint(2)\n```';
  appendMessages(el, [message('code', partial)]);
  const row = el.find('article');
  const opened = el.find('pre').find('code');
  assert.equal(opened.textContent, 'print(1)\n');
  appendMessages(el, [message('code', full)]);
  const code = el.find('pre').find('code');
  assert.equal(el.find('article'), row);
  assert.equal(code.textContent, 'print(1)\nprint(2)');
  assert.ok(code.children.some(child => typeof child === 'string' && child.includes('print(2)')));
  assert.equal(el.all(node => node.className === 'chat-code').length, 1);
});

test('GEMINI-CHATFIX B: a specific tool summary survives a tool name or a shorter prefix', () => {
  const el = fixture();
  const specific = 'Read sample.txt lines 1-40';
  appendMessages(el, [cardTool('a', 'tool_call', 'pending', specific)]);
  const caption = el.class('chat-tool-caption');
  assert.equal(caption.textContent, specific);
  appendMessages(el, [cardTool('b', 'tool_result', 'ok', 'Read')]);
  assert.equal(caption.textContent, specific);
  assert.equal(el.class('chat-tool-status').textContent, '成功');
  appendMessages(el, [cardTool('c', 'tool_result', 'ok', '')]);
  assert.equal(caption.textContent, specific);
  appendMessages(el, [cardTool('d', 'tool_result', 'ok', 'Read sample.txt')]);
  assert.equal(caption.textContent, specific);
  appendMessages(el, [cardTool('e', 'tool_result', 'ok', 'Read sample.txt lines 1-40 and the header')]);
  assert.equal(caption.textContent, 'Read sample.txt lines 1-40 and the header');
  appendMessages(el, [cardTool('f', 'tool_result', 'ok', 'Grep notes', 'Grep')]);
  assert.equal(caption.textContent, 'Grep notes');
});

test('GEMINI-CHATFIX C: identical time dividers are not redrawn, and a new gap still inserts one', () => {
  const el = fixture();
  const start = new Date(1999, 0, 2, 9, 0, 0).getTime();
  appendMessages(el, [at('a', start, 'first')], 'zh');
  const items = el.class('chat-items');
  const sep = items.children.find(node => node.className === 'chat-time-sep');
  const row = items.children.find(node => node.dataset?.messageId === 'a');
  let redraws = 0;
  const original = items.replaceChildren.bind(items);
  items.replaceChildren = (...nodes) => { redraws += 1; return original(...nodes); };
  appendMessages(el, [at('b', start + 60_000, 'same window')], 'zh');
  assert.equal(redraws, 0);
  assert.equal(items.children.find(node => node.className === 'chat-time-sep'), sep);
  assert.equal(items.children.find(node => node.dataset?.messageId === 'a'), row);
  assert.equal(items.children.filter(node => node.className === 'chat-time-sep').length, 1);
  appendMessages(el, [at('c', start + 6 * 60_000, 'next window')], 'zh');
  assert.equal(redraws, 1);
  assert.equal(items.children.filter(node => node.className === 'chat-time-sep').length, 2);
  assert.equal(items.children.find(node => node.dataset?.messageId === 'a'), row);
});

test('GEMINI-CHATFIX D: a non-2xx transcript reason is returned as data and does not invent or erase records', async () => {
  const shapes = [
    { status: 400, body: { error: 'bad-query', reason: '聊天记录读取失败，稍后会重试' } },
    { status: 500, body: { error: '聊天记录读取失败，稍后会重试', reason: '聊天记录读取失败，稍后会重试' } },
    { status: 504, body: { error: '读取聊天记录超时，稍后会重试', reason: '读取聊天记录超时，稍后会重试' } },
  ];
  for (const shape of shapes) {
    const page = await askTranscript({ ok: false, status: shape.status, body: shape.body });
    assert.equal(page.reason, shape.body.reason);
    assert.equal(page.error, shape.body.error);
    assert.equal(page.members, undefined);
  }
  await assert.rejects(askTranscript({ ok: false, status: 500, body: { error: 'plain', reason: '   ' } }));
  await assert.rejects(askTranscript({ ok: false, status: 500, body: { error: 'plain' } }));
  await assert.rejects(askTranscript({
    ok: false,
    status: 403,
    json: async () => { throw new SyntaxError('not json'); },
  }));
  const ok = await askTranscript({ ok: true, status: 200, body: { members: { crew: { messages: [] } } } });
  assert.deepEqual(ok.members.crew.messages, []);

  const earlierSource = clientHtml.match(/function loadEarlier\(gen, cursor\) \{[\s\S]*?\n  \}/);
  assert.ok(earlierSource, 'loadEarlier must exist in client.html');
  let remembered = 0;
  const earlierPages = {
    current: async () => ({ error: 'bad-query', reason: '聊天记录读取失败，稍后会重试' }),
  };
  const earlierOut = {};
  runInNewContext(earlierSource[0] + '; out.loadEarlier = loadEarlier;', {
    Error, Promise,
    F: { state: { boardUrl: 'http://127.0.0.1:8793/api/board' } },
    ownerRoom: { open: false },
    memberTranscriptOptions: {},
    memberSession: {
      beforeUrl: () => 'http://127.0.0.1:8793/api/transcript?member=crew&before=b1',
      snapshot: () => ({ generation: 1, key: 'crew' }),
    },
    askTranscript: (...args) => earlierPages.current(...args),
    liveStore: { rememberEarlier() { remembered += 1; } },
    out: earlierOut,
  });
  await assert.rejects(earlierOut.loadEarlier(1, 'b1'), /聊天记录读取失败/);
  assert.equal(remembered, 0);
  earlierPages.current = async () => ({ messages: [{ id: 'o', text: '更早' }], before: 'b0' });
  const older = await earlierOut.loadEarlier(1, 'b1');
  assert.equal(older.messages[0].text, '更早');
  assert.equal(remembered, 1);

  const timeout = shapes[2].body;
  let now = 20_000;
  const store = createStore(() => now);
  store.absorb('crew', {
    messages: [message('m1', '已有的一句')],
    after: 'c1',
    before: 'b1',
    reason: '',
  }, '');
  const kept = store.slot('crew');
  kept.older = [message('old', '更早的一句')];
  const applied = [];
  const puller = createPuller({
    store,
    ask: () => Promise.resolve(timeout),
    roster: () => [{ key: 'crew', working: false }, { key: 'empty', working: false }],
    openKey: () => 'crew',
    covered: () => false,
    batchUrl: (items, viewing) => batchUrl(board, items, viewing),
    onApplied: entries => applied.push(entries),
  });
  try {
    puller.start();
    await new Promise(resolve => setTimeout(resolve, 80));
    assert.deepEqual(store.slot('crew').messages.map(item => item.text), ['已有的一句']);
    assert.deepEqual(store.slot('crew').older.map(item => item.text), ['更早的一句']);
    assert.equal(store.slot('crew').before, 'b1');
    assert.equal(store.slot('crew').after, 'c1');
    const empty = store.asPage('empty');
    assert.deepEqual(empty.messages, []);
    assert.equal(empty.reason, timeout.reason);
    assert.equal(JSON.stringify(empty).includes('已有的一句'), false);
    const painted = applied.flat();
    assert.deepEqual(painted.map(entry => entry.key), ['empty']);
    assert.equal(painted[0].page.messages.length, 0);
  } finally {
    puller.stop();
  }
});

test('GEMINI-CHATFIX E: a hidden main window stops pulling unless the member panel itself is out', async () => {
  const factory = memberPullCovered();
  const gate = ({ memberOut, windowCovered = false, hidden = false }) => factory(windowCovered, { hidden }, {
    FleetModules: {
      hasPanels: () => true,
      memberOnDesktop: () => memberOut,
    },
  })();
  assert.equal(gate({ memberOut: false, windowCovered: true }), true);
  assert.equal(gate({ memberOut: false, hidden: true }), true);
  assert.equal(gate({ memberOut: true, windowCovered: true, hidden: true }), false);
  assert.equal(gate({ memberOut: false }), false);

  async function sample(memberOut) {
    let now = 30_000;
    const store = createStore(() => now);
    const asked = [];
    const puller = createPuller({
      store,
      ask: (url) => {
        asked.push(url);
        return Promise.resolve({ members: { crew: { messages: [], after: 'a1', reason: '' } } });
      },
      roster: () => [{ key: 'crew' }],
      openKey: () => 'crew',
      covered: () => gate({ memberOut, windowCovered: true }),
      batchUrl: (items, viewing) => batchUrl(board, items, viewing),
    });
    try {
      puller.start();
      await new Promise(resolve => setTimeout(resolve, 80));
      now += 1000;
      puller.kick();
      await new Promise(resolve => setTimeout(resolve, 80));
      return asked.slice();
    } finally {
      puller.stop();
    }
  }

  const stopped = await sample(false);
  const kept = await sample(true);
  assert.equal(stopped.length, 1);
  assert.equal(new URL(stopped[0]).searchParams.has('viewing'), false);
  assert.equal(kept.length, 2);
  assert.equal(new URL(kept[0]).searchParams.get('viewing'), 'crew');
  assert.equal(new URL(kept[1]).searchParams.get('viewing'), 'crew');
});
