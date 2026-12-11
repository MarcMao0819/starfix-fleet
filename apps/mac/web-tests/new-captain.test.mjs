import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { runInNewContext } from 'node:vm';
import drafts from '../Sources/FleetApp/Resources/web/drafts.js';
import memberChat from '../Sources/FleetApp/Resources/web/member-chat.js';
import report from '../Sources/FleetApp/Resources/web/report.js';
import secretary from '../Sources/FleetApp/Resources/web/secretary.js';

const client = readFileSync(new URL('../Sources/FleetApp/Resources/web/client.html', import.meta.url), 'utf8');
const fleet = readFileSync(new URL('../Sources/FleetApp/Resources/web/fleet.js', import.meta.url), 'utf8');
const transcripts = readFileSync(new URL('../Sources/FleetApp/Resources/web/member-transcripts.js', import.meta.url), 'utf8');
const dockSource = readFileSync(new URL('../Sources/FleetApp/Resources/web/dock-rail.js', import.meta.url), 'utf8');
const [, inline] = client.match(/<script>\s*([\s\S]+?)<\/script>/);
const secretaryMember = { key: 'demo-secretary', role: 'secretary', name: '演示书记' };

function mount(members, lang = 'zh') {
  const messages = [];
  const elements = new Map();
  const document = {
    addEventListener() {},
    getElementById(id) {
      if (!elements.has(id)) elements.set(id, { ...this.createElement(), id });
      return elements.get(id);
    },
    createElement() {
      const handlers = new Map();
      return {
        ownerDocument: document,
        children: [], childNodes: [], dataset: {}, attributes: {},
        style: { getPropertyValue() { return ''; }, setProperty(k, v) { this[k] = v; } },
        textContent: '', value: '', hidden: false, open: false,
        classList: { remove() {}, toggle() {}, contains() { return false; } },
        addEventListener(type, fn) { handlers.set(type, fn); },
        fire(type, event) { handlers.get(type)?.(event); },
        append(...children) { this.children.push(...children); this.childNodes.push(...children); },
        appendChild(child) { this.append(child); },
        replaceChildren(...children) { this.children = children; this.childNodes = [...children]; },
        replaceWith() {},
        setAttribute(name, value) { this.attributes[name] = value; },
        getAttribute(name) { return this.attributes[name] ?? null; },
        closest() { return this; },
        querySelector() { return null; },
        querySelectorAll() { return []; },
        setSelectionRange() {},
        showModal() { this.open = true; },
        close() { this.open = false; },
        focus() { document.focused = this; },
      };
    },
    createTextNode(textContent) { return { textContent }; },
  };
  const window = {
    webkit: { messageHandlers: { fleet: { postMessage(payload) { messages.push(structuredClone(payload)); } } } },
    FleetReport: report,
    MemberChat: memberChat,
    FleetDrafts: drafts,
    // 这里测的是新建舰长，纸飞机只需要在场：发话照常走，不画。
    PlaneClient: { connect: () => ({ sent() {}, result() {}, observe() {}, recallResult() {}, refresh() {}, setCovered() {}, feed() {}, withFeed: url => url, leave() {}, stay() {} }) },
    MemberLive: { createStore: () => ({ openFromCache: (s, k, n) => ({ opened: s.open(k, n), page: null, result: { ignored: true } }), slot: () => ({ pending: [] }) }) },
    FleetAttach: { createTray: () => ({ show() {}, ready: () => [], saving: () => false }) },
    Secretary: secretary,
  };
  // dock-rail.js 认的是装载时的 window；跟 dock-rail.test.mjs 一样跑进上下文，别让它拿个 null root。
  runInNewContext(dockSource, { window, setTimeout, clearTimeout });
  runInNewContext(transcripts, { window });
  runInNewContext(fleet, { window });
  Object.assign(window.Fleet.state, { members, lang });
  // Run the actual event bindings without starting the polling and full-page render.
  const beforeStartup = inline.slice(0, inline.indexOf('  livePull = window.MemberLive.createPuller('));
  runInNewContext(`${beforeStartup}\nwindow.paintPulse = paintPulse;\n})();`, { window, document });
  window.Fleet.state.onUpdate = null;
  const element = (id) => document.getElementById(id);
  const click = (id) => element(id).fire('click');
  return { click, element, messages, window, document };
}

