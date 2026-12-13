import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import test from 'node:test';
import { runInNewContext } from 'node:vm';

const require = createRequire(import.meta.url);
import { activityLine, appendMessages, configureTranscript, parseTimeMs, formatTimeDivider, renderTranscript, setTranscriptActivity, syncPending }
  from '../Sources/FleetApp/Resources/web/chat.js';

// A small DOM double keeps the component tests runnable without a browser dependency.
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
  const clips = [];
  const document = {
    createElement: tag => new Node(document, tag),
    createDocumentFragment: () => new Node(document, 'fragment'),
    defaultView: { navigator: { clipboard: { writeText: async text => { clips.push(text); } } } },
  };
  const el = document.createElement('section');
  Object.defineProperty(el, 'scrollTop', {
    get: () => el.top || 0,
    set: value => { el.top = Math.max(0, Math.min(value, el.scrollHeight - el.clientHeight)); },
  });
  return { el, clips };
}

const message = (id, text, role = 'assistant') => ({ id, type: 'text', role, text });
const tool = (id, call_id, type, status, preview = '') => ({
  id, role: 'tool', type, text: '', tool: { call_id, name: 'Read', summary: 'Read sample.txt', status, preview },
});

test('safe Markdown supports paragraphs, headings, lists, code, tables, quotes and links', async () => {
  const { el, clips } = fixture();
  const body = [
    '## Observatory',
    'Use **bright** stars, *clear* skies and `notes`.',
    '',
    '- North',
    '- South',
    '',
    '3. Open',
    '4. Close',
    '',
    '> Clear night.',
    '',
    '| Key | Value |',
    '| --- | :---: |',
    '| Sky | Clear |',
    '',
    '```python',
    'print("<star>")',
    '```',
    '',
    '[Map](https://example.test/map) [Bad](javascript:alert) <img src=x onerror=alert(1)>',
  ].join('\n');
  renderTranscript(el, [message('a', body), message('b', '  user\ntext ', 'user')], 'en');
  assert.equal(el.find('h2').textContent, 'Observatory');
  assert.equal(el.find('strong').textContent, 'bright');
  assert.equal(el.find('em').textContent, 'clear');
  assert.equal(el.find('code').textContent, 'notes');
  assert.equal(el.find('ul').children.length, 2);
  assert.equal(el.find('ol').attributes.start, '3');
  assert.equal(el.find('blockquote').textContent, 'Clear night.');
  assert.equal(el.find('th').textContent, 'Key');
  assert.equal(el.find('td').textContent, 'Sky');
  assert.equal(el.find('a').attributes.href, 'https://example.test/map');
  assert.equal(el.all(node => node.tag === 'a').length, 1);
  assert.equal(el.find('img'), undefined);
  assert.match(el.textContent, /<img src=x/);
  assert.equal(el.class('chat-code-bar').find('span').textContent, 'python');
  await el.class('chat-copy').events.click();
  assert.deepEqual(clips, ['print("<star>")']);
  assert.equal(el.class('chat-copy').textContent, 'Copied');
  assert.equal(el.class('chat-bubble').textContent, '  user\ntext ');
});

test('tool results update retained cards and consecutive tools collapse', () => {
  const { el } = fixture();
  const messages = [tool('a', 'call-a', 'tool_call', 'pending'),
    tool('b', 'call-a', 'tool_result', 'ok', 'preview'),
    tool('c', 'call-b', 'tool_call', 'pending'),
    tool('d', 'call-b', 'tool_result', 'failed', 'second preview')];
  renderTranscript(el, messages.slice(0, 1));
  const first = el.class('chat-tool');
  appendMessages(el, messages);
  assert.equal(el.class('chat-tool'), first);
  const group = el.class('chat-tool-group');
  assert.equal(group.open, false);
  assert.equal(group.find('summary').textContent, '做了 2 步');
  assert.equal(group.children.length, 3);
  assert.equal(first.class('chat-tool-preview').textContent, 'preview');
  assert.equal(first.class('chat-tool-status').textContent, '成功');
  assert.equal(group.children[2].class('chat-tool-status').textContent, '失败');
  group.open = true;
  first.open = true;
  appendMessages(el, messages);
  assert.equal(el.class('chat-tool-group'), group);
  assert.equal(group.open, true);
  assert.equal(first.open, true);
});

test('incremental rendering follows the bottom and preserves an older viewport', async () => {
  const { el } = fixture();
  const rows = Array.from({ length: 10 }, (_, i) => message('m' + i, 'sample ' + i));
  renderTranscript(el, rows);
  const article = el.find('article');
  assert.equal(el.scrollTop, el.scrollHeight - el.clientHeight);
  renderTranscript(el, rows);
  assert.equal(el.find('article'), article);
  let queries = 0;
  configureTranscript(el, { before: 'first', loadBefore: async cursor => {
    assert.equal(cursor, 'first');
    queries++;
    return { before: null, messages: [message('older', 'Earlier'), rows[0]] };
  } });
  el.scrollTop = 80;
  el.events.scroll();
  appendMessages(el, [message('new', 'New')]);
  assert.equal(el.scrollTop, 80);
  const jump = el.class('chat-jump');
  assert.equal(jump.hidden, false);
  jump.events.click();
  assert.equal(el.scrollTop, el.scrollHeight - el.clientHeight);
  appendMessages(el, [message('newer', 'Newer')]);
  assert.equal(el.scrollTop, el.scrollHeight - el.clientHeight, 'back at the bottom, it follows again');
  el.scrollTop = 0;
  el.events.wheel({ deltaY: -100 });
  el.events.scroll();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(queries, 1);
  assert.equal(el.find('article').dataset.messageId, 'older');
  assert.equal(el.scrollTop, 48);
  assert.equal(el.all(node => node.tag === 'article')[1], article);
});

test('empty sessions, activity and very long messages', () => {
  const { el } = fixture();
  renderTranscript(el, [], 'en');
  assert.equal(el.class('chat-empty').textContent, 'No messages yet');
  assert.equal(el.class('chat-empty').hidden, false);
  const activity = { member: 'worker', working: true };
  setTranscriptActivity(el, activity, 'en');
  assert.equal(el.class('chat-working').textContent, '✽Working…');
  activity.usage = { tokens: { live: [{ member: 'other', verb: 'Other' }, { member: 'worker', verb: 'Calculating' }] } };
  setTranscriptActivity(el, activity, 'en');
  assert.equal(el.class('chat-working-text').textContent, 'Calculating…');
  setTranscriptActivity(el, { ...activity, working: false }, 'en');
  assert.equal(el.class('chat-working').hidden, true);
  // The transcript's own activity wins over the board: it knows when the turn began and what it has written.
  const since = Date.now() / 1000 - 400;
  setTranscriptActivity(el, { member: 'worker', working: false, activity: { working: true, since, tokens: 12000 } }, 'en');
  assert.equal(el.class('chat-working').hidden, false);
  assert.match(el.class('chat-working-text').textContent, /^Working… \(6m 4\ds · ↓ 12\.0k tokens\)$/);
  setTranscriptActivity(el, { member: 'worker', working: true, activity: { working: false } }, 'en');
  assert.equal(el.class('chat-working').hidden, true);
  const long = '🌙'.repeat(100_000);
  appendMessages(el, [message('long', long)], 'en');
  assert.equal(el.find('article').textContent, long);
  assert.equal(el.class('chat-empty').hidden, true);
});

