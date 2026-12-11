// 守卫：目录里每个 *.test.mjs 都必须被 all.test.mjs 带上，除非写进下面的「故意不挂」名单。
// 门禁是 `node --test apps/mac/web-tests/`，按 package.json 的 main 只跑 all.test.mjs，
// 没被它载入的文件就等于没跑。
// all.test.mjs 按名单一份一份载入（哪份载入时抛错只红它自己），所以这里认的是名单里的那一行，
// 不认静态 import；另有一条守着它别改回静态 import（那样一份抛错会带停后面的文件）。
import assert from 'node:assert/strict';
import { readFileSync, readdirSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import test from 'node:test';

const SELF = 'all-imports.test.mjs';
const dir = new URL('./', import.meta.url);
const allPath = fileURLToPath(new URL('all.test.mjs', dir));

// 故意不挂的文件：每项写清为什么不挂。名单里的文件必须真实存在，过期了这里会红。
const SKIP = [
  // { file: 'slow-browser.test.mjs', reason: '…' },
];

const files = readdirSync(fileURLToPath(dir))
  .filter((name) => name.endsWith('.test.mjs') && name !== 'all.test.mjs' && name !== SELF)
  .sort();
const all = readFileSync(allPath, 'utf8');

function imported(name) {
  // 只认名单里独占一行的 './x.test.mjs',，注释掉的不算。
  const hit = [`'./${name}',`, `"./${name}",`];
  return all.split('\n').some((line) => hit.includes(line.trim()));
}

test('this guard itself is imported by all.test.mjs', () => {
  assert.ok(imported(SELF), `all.test.mjs 的名单里没有 './${SELF}'，守卫在门禁里等于不存在`);
});

test('each *.test.mjs in this directory is imported by all.test.mjs or explicitly skipped', () => {
  const missing = files.filter((name) => !imported(name) && !SKIP.some((s) => s.file === name));
  assert.deepEqual(missing, [], `这些测试没被 all.test.mjs 带上：${missing.join(', ')}`);
});

test('all.test.mjs carries the files as a list it loads one at a time, not as static imports', () => {
  const staticImports = all
    .split('\n')
    .filter((line) => /^import\s+['"]\.\/[^'"]+['"];?$/.test(line.trim()));
  assert.deepEqual(staticImports, [], `all.test.mjs 里又有静态 import，一份载入抛错会带停它后面的文件：${staticImports.join(' ')}`);
});

test('the skip list names real files and carries a reason each', () => {
  for (const { file, reason } of SKIP) {
    assert.ok(files.includes(file), `「故意不挂」名单里的 ${file} 已不存在，删掉这一项`);
    assert.ok(typeof reason === 'string' && reason.trim().length > 0, `${file} 的「故意不挂」要求写一句原因`);
  }
});

test('the skip list stays disjoint from the files all.test.mjs imports', () => {
  for (const { file } of SKIP) {
    assert.ok(!imported(file), `${file} 已挂进 all.test.mjs，把它从「故意不挂」名单里删掉`);
  }
});
