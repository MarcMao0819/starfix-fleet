import test from 'node:test';
import {execFileSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';

const script = fileURLToPath(new URL('./floating-queue-browser.py', import.meta.url));

test('queued desktop plane parks beside its own wrapped message with either side rail', () => {
  execFileSync('python3', [script], {timeout: 45000});
});

test('holding desktop planes exchange missiles while the activity clock updates', () => {
  execFileSync('python3', [script, '--duel'], {timeout: 45000});
});
