// 撤回提示在英文模式下的回归。
// 撤回失败时提示牌上那句原因有两个来处：网页自己写的（paper-plane.js、paper-plane-core.js、
// paper-plane-client.js），和后端给的（scripts/fleet_recall.py 的原因句，经 WebBridge.swift 原样回传）。
// Use the English terms table for the delivery state labels.
import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import {readFileSync} from 'node:fs';
import {fileURLToPath} from 'node:url';
import test from 'node:test';

import {Fleet} from '../Sources/FleetApp/Resources/web/fleet.js';
import {makePage, rig, queued} from './paper-plane-harness.mjs';

const web = name => readFileSync(new URL(`../Sources/FleetApp/Resources/web/${name}`, import.meta.url), 'utf8');
const CJK = /[\u3400-\u9fff]/;
const hasEnglish = text => Fleet.tr(text, 'en') !== text;

// 网页这一侧写的原因句：`reason: '…'`、`say('…')`、`say(… || '…')` 三种写法里的中文字面量，按文件去重。
function webReasons() {
  const patterns = [/reason:\s*'([^']+)'/g, /\bsay\('([^']+)'\)/g, /\|\|\s*'([^']+)'\s*\)/g];
  return ['paper-plane.js', 'paper-plane-core.js', 'paper-plane-client.js'].flatMap((file) => {
    const texts = patterns.flatMap((pattern) => [...web(file).matchAll(pattern)].map((match) => match[1]));
    return [...new Set(texts)].filter((text) => CJK.test(text)).map((text) => [file, text]);
  });
}

// 后端的原因句：fleet_recall.py 里任何以状态字打头的元组的第二项，用 python 自己的 ast 读，不靠正则猜。
// 定句原样给；拼出来的（f-string、加号）给一个样本并标 dynamic——这种按结构永远对不上词典。
const PYTHON_REASONS = `
import ast, json, sys
STATUS = {'FAILED', 'UNSUPPORTED', 'DELIVERED', 'RECALLED'}
tree = ast.parse(open(sys.argv[1], encoding='utf-8').read())
consts = {node.targets[0].id: node.value.value for node in tree.body if isinstance(node, ast.Assign)
          and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)
          and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)}

def texts(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [(node.value, False)]
    if isinstance(node, ast.Name) and node.id in consts:
        return [(consts[node.id], False)]
    if isinstance(node, ast.IfExp):
        return texts(node.body) + texts(node.orelse)
    if isinstance(node, ast.BoolOp):
        return [row for value in node.values for row in texts(value)]
    if isinstance(node, ast.JoinedStr):
        return [(''.join(value.value if isinstance(value, ast.Constant) else '3' for value in node.values), True)]
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = texts(node.left)
        return [(left[0][0] + '…', True)] if left else []
    return []

def named(node):
    if isinstance(node, ast.Name):
        return node.id
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else ''

rows = []
for node in ast.walk(tree):
    if isinstance(node, ast.Tuple) and len(node.elts) >= 2 and named(node.elts[0]) in STATUS:
        rows.extend([node.lineno, named(node.elts[0]), text, dynamic]
                    for text, dynamic in texts(node.elts[1]) if text and text not in STATUS)
print(json.dumps(rows, ensure_ascii=False))
`;

function backendReasons() {
  const script = fileURLToPath(new URL('../../../scripts/fleet_recall.py', import.meta.url));
  const rows = JSON.parse(String(execFileSync('python3', ['-c', PYTHON_REASONS, script], {encoding: 'utf8'})))
    .map(([line, status, text, dynamic]) => ({where: `fleet_recall.py:${line}`, status, text, dynamic}));
  const bridge = readFileSync(new URL('../Sources/FleetApp/WebBridge.swift', import.meta.url), 'utf8');
  for (const match of bridge.matchAll(/"recallResult",\s*\[[^\]]*"reason":\s*"([^"]+)"/g)) {
    rows.push({where: `WebBridge.swift:${bridge.slice(0, match.index).split('\n').length}`, status: 'failed', text: match[1], dynamic: false});
  }
  return rows;
}

// 照 client.html 的接法：label: text => F.tr(text, F.state.lang)，这里固定英文。拽一下排队中的飞机就是撤回。
async function recallPill(reason) {
  const page = makePage();
  const r = rig(page, {label: text => Fleet.tr(text, 'en'), recall: () => Promise.resolve({status: 'failed', reason})});
  const el = await queued(r, page, 'q-i18n');
  el.fire('pointerdown', {clientX: 100, clientY: 100});
  el.fire('pointermove', {clientX: 500, clientY: 630});
  el.fire('pointerup', {clientX: 500, clientY: 630});
  await page.flush();
  await page.flush();
  return page.tip();
}

test('网页生成的撤回原因在英文模式下使用英文', () => {
  // client.html 把引擎的 label 接到 F.tr 上，原因句才过得了词典；这条线断了下面两条都无从谈起。
  assert.match(web('client.html'), /label:\s*text\s*=>\s*F\.tr\(text,\s*F\.state\.lang\)/);
  const rows = webReasons();
  assert.ok(rows.some(([, text]) => text === '这句不是从这里发的，谁发的谁追回'), '撤回提示来自 paper-plane-client.js');
  assert.deepEqual(rows.filter(([, text]) => !hasEnglish(text)), []);
});

test('后端给的撤回原因句（fleet_recall.py、WebBridge.swift），英文模式下都有英文', () => {
  const rows = backendReasons();
  assert.ok(rows.length >= 40 && rows.some((row) => row.text === '对方没收到这句'), 'fleet_recall.py 的原因句没读全，下面的数不作数');
  const missing = new Map();
  for (const row of rows.filter((item) => !hasEnglish(item.text))) {
    if (!missing.has(row.text)) missing.set(row.text, {where: [], dynamic: row.dynamic});
    missing.get(row.text).where.push(row.where);
  }
  assert.deepEqual([...missing].map(([text, {where, dynamic}]) => `${text}${dynamic ? '（拼出来的）' : ''} [${where.join(', ')}]`), []);
});

test('英文模式下撤回失败，胶囊按词典出英文：词典里有这句就不冒中文', async () => {
  const pill = await recallPill('排队里有别人打的话，这句先不撤');
  assert.ok(pill && !pill.hidden, '有胶囊');
  assert.equal(pill.textContent, 'Someone else typed a message into the queue. This one was left alone.');
});

test('英文模式下撤回失败，胶囊不冒中文：词典里没有的原因句', async () => {
  const pill = await recallPill('对方输入框里有字，没敢动');
  assert.ok(pill && !pill.hidden, '有胶囊');
  assert.doesNotMatch(pill.textContent, CJK, `英文模式下胶囊出了中文：${pill && pill.textContent}`);
});