test('the working line reads like the terminal one', () => {
  const zh = { working: '干活中', elapsed: (m, s) => m ? `${m}分${s}秒` : `${s}秒`,
    tokens: n => `↓ ${n >= 10000 ? `${(n / 10000).toFixed(1)}万` : n} 词元` };
  const now = 1_000_000_000;
  assert.equal(activityLine(zh, { since: now / 1000 - 400, tokens: 12000 }, now), '干活中… (6分40秒 · ↓ 1.2万 词元)');
  assert.equal(activityLine(zh, { since: now / 1000 - 9, tokens: 0 }, now), '干活中… (9秒)');
  assert.equal(activityLine(zh, { verb: 'Calculating' }, now), 'Calculating…');
  assert.equal(activityLine(zh, { since: now / 1000 + 5, tokens: 850 }, now), '干活中… (0秒 · ↓ 850 词元)');
  const { el } = fixture();
  renderTranscript(el, [message('a', 'sample')], 'zh');
  setTranscriptActivity(el, { member: 'worker', activity: { working: true, since: Date.now() / 1000 - 400, tokens: 12000 } }, 'zh');
  assert.match(el.class('chat-working-text').textContent, /^干活中… \(6分4\d秒 · ↓ 1\.2万 词元\)$/);
});

test('verified assistant paths and Markdown labels open local deliveries with literal Unicode and punctuation', () => {
  const { el } = fixture();
  const file = '/tmp/演示 **(A)**.html';
  const md = '[预览](<' + file + '>)';
  const prefix = '📄 交付 ';
  const mid = '，另见 `';
  const body = prefix + md + mid + file + '`';
  const start = Array.from(prefix).length;
  const next = start + md.length + mid.length;
  const files = [{ start, end: start + md.length, label: '预览', path: file },
    { start: next, end: next + file.length, label: file, path: file }];
  renderTranscript(el, [{ ...message('a', body), files }, { ...message('b', body, 'user'), files }]);
  const links = el.all(node => node.tag === 'a');
  assert.deepEqual(links.map(node => node.textContent), ['预览', file]);
  for (const link of links) assert.equal(link.attributes.href, 'fleet-delivery:' + encodeURIComponent(file));
  assert.equal(el.find('code').textContent, file);
  assert.equal(el.class('chat-user').textContent, body);
});

test('user bubbles strip Claude pasted_content tags and leading/trailing blank lines while preserving body', () => {
  const { el } = fixture();
  const longSingleLine = '长'.repeat(6620);
  renderTranscript(el, [
    message('p1', '\n\n<pasted_content id="663c">舰员守则\n第一条：只做任务书写的活</pasted_content id="663c">\n', 'user'),
    message('c1', '<timestamp>Thursday, Mar 14, 2024, 10:28 PM (UTC+8)</timestamp>\n<user_query>\n测试 Cursor 气泡\n</user_query>\n', 'user'),
    message('l1', `\n\n<pasted_content id="663c">${longSingleLine}</pasted_content id="663c">\n`, 'user'),
    message('a1', '收到，已去掉 `<pasted_content id="663c">` 和 `<user_query>` 标记。', 'assistant'),
  ]);
  const bubbles = el.all(node => node.className === 'chat-bubble');
  assert.equal(bubbles[0].textContent, '舰员守则\n第一条：只做任务书写的活');
  assert.equal(bubbles[1].textContent, '测试 Cursor 气泡');
  assert.equal(bubbles[2].textContent, longSingleLine);
  assert.match(el.find('code').textContent, /<pasted_content id="663c">/);
});

test('activity verbs and tool prefixes translate to English in English mode', () => {
  const { el } = fixture();
  renderTranscript(el, [{
    id: 't1', role: 'tool', type: 'tool_call', text: '',
    tool: { call_id: 'c1', name: 'Bash', summary: '跑命令 pwd', status: 'pending' },
  }], 'en');
  assert.equal(el.class('chat-tool-caption').textContent, 'Run pwd');
  setTranscriptActivity(el, {
    member: 'worker', working: true,
    usage: { tokens: { live: [{ member: 'worker', verb: '跑命令…', action: 'shell' }] } },
  }, 'en');
  assert.equal(el.class('chat-working-text').textContent, 'Running a command…');
  setTranscriptActivity(el, {
    member: 'worker', working: true,
    usage: { tokens: { live: [{ member: 'worker', verb: '改文件…' }] } },
  }, 'en');
  assert.equal(el.class('chat-working-text').textContent, 'Editing files…');
});

test('thinking blocks start collapsed and expand to show full text alongside replies', () => {
  const { el } = fixture();
  renderTranscript(el, [
    { id: 't1', role: 'assistant', type: 'thinking', text: 'First inspect **files** before editing.' },
    message('r1', 'Done inspecting.'),
  ], 'zh');
  const thinking = el.class('chat-thinking');
  assert.equal(thinking.tag, 'details');
  assert.equal(thinking.open, false);
  assert.equal(thinking.class('chat-thinking-title').textContent, '思考');
  assert.equal(thinking.class('chat-thinking-body').textContent, 'First inspect files before editing.');
  assert.equal(el.all(node => node.tag === 'article').length, 1);
  assert.equal(el.find('article').textContent, 'Done inspecting.');
  thinking.open = true;
  assert.equal(thinking.open, true);

  const en = fixture();
  renderTranscript(en.el, [
    { id: 't2', role: 'assistant', type: 'thinking', text: 'Checking tool output.' },
  ], 'en');
  const enThinking = en.el.class('chat-thinking');
  assert.equal(enThinking.open, false);
  assert.equal(enThinking.class('chat-thinking-title').textContent, 'Thinking');
  assert.equal(enThinking.class('chat-thinking-body').textContent, 'Checking tool output.');
});

test('activity line falls back to activity action and verb when usage has no live row', () => {
  const { el } = fixture();
  const since = Date.now() / 1000 - 590;
  setTranscriptActivity(el, {
    member: 'agy-crew',
    working: false,
    usage: { tokens: { live: [] } },
    activity: { working: true, since, tokens: 17000, action: 'shell', verb: '跑命令…' },
  }, 'zh');
  assert.equal(el.class('chat-working').hidden, false);
  assert.match(el.class('chat-working-text').textContent, /^跑命令… \(9分5\d秒 · ↓ 1\.7万 词元\)$/);

  setTranscriptActivity(el, {
    member: 'agy-crew',
    usage: { tokens: { live: [] } },
    activity: { working: true, since, tokens: 17000, action: 'shell', verb: '跑命令…' },
  }, 'en');
  assert.match(el.class('chat-working-text').textContent, /^Running a command… \(9m 5\ds · ↓ 17\.0k tokens\)$/);

  setTranscriptActivity(el, {
    member: 'agy-crew',
    activity: { working: true, since: Date.now() / 1000 - 12, tokens: 450, action: 'thinking' },
  }, 'zh');
  assert.match(el.class('chat-working-text').textContent, /^思考中… \(1\d秒 · ↓ 450 词元\)$/);

  setTranscriptActivity(el, {
    member: 'agy-crew',
    activity: { working: true, verb: '整理中…' },
  }, 'zh');
  assert.equal(el.class('chat-working-text').textContent, '整理中…');
});

