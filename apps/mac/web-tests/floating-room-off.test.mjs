import test from 'node:test';
import {execFileSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';

const script = fileURLToPath(new URL('./floating-room-off-browser.py', import.meta.url));

test('聊天室没开或超长拒发时，浮动输入框的字留在眼前收话人的框里，不塞回原框草稿（中／英）', () => {
  execFileSync('python3', [script], {timeout: 60 * 1000});
});

test('聊天室拒发提示在重画后留在浮窗 #memberNote，打字、切人或新发话后清除（中／英）', () => {
  execFileSync('python3', [script, '--note'], {timeout: 60 * 1000});
});

test('浮窗按下后变更、键盘提交、旧回执和原生拒发都按本次收件人和草稿处理', () => {
  execFileSync('python3', [script, '--safety'], {timeout: 90 * 1000});
});

test('浮窗附件可转对话，切走或撤权时拒发有草稿和提示，取消的按键不影响下次发送', () => {
  execFileSync('python3', [script, '--recovery'], {timeout: 90 * 1000});
});

test('旧拒发和回填原文在同一处显示，附件编辑清除旧提示，失败草稿按对话重发', () => {
  const results = fileURLToPath(new URL('./floating-room-results-browser.py', import.meta.url));
  execFileSync('python3', [results], {timeout: 90 * 1000});
});
