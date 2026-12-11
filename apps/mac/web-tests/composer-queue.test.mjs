import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { fileURLToPath } from 'node:url';

test('主窗口输入框有排队提示时拆成独立行，不挤进工具行也不把附件按钮顶到中间（CSS 契约）', () => {
  const css = readFileSync(new URL('../Sources/FleetApp/Resources/web/client-chat.css', import.meta.url), 'utf8');
  assert.match(css, /\.composer-well:has\(\.cbar\s*>\s*\.note:not\(:empty\)\)\s*\{[^}]*flex-direction:\s*column/s);
  assert.match(css, /\.composer\s+\.composer-well\s+\.cbar\s*>\s*\.note:not\(:empty\)\s*\{[^}]*order:\s*-1[^}]*flex:\s*1 0 100%/s);
});

test('主窗口输入框排队状态在中英两语与 900/1120 宽度下独立成行且工具按钮靠左不重叠', () => {
  const script = fileURLToPath(new URL('./composer-queue-browser.py', import.meta.url));
  execFileSync('python3', [script], { timeout: 120000, stdio: 'inherit' });
});
