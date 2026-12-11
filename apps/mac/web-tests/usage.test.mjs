import assert from 'node:assert/strict';
import test from 'node:test';
import { renderQuota, renderTokens, renderCluster, quotaFit, quotaRoom, quotaFolded, providerLabel } from '../Sources/FleetApp/Resources/web/usage.js';

class Node {
  children = [];
  attributes = new Map();
  text = '';

  constructor(tag, document, ns) {
    this.tag = tag;
    this.ownerDocument = document;
    this.ns = ns;
    this.style = {};
    this.className = '';
  }

  get classList() {
    const node = this;
    return {
      toggle(name, on) {
        const parts = new Set((node.className || '').split(/\s+/).filter(Boolean));
        const enable = on === undefined ? !parts.has(name) : Boolean(on);
        if (enable) parts.add(name);
        else parts.delete(name);
        node.className = [...parts].join(' ');
      },
      contains(name) {
        return (node.className || '').split(/\s+/).includes(name);
      },
      add(name) { this.toggle(name, true); },
      remove(name) { this.toggle(name, false); },
    };
  }

  set textContent(text) {
    this.text = String(text);
    this.children = [];
  }

  get textContent() {
    return this.text + this.children.map((child) => child.textContent).join('');
  }

  replaceChildren() {
    this.textContent = '';
  }

  appendChild(node) {
    this.children.push(node);
  }

  setAttribute(key, value) {
    this.attributes.set(key, String(value));
  }

  getAttribute(key) {
    return this.attributes.get(key);
  }

  descendants(match) {
    return this.children.flatMap((node) => [
      ...(match(node) ? [node] : []),
      ...node.descendants(match),
    ]);
  }

  withClass(name) {
    return this.descendants((node) => (node.className || node.getAttribute('class') || '').split(' ').includes(name));
  }
}

const document = {
  createElement: (tag) => new Node(tag, document),
  createElementNS: (ns, tag) => new Node(tag, document, ns),
};

test('quota renders the empty state with a way to connect a feed', () => {
  const root = document.createElement('div');
  renderQuota(root, [], 'zh');
  assert.match(root.textContent, /没有额度数据.*FLEET_QUOTA_CMD.*quota.json/);
  renderQuota(root, null, 'en');
  assert.match(root.textContent, /Quota data unavailable/);
  assert.equal(root.children.length, 1);
});

test('quota renders provider names and notes as text and colors the exact thresholds', () => {
  const root = document.createElement('div');
  const row = { name: '<img src=x>', week: 80, short: 95, reset: 'Fri 18:00', note: '<script>demo</script>' };
  renderQuota(root, [row, { name: 'Other', week: 79.5, short: 94.5 }], 'en');
  assert.equal(root.withClass('usage-provider')[0].textContent, row.name);
  assert.equal(root.withClass('usage-provider')[0].title, row.note);
  assert.equal(root.descendants((node) => node.tag === 'img' || node.tag === 'script').length, 0);
  assert.match(root.textContent, /Week80%5 hours95%At limitResetsFri 18:00/);
  assert.equal(root.withClass('usage-meter-hot')[0].value, 95);
  assert.deepEqual(root.withClass('usage-meter-warn').map((bar) => bar.value), [80, 94.5]);
  assert.equal(root.withClass('usage-meter-normal')[0].value, 79.5);
});

test('quota leaves missing fields blank and handles zero usage', () => {
  const root = document.createElement('div');
  renderQuota(root, [null, {}, { name: 'Codex', short: 0 }], 'zh');
  assert.equal(root.withClass('usage-quota-row').length, 1);
  assert.equal(root.withClass('usage-meter-empty').length, 1);
  assert.equal(root.withClass('usage-meter-normal')[0].value, 0);
  assert.match(root.textContent, /本周—5 小时0%重置—/);
});

