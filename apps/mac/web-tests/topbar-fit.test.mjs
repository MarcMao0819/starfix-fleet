import test from 'node:test';
import {execFileSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';

test('顶栏在五种宽度和中英两种语言里互不重叠', () => {
  const script = fileURLToPath(new URL('./topbar-fit-browser.py', import.meta.url));
  execFileSync('python3', [script], {timeout: 120000, stdio: 'inherit'});
});