test('member transcripts sync pending messages without delivery dependencies', () => {
  const window = { MemberLive: { KEEP: 10 }, MemberChat: { reasonText: () => '' } };
  const source = new URL('../Sources/FleetApp/Resources/web/member-transcripts.js', import.meta.url);
  runInNewContext(readFileSync(source, 'utf8'), { window });
  const renderer = { configureTranscript, appendMessages, syncPending, viewingHistory: () => false };
  for (const optional of [{}, { recipient: 'pilot', deliveries: [], paintDelivery: true },
    { recipient: () => 'pilot', deliveries: [], paintDelivery: true }]) {
    const { el } = fixture();
    const page = { messages: [message('reply', 'Ready')] };
    const transcripts = window.MemberTranscripts.create({
      main: el, chat: () => renderer, lang: () => 'en', page: () => page, ...optional,
    });
    transcripts.update(page, true);
    transcripts.receipts([{ id: 'failed', status: 'failed', text: 'Please confirm' }]);
    assert.match(el.textContent, /Ready/);
    assert.match(el.textContent, /Please confirm/);
    assert.equal(el.class('delivery-tag'), undefined);
  }
});

test('a written row keeps its label until the later stage, without a resend prompt', () => {
  const { stageNote, deliveryNote } = require('../Sources/FleetApp/Resources/web/member-chat.js');
  const { Fleet } = require('../Sources/FleetApp/Resources/web/fleet.js');
  const paint = (tag, item, lang) => {
    const staged = stageNote(item.deliveryStage, item.deliveryEvidence, item.deliveryQueue);
    tag.textContent = Fleet.tr(staged || deliveryNote(item.deliveryStatus, true), lang);
    tag.dataset.deliveryStatus = item.deliveryStatus;
  };
  const { el } = fixture();
  const written = { deliveryId: 'say-1', recipientKey: 'pilot', text: '核对窗口', deliveryStatus: 'delivered', deliveryStage: 'written', deliveryEvidence: 'transcript' };
  syncPending(el, [], 'zh', [written], paint, 'pilot');
  assert.match(el.textContent, /已写入/);
  assert.equal(el.textContent.includes('请先查看对话再重发'), false);
  const unconfirmed = { ...written, deliveryStatus: 'unconfirmed', deliveryStage: 'unconfirmed', deliveryEvidence: 'screen' };
  syncPending(el, [], 'zh', [unconfirmed], paint, 'pilot');
  assert.match(el.textContent, /未确认（读屏），请先查看对话再重发/);
  const delivered = { ...written, deliveryStage: 'delivered', deliveryEvidence: 'transcript' };
  syncPending(el, [], 'zh', [delivered], paint, 'pilot');
  assert.match(el.textContent, /已送达/);
  assert.equal(el.textContent.includes('已写入'), false);
  assert.equal(el.textContent.includes('请先查看对话再重发'), false);
  const english = fixture();
  const base = { deliveryId: 'say-2', recipientKey: 'pilot', text: '另一句', deliveryStatus: 'unconfirmed', deliveryStage: 'unconfirmed', deliveryEvidence: 'screen' };
  syncPending(english.el, [], 'en', [{ ...base, deliveryStatus: 'delivered', deliveryStage: 'written', deliveryEvidence: 'transcript' }], paint, 'pilot');
  syncPending(english.el, [], 'en', [base], paint, 'pilot');
  assert.match(english.el.textContent, /Unconfirmed \(screen check\)\. Check the conversation before resending\./);
  syncPending(english.el, [], 'en', [{ ...base, deliveryStatus: 'delivered', deliveryStage: 'delivered', deliveryEvidence: 'transcript' }], paint, 'pilot');
  assert.match(english.el.textContent, /Delivered/);
  assert.equal(english.el.textContent.includes('Unconfirmed'), false);
  assert.equal(english.el.textContent.includes('screen check'), false);
});

test('直投落盘后在唯一原生气泡上更新阶段，回执移出时保留原文', () => {
  const text = '请核对\n最后一行';
  const wrapped = `<pasted_content id="a2b3">\n${text}\n</pasted_content id="a2b3">`;
  const paint = (tag, item) => { tag.textContent = item.deliveryStage; };
  for (const first of ['written', 'unconfirmed', 'delivered']) {
    const { el } = fixture();
    const rows = () => el.all(node => node.tag === 'article');
    const update = stage => syncPending(el, [], 'zh', [{
      deliveryId: 'say-one', recipientKey: 'pilot', text, deliveryStage: stage,
      deliveryStatus: stage === 'written' ? 'delivered' : stage, deliveryEvidence: 'transcript',
    }], paint, 'pilot');
    if (first !== 'delivered') {
      update(first);
      assert.equal(rows().length, 1);
      assert.equal(el.class('delivery-tag').textContent, first);
    }
    appendMessages(el, [message('input', wrapped, 'user'), message('answer', text)]);
    const original = rows().find(row => row.dataset.messageId === 'input');
    for (const stage of [first, 'delivered', 'delivered']) {
      update(stage);
      assert.deepEqual(rows().map(row => row.dataset.messageId), ['input', 'answer']);
      assert.equal(rows()[0], original);
      assert.equal(original.dataset.text, wrapped);
      assert.equal(original.class('delivery-tag').textContent, stage);
      assert.equal(el.all(node => node.className === 'delivery-tag').length, 1);
    }
    syncPending(el, [], 'zh', [], paint, 'pilot');
    assert.equal(rows()[0], original);
    assert.equal(rows().length, 2);
    assert.equal(el.class('delivery-tag'), undefined);
  }
});

test('直投不按正文认领更早的输入、同文多条或另一条排队消息', () => {
  const text = '同一句';
  const at = 1797000000;
  const item = { deliveryId: 'say-one', recipientKey: 'pilot', text, at,
    deliveryStatus: 'delivered', deliveryStage: 'written', deliveryEvidence: 'transcript' };
  const native = (id, time) => ({ ...message(id, text, 'user'), time });
  for (const [inputs, extra] of [
    [[native('old', at - 60)], []],
    [[native('one', at), native('two', at + 1)], []],
    [[native('one', at)], [{ ...item, deliveryId: 'say-two', deliveryStatus: 'queued', deliveryStage: 'queued' }]],
  ]) {
    const { el } = fixture();
    renderTranscript(el, inputs);
    syncPending(el, [], 'zh', [item, ...extra], (tag, row) => { tag.textContent = row.deliveryStage; }, 'pilot');
    const rows = el.all(node => node.tag === 'article');
    assert.equal(rows.length, inputs.length + extra.length + 1);
    assert.equal(rows.filter(row => !row.dataset.placeholder && row.class('delivery-tag')).length, 0);
    assert.equal(rows.find(row => row.dataset.deliveryId === 'say-one').class('delivery-tag').textContent, 'written');
  }
});

function receiptScene(text = '继续') {
  const { el } = fixture();
  const at = 1797001000;
  const input = (id, time, body = text) => ({ ...message(id, body, 'user'), time });
  const segment = { ...message('seg-1', '新会话'), type: 'notice', kind: 'segment', at };
  const receipt = (deliveryId, deliveryStage, time) => ({
    deliveryId, recipientKey: 'pilot', text, at: time, deliveryStage, deliveryEvidence: 'screen',
    deliveryStatus: deliveryStage === 'written' ? 'delivered' : deliveryStage,
  });
  const rows = () => el.all(node => node.tag === 'article' && node.className.includes('chat-user'));
  const sync = (items, pending = []) => syncPending(el, pending, 'zh', items,
    (tag, item) => { tag.textContent = item.deliveryStage || item.deliveryStatus; }, 'pilot');
  return { el, at, input, segment, receipt, rows, sync };
}

