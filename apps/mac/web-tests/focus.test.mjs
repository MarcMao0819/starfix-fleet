import test from 'node:test';
import {execFileSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';

const script = fileURLToPath(new URL('./focus-browser.py', import.meta.url));
for (const scenario of ['initial', 'member', 'matters', 'report', 'island', 'floating', 'dialog', 'archive', 'placeholder', 'edge-report', 'edge-matters']) {
  test('editing during refresh in ' + scenario, () => {
    execFileSync('python3', [script, scenario], {timeout: 30000});
  });
}
