import test from 'node:test';
import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import {readFileSync} from 'node:fs';
import {fileURLToPath} from 'node:url';
import {runInNewContext} from 'node:vm';
import S from '../Sources/FleetApp/Resources/web/reseat.js';
import rules from '../Sources/FleetApp/Resources/web/member-rules.js';
import {Fleet} from '../Sources/FleetApp/Resources/web/fleet.js';

const sample = key => S.member({key, name:key, vendor:'claude', seat:'main', can_reseat:true, reseat_reason:null});
const a = sample('optics'), b = sample('log');
const reply = (data, status = 200) => ({ok:status < 300, status, json:async () => data});
const url = '/local/api/board';
test('seat badges and eligibility use the board contract, including explicit null', () => {
  const row = {key:'optics', vendor:'Claude', can_reseat:true, reseat_reason:null};
  for (const [seat, label] of [['pro','2 号'], ['main','主号'], [null,'待核实']]) {
    const member = S.member({...row, seat});
    assert.equal(S.seatName(member.seat), label);
    assert.equal(member.can, true);
    for (const field of ['seat','can_reseat','reseat_reason']) {
      const legacy = {...row, seat}; delete legacy[field];
      const m = S.member(legacy, {...row, seat:'main'});
      assert.equal(m.can, false); assert.equal(m.reason, 'legacy');
    }
  }
  assert.equal(S.member({...row, vendor:'codex'}), null);
  for (const reason of ['binding_required','unsupported','read_only']) {
    const m = S.member({...row, seat:null, can_reseat:false, reseat_reason:reason});
    assert.equal(m.can, false);
    assert.ok(S.reasons[m.reason]);
  }
  assert.deepEqual(S.roster({members:[{...row, seat:'pro'}]}, [row]), [{...a, seat:'pro'}]);
  assert.deepEqual(S.confirmLines([a,b], 'pro', s => Fleet.tr(s,'en')), ['optics · Main → Seat 2', 'log · Main → Seat 2']);
});

test('iTerm offers migration while a bound tmux member can switch seats', () => {
  const window = {ClaudeSeats:S, MemberRules:rules, BoardRequest:{fetch:async () => assert.fail('unexpected fetch')}};
  const view = new URL('../Sources/FleetApp/Resources/web/reseat-view.js', import.meta.url);
  runInNewContext(readFileSync(view, 'utf8'), {window});
  const doc = {createElement(tag) {
    return {tag, ownerDocument:doc, children:[], append(child) { this.children.push(child); },
      replaceChildren() { this.children = []; }};
  }};
  const members = [
    {key:'iterm', vendor:'claude', backend:'iterm', seat:'main', can_reseat:false, reseat_reason:'unsupported_backend'},
    {key:'tmux', vendor:'claude', backend:'tmux', seat:'main', can_reseat:true, reseat_reason:null},
  ];
  for (const [lang, hint, migrate, switchSeat] of [
    ['zh', '暂不支持，先迁入 tmux', '迁入 tmux', '切到 2 号'],
    ['en', 'Not supported yet. Move into tmux first.', 'Move into tmux', 'Switch to Seat 2'],
  ]) {
    const host = doc.createElement('section'), messages = [];
    const state = {lang, boardUrl:url, board:{members}, members};
    const ui = window.ReseatView.connect({state, tr:Fleet.tr, postNative:m => messages.push(m.type)}, host);
    ui.member('iterm');
    const controls = host.children[0].children;
    assert.equal(controls.find(el => el.textContent === switchSeat).disabled, true);
    assert.equal(controls.find(el => el.className === 'seat-reason').textContent, hint);
    controls.find(el => el.tag === 'button' && el.textContent === migrate).onclick();
    assert.deepEqual(messages, ['importFleet']);
    const result = S.resultText({state:'done', code:'UNSUPPORTED', reason:'unsupported_backend'});
    assert.equal(Fleet.tr(result[1], lang), hint);
    ui.member('tmux');
    const buttons = host.children[0].children.filter(el => el.tag === 'button');
    assert.deepEqual(buttons.map(el => [el.textContent, el.disabled]), [[switchSeat, false]]);
  }
});

