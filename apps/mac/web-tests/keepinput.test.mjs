import test from 'node:test';
import {execFileSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';

test('detached and main composers share recipient drafts and send once from either window', () => {
  const script = fileURLToPath(new URL('./keepinput-browser.py', import.meta.url));
  execFileSync('python3', [script], {timeout: 45000});
});