test('new captain asks the registered secretary over the member message route and shows the delivery result', () => {
  const { click, element, messages, window, document } = mount([secretaryMember]);
  click('newCaptainBtn');
  assert.equal(element('newCaptainDialog').open, true);
  assert.equal(document.focused, element('newCaptainInput'));
  assert.equal(element('newCaptainSend').textContent, '让书记开');
  assert.equal(element('newCaptainSend').disabled, true);
  assert.equal(messages.length, 0);
  const input = element('newCaptainInput');
  input.value = ' 整理演示文档 ';
  input.fire('input');
  click('newCaptainSend');
  assert.equal(element('newCaptainNote').textContent, '发送中…');
  assert.equal(element('newCaptainSend').disabled, true);
  click('newCaptainSend');
  assert.equal(messages.length, 1);
  const { id, ...payload } = messages[0];
  assert.match(id, /^say-\d+-\d+$/);
  assert.deepEqual(payload, {
    type: 'say', to: secretaryMember.key, text: '【负责人在 Starfix 里】要开一位舰长：整理演示文档',
  });
  window.__onFleetDeliveryResult(id, 'busy');
  assert.equal(element('newCaptainNote').textContent, memberChat.deliveryNote('busy'));
  assert.equal(input.value, ' 整理演示文档 ');
  assert.equal(element('newCaptainSend').disabled, false);
  click('newCaptainSend');
  window.__onFleetDeliveryResult(messages[1].id, 'delivered');
  assert.equal(input.value, '');
  assert.equal(element('newCaptainNote').textContent, '已交给书记，开好会自己出现在左栏');
});

test('an unconfirmed delegation retains the draft and explains how to check delivery', () => {
  const { click, element, messages, window } = mount([secretaryMember], 'en');
  click('newCaptainBtn');
  element('newCaptainInput').value = 'Sort the demo files';
  click('newCaptainSend');
  click('newCaptainClose');
  window.Fleet.deliveryResult(messages[0].id, 'unconfirmed');
  click('newCaptainBtn');
  assert.equal(element('newCaptainNote').textContent, 'Delivery is unconfirmed. Check the conversation before resending.');
  assert.equal(element('newCaptainInput').value, 'Sort the demo files');
  assert.equal(element('newCaptainSend').disabled, false);
});

test('creating a captain directly closes the dialog and sends the original native message', () => {
  const { click, element, messages } = mount([secretaryMember], 'en');
  click('newCaptainBtn');
  assert.equal(element('newCaptainSend').textContent, 'Ask the secretary');
  assert.equal(element('newCaptainDirect').textContent, 'Create one myself');
  click('newCaptainDirect');
  assert.equal(element('newCaptainDialog').open, false);
  assert.deepEqual(messages, [{ type: 'newCaptain' }]);
});

test('without a secretary only direct creation is shown and the hint opens the two setup steps', () => {
  const { click, element, messages } = mount([]);
  click('newCaptainBtn');
  assert.equal(element('newCaptainInput').hidden, true);
  assert.equal(element('newCaptainSend').hidden, true);
  assert.equal(element('newCaptainDirect').hidden, false);
  assert.equal(element('newCaptainSetupHint').hidden, false);
  assert.equal(element('newCaptainSetup').textContent, '还没认书记，先认一位就能交给书记开');
  click('newCaptainSend');
  assert.equal(messages.length, 0);
  click('newCaptainSetup');
  assert.equal(element('newCaptainDialog').open, false);
  const first = element('first');
  assert.equal(first.hidden, false);
  assert.equal(first.children[0].children[1].textContent, '先认一下书记');
  first.fire('click', { target: { closest: () => ({ dataset: { act: 'next' } }) } });
  assert.equal(first.children[0].children[1].textContent, '以后舰长、舰员由书记去开');
  assert.equal(messages.length, 0);
});

const firstRunRoster = [
  { key: 'captain', role: 'captain', main: true, name: '主舰长', vendor: 'Claude' },
  { key: 'a', role: 'crew', captain: 'captain', name: '舰员甲', vendor: 'agy' },
  { key: 'b', role: 'crew', captain: 'captain', name: 'Crew-b', vendor: 'codex' },
];

function leafTexts(node, bag = []) {
  if (node.textContent) bag.push(node.textContent);
  for (const child of node.children || []) leafTexts(child, bag);
  return bag;
}

