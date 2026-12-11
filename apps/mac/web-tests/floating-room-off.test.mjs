import test from 'node:test';
import {execFileSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';

const script = fileURLToPath(new URL('./floating-room-off-browser.py', import.meta.url));

test('聊天室没开或超长拒发时，浮动输入框的字留在眼前收话人的框里，不塞回原框草稿（中／英）', () => {
  execFileSync('python3', [script], {timeout: 60 * 1000});
});