test('every contract code, reason, recovery and request error has localized safe copy', () => {
  const expected = {
    OK:[], ALREADY:[], SKIP_BIG:[],
    SKIP_BUSY:['background_task','turn_busy','draft','interactive','not_foreground','operation_in_progress','state_unknown'],
    NOT_FOUND:['member_missing'], UNSUPPORTED:['binding_required','unsupported_backend','not_claude'],
    FAILED:['pro_unavailable','binding_changed','startup_failed','verification_failed','recovery_failed'],
  };
  for (const [code, reasons] of Object.entries(expected)) {
    for (const reason of reasons.length ? reasons : [null]) {
      const words = S.resultText({state:'done', code, reason});
      assert.equal(words.length, reason ? 2 : 1);
      for (const word of words) assert.match(Fleet.tr(word,'zh'), /[\u4e00-\u9fff]/);
    }
  }
  for (const word of [...Object.values(S.codes), ...Object.values(S.reasons), ...Object.values(S.recoveries), ...Object.values(S.errors)]) {
    assert.match(Fleet.tr(word,'en'), /[a-z]/i);
    assert.doesNotMatch(Fleet.tr(word,'en'), /[\u4e00-\u9fff]/);
  }
  assert.deepEqual(S.resultText({state:'done', code:'FAILED', reason:'unexpected detail', recovery:'restored_original'}), ['切座失败','已退回原座']);
  assert.deepEqual(S.resultText({state:'done', code:'FAILED', reason:'recovery_failed', recovery:'unverified'}), ['切座失败','未能恢复原座','待核实']);
});

function setup(responses) {
  const requests = [], refreshed = [], snapshots = [];
  const maxRequests = responses.length;
  const controller = S.controller({endpoint:rules.endpoint, id:()=>'operation-' + requests.length,
    refresh:url => refreshed.push(url), change:() => snapshots.push(structuredClone(controller.current)),
    delay: async ms => { assert.ok(ms >= 1000 && ms <= 2000); assert.ok(requests.length < maxRequests); },
    fetcher:async (path, options) => {
      requests.push([path, options]);
      const next = responses.shift();
      if (!next) throw assert.fail('unexpected fetch');
      if (next instanceof Error) throw next;
      return next;
    }});
  return {controller, requests, refreshed, snapshots};
}
test('batch de-duplicates, polls to done, counts in request order, blocks double submission and retries only a new selection', async () => {
  const done = (member, code) => ({member, state:'done', code});
  const results = [done(b.key,'SKIP_BUSY'),done(a.key,'OK')];
  const {controller, requests, refreshed, snapshots} = setup([
    reply({state:'running', request_id:'operation-0', results:[done(a.key,'OK'), {member:b.key,state:'pending'}]},202),
    reply({state:'done', request_id:'operation-0', results}),
    reply({state:'done', request_id:'operation-2', results:[done(b.key,'ALREADY')]},202),
  ]);
  const first = controller.start(url,[a,b,a], 'pro');
  await controller.start(url,[a], 'pro');
  await first;
  assert.equal(snapshots.some(op => op.busy && S.counts(op.results).ok === 1), true);
  assert.deepEqual(controller.current.results.map(r => r.member), [a.key,b.key]);
  assert.deepEqual(S.counts(controller.current.results), {ok:1,already:0,skipped:1,failed:0});
  await controller.start(url,[b], 'main');
  assert.deepEqual(requests.map(([path]) => path), ['/local/api/reseat','/local/api/reseat-status?request_id=operation-0','/local/api/reseat']);
  assert.deepEqual(requests.filter(([,opt]) => opt.method === 'POST').map(([,opt]) => JSON.parse(opt.body)), [
    {request_id:'operation-0', members:[a.key,b.key], seat:'pro'}, {request_id:'operation-2',members:[b.key], seat:'main'}]);
  assert.deepEqual(S.counts([...controller.current.results,done(a.key,'FAILED')]), {ok:0,already:1,skipped:0,failed:1});
  assert.deepEqual(refreshed,[url,url,url]);
});
test('lost submit response and failed poll keep querying the original ID', async () => {
  const {controller, requests} = setup([new Error('timeout'), reply({},503),
    reply({state:'done',request_id:'operation-0',results:[{member:a.key,state:'done',code:'ALREADY'}]})]);
  await controller.start(url,[a],'main');
  assert.equal(requests.filter(([,opt]) => opt.method === 'POST').length, 1);
  assert.deepEqual(requests.slice(1).map(([path])=>path),Array(2).fill('/local/api/reseat-status?request_id=operation-0'));
  assert.equal(controller.current.busy,false);
});
test('a window without the board owner token is told which window can switch seats', async () => {
  const {controller} = setup([reply({error:'not_board_owner'}, 403)]);
  await controller.start(url,[a],'pro');
  assert.equal(controller.current.busy,false);
  assert.equal(controller.current.notice,'请在起看板的那个窗口操作。');
  assert.equal(Fleet.tr(controller.current.notice,'en'),'Use the window that started the board.');
});
for (const status of [400,403,404,409,413]) {
  test('status ' + status + ' ends the operation with guidance', async () => {
    const {controller, refreshed} = setup([...(status === 404 ? [new Error('timeout')] : []),reply({},status)]);
    await controller.start(url,[a],'pro');
    assert.equal(controller.current.busy,false);
    assert.equal(controller.current.notice,S.errors[status]);
    assert.deepEqual(refreshed,status === 404 ? [url] : []);
  });
}