// 名册里没有书记时首次进来的引导框：照真实路径（memberView 的中文原词 → choices → render）把两步都画出来。
function firstRunDialog(lang) {
  const ui = mount(firstRunRoster, lang);
  // 真机上语言记在 localStorage，收看板时会回读；头像是画出来的 SVG，这里没有 createElementNS。
  ui.window.localStorage = { getItem: () => lang, setItem() {} };
  ui.window.Fleet.miniAvatarSvg = () => ({});
  ui.window.Fleet.receiveBoard({ members: [{ key: 'captain', live: 'busy' }, { key: 'b', live: 'exited' }] });
  ui.click('newCaptainBtn');
  ui.click('newCaptainSetup');
  const first = ui.element('first');
  assert.equal(first.hidden, false);
  return { ui, first };
}

test('the first-run secretary dialog shows member names and statuses in English, with no Chinese left over', () => {
  const { ui, first } = firstRunDialog('en');
  assert.deepEqual(leafTexts(first), [
    'Step 1 of 2',
    'Name a secretary first',
    'The secretary runs the fleet: opens captains, assigns crew, and files a report each evening. A fleet has one secretary. These are the sessions open on this computer.',
    'captain', 'Claude · In progress',
    'Crew A', 'agy · Can’t tell if busy',
    'Crew-b', 'codex · Exited',
    '+',
    'No secretary yet. Open a new one',
    'Opens a new session with the secretary briefing. They register themselves.',
    'Not now',
    'This one',
  ]);
  assert.doesNotMatch(leafTexts(first).join('\n'), /[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]/);
  first.fire('click', { target: { closest: () => ({ dataset: { act: 'next' } }) } });
  assert.deepEqual(leafTexts(first), [
    'Step 2 of 2',
    'Captains and crew are opened by the secretary',
    'You tell the secretary what to do. They decide whether to open a captain or assign crew. New people register themselves and show up in the left column. New captain stays at the bottom left.',
    'Not now',
    'Done',
  ]);
  assert.equal(ui.messages.some((message) => message.type === 'setRole' || message.type === 'newSecretary'), false);
});

test('the first-run secretary dialog keeps every Chinese word as before', () => {
  const { first } = firstRunDialog('zh');
  assert.deepEqual(leafTexts(first), [
    '第 1 步，共 2 步',
    '先认一下书记',
    '书记管全队：替你开舰长、派舰员，每晚交一份日报。一支舰队只认一位书记。下面是这台电脑上正开着的会话。',
    '舰长', 'Claude · 施工中',
    '舰员甲', 'agy · 看不出忙闲',
    'Crew-b', 'codex · 已退出',
    '+',
    '还没有书记，新开一位',
    '开一个新会话，带好书记的规矩，自己登记进来',
    '稍后再说',
    '就是它',
  ]);
  first.fire('click', { target: { closest: () => ({ dataset: { act: 'next' } }) } });
  assert.deepEqual(leafTexts(first), [
    '第 2 步，共 2 步',
    '以后舰长、舰员由书记去开',
    '你跟书记说要做什么，它定开一位舰长还是派个舰员；开好的自己登记进来，左栏里会出现。左下角的「新建舰长」还留着，你也能直接开。',
    '稍后再说',
    '好了',
  ]);
});

test('the working pill counts only registered members and explains the count in both languages', () => {
  const { element, window } = mount([]);
  const nodes = [
    { key: 'demo-crew', state: 'working', live: 'busy' },
    { key: 'demo-idle', state: 'idle', live: 'idle' },
    { key: '', state: 'working' },
    { isOwner: true, state: 'working' },
  ];
  for (const [lang, label, detail] of [
    ['zh', '清单里在干活 1 位', /只算登记在清单里的。书记看板那个数算的是这台电脑上 90 秒内有动静的会话/],
    ['en', '1 working on the roster', /Only registered members count here.*active in the last 90 seconds/],
  ]) {
    window.paintPulse(nodes, lang);
    const [pill] = element('pulse').children;
    assert.equal(pill.children.map((child) => child.textContent).join(''), label);
    assert.equal(pill.attributes['aria-label'], label);
    assert.equal(element('workingTooltipTitle').textContent, label);
    assert.match(element(pill.attributes['aria-describedby']).textContent, detail);
  }
});

function renderRoster(ui, members, lang = 'zh', board = {}) {
  ui.window.paintPulse(ui.window.Fleet.memberView(board, members), lang);
  return ui.element('pulse').children.find((button) => button.dataset.jump === 'working');
}