test('quota renames the two Claude accounts and says when a row cannot be read', () => {
  const root = document.createElement('div');
  renderQuota(root, [
    { name: 'Claude', week: 11, short: 5, reset: 'later' },
    { name: 'Claude 2', note: '读不到' },
    { name: 'Other', week: 0, short: 0 },
  ], 'zh');
  assert.deepEqual(root.withClass('usage-provider').map((node) => node.textContent), ['Claude 主号', 'Claude 第二号', 'Other']);
  assert.equal(root.withClass('usage-unread').length, 1);
  assert.match(root.withClass('usage-unread')[0].textContent, /读不到/);
  assert.equal(root.withClass('usage-meter-normal').length, 4);
  assert.equal(providerLabel('Claude 2', 'en'), 'Claude second');
  assert.equal(providerLabel('Cursor', 'zh'), 'Cursor');
});

test('the top bar lists every provider and folds when the bar is too narrow', () => {
  const root = document.createElement('div');
  renderCluster(root, {
    quota: [
      { name: 'Claude', week: 11, short: 5, reset: 'later' },
      { name: 'Claude 2', week: null, short: null, note: '读不到' },
      { name: 'MiniMax', week: null, short: 3, reset: 'later' },
      { name: 'Codex', week: 0, short: 0 },
    ],
  }, 'zh');
  assert.equal(root.withClass('uc-meter').length, 4);
  assert.deepEqual(root.withClass('uc-meter').map((node) => node.textContent), ['Claude 主号11%', 'Claude 第二号读不到', 'MiniMax—', 'Codex0%']);
  assert.match(root.withClass('uc-meter')[0].title, /本周 11% · 5 小时 5% · 重置 later/);
  assert.match(root.withClass('uc-meter')[1].title, /5 小时 —/);
  assert.match(root.withClass('uc-meter')[2].title, /本周 — · 5 小时 3%/);
  assert.equal(root.withClass('uc-fold')[0].textContent, '额度');
  assert.equal(root.withClass('uc-bar')[1].style.width, '0%');
  assert.equal(root.withClass('uc-bar')[3].style.width, '0%');
  const wide = { bar: 1600, pad: 30, title: 40, lang: 70, pulseChildren: 2, rest: 140 };
  const narrow = { ...wide, bar: 640 };
  assert.equal(quotaFolded(800, quotaRoom(wide)), false);
  assert.equal(quotaFolded(800, quotaRoom(narrow)), true);
  assert.equal(quotaRoom({ ...wide, pulseChildren: 0 }), quotaRoom(wide) + 96);
});

test('shared quotaFit progressively packs top-bar providers before folding all to one button', () => {
  const realEight = [
    { name: 'Claude', minWidth: 96, value: 72 },
    { name: 'Claude 第二个账号', minWidth: 132, value: 41 },
    { name: 'Codex', minWidth: 82, value: 64 },
    { name: 'GLM', minWidth: 74, value: 52 },
    { name: 'MiniMax', minWidth: 94, value: 44 },
    { name: 'opencode', minWidth: 98, value: 33 },
    { name: 'Cursor', minWidth: 84, value: 86 },
    { name: 'agy', minWidth: 68, value: 29 },
  ];
  const opts = { preserveOrder: true, equalWidth: false, pad: 0, gap: 10, moreWidth: 44 };
  const wideFit = quotaFit(realEight, 565, [], [], '', opts);
  assert.deepEqual(wideFit.shown, ['Claude', 'Claude 第二个账号', 'Codex', 'GLM', 'MiniMax']);
  assert.equal(wideFit.overflow, 3);
  const midFit = quotaFit(realEight, 480, [], [], '', opts);
  assert.deepEqual(midFit.shown, ['Claude', 'Claude 第二个账号', 'Codex', 'GLM']);
  assert.equal(midFit.overflow, 4);
  const fullFit = quotaFit(realEight, 860, [], [], '', opts);
  assert.equal(fullFit.shown.length, 8);
  assert.equal(fullFit.overflow, 0);
  const tinyFit = quotaFit(realEight, 90, [], [], '', opts);
  assert.deepEqual(tinyFit.shown, []);
  assert.equal(tinyFit.overflow, 8);
});

