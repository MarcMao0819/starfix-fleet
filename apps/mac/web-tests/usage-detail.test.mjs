// 验证点击和窗口事件如何影响用量详情。
// The usage detail stays open when the application loses focus.
// These assertions cover the web layer's dismiss behavior.
import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';
import test from 'node:test';

import {braces, handlerBody, webSource as web} from './source-read.mjs';

test('失焦不关：client.html、module-layout.js 里 blur／focusout／visibilitychange 的监听都不关用量详情', () => {
  const listeners = /addEventListener\(\s*['"](blur|focusout|visibilitychange)['"]\s*,/g;
  const closers = /setUsageOpen\(\s*false|dismissUsage|closeUsage\s*\(|toggleUsage/;
  const bodies = [];
  for (const file of ['client.html', 'module-layout.js']) {
    const source = web(file);
    for (const match of source.matchAll(listeners)) bodies.push([file, match[1], handlerBody(source, match.index + match[0].length)]);
  }
  assert.deepEqual(bodies.map(([file, event]) => `${file}:${event}`),
    ['client.html:blur', 'client.html:visibilitychange', 'module-layout.js:focusout', 'module-layout.js:blur'],
    '失焦类监听增减了：新加的要是也会关详情，这里得跟着改');
  for (const [file, event, body] of bodies) {
    assert.ok(body.length > 2, `${file} 的 ${event} 监听正文没取出来`);
    assert.doesNotMatch(body, closers, `${file} 的 ${event} 监听里关了用量详情：${body}`);
  }
});

test('无头浏览器：主窗里的详情和外置小窗里的详情，点里面不关、失焦／App 不活跃不关、点外面关、小窗自己走人才收尾', () => {
  const out = execFileSync('python3', [fileURLToPath(new URL('./usage-detail-browser.py', import.meta.url))], {timeout: 90000});
  assert.match(String(out), /USAGE DETAIL BROWSER PASS/);
});