test('the unknown count disappears when the board resolves the last unknown member', () => {
  const ui = mount([]);
  const members = [{ key: 'a', live: 'busy' }, { key: 'b' }];
  renderRoster(ui, members);
  const pill = renderRoster(ui, members, 'zh', { members: [{ key: 'b', live: 'idle' }] });
  assert.equal(pill.attributes['aria-label'], '清单里在干活 1 位');
  assert.ok(!pill.children.some((child) => child.className === 'pulse-unknown'));
  assert.doesNotMatch(ui.element('workingTooltipDetail').textContent, /看不出/);
  assert.equal(renderRoster(ui, [{ key: 'b', live: 'idle' }]), undefined);
});

test('unknown members remain visible even with zero working, in both languages and compact form', () => {
  const ui = mount([]);
  const members = [{ key: 'a', role: 'secretary' }, { key: 'b', role: 'crew', live: null }];
  for (const [lang, label, suffix] of [
    ['zh', '清单里在干活 0 位 · 另有 2 位看不出', '· 另有 2 位看不出'],
    ['en', '0 working on the roster · 2 unknown', '· 2 unknown'],
  ]) {
    const pill = renderRoster(ui, members, lang);
    const indicator = pill.children.find((child) => child.className === 'pulse-unknown');
    assert.equal(indicator.textContent, suffix);
    assert.equal(indicator.dataset.compact, '? 2');
    assert.equal(pill.attributes['aria-label'], label);
    assert.equal(ui.element('workingTooltipTitle').textContent, label);
  }
});

test('hover names follow registered live readings even with task status and same-count renames', () => {
  const ui = mount([]);
  const members = [
    { key: 'cap', name: 'North', role: 'captain', live: 'idle' },
    { key: 'a', name: 'West', captain: 'cap' }, { key: 'b', name: 'East', captain: 'cap' },
  ];
  const board = { crew: [{ role: 'West', status: '卡住' }, { role: 'Spare', status: '待开工' }] };
  renderRoster(ui, members, 'zh', board);
  assert.match(ui.element('workingTooltipDetail').textContent, /看不出忙闲的成员：West、East。$/);
  members[2].name = 'South';
  renderRoster(ui, members, 'zh', board);
  assert.match(ui.element('workingTooltipDetail').textContent, /West、South。$/);
});

test('hover lists all five names at the limit and gives the total beyond it', () => {
  const ui = mount([]);
  const members = Array.from('ABCDEF', (name) => ({ key: name, name }));
  for (const [lang, five, six] of [
    ['zh', 'A、B、C、D、E。', 'A、B、C、D、E等 6 位。'],
    ['en', 'A, B, C, D, E.', 'A, B, C, D, E and others (6 total).'],
  ]) {
    renderRoster(ui, members.slice(0, 5), lang);
    assert.ok(ui.element('workingTooltipDetail').textContent.endsWith(five));
    renderRoster(ui, members, lang);
    assert.ok(ui.element('workingTooltipDetail').textContent.endsWith(six));
  }
});

test('top bar move mode button posts toggleMoveMode and reflects active state in zh and en', () => {
  assert.match(client, /<title>Starfix<\/title>/);
  assert.match(client, /id="clientTitle">Starfix<\/span>/);
  const zh = mount([]);
  assert.equal(zh.element('moveModeText').textContent, '移动');
  assert.equal(zh.element('moveModeBtn').attributes['aria-pressed'], 'false');
  zh.click('moveModeBtn');
  assert.deepEqual(zh.messages, [{ type: 'toggleMoveMode' }]);
  zh.window.FleetClient.setMoveMode({ active: true });
  assert.equal(zh.element('moveModeText').textContent, '退出移动');
  assert.equal(zh.element('moveModeBtn').attributes['aria-pressed'], 'true');

  const en = mount([], 'en');
  assert.equal(en.element('moveModeText').textContent, 'Move');
  en.window.FleetClient.setMoveMode({ active: true });
  assert.equal(en.element('moveModeText').textContent, 'Done moving');
  en.window.FleetClient.setMoveMode({ active: false });
  assert.equal(en.element('moveModeText').textContent, 'Move');
});

test('new captain native post failure reports delivery failed cleanly without throwing ReferenceError', () => {
  const { click, element, window } = mount([secretaryMember]);
  delete window.webkit;
  click('newCaptainBtn');
  const input = element('newCaptainInput');
  input.value = '排查线上故障';
  input.fire('input');
  assert.doesNotThrow(() => click('newCaptainSend'));
  assert.equal(element('newCaptainNote').textContent, '发送失败');
  assert.equal(input.value, '排查线上故障');
  assert.equal(input.disabled, false);
  assert.equal(element('newCaptainSend').disabled, false);
});

