import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { existsSync, mkdtempSync, readdirSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { text } from 'node:stream/consumers';
import test from 'node:test';
import { setTimeout as delay } from 'node:timers/promises';
import { fileURLToPath } from 'node:url';

const fixture = fileURLToPath(new URL('./fixtures/browser-script-case.mjs', import.meta.url));
const bodyLength = Math.floor(1300 * 1024 / 3);

// 让独立运行器接收诊断和 Python 的标准错误，预期失败不影响外层运行器。
async function runCase(mode, { args = [], env = {} } = {}) {
  const child = spawn(process.execPath, ['--test', '--test-concurrency=1', '--test-reporter=tap', ...args, fixture], {
    env: { ...process.env, NODE_TEST_CONTEXT: undefined, BROWSER_SCRIPT_CASE: mode, ...env },
  });
  const [[status], out, err] = await Promise.all([once(child, 'close'), text(child.stdout), text(child.stderr)]);
  return { status, out, log: out + err };
}

function checkBody(body) {
  let count = 0;
  for (const char of body) if (char === '段') count++;
  assert.equal(count, bodyLength);
}

async function runLargeOutput(fail) {
  const { status, out, log } = await runCase(fail ? 'fail' : 'success');
  assert.equal(status, fail ? 1 : 0);
  assert.ok(out.includes('输出开头') && out.includes('输出完成'));
  assert.ok(!out.includes('\uFFFD'), '分块读取不能截断多字节字符');
  checkBody(out.split('输出开头')[1].split('输出完成')[0]);
  return log;
}

test('大输出成功时运行器收到完成标记', async () => {
  await runLargeOutput(false);
});

test('大输出失败时保留标准错误和最后的断言', async () => {
  const log = await runLargeOutput(true);
  assert.ok(log.includes('脚本退出码 1'));
  assert.ok(log.includes('错误提示') && log.includes('Traceback'));
  assert.ok(log.includes('AssertionError: 最后断言'));
});

for (const delta of [-1, 1]) {
  test('正文' + (delta < 0 ? '少' : '多') + '一个字时必须报错', () => {
    assert.throws(() => checkBody('段'.repeat(bodyLength + delta)), assert.AssertionError);
  });
}

test('外层运行器超时后，脚本完成也不留下输出或动态夹具', async t => {
  const dir = mkdtempSync(join(tmpdir(), 'browser-cutoff-'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const done = join(dir, 'done');
  const { status, log } = await runCase('cutoff', {
    args: ['--test-timeout=2000'], env: { TMPDIR: dir, BROWSER_SCRIPT_DONE: done },
  });
  assert.equal(status, 1);
  assert.match(log, /testTimeoutFailure|timed out/);
  // 工作进程超时退出后，Python 可能仍在写。等脚本自己报完再查目录。
  const deadline = performance.now() + 10000;
  while (!existsSync(done) && performance.now() < deadline) await delay(50);
  assert.deepEqual(readdirSync(dir), ['done']);
});

for (const [mode, label] of [
  ['exit-read', '退出 37 后回读失败仍保留退出码'],
  ['timeout-read', '脚本内部超时后回读失败仍保留超时和信号'],
  ['timeout', '脚本内部超时仍交回已刷新的输出'],
  ['ok-read', '脚本成功后回读失败仍报错'],
]) {
  test(label, async () => {
    const { status, log } = await runCase(mode);
    assert.equal(status, 0, log);
    assert.ok(log.includes('断言已完成'));
  });
}
