import {webcrypto} from 'node:crypto';
import {readFileSync} from 'node:fs';
import {runInNewContext} from 'node:vm';
import {Doc} from './fake-dom.mjs';

const web = new URL('../Sources/FleetApp/Resources/web/', import.meta.url);
const fixture = name => JSON.parse(readFileSync(new URL('fixtures/peer-chat-' + name + '.json', import.meta.url)));
const flush = () => new Promise(resolve => setImmediate(resolve));
export async function mountChat(lang = 'zh') {
  const document = new Doc();
  const group = document.createElement('section'), pane = document.createElement('section');
  const peers = fixture('peers'), log = fixture('log');
  const timers = new Map(), requests = [], sent = [];
  const F = {state:{lang, boardUrl:'/api/board', members:[{key:'local', name:'Local', role:'crew'}]},
    bindEnterToSend() {}, postNative(msg) { sent.push({...msg}); return true; }};
  const win = {Fleet:F, BoardRequest:{async fetch(path) {
    requests.push(path);
    const url = new URL(path, 'https://fixture.invalid');
    const data = url.pathname.endsWith('/peers') ? peers : {...log, peer:url.searchParams.get('peer'),
      messages:log.messages.filter(row => row.rev > Number(url.searchParams.get('since')))};
    return {ok:true, json:async () => structuredClone(data)};
  }}, MemberRules:{endpoint:(board, path) => board.slice(0,-5) + path}};
  const ctx = {window:win, document, crypto:webcrypto, TextEncoder, URLSearchParams, AbortController,
    setTimeout, clearTimeout, setInterval(fn, ms) { timers.set(ms, fn); return ms; }, clearInterval(ms) { timers.delete(ms); }};
  for (const file of ['remote-peer.js','peer-chat.js']) runInNewContext(readFileSync(new URL(file, web), 'utf8'), ctx);
  const chat = win.FleetPeerChat.connect({group, pane, enter() {}, leave() {}, rosterChanged() {}});
  await flush();
  const open = async (id = log.peer) => { F.openPeerChat(id); await flush(); };
  async function poll(ms) { await timers.get(ms)(); await flush(); }
  const input = text => {
    const node = pane.querySelector('textarea');
    node.value = text;
    node.listeners.input.forEach(fn => fn());
    return node;
  };
  return {F, win, chat, document, group, pane, peers, log, requests, sent, timers, open, input, poll};
}