test('working pulse pill lists all N working members instead of jumping only to the first', () => {
  const { element, window } = mount([
    { key: 'a', name: '舰长甲', role: 'captain', live: 'busy' },
    { key: 'b', name: '舰长乙', role: 'captain', live: 'busy' },
    { key: 'c', name: '舰长丙', role: 'captain', live: 'idle' },
  ]);
  window.paintPulse([
    { key: 'a', name: '舰长甲', state: 'working', status: '施工中', live: 'busy' },
    { key: 'b', name: '舰长乙', state: 'working', status: '施工中', live: 'busy' },
    { key: 'c', name: '舰长丙', state: 'idle', status: '闲着', live: 'idle' },
  ], 'zh');
  const pill = element('pulse').children.find((node) => node.dataset.jump === 'working');
  assert.ok(pill);
  element('workingPop').hidden = true;
  element('pulse').fire('click', { target: { closest: () => pill }, stopPropagation() {} });
  assert.equal(element('workingPop').hidden, false);
  const items = element('workingPop').children[1].children;
  assert.deepEqual(items.map((node) => node.dataset.key), ['a', 'b']);
  // Clicking again toggles closed.
  element('pulse').fire('click', { target: { closest: () => pill }, stopPropagation() {} });
  assert.equal(element('workingPop').hidden, true);
});

test('detached status opens workingPop on desktop via openUsage and exposes hover details via title', () => {
  const { element, messages, window, document } = mount([
    { key: 'a', name: '舰长甲', role: 'captain', live: 'busy' },
  ]);
  document.createElementNS = () => {
    const el = document.createElement();
    el.querySelector = (sel) => (sel === '.mono' ? document.createElement() : null);
    return el;
  };
  const detachedDoc = { name: 'status-popup', createElement: document.createElement.bind(document), createTextNode: document.createTextNode.bind(document) };
  const openedCalls = [];
  const closedCalls = [];
  const revealed = [];
  const focused = [];
  window.FleetModules = {
    openUsage(anchor, node) {
      openedCalls.push({ anchor, node });
      node.ownerDocument = detachedDoc;
      for (const list of node.children) {
        for (const item of list.children || []) item.ownerDocument = detachedDoc;
      }
      return true;
    },
    closeUsage(target) {
      closedCalls.push(target);
      if (target) target.ownerDocument = document;
    },
    memberOnDesktop: () => true,
    composerOnDesktop: () => true,
    mattersOnDesktop: () => false,
    revealModule(id) { revealed.push(id); },
    focusModule(id) { focused.push(id); },
    selectQuotaSeat() {},
    context() {},
    dockMessage() {},
    find: (id) => document.getElementById(id),
    all: () => [],
  };

  const pulse = element('pulse');
  pulse.ownerDocument = detachedDoc;
  pulse.querySelector = (sel) => (sel === '[data-jump="working"]' ? pulse.children.find((n) => n.dataset.jump === 'working') : null);

  window.paintPulse([
    { key: 'a', name: '舰长甲', state: 'working', status: '施工中', live: 'busy' },
  ], 'zh');
  const pill = pulse.children.find((node) => node.dataset.jump === 'working');
  pill.ownerDocument = detachedDoc;
  assert.match(pill.title || '', /清单里在干活 1 位/);
  assert.match(pill.title || '', /只算登记在清单里的/);

  pulse.fire('click', { target: { closest: () => pill }, stopPropagation() {} });
  assert.equal(openedCalls.length, 1);
  assert.equal(openedCalls[0].anchor, pill);
  assert.equal(openedCalls[0].node, element('workingPop'));

  const item = element('workingPop').children[1].children[0];
  item.fire('click');
  assert.equal(element('workingPop').hidden, true);
  assert.ok(closedCalls.includes(element('workingPop')));
  assert.deepEqual(revealed, ['member', 'composer']);
  assert.deepEqual(focused, ['member']);
  assert.ok(!messages.some((m) => m.type === 'moduleLayout' && m.command === 'present'));

  pulse.ownerDocument = document;
  window.FleetClient.syncPulseTooltip?.();
  assert.equal(pill.title || '', '');
});