test('上段直投不能标记新段同文输入，也不能补到新段末尾', () => {
  for (const stage of ['unconfirmed', 'written', 'delivered']) {
    const { el, at, input, segment, receipt, rows, sync } = receiptScene();
    renderTranscript(el, [segment, input('new-u', at + 60)]);
    sync([receipt('say-old', stage, at - 1000)]);
    assert.deepEqual(rows().map(row => row.dataset.messageId), ['new-u']);
    assert.equal(rows()[0].dataset.deliveryId, undefined, stage);
    assert.equal(el.class('delivery-tag'), undefined);
  }
});

test('新段不同文输入旁没有旧占位，仍在实时队列里的投递例外', () => {
  const { el, at, input, segment, receipt, rows, sync } = receiptScene();
  renderTranscript(el, [segment, input('new-other', at + 60, '别的事')]);
  const items = [receipt('old-unconf', 'unconfirmed', at - 1000), receipt('old-written', 'written', at - 1000)];
  sync(items);
  assert.deepEqual(rows().map(row => row.dataset.messageId), ['new-other']);
  sync(items, [{ id: 'old-written', status: 'queued', text: '继续' }]);
  assert.deepEqual(rows().map(row => row.dataset.messageId), ['old-written', 'new-other']);
  sync(items);
  assert.deepEqual(rows().map(row => row.dataset.messageId), ['new-other']);
});

test('回执时间缺失不认领带时间的原生输入，段首两秒内允许时差', () => {
  const { el, at, input, segment, receipt, rows, sync } = receiptScene();
  renderTranscript(el, [segment, input('new-u', at)]);
  sync([receipt('unknown', 'delivered', 0)]);
  assert.equal(rows()[0].dataset.deliveryId, undefined);
  sync([receipt('edge', 'delivered', at - 2)]);
  assert.equal(rows()[0].dataset.deliveryId, 'edge');
});

test('同段第二条同文直投先送达再落盘，原生两行齐全就撤掉占位', () => {
  for (const landedFirst of [true, false]) {
    const { el, at, input, receipt, rows, sync } = receiptScene('好的');
    renderTranscript(el, [input('u1', at)]);
    sync([receipt('say-2', 'written', at + 60)]);
    assert.deepEqual(rows().map(row => row.dataset.messageId), ['u1', 'say-2']);
    const delivered = receipt('say-2', 'delivered', at + 60);
    if (!landedFirst) {
      sync([delivered]);
      assert.equal(rows()[1].class('delivery-tag').textContent, 'delivered');
    }
    appendMessages(el, [input('u2', at + 61)]);
    sync([delivered]);
    sync([delivered]);
    assert.deepEqual(rows().map(row => row.dataset.messageId), ['u1', 'u2']);
    assert.equal(el.class('delivery-tag'), undefined);
  }
});

test('旧送达不占普通排队的唯一匹配，跨段回执也不影响本段直投', () => {
  for (const divided of [true, false]) {
    const { el, at, input, segment, receipt, rows, sync } = receiptScene();
    renderTranscript(el, [...(divided ? [segment] : []), input('new-u', at + 60)]);
    const old = receipt('say-old', 'delivered', at - 1000);
    sync([old], [{ id: 'pend-1', status: 'queued', text: '继续' }]);
    assert.deepEqual(rows().map(row => row.dataset.messageId), ['new-u']);
    assert.ok(rows()[0].class('chat-queued'));
    assert.equal(rows()[0].dataset.deliveryId, undefined);
    if (divided) {
      for (const stage of ['written', 'delivered']) {
        sync([old, receipt('say-new', stage, at + 59)]);
        assert.deepEqual(rows().map(row => row.dataset.messageId), ['new-u']);
        assert.equal(rows()[0].dataset.deliveryId, 'say-new');
        assert.equal(rows()[0].class('delivery-tag').textContent, stage);
      }
    }
  }
});

test('排队失败清掉旧阶段，原行不再占用另一个排队项的唯一匹配', () => {
  const { el, at, input, receipt, rows } = receiptScene();
  renderTranscript(el, [input('input', at)]);
  const item = Object.freeze({ ...receipt('q-fail', 'queued', at), deliveryQueue: 'cli' });
  let failed;
  syncPending(el, [{ id: 'q-fail', text: '继续', status: 'failed' }, { id: 'q-live', text: '继续', status: 'queued' }],
    'zh', [item], (_, row) => { failed = row; }, 'pilot');
  assert.equal(failed.deliveryStatus, 'queue-failed');
  for (const field of ['deliveryStage', 'deliveryEvidence', 'deliveryQueue']) assert.equal(field in failed, false);
  assert.equal(rows().length, 2);
  assert.ok(rows().find(row => row.dataset.messageId === 'input').class('chat-queued'));
});

test('不再跟踪显示灰字，不显示排队中', () => {
  const { el } = fixture();
  syncPending(el, [
    { id: 'lost-1', text: '这句已经不在排队', status: 'untracked' },
    { id: 'wait-1', text: '这句还排着', status: 'queued' },
  ]);
  const notes = el.all(node => node.className === 'chat-untracked');
  const tags = el.all(node => node.className === 'chat-queued');
  assert.equal(notes.length, 1);
  assert.equal(notes[0].textContent, '已不在排队，没核到送达');
  assert.equal(tags.length, 1);
  assert.equal(tags[0].textContent, '排队中');
  const lost = el.all(node => node.dataset && node.dataset.messageId === 'lost-1')[0];
  assert.equal(lost.all(node => node.className === 'chat-queued').length, 0);

  const shown = fixture();
  renderTranscript(shown.el, [{ id: 'real-1', role: 'user', type: 'text', text: '记录里已有这句' }]);
  syncPending(shown.el, [{ id: 'lost-real', text: '记录里已有这句', status: 'untracked' }]);
  const real = shown.el.all(node => node.dataset && node.dataset.messageId === 'real-1')[0];
  assert.equal(real.all(node => node.className === 'chat-untracked').length, 1);
  assert.equal(real.all(node => node.className === 'chat-queued').length, 0);
  assert.equal(shown.el.all(node => node.dataset && node.dataset.messageId === 'lost-real').length, 0);

  const back = fixture();
  renderTranscript(back.el, [
    { id: 'old-1', role: 'user', type: 'text', text: '昨晚那句', delivered: true },
    { id: 'new-1', role: 'assistant', type: 'text', text: '最新回复' },
  ]);
  const old = back.el.all(node => node.dataset && node.dataset.messageId === 'old-1')[0];
  assert.equal(old.all(node => node.className === 'chat-delivered')[0].textContent, '已送达');
  assert.equal(old.all(node => node.className === 'chat-queued').length, 0);
  const articles = back.el.all(node => node.tag === 'article');
  assert.equal(articles[0].dataset.messageId, 'old-1');
  assert.equal(articles.at(-1).dataset.messageId, 'new-1');
});

