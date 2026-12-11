// 用无头浏览器检查纸飞机和模块小窗的计算样式。
// Queued planes and detached menus should react immediately.
// The browser test also checks move controls and corners shared by adjacent modules.
import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';
import test from 'node:test';

test('在真页面上按计算样式检查四种纸飞机和小窗场景', () => {
  const out = execFileSync('python3', [fileURLToPath(new URL('./css-fixes-browser.py', import.meta.url))], {timeout: 90000});
  assert.match(String(out), /CSS FIXES BROWSER PASS/);
});