for (const [failure, response] of [
  ['offline', new Error('offline')], ['server error', reply({}, 503)],
  ['non-JSON', {ok:true, json:async () => { throw new SyntaxError(); }}],
  ['wrong request', reply({request_id:'another', state:'running', results:[]})],
]) {
  test('five consecutive invalid status reads stop polling: ' + failure, async () => {
    const accepted = reply({request_id:'operation-0', state:'running', results:[{member:a.key, state:'running'}]}, 202);
    const {controller, requests, refreshed} = setup([accepted, ...Array(5).fill(response)]);
    await controller.start(url,[a],'main');
    assert.equal(requests.length, 6);
    assert.equal(controller.current.busy, false);
    assert.equal(controller.current.notice, S.errors[404]);
    assert.deepEqual(refreshed,[url]);
  });
}

test('valid progress resets consecutive failures without resubmitting', async () => {
  const running = reply({request_id:'operation-0', state:'running', results:[{member:a.key,state:'pending'}]});
  const errors = Array(4).fill(reply({}, 503));
  const done = reply({request_id:'operation-0', state:'done', results:[{member:a.key,state:'done',code:'OK'}]});
  const {controller,requests} = setup([running, ...errors, running, ...errors, done]);
  await controller.start(url,[a],'pro');
  assert.equal(requests.length, 11);
  assert.equal(requests.filter(([,options]) => options.method === 'POST').length, 1);
  assert.equal(controller.current.results[0].code, 'OK');
  assert.equal(controller.current.notice, '');
});

test('switching boards aborts an in-flight read and ignores a late completion', async () => {
  const next = '/next/api/board', refreshed = [];
  let oldSignal, finishRead, signalRead;
  const reading = new Promise(resolve => { signalRead = resolve; });
  const controller = S.controller({endpoint:rules.endpoint, change:()=>{}, refresh:board => refreshed.push(board),
    id:()=>'operation', delay:async()=>{}, fetcher:async (path, options) => {
      if (path.includes('reseat-status')) {
        oldSignal = options.signal;
        signalRead();
        return new Promise(resolve => { finishRead = resolve; });
      }
      const isNew = path.startsWith('/next/');
      return reply({request_id:'operation', state:isNew ? 'done' : 'running',
        results:[{member:a.key, state:isNew ? 'done' : 'pending', code:isNew ? 'ALREADY' : null}]}, 202);
    }});
  const previous = controller.start(url,[a],'pro','member');
  await reading;
  controller.switchBoard(next);
  assert.equal(oldSignal.aborted, true);
  await controller.start(next,[a],'main','quota');
  finishRead(reply({},404));
  await previous;
  assert.deepEqual(refreshed,[next]);
  assert.equal(controller.current.source, 'quota');
  assert.equal(controller.current.notice, '');
  assert.equal(controller.current.busy, false);
});

test('ReseatView marks explicit pending data attributes for unverified seats only, not ordinary verified seats', () => {
  const window = {ClaudeSeats:S, MemberRules:rules, BoardRequest:{fetch:async () => assert.fail('unexpected fetch')}};
  const view = new URL('../Sources/FleetApp/Resources/web/reseat-view.js', import.meta.url);
  runInNewContext(readFileSync(view, 'utf8'), {window});
  const doc = {createElement(tag) {
    return {tag, ownerDocument:doc, children:[], dataset:{}, attrs:{},
      setAttribute(k, v) { this.attrs[k] = v; },
      append(child) { this.children.push(child); },
      replaceChildren() { this.children = []; }};
  }};
  const members = [
    {key:'verified', vendor:'claude', backend:'tmux', seat:'main', can_reseat:true, reseat_reason:null},
    {key:'unverified', vendor:'claude', backend:'tmux', seat:null, can_reseat:true, reseat_reason:null},
    {key:'codex', vendor:'codex', backend:'tmux'},
  ];
  const host = doc.createElement('section');
  const state = {lang:'zh', boardUrl:url, board:{members}, members};
  const ui = window.ReseatView.connect({state, tr:Fleet.tr, postNative() {}}, host);
  ui.member('verified');
  assert.equal(host.hidden, false);
  assert.equal(host.dataset.seatPending, undefined);
  assert.equal(host.dataset.seatUnverified, undefined);
  assert.equal(host.dataset.seatResultId, undefined);
  ui.member('unverified');
  assert.equal(host.hidden, false);
  assert.equal(host.dataset.seatPending, '1');
  assert.equal(host.dataset.seatUnverified, '1');
  ui.member('codex');
  assert.equal(host.hidden, true);
  assert.equal(host.dataset.seatPending, undefined);
  assert.equal(host.dataset.seatUnverified, undefined);
});

test('main-window info drawer orange dot tracks pending Claude seat notices in zh and en', () => {
  const script = fileURLToPath(new URL('./seat-dot-browser.py', import.meta.url));
  execFileSync('python3', [script], {timeout: 120000, stdio: 'inherit'}); // 非端口：毫秒
});