test('带纳秒时间的普通排队占位首屏插在两条记录之间，后到回复在下面，结算只移走占位', () => {
  const { el } = fixture();
  const articleRows = () => el.all(node => node.tag === 'article');
  const ids = () => articleRows().map(node => node.dataset.messageId);
  const at = '1700000000123999999';
  const turn = (id, time) => ({ ...message(id, id), time: new Date(time).toISOString() });
  const pending = [{ id: 'waiting', text: '外舰回话', status: 'queued', at }];

  renderTranscript(el, [turn('before', 1700000000123), turn('reply', 1700000000124)]);
  syncPending(el, pending);
  assert.deepEqual(ids(), ['before', 'waiting', 'reply']);
  const [before, placeholder, reply] = articleRows();
  assert.equal(placeholder.class('chat-queued').textContent, '排队中');

  appendMessages(el, [turn('later', 1700000000125)]);
  syncPending(el, pending);
  assert.deepEqual(ids(), ['before', 'waiting', 'reply', 'later']);
  const later = articleRows().at(-1);
  assert.equal(articleRows()[1], placeholder);

  syncPending(el, []);
  assert.deepEqual(ids(), ['before', 'reply', 'later']);
  for (const [index, row] of [before, reply, later].entries()) assert.equal(articleRows()[index], row);
});

test('原生长文的单层同号粘贴包装匹配到原位，出现第二条同文就恢复带时间的占位', () => {
  const { el } = fixture();
  const articleRows = () => el.all(node => node.tag === 'article');
  const ids = () => articleRows().map(node => node.dataset.messageId);
  const text = '外舰长回话\n' + '这一段是完整回话。'.repeat(80);
  const wrapped = `\n\n<pasted_content id="663c">\n${text}\n</pasted_content id="663c">\n`;
  const pending = [{ id: 'waiting', text, status: 'queued', at: '1700000000123000000' }];
  renderTranscript(el, [
    { ...message('native', wrapped, 'user'), time: 1700000000122 },
    { ...message('reply', text), time: 1700000000124 },
  ]);
  const [native, reply] = articleRows();
  syncPending(el, pending);
  assert.deepEqual(ids(), ['native', 'reply']);
  assert.equal(native.class('chat-queued').textContent, '排队中');
  assert.equal(reply.class('chat-queued'), undefined);
  assert.equal(native.dataset.text, wrapped);

  appendMessages(el, [{ ...message('second', text, 'user'), time: 1700000000125 }]);
  const second = articleRows().at(-1);
  syncPending(el, pending);
  assert.deepEqual(ids(), ['native', 'waiting', 'reply', 'second']);
  assert.equal(el.all(node => node.className === 'chat-queued').length, 1);
  assert.equal(articleRows()[1].class('chat-queued').textContent, '排队中');

  syncPending(el, []);
  assert.deepEqual(ids(), ['native', 'reply', 'second']);
  for (const [index, row] of [native, reply, second].entries()) assert.equal(articleRows()[index], row);
  assert.equal(el.class('chat-queued'), undefined);
});

test('排队匹配只拆一层同号的整段包装', () => {
  const wrap = (text, open = '663c', close = open) => `<pasted_content id="${open}">\n${text}\n</pasted_content id="${close}">`;
  for (const text of [wrap('回话', '663c', '1234'), wrap(wrap('回话', '4321')), wrap('回话') + '\n附言']) {
    const { el } = fixture();
    renderTranscript(el, [message('native', text, 'user')]);
    syncPending(el, [{ id: 'waiting', text: '回话', status: 'queued' }]);
    const [native, placeholder] = el.all(node => node.tag === 'article');
    assert.equal(native.class('chat-queued'), undefined);
    assert.equal(placeholder.dataset.messageId, 'waiting');
  }
});

test('普通排队占位在当前会话段插入，缺 at 的旧回执仍追加', () => {
  const { el } = fixture();
  renderTranscript(el, [
    { ...message('previous', '本轮消息', 'user'), time: 1700000000122 },
    { ...message('segment', '新会话'), type: 'notice', kind: 'segment' },
    { ...message('reply', '本轮回复'), time: 1700000000124 },
  ]);
  syncPending(el, [
    { id: 'timed', text: '本轮消息', status: 'queued', at: '1700000000121000000' },
    { id: 'legacy', text: '没有时间的回话', status: 'queued' },
  ]);
  const rows = el.all(node => node.tag === 'article');
  assert.deepEqual(rows.map(node => node.dataset.messageId), ['previous', 'segment', 'timed', 'reply', 'legacy']);
  assert.equal(rows[0].class('chat-queued'), undefined);
});

test('拆在外面不画思考和工具行、对话照画', async () => {
  const { el } = fixture();
  configureTranscript(el, {
    before: 'older-1',
    loadBefore: async () => ({
      before: null,
      messages: [
        { id: 'h-user', role: 'user', type: 'text', text: '早些时候的问题' },
        { id: 'h-think', role: 'assistant', type: 'thinking', text: '较早的推理过程' },
        tool('h-tool', 'call-h', 'tool_call', 'ok', 'older output'),
        { id: 'h-reply', role: 'assistant', type: 'text', text: '较早的回复正文' },
      ],
    }),
    dialogueOnly: true,
  }, 'zh');
  renderTranscript(el, [
    message('u1', '请检查构建日志', 'user'),
    { id: 'th1', role: 'assistant', type: 'thinking', text: '先查看构建目录里的报错。' },
    tool('tc1', 'call-1', 'tool_call', 'pending'),
    tool('tr1', 'call-1', 'tool_result', 'ok', 'build ok'),
    message('a1', '日志已经核对完毕。', 'assistant'),
  ], 'zh');

  assert.equal(el.all(node => node.className === 'chat-thinking').length, 0);
  assert.equal(el.all(node => node.className === 'chat-tool-group').length, 0);
  assert.equal(el.all(node => node.className === 'chat-tool').length, 0);
  assert.deepEqual(
    el.all(node => node.tag === 'article').map(node => [node.dataset.messageId, node.textContent]),
    [['u1', '请检查构建日志'], ['a1', '日志已经核对完毕。']],
  );

  // 增量新消息到达时，同样不画思考和工具行，只画对话。
  appendMessages(el, [
    { id: 'th2', role: 'assistant', type: 'thinking', text: '继续分析第二段。' },
    tool('tc2', 'call-2', 'tool_call', 'pending'),
    tool('tr2', 'call-2', 'tool_result', 'failed', 'stderr'),
    message('a2', '第二项也确认好了。', 'assistant'),
  ], 'zh');
  assert.equal(el.all(node => node.className === 'chat-thinking').length, 0);
  assert.equal(el.all(node => node.className === 'chat-tool-group').length, 0);
  assert.deepEqual(
    el.all(node => node.tag === 'article').map(node => node.dataset.messageId),
    ['u1', 'a1', 'a2'],
  );

  // 向上翻看较早记录时，也不画较早的思考和工具行。
  el.scrollTop = 0;
  el.events.scroll();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(el.all(node => node.className === 'chat-thinking').length, 0);
  assert.equal(el.all(node => node.className === 'chat-tool-group').length, 0);
  assert.deepEqual(
    el.all(node => node.tag === 'article').map(node => node.dataset.messageId),
    ['h-user', 'h-reply', 'u1', 'a1', 'a2'],
  );
});