test('tokens render zero and no sessions, or report an unavailable source', () => {
  const root = document.createElement('div');
  renderTokens(root, { total: { all: 0 }, per_min: 0, live: [] }, 'zh');
  assert.equal(root.withClass('usage-total')[0].textContent, '0');
  assert.match(root.textContent, /过去一分钟0.*暂无活跃会话/);
  renderTokens(root, null, 'en');
  assert.match(root.textContent, /Token data unavailable/);
  assert.equal(root.children.length, 1);
});

test('tokens render localized counts, a 30-point SVG, and gray stale sessions', () => {
  const root = document.createElement('div');
  const snapshot = {
    now: 1000, total: { all: 1200000 }, per_min: 8500, spark: [100, 0, 850],
    live: [
      { member: 'captain', member_name: '舰长', member_name_en: 'Captain', last: 981, turn_all: 2400, action: 'editing' },
      { kind: 'codex', model: 'GPT', last: 940, turn_all: 25, verb: '<em>Working</em>' },
    ],
  };
  renderTokens(root, snapshot, 'en');
  assert.equal(root.withClass('usage-total')[0].textContent, '1.2M');
  assert.match(root.textContent, /Last minute8.5K.*CaptainEditing files…2.4K19s ago/);
  assert.match(root.withClass('usage-stale')[0].textContent, /Codex · GPT<em>Working<\/em>251m ago/);
  assert.equal(root.descendants((node) => node.tag === 'em').length, 0);
  assert.equal(root.withClass('usage-spark')[0].ns, 'http://www.w3.org/2000/svg');
  assert.equal(root.withClass('usage-spark')[0].getAttribute('role'), 'img');
  assert.equal(root.withClass('usage-spark-line')[0].getAttribute('points').split(' ').length, 30);
  renderTokens(root, snapshot, 'zh', new Date(999 * 1000));
  assert.equal(root.withClass('usage-total')[0].textContent, '120万');
  assert.match(root.textContent, /舰长改文件…/);
  assert.equal(root.withClass('usage-stale').length, 0);
  renderTokens(root, { total: { all: 210000000 } }, 'zh');
  assert.equal(root.withClass('usage-total')[0].textContent, '2.1亿');
});

test('tokens handle missing fields and malformed spark values', () => {
  const root = document.createElement('div');
  renderTokens(root, { spark: [NaN, '<svg>'], live: [null, {}] }, 'en');
  assert.equal(root.withClass('usage-total')[0].textContent, '—');
  assert.equal(root.withClass('usage-live-row').length, 1);
  assert.equal(root.withClass('usage-stale').length, 0);
  assert.match(root.textContent, /Session———/);
  assert.doesNotMatch(root.withClass('usage-spark-line')[0].getAttribute('points'), /NaN|<svg>/);
});

test('tokens map non-Claude live session kinds to clean display labels', () => {
  const root = document.createElement('div');
  renderTokens(root, {
    now: 1000,
    total: { all: 400 },
    per_min: 50,
    live: [
      { kind: 'glm', model: 'glm-5', last: 995, turn_all: 100, action: 'thinking' },
      { kind: 'minimax', model: 'MiniMax', last: 995, turn_all: 80, action: 'reading' },
      { kind: 'cursor-agent', model: 'sonnet', last: 995, turn_all: 60, action: 'editing' },
      { kind: 'gemini', model: '2.5-pro', last: 995, turn_all: 40, action: 'searching' },
    ],
  }, 'en');
  const labels = root.withClass('usage-agent').map((node) => node.children[0].textContent);
  assert.deepEqual(labels, [
    'GLM · glm-5',
    'MiniMax',
    'Cursor · sonnet',
    'Gemini · 2.5-pro',
  ]);
});
