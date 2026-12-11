import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {runInNewContext} from 'node:vm';

function client(handler, fetch) {
  const window = {webkit:{messageHandlers:{boardRequest:handler}}};
  const source = readFileSync(new URL('../Sources/FleetApp/Resources/web/board-request.js',import.meta.url),'utf8');
  runInNewContext(source,{window, fetch, URL, Response, DOMException});
  return window.BoardRequest.fetch;
}

test('management writes and owner reads use the native reply without exposing request headers', async () => {
  const sent = [];
  const fetch = client({postMessage:async msg => {sent.push(msg);return {status:202,body:{state:'pending'}};}},
    () => assert.fail('unexpected browser fetch'));
  for (const path of ['case-propose','reseat','board','reseat-status?request_id=one']) {
    const url = 'http://localhost/api/' + path;
    const options = ['case-propose','reseat'].includes(path) ? {method:'POST',body:'{"member":"example"}'} : {};
    const res = await fetch(url,options);
    assert.equal(res.status,202);
    assert.equal((await res.json()).state,'pending');
    assert.deepEqual(JSON.parse(JSON.stringify(sent.at(-1))),{method:options.method || 'GET',url,...(options.body ? {body:JSON.parse(options.body)} : {})});
  }
});

test('browser-only writes use ordinary fetch and native failures never resubmit', async () => {
  const calls = [];
  const fallback = client(null, (...args)=>{calls.push(args); return new Response('{}');});
  const options = {method:'POST',headers:{'Content-Type':'application/json'},body:'{}'};
  await fallback('/api/reseat', options);
  assert.deepEqual(calls,[['/api/reseat',options]]);
  const native = client({postMessage:async()=>{throw new Error();}},()=>assert.fail('duplicate request'));
  await assert.rejects(native('http://localhost/api/reseat',options));
});

test('board refresh respects native rejection without a second unlimited read', async () => {
  const messages = [];
  let reads = 0;
  const sandbox = {
    fetch: () => assert.fail('unexpected browser read'),
    BoardRequest: {fetch: async () => { reads++; throw new Error('unavailable'); }},
    webkit: {messageHandlers: {boardRequest: {}, fleet: {postMessage: value => messages.push(value.type)}}}
  };
  sandbox.window = sandbox;
  const source = readFileSync(new URL('../Sources/FleetApp/Resources/web/fleet.js', import.meta.url), 'utf8');
  runInNewContext(source, sandbox);
  sandbox.Fleet.state.boardUrl = 'http://localhost/api/board';
  sandbox.Fleet.refreshBoard();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(reads, 1);
  assert.deepEqual(messages, []);
});