test('拆在外面状态行有干活中＋用时＋token，样式复制到小窗不丢梯度', async () => {
  const { readFile } = await import('node:fs/promises');
  const css = await readFile(new URL('../Sources/FleetApp/Resources/web/chat.css', import.meta.url), 'utf8');
  const verbRule = css.match(/#chatWorking\s+\.verb\s*\{[^}]*\}/)?.[0] || '';
  assert.match(verbRule, /\bbackground-image\s*:/, '用 background-image 长属性，避免 copyStyles 的 cssText 丢掉 var() 渐变导致干活中透明消失');
  assert.doesNotMatch(verbRule, /(?:^|[;\s])background\s*:/, '不能用含 var() 的 background 简写再叠加 background-size/clip');

  const { el } = fixture();
  configureTranscript(el, { dialogueOnly: true }, 'zh');
  renderTranscript(el, [
    message('u1', '整理这一轮改动', 'user'),
    { id: 'th1', role: 'assistant', type: 'thinking', text: '正在核对细节。' },
    tool('tc1', 'call-1', 'tool_call', 'pending'),
  ], 'zh');
  const since = Date.now() / 1000 - 125;
  setTranscriptActivity(el, {
    member: 'worker',
    activity: { working: true, since, tokens: 12000 },
  }, 'zh');
  assert.equal(el.class('chat-working').hidden, false);
  assert.equal(el.class('verb').textContent, '干活中…');
  assert.match(el.class('facts').textContent, /^\s*\(2分[5-9]秒 · ↓ 1\.2万 词元\)$/);
  assert.equal(el.all(node => node.className === 'chat-thinking').length, 0);
  assert.equal(el.all(node => node.className === 'chat-tool-group').length, 0);

  // 英文界面同样完整显示 Working… + elapsed + tokens。
  setTranscriptActivity(el, {
    member: 'worker',
    activity: { working: true, since, tokens: 12000 },
  }, 'en');
  assert.equal(el.class('chat-working').hidden, false);
  assert.equal(el.class('verb').textContent, 'Working…');
  assert.match(el.class('facts').textContent, /^\s*\(2m [5-9]s · ↓ 12\.0k tokens\)$/);
});

test('收回来恢复全显示（含拆出前与拆出期间收到的思考和工具行）', () => {
  const { el } = fixture();
  renderTranscript(el, [
    message('u1', '先看现状', 'user'),
    { id: 'th1', role: 'assistant', type: 'thinking', text: '拆出前的思考。' },
    tool('tc1', 'call-1', 'tool_call', 'pending'),
    tool('tr1', 'call-1', 'tool_result', 'ok', 'before detach'),
    message('a1', '先给你第一段回复。', 'assistant'),
  ], 'zh');
  assert.equal(el.all(node => node.className === 'chat-thinking').length, 1);
  assert.equal(el.all(node => node.className === 'chat-tool-group').length, 1);

  // 拆到桌面：隐藏已有的思考与工具行，拆出期间新到的也不画进界面。
  configureTranscript(el, { dialogueOnly: true }, 'zh');
  assert.equal(el.all(node => node.className === 'chat-thinking').length, 0);
  assert.equal(el.all(node => node.className === 'chat-tool-group').length, 0);
  appendMessages(el, [
    { id: 'th2', role: 'assistant', type: 'thinking', text: '拆出期间的思考。' },
    tool('tc2', 'call-2', 'tool_call', 'pending'),
    tool('tc3', 'call-3', 'tool_call', 'pending'),
    tool('tr2', 'call-2', 'tool_result', 'ok', 'while detached 1'),
    tool('tr3', 'call-3', 'tool_result', 'ok', 'while detached 2'),
    message('a2', '拆出期间的回复。', 'assistant'),
  ], 'zh');
  assert.equal(el.all(node => node.className === 'chat-thinking').length, 0);
  assert.equal(el.all(node => node.className === 'chat-tool-group').length, 0);
  assert.deepEqual(
    el.all(node => node.tag === 'article').map(node => node.dataset.messageId),
    ['u1', 'a1', 'a2'],
  );

  // 收回主窗口：拆出前与拆出期间的思考和工具行按原顺序全部恢复。
  configureTranscript(el, { dialogueOnly: false }, 'zh');
  assert.equal(el.all(node => node.className === 'chat-thinking').length, 2);
  const groups = el.all(node => node.className === 'chat-tool-group');
  assert.equal(groups.length, 2);
  assert.equal(groups[1].find('summary').textContent, '做了 2 步');
  assert.deepEqual(
    el.class('chat-items').children.map(node => node.className),
    ['chat-message chat-user', 'chat-thinking', 'chat-tool-group', 'chat-message chat-assistant',
      'chat-thinking', 'chat-tool-group', 'chat-message chat-assistant'],
  );
});

test('a streamed assistant reply updates one bubble in full and dialogue-only views', () => {
  for (const dialogueOnly of [false, true]) {
    const {el} = fixture();
    configureTranscript(el, {dialogueOnly});
    const reply = message('same', 'partial');
    appendMessages(el, [reply, message('next', 'next row')]);
    const original = el.find('article');
    const long = 'long paragraph '.repeat(1000).trim();
    const full = ['final', '| A | B |', '| --- | --- |', '| one | two |', '```js', 'code tail', '```', long].join('\n');
    appendMessages(el, [{...reply, text: full}]);
    assert.equal(el.find('article'), original);
    assert.equal(original.dataset.text, full);
    assert.equal(original.find('td').textContent, 'one');
    assert.equal(original.find('pre').textContent, 'code tail');
    assert.ok(original.textContent.endsWith(long));
    assert.equal(el.all(n => n.tag === 'article').length, 2);
    const table = original.find('table');
    appendMessages(el, [{...reply, text: full}]);
    assert.equal(original.find('table'), table);
  }
});

for (const dialogueOnly of [false, true]) {
  test(`reader timestamps render nonempty dividers on the ${dialogueOnly ? 'detached' : 'main'} transcript`, () => {
    const { el } = fixture();
    const start = new Date(2024, 6, 8, 23, 49, 59).getTime();
    const iso = ms => new Date(ms).toISOString();
    const ns = ms => String(BigInt(ms) * 1000000n);
    const at = (id, time, type = 'text') => ({ ...message(id, id), time, type });
    configureTranscript(el, { dialogueOnly, retainDetails: false }, 'en');
    appendMessages(el, [
      at('notice', null, 'notice'), at('zero', 0),
      at('claude', iso(start)), at('codex', iso(start + 299000).replace('Z', '000Z')),
      at('numeric', ns(start + 599000)), at('agy', iso(start + 601000).replace('.000Z', 'Z')),
      at('thinking', (start + 841000) / 1000, 'thinking'),
      at('opencode', iso(start + 901000).replace('Z', '+00:00')),
      at('milliseconds', start + 1201000), at('nanos', Number(ns(start + 1501000))),
      at('bad', 'not a timestamp'), at('no-clock', undefined),
    ], 'en');
    const rows = el.class('chat-items').children;
    const separators = rows.flatMap((node, i) => node.className === 'chat-time-sep'
      ? [[rows[i+1].dataset.messageId, node.textContent]] : []);
    const ids = ['claude', 'numeric', 'agy', ...(dialogueOnly ? ['opencode'] : []), 'milliseconds', 'nanos'];
    assert.deepEqual(separators.map(([id]) => id), ids);
    assert.ok(separators.every(([, label]) => /\d\d:\d\d$/.test(label)));
    assert.equal(Boolean(el.class('chat-thinking')), !dialogueOnly);
  });
}

test('timed tool calls keep the five-minute boundary and use the last call inside a group', () => {
  const { el } = fixture();
  const start = new Date(2024, 6, 8, 9).getTime();
  const calls = [0, 240, 540, 780].map((seconds, i) => ({
    ...tool('t' + i, 'call' + i, 'tool_call', 'pending'), time: (start + seconds * 1000) / 1000,
  }));
  renderTranscript(el, [...calls, { ...message('answer', 'done'), time: start + 840000 }]);
  const rows = el.class('chat-items').children;
  assert.deepEqual(rows.map(n => n.className), ['chat-time-sep', 'chat-tool-group',
    'chat-time-sep', 'chat-tool-group', 'chat-message chat-assistant']);
});

test('timestamp normalization keeps the last millisecond before a boundary and rejects unusable clocks', () => {
  const ms = new Date(2024, 6, 8, 14, 5).getTime();
  assert.equal(parseTimeMs(String(BigInt(ms) * 1000000n - 1n)), ms - 1);
  assert.equal(parseTimeMs(ms / 1000), ms);
  assert.equal(parseTimeMs(String(ms)), ms);
  assert.equal(parseTimeMs(new Date(ms).toISOString().replace('Z', '999999Z')), ms);
  for (const missing of [null, undefined, 0, '0', -1, '-1', Infinity, 'unknown', '9999-02-30']) {
    assert.equal(parseTimeMs(missing), null);
    assert.equal(formatTimeDivider(missing), '');
  }
});

test('board receipts follow the owner delivery and recipient even when messages repeat', async () => {
  const { Fleet } = await import('../Sources/FleetApp/Resources/web/fleet.js');
  const row = (deliveryId, recipientKey) => ({ deliveryId, recipientKey, from: '负责人',
    to: recipientKey, text: '（这家不支持插话，做完这一步才看到）same' });
  const chat = [row('one', 'a'), row('two', 'a'), row('three', 'b')];
  for (const status of ['pending-local', 'queued', 'queue-failed']) {
    chat[0].deliveryStatus = status;
    const items = Fleet.buildTimeline({ chat }, 'en');
    assert.deepEqual(items.map(item => [item.deliveryId, item.recipientKey, item.deliveryStatus]), [
      ['one', 'a', status], ['two', 'a', 'queued'], ['three', 'b', 'queued'],
    ]);
    assert.deepEqual(items.map(item => item.text), ['same', 'same', 'same']);
  }
});

test('a failed event overrides a stale board queue only for its recipient and delivery', async () => {
  const { Fleet } = await import('../Sources/FleetApp/Resources/web/fleet.js');
  const row = { deliveryId: 'one', recipientKey: 'a', from: '负责人', deliveryStatus: 'queued', text: 'same' };
  const chat = [row, { ...row, recipientKey: 'b' }, { ...row, deliveryId: 'two' }];
  const failed = new Set([Fleet.deliveryKey('a', 'one')]);
  assert.deepEqual(Fleet.buildTimeline({ chat }, 'zh', failed).map(r => r.deliveryStatus),
    ['queue-failed', 'queued', 'queued']);
});

test('ancient recalled and failed deliveries do not pin below newer turns or leak across handoffs', () => {
  const baseSec = 1_733_080_000;
  const iso = offsetSec => new Date((baseSec + offsetSec) * 1000).toISOString();
  const paintTag = (tag, item) => {
    tag.textContent = item.deliveryStatus === 'recalled' ? '已撤回，没发出去' : '没送到，点重发';
  };

  // 1) Pre-handoff / pre-session recalled & failed rows are filtered out completely
  const { el } = fixture();
  configureTranscript(el, { before: 'older-cursor', recordCreated: baseSec + 3600 }, 'zh');
  renderTranscript(el, [
    { id: 'u-now', role: 'user', type: 'text', text: '新一轮指令', time: iso(3660) },
    { id: 'a-now', role: 'assistant', type: 'text', text: '正在执行新一轮指令。', time: iso(3720) },
  ], 'zh');
  syncPending(el, [], 'zh', [
    { deliveryId: 'old-rec-1', recipientKey: 'captain', text: '几小时前撤回的话', deliveryStatus: 'recalled', at: baseSec + 100 },
    { deliveryId: 'old-fail-1', recipientKey: 'captain', text: '几小时前失败的话', deliveryStatus: 'queue-failed', at: baseSec + 200 },
    { deliveryId: 'mid-rec-2', recipientKey: 'captain', text: '本轮中间撤回的话', deliveryStatus: 'recalled', at: baseSec + 3690 },
  ], paintTag, 'captain');

  const ids = el.all(node => node.tag === 'article').map(node => node.dataset.messageId);
  assert.deepEqual(ids, ['u-now', 'mid-rec-2', 'a-now'],
    'ancient pre-session rows stay out, and in-session withdrawn row sits chronologically between u-now and a-now');

  // 2) Appending newer turns keeps the withdrawn row in its chronological slot instead of pinning it at the bottom
  appendMessages(el, [
    { id: 'u-later', role: 'user', type: 'text', text: '后续追问', time: iso(3800) },
    { id: 'a-later', role: 'assistant', type: 'text', text: '后续答复', time: iso(3860) },
  ], 'zh');
  syncPending(el, [], 'zh', [
    { deliveryId: 'old-rec-1', recipientKey: 'captain', text: '几小时前撤回的话', deliveryStatus: 'recalled', at: baseSec + 100 },
    { deliveryId: 'mid-rec-2', recipientKey: 'captain', text: '本轮中间撤回的话', deliveryStatus: 'recalled', at: baseSec + 3690 },
  ], paintTag, 'captain');
  assert.deepEqual(
    el.all(node => node.tag === 'article').map(node => node.dataset.messageId),
    ['u-now', 'mid-rec-2', 'a-now', 'u-later', 'a-later'],
  );

  // 3) Crossing a segment handoff divider clears old placeholders and never re-injects them below the segment
  appendMessages(el, [
    { id: 'seg-next', role: 'assistant', type: 'notice', kind: 'segment', text: '从这里起是新的一段对话', at: iso(4000) },
    { id: 'a-fresh', role: 'assistant', type: 'text', text: '新会话就绪', time: iso(4010) },
  ], 'zh');
  syncPending(el, [], 'zh', [
    { deliveryId: 'mid-rec-2', recipientKey: 'captain', text: '本轮中间撤回的话', deliveryStatus: 'recalled', at: baseSec + 3690 },
  ], paintTag, 'captain');
  assert.deepEqual(
    el.all(node => node.tag === 'article').map(node => node.dataset.messageId),
    ['u-now', 'a-now', 'u-later', 'a-later', 'seg-next', 'a-fresh'],
  );
});

test('Session Flag mounts outside transcript textContent and jumps using scroll-container coordinates minus sticky bar height', () => {
  const { el } = fixture();
  const hostParent = el.ownerDocument.createElement('div');
  hostParent.append(el);
  el.parentElement = hostParent;
  Object.defineProperty(el, 'scrollHeight', { get: () => 2000, configurable: true });
  renderTranscript(el, [
    message('r1', '## 第一轮\n正文一'),
    message('r2', '## 第二轮\n正文二'),
  ], 'zh');
  // Transcript container textContent must not include sticky bar or TOC summary duplicates.
  assert.equal(el.class('chat-sticky-summary'), undefined);
  assert.equal(el.class('chat-session-flag'), undefined);
  assert.equal(el.textContent.split('第一轮').length - 1, 1);
  assert.equal(el.textContent.split('第二轮').length - 1, 1);
  assert.equal(el.textContent.indexOf('第一轮') < el.textContent.indexOf('第二轮'), true);

  const [r1, r2] = el.all(node => node.tag === 'article');
  const stickyBar = hostParent.class('chat-sticky-summary');
  const flagRail = hostParent.class('chat-session-flag');
  const ticks = hostParent.class('chat-flag-ticks').children;
  const popItems = hostParent.class('chat-flag-list').children;

  // Simulate .chat-head + #memberTask (112px) above #memberTranscript and a 40px sticky bar.
  const headerOffset = 112;
  const r1InScroll = 300;
  const r2InScroll = 700;
  el.offsetTop = headerOffset;
  r1.offsetTop = headerOffset + r1InScroll;
  r2.offsetTop = headerOffset + r2InScroll;
  el.scrollTop = 120;
  el.getBoundingClientRect = () => ({ top: headerOffset, height: 420 });
  r1.getBoundingClientRect = () => ({ top: headerOffset + r1InScroll - el.scrollTop });
  r2.getBoundingClientRect = () => ({ top: headerOffset + r2InScroll - el.scrollTop });
  stickyBar.getBoundingClientRect = () => ({ height: 40 });

  const jumped = [];
  el.scrollTo = ({ top }) => { jumped.push(top); el.scrollTop = top; };

  // 1) Click tick #2 -> 700 - (40 + 14) = 646 (not offsetTop 812 - 46 = 766).
  flagRail.events.click({ target: { closest: () => ticks[1] } });
  assert.equal(jumped.at(-1), 646);

  // 2) Alt+ArrowUp -> #1 at 300 - (40 + 14) = 246.
  el.events.keydown({ altKey: true, key: 'ArrowUp' });
  assert.equal(jumped.at(-1), 246);

  // 3) Click sticky bar -> stays on active #1 at 246.
  stickyBar.events.click();
  assert.equal(jumped.at(-1), 246);

  // 4) Click TOC item #2 -> 646.
  flagRail.events.click({ target: { closest: () => popItems[1] } });
  assert.equal(jumped.at(-1), 646);

  // 5) Fallback without getBoundingClientRect subtracts el.offsetTop and uses stickyBar.offsetHeight.
  delete el.getBoundingClientRect;
  delete r1.getBoundingClientRect;
  delete r2.getBoundingClientRect;
  delete stickyBar.getBoundingClientRect;
  stickyBar.offsetHeight = 36;
  flagRail.events.click({ target: { closest: () => ticks[1] } });
  assert.equal(jumped.at(-1), 650);

  // 6) Sticky anchor aligns flush with transcript top (padding masks the 8px band above the pill), flag rail centers on transcript.
  const stickyAnchor = hostParent.class('chat-sticky-anchor');
  const flagAnchor = hostParent.class('chat-flag-anchor');
  hostParent.getBoundingClientRect = () => ({ top: 0, height: 600 });
  el.getBoundingClientRect = () => ({ top: headerOffset, height: 420 });
  r2.getBoundingClientRect = () => ({ top: headerOffset + r2InScroll - el.scrollTop });
  stickyBar.getBoundingClientRect = () => ({ height: 40 });
  flagRail.events.click({ target: { closest: () => ticks[1] } });
  assert.equal(stickyAnchor.style.top, `${headerOffset}px`);
  assert.match(stickyAnchor.className, /\bis-visible\b/);
  assert.equal(flagAnchor.style.top, `${headerOffset + 210}px`);
  // Target reply top lands right below sticky bar bottom (headerOffset + 8 + 40 = 160) with 6px gap (166).
  assert.equal(r2.getBoundingClientRect().top, headerOffset + 8 + 40 + 6);
});

test('sticky bar backdrop, local rail label, and docked composer frame styles are present', () => {
  const webDir = new URL('../Sources/FleetApp/Resources/web/', import.meta.url);
  const chatCss = readFileSync(new URL('chat.css', webDir), 'utf8');
  const panelsCss = readFileSync(new URL('client-panels.css', webDir), 'utf8');
  const clientChatCss = readFileSync(new URL('client-chat.css', webDir), 'utf8');
  const layoutCss = readFileSync(new URL('module-layout.css', webDir), 'utf8');

  assert.match(chatCss, /\.chat-sticky-anchor\.is-visible\s*\{[^}]*linear-gradient/s);
  assert.match(panelsCss, /\.remote-local-label\s*\{[^}]*padding:\s*8px 13px 4px/s);
  assert.match(clientChatCss, /body\.client-page \.composer-wrap\s*\{[^}]*background:\s*var\(--win\)/s);
  assert.match(layoutCss, /html:not\(\.module-document\) body\.client-page \.composer:has\(\.composer-extras\)\s*\{[^}]*border:\s*1px solid var\(--line2\)/s);
});

test('programmatic scroll restoration after prepending a short history page does not immediately re-fetch', async () => {
  const { el } = fixture();
  Object.defineProperty(el, 'scrollHeight', {
    get: () => 70 + Math.max(0, el.all(node => node.tag === 'article').length - 2) * 12,
    configurable: true,
  });
  renderTranscript(el, [message('a1', '第一条'), message('a2', '第二条')], 'zh');
  const calls = [];
  configureTranscript(el, {
    before: 'h1.segA.b.0000',
    loadBefore: async cursor => {
      calls.push(cursor);
      if (cursor === 'h1.segA.b.0000') {
        return {
          before: 'h1.seg0.b.0001',
          messages: [{ id: 'missing-mid', type: 'notice', kind: 'history-missing', text: '更早的记录找不到了' }],
        };
      }
      return { before: null, messages: [message('s0-1', '更早段消息', 'user')] };
    },
  }, 'zh');

  el.scrollTop = 0;
  el.events.scroll();
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(calls, ['h1.segA.b.0000']);
  assert.equal(el.scrollTop, 12);

  // Native async scroll event fired by the browser after el.scrollTop became 12 (<= 20) must not trigger another fetch.
  el.events.scroll();
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(calls, ['h1.segA.b.0000']);

  // Explicit user scroll back to top loads the next earlier page.
  el.scrollTop = 0;
  el.events.scroll();
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(calls, ['h1.segA.b.0000', 'h1.seg0.b.0001']);
});

test('不再跟踪的旧队列标记不占普通排队名额', () => {
  const { el, at, input, receipt, rows } = receiptScene();
  renderTranscript(el, [input('input', at)]);
  const queue = { ...receipt('lost', 'queued', at), deliveryQueue: 'cli' };
  syncPending(el, [{ id: 'lost', text: '继续', status: 'untracked' }, { id: 'live', text: '继续', status: 'queued' }],
    'zh', [queue], undefined, 'pilot');
  assert.equal(rows().length, 2);
  assert.ok(rows().find(row => row.dataset.messageId === 'input').class('chat-queued'));
});

test('分段通知缺少时间时仍用新段首条记录隔离历史回执', () => {
  const { el, at, input, segment, receipt, rows, sync } = receiptScene();
  renderTranscript(el, [{ ...segment, at: undefined }, input('new-u', at)]);
  sync([receipt('old', 'unconfirmed', at - 3)]);
  assert.equal(rows().length, 1);
  assert.equal(rows()[0].dataset.deliveryId, undefined);
});
