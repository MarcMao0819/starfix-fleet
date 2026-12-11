// 英文模式下，撤回失败的原因句必须有英文。句子从 fleet_recall.py 和 WebBridge.swift 读出来，不手写清单。
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import test from 'node:test';

import { Fleet } from '../Sources/FleetApp/Resources/web/fleet.js';

const CJK = /[\u3400-\u9fff]/;

// 以状态字打头的元组第二项。定句原样；拼出来的换成一个样本并标 dynamic。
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

function recallReasons() {
  const script = fileURLToPath(new URL('../../../scripts/fleet_recall.py', import.meta.url));
  const rows = JSON.parse(String(execFileSync('python3', ['-c', PYTHON_REASONS, script], { encoding: 'utf8' })))
    .map(([line, status, text, dynamic]) => ({ where: `fleet_recall.py:${line}`, status, text, dynamic }));
  const bridge = readFileSync(new URL('../Sources/FleetApp/WebBridge.swift', import.meta.url), 'utf8');
  for (const match of bridge.matchAll(/"recallResult",\s*\[[^\]]*"reason":\s*"([^"]+)"/g)) {
    rows.push({
      where: `WebBridge.swift:${bridge.slice(0, match.index).split('\n').length}`,
      status: 'failed',
      text: match[1],
      dynamic: false,
    });
  }
  return rows;
}

function uniqueReasons(rows) {
  const seen = new Map();
  for (const row of rows) {
    if (!seen.has(row.text)) seen.set(row.text, row);
  }
  return [...seen.values()];
}

test('撤回原因句在英文模式下不含汉字', () => {
  const rows = recallReasons();
  assert.ok(rows.length >= 40 && rows.some((row) => row.text === '对方没收到这句'), 'fleet_recall.py 的原因句没读全');
  const unique = uniqueReasons(rows);
  assert.equal(unique.length, 28, unique.map((row) => row.text).join('\n'));
  assert.ok(unique.some((row) => row.where.startsWith('WebBridge.swift') && row.text === '这句不是这次打开后从这里发的，撤不了'));
  const leftover = unique.filter((row) => CJK.test(Fleet.tr(row.text, 'en')));
  assert.deepEqual(leftover.map((row) => `${row.text}${row.dynamic ? '（拼出来的）' : ''}`), []);
});

test('拼出来的两句按条数和出错原文套英文', () => {
  const one = Fleet.tr('Codex 只能撤回最后排进去的那条，这句后面还排着 1 条，先撤后面的', 'en');
  const twelve = Fleet.tr('Codex 只能撤回最后排进去的那条，这句后面还排着 12 条，先撤后面的', 'en');
  assert.match(one, /\b1\b/);
  assert.match(twelve, /\b12\b/);
  assert.doesNotMatch(one, CJK);
  assert.doesNotMatch(twelve, CJK);
  for (const err of ['timeout', 'disk full', '找不到对方的窗格', 'read error 读失败']) {
    const en = Fleet.tr(`连不上对方的终端：${err}`, 'en');
    assert.ok(en.includes(err), en);
    assert.equal(en.startsWith('Cannot reach their terminal: '), true, en);
    assert.doesNotMatch(en.replace(err, ''), CJK);
  }
});

test('中文模式原样返回，其余词条仍是查到就译、查不到原样', () => {
  assert.equal(Fleet.tr('对方输入框里有字，没敢动', 'zh'), '对方输入框里有字，没敢动');
  assert.equal(Fleet.tr('已经送到，撤不回了', 'en'), 'Already delivered. It cannot be withdrawn.');
  assert.equal(Fleet.tr('排队里有别人打的话，这句先不撤', 'en'), 'Someone else typed a message into the queue. This one was left alone.');
  assert.equal(Fleet.tr('没有这句词典', 'en'), '没有这句词典');
  assert.equal(Fleet.tr('Owner', 'en'), 'Owner');
  assert.equal(Fleet.tr('Owner', 'zh'), '负责人');
});
