import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { runInNewContext } from 'node:vm';

const html = readFileSync(new URL('../Sources/FleetApp/Resources/web/client.html', import.meta.url), 'utf8');
const match = html.match(/function askTranscript\(url, timeoutMs\) \{[\s\S]*?\n  \}/);

test('askTranscript honors mocked fetch on file:, avoids stacking 8s native timeout, and falls back with remaining budget', async () => {
  assert.ok(match, 'askTranscript must exist in client.html');

  let nativeCalls = 0;
  const fileInterceptOut = {};
  runInNewContext(match[0] + '; out.askTranscript = askTranscript;', {
    Date: { now: () => 1000 }, Math, Error, Promise,
    location: { protocol: 'file:' },
    AbortController: class { constructor() { this.signal = {}; } abort() {} },
    setTimeout: () => 1, clearTimeout: () => {},
    fetch: () => Promise.resolve({ ok: true, json: async () => ({ members: { a: { messages: [{ type: 'tool_call' }] } } }) }),
    transcriptSeq: 0, transcriptWaits: new Map(),
    F: { postNative() { nativeCalls += 1; return true; } },
    out: fileInterceptOut,
  });
  const got = await fileInterceptOut.askTranscript('http://localhost/api/transcripts?batch=%5B%5D', 4000);
  assert.equal(got.members.a.messages[0].type, 'tool_call');
  assert.equal(nativeCalls, 0);

  let now = 1000;
  const timers = [];
  const fallbackOut = {};
  let onNativePosted;
  const nativePosted = new Promise(resolve => { onNativePosted = resolve; });
  runInNewContext(match[0] + '; out.askTranscript = askTranscript;', {
    Date: { now: () => now }, Math, Error, Promise,
    location: { protocol: 'file:' },
    AbortController: class { constructor() { this.signal = {}; } abort() {} },
    setTimeout(fn, ms) { const t = { fn, ms }; timers.push(t); return t; },
    clearTimeout() {},
    fetch() { now = 1120; return Promise.reject(new TypeError('Failed to fetch')); },
    transcriptSeq: 0, transcriptWaits: new Map(),
    F: { postNative() { nativeCalls += 1; onNativePosted(); return true; } },
    out: fallbackOut,
  });
  const fallbackPromise = fallbackOut.askTranscript('http://localhost/api/transcript?member=a', 4000);
  await Promise.race([
    nativePosted,
    fallbackPromise.catch(() => {}),
    new Promise(resolve => setImmediate(resolve)),
  ]);
  assert.equal(nativeCalls, 1);
  assert.equal(timers[timers.length - 1].ms, 3880);

  nativeCalls = 0;
  let timedOutErr = null;
  const httpTimers = [];
  let onAbortReject = null;
  const httpOut = {};
  runInNewContext(match[0] + '; out.askTranscript = askTranscript;', {
    Date: { now: () => 1000 }, Math, Error, Promise,
    location: { protocol: 'http:' },
    AbortController: class { constructor() { this.signal = {}; } abort() { if (onAbortReject) onAbortReject(new Error('AbortError')); } },
    setTimeout(fn, ms) { const t = { fn, ms }; httpTimers.push(t); return t; },
    clearTimeout() {},
    fetch() { return new Promise((_r, rej) => { onAbortReject = rej; }); },
    transcriptSeq: 0, transcriptWaits: new Map(),
    F: { postNative() { nativeCalls += 1; return true; } },
    out: httpOut,
  });
  const p = httpOut.askTranscript('http://localhost/api/transcript?member=a', 4000).catch(e => { timedOutErr = e; });
  httpTimers[0].fn();
  await p;
  assert.equal(timedOutErr?.message, 'timeout');
  assert.equal(nativeCalls, 0);
});
