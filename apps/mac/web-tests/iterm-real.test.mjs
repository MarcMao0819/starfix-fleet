import {test} from 'node:test';
import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';
import M from '../Sources/FleetApp/Resources/web/member-ops.js';
import S from '../Sources/FleetApp/Resources/web/reseat.js';
import {Fleet} from '../Sources/FleetApp/Resources/web/fleet.js';

test('closure refusals that cannot prove the terminal offer migration in both languages', () => {
  for (const reason of ['unsupported_backend','binding_unknown','ambiguous_terminal']) {
    assert.equal(M.migrate(reason), true, reason);
    assert.match(M.message(reason,'zh'),/[\u3400-\u9fff]/);
    assert.match(M.message(reason,'en'),/^[^\u3400-\u9fff]+$/);
  }
  for (const reason of ['stale_preview','confirmation_required','has_children','closed_roster_pending',
    'no_member','no_operation','terminal_still_open','operation_failed',undefined]) {
    assert.equal(M.migrate(reason), false, String(reason));
  }
  assert.equal(M.message('binding_unknown','zh'),'无法核实终端归属，已保留登记。');
  assert.equal(M.message('ambiguous_terminal','en'),'The terminal is shared and cannot be closed independently.');
});

test('a proven iTerm Claude row switches seats while an unproven one explains migration', () => {
  const proven = S.member({key:'seat', name:'Seat', vendor:'claude', backend:'iterm', seat:'main',
    can_reseat:true, reseat_reason:null});
  assert.deepEqual([proven.can, proven.reason, proven.seat], [true, '', 'main']);
  const ghost = S.member({key:'ghost', name:'Ghost', vendor:'claude', backend:'iterm', seat:null,
    can_reseat:false, reseat_reason:'binding_required'});
  assert.deepEqual([ghost.can, ghost.reason, ghost.seat], [false, 'binding_required', null]);
  assert.equal(Fleet.tr(S.reasons.binding_required,'zh'),'需要先核实会话绑定，可迁入 tmux');
  assert.equal(Fleet.tr(S.reasons.binding_required,'en'),'Verify the session binding or move the session into tmux.');
  assert.deepEqual(S.resultText({state:'done', code:'OK', reason:null, seat:'pro', recovery:'none'}), ['切座成功']);
  assert.deepEqual(S.counts([{state:'done', code:'OK'}]), {ok:1, already:0, skipped:0, failed:0});
  assert.deepEqual(S.confirmLines([proven], 'pro', text => Fleet.tr(text,'en')), ['Seat · Main → Seat 2']);
});

const reply=(status,data)=>new Response(JSON.stringify(data),{status});
test('an identity failure at confirmation stops at the 409 and keeps the migration reason', async()=>{
  const calls=[];
  const controller=M.controller({request:async url=>{calls.push(url);return reply(409,{error:'binding_unknown'});},
    endpoint:(b,p)=>b+'/'+p,id:()=>'job',delay:async()=>{},change:()=>{},refresh:()=>{}});
  await controller.start('a','close',{member:'iterm-ghost',confirmation:'double',preview_id:'earlier'});
  assert.deepEqual(calls,['a/member-close']);
  assert.equal(controller.current.reason,'binding_unknown');
  assert.equal(M.migrate(controller.current.reason),true);
  assert.equal(controller.current.busy,false);
});

test('a proven iTerm member closes after one submit and the original operation id', async()=>{
  const calls=[];
  const controller=M.controller({request:async url=>{calls.push(url);return calls.length===1?reply(202,{request_id:'job'}):
    reply(200,{request_id:'job',action:'close',member:'iterm-target',state:'done',code:'OK',reason:null});},
    endpoint:(b,p)=>b+'/'+p,id:()=>'job',delay:async()=>{},change:()=>{},refresh:()=>{}});
  await controller.start('a','close',{member:'iterm-target',confirmation:'single',preview_id:'ticket'});
  assert.deepEqual(calls,['a/member-close','a/member-operation?request_id=job']);
  assert.deepEqual([controller.current.code, controller.current.reason], ['OK', null]);
});

test('headless pages show the three iTerm pairing screens in both languages',()=>{
  const script=fileURLToPath(new URL('./iterm-real-browser.py',import.meta.url));
  execFileSync('python3',[script],{timeout:90000});
});
