import assert from 'node:assert/strict';
import childProcess from 'node:child_process';
import fs from 'node:fs';
import { syncBuiltinESMExports } from 'node:module';
import test from 'node:test';
import { runBrowserScript } from '../browser-script.mjs';

const mode = process.env.BROWSER_SCRIPT_CASE;
const script = new URL('./browser-script-output.py', import.meta.url);

test('脚本输出', t => {
  if (mode.endsWith('-read') || mode === 'timeout') {
    checkErrors(t);
    t.diagnostic('断言已完成');
    return;
  }
  try {
    runBrowserScript(t, script);
  } catch (error) {
    t.diagnostic('脚本退出码 ' + error.status);
    throw error;
  }
});

// 只在本例的独立工作进程内缩短超时、模拟诊断文件读取失败。
function checkErrors(t) {
  const execute = childProcess.execFileSync;
  const read = fs.readSync;
  let output;
  t.mock.method(childProcess, 'execFileSync', (file, args, options) => {
    assert.equal(options.timeout, 120000);
    output = options.stdio[1];
    return execute(file, args, { ...options, timeout: mode.startsWith('timeout') ? 800 : options.timeout });
  });
  const readError = Object.assign(new Error('诊断读取失败'), { code: 'EIO' });
  t.mock.method(fs, 'readSync', (fd, ...args) => {
    if (fd === output && mode.endsWith('-read')) throw readError;
    return read(fd, ...args);
  });
  syncBuiltinESMExports();
  const chunks = [];
  assert.throws(() => runBrowserScript({ diagnostic: chunk => chunks.push(chunk) }, script), error => {
    if (mode === 'ok-read') {
      assert.equal(error, readError);
    } else if (mode === 'exit-read') {
      assert.equal(error.status, 37);
    } else {
      assert.equal(error.code, 'ETIMEDOUT');
      assert.equal(error.signal, 'SIGTERM');
    }
    if (mode === 'timeout') assert.ok(chunks.join('').includes('输出开头'));
    if (mode === 'exit-read' || mode === 'timeout-read') assert.equal(error.cause, readError);
    return true;
  });
}
