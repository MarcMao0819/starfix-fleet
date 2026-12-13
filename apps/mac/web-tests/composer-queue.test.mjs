import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { runBrowserScript } from './browser-script.mjs';

test('主窗口输入框有排队提示时拆成独立行，不挤进工具行也不把附件按钮顶到中间（CSS 契约）', () => {
  const css = readFileSync(new URL('../Sources/FleetApp/Resources/web/client-chat.css', import.meta.url), 'utf8');
  assert.match(css, /\.composer-well:has\(\.cbar\s*>\s*\.note:not\(:empty\)\)\s*\{[^}]*flex-direction:\s*column/s);
  assert.match(css, /\.composer\s+\.composer-well\s+\.cbar\s*>\s*\.note:not\(:empty\)\s*\{[^}]*order:\s*-1[^}]*flex:\s*1 0 100%/s);
});

test('主窗口输入框排队状态在中英两语与 900/1120 宽度下独立成行且工具按钮靠左不重叠', (t) => {
  runBrowserScript(t, './composer-queue-browser.py');
});
