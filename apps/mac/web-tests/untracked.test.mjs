import test from 'node:test';
import {execFileSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';

test('untracked member deliveries keep retryable actions and chat history when dismissal is busy', () => {
  execFileSync('python3', [fileURLToPath(new URL('./untracked-browser.py', import.meta.url))], {timeout:45000});
});
