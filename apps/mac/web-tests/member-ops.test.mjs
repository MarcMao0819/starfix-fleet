import {test} from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {execFileSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';
import M from '../Sources/FleetApp/Resources/web/member-ops.js';

const parents = ['captain','deputy','secretary','crew'].map(role => ({role,key:role,name:'Sample'}));
const options = {roles:['captain','deputy','crew'],parents,vendors:[
  {id:'a',models:[{id:'default',efforts:[]},{id:'m',efforts:['high']}]},{id:'b',models:[]}]};
test('roles filter parent keys and preserve an eligible selection', () => {
  for (const [role,keys] of [['captain',[]],['deputy',['captain']],['crew',['captain','deputy','secretary']]]) {
    assert.deepEqual(M.parents(options,role).map(m=>m.key),keys);
    for (const parent of parents) assert.equal(M.defaultParent(options,role,parent.key),keys.includes(parent.key)?parent.key:'');
  }
});
test('create projects only supported fields and validates dependent options', () => {
  const form = {name:' Example ',role:'crew',captain:'deputy',vendor:'a',model:'m',effort:'high',cwd:'/sample',command:'ignored'};
  assert.deepEqual(M.createBody(options,form),{name:'Example',role:'crew',captain:'deputy',vendor:'a',model:'m',effort:'high',cwd:'/sample'});
  assert.throws(()=>M.createBody(options,{...form,vendor:'b'}),/invalid_model/);
  assert.throws(()=>M.createBody(options,{...form,model:''}),/invalid_effort/);
  assert.throws(()=>M.createBody(options,{...form,role:'deputy',captain:''}),/invalid_parent/);
  assert.throws(()=>M.createBody(options,{...form,captain:''}),/invalid_parent/);
  assert.deepEqual(M.createBody(options,{name:'Sample',role:'captain',vendor:'b'}),{name:'Sample',role:'captain',vendor:'b'});
});
test('OpenCode sends the selected profile and validates its fixed model', () => {
  const form = {name:'Sample',role:'captain',vendor:'opencode',profile:'claude-api-1'};
  const opts = {...options,vendors:[{id:'opencode',models:[{id:'default',efforts:[]}],
    profiles:[{id:'claude-api-1',model:'anthropic/claude-opus-5-5'}]}]};
  assert.deepEqual(M.createBody(opts,form),form);
  assert.throws(()=>M.createBody(opts,{...form,model:'other/model'}),/invalid_model/);
  assert.throws(()=>M.createBody(opts,{...form,profile:'unknown'}),/invalid_field/);
});
test('claude seat option defaults to default_seat, validates allowed seats, and is omitted for other vendors', () => {
  const seated = {
    roles: ['captain', 'deputy', 'crew'],
    parents,
    vendors: [
      { id: 'claude', seats: ['main', 'pro'], default_seat: 'pro', models: [{ id: 'default', efforts: [] }] },
      { id: 'codex', models: [{ id: 'default', efforts: [] }] },
    ],
  };
  assert.equal(M.seatName('main', 'zh'), '主号');
  assert.equal(M.seatName('pro', 'zh'), '2 号');
  assert.equal(M.seatName('main', 'en'), 'Main');
  assert.equal(M.seatName('pro', 'en'), 'Seat 2');
  assert.deepEqual(M.createBody(seated, { name: 'Alpha', role: 'captain', vendor: 'claude' }), {
    name: 'Alpha', role: 'captain', vendor: 'claude', seat: 'pro',
  });
  assert.deepEqual(M.createBody(seated, { name: 'Beta', role: 'captain', vendor: 'claude', seat: 'main' }), {
    name: 'Beta', role: 'captain', vendor: 'claude', seat: 'main',
  });
  assert.throws(() => M.createBody(seated, { name: 'Gamma', role: 'captain', vendor: 'claude', seat: 'third' }), err => err.message === 'invalid_field' && err.field === 'seat');
  const codexBody = M.createBody(seated, { name: 'Delta', role: 'captain', vendor: 'codex' });
  assert.equal('seat' in codexBody, false);
  assert.throws(() => M.createBody(seated, { name: 'Delta', role: 'captain', vendor: 'codex', seat: 'pro' }), err => err.message === 'invalid_field' && err.field === 'seat');
});
test('authoritative preview controls the level and warning', () => {
  for (const role of options.roles) for (const live of ['idle','draft','unknown','busy','closed']) {
    const warning=['draft','unknown','busy'].includes(live);
    const preview={role,live,confirmation:role==='crew'?'single':'double'};
    assert.equal(M.level(preview),role==='crew'&&!warning?'single':'double');
    assert.equal(M.warn(preview),warning);
  }
});
test('reasons have distinct safe localized instructions', () => {
  const known = 'invalid_field invalid_parent invalid_model invalid_effort invalid_cwd read_only not_board_owner no_member no_operation confirmation_required stale_preview has_children binding_unknown ambiguous_terminal unsupported_backend closed_roster_pending register_failed launch_failed ready_failed terminal_exited trust_required welcome_failed finish_failed'.split(' ');
  const seenZh = new Set();
  const seenEn = new Set();
  for(const reason of known){
    const zh = M.message(reason,'zh');
    const en = M.message(reason,'en');
    assert.match(zh,/[\u3400-\u9fff]/);
    assert.match(en,/^[^\u3400-\u9fff]+$/);
    assert.notEqual(en,M.message('/private/raw','en'));
    assert.notEqual(zh,M.message('/private/raw','zh'));
    seenZh.add(zh);
    seenEn.add(en);
  }
  assert.equal(seenZh.size, known.length);
  assert.equal(seenEn.size, known.length);
  assert.match(M.message('no_operation','en'),/roster.*terminal/i);
});
const reply=(status,data)=>new Response(JSON.stringify(data),{status});
function rig(sequence,limits={}) {
  const calls=[],changed=[],refreshed=[];
  const controller=M.controller({request:async(url,opts)=>{calls.push([url,opts]);return sequence(calls.length,url,opts);},
    endpoint:(b,p)=>b+'/'+p,id:()=>'job',delay:async()=>{},change:s=>changed.push({...s}),refresh:b=>refreshed.push(b),...limits});
  return {calls,changed,refreshed,controller};
}
test('validation uses field-specific localized wording without native 姓名 copy and records server field on 4xx', async () => {
  assert.doesNotMatch(M.message('invalid_field', 'zh'), /姓名/);
  assert.match(M.message('invalid_field', 'zh', 'name'), /成员名/);
  assert.doesNotMatch(M.message('invalid_field', 'zh', 'name'), /角色|厂商|姓名/);
  assert.match(M.message('name_empty', 'zh', 'name'), /成员名/);
  assert.match(M.message('name_empty', 'en', 'name'), /member name/i);
  const bad = M.validateCreate(options, { name: '   ', role: 'crew', captain: '', vendor: 'a' });
  assert.equal(bad.body, null);
  assert.deepEqual(bad.errors.map(e => [e.field, e.code, e.detail || null]), [
    ['name', 'invalid_field', 'name_empty'],
    ['captain', 'invalid_parent', null],
  ]);
  const { controller } = rig(() => reply(400, { error: 'invalid_cwd', field: 'cwd' }));
  await controller.start('a', 'create', { name: 'Example', role: 'captain', vendor: 'a', cwd: '/missing' });
  assert.equal(controller.current.reason, 'invalid_cwd');
  assert.equal(controller.current.field, 'cwd');
  assert.equal(controller.current.submitRejected, true);
  assert.equal(M.isFormError(controller.current), true);
  const topOnly = rig(() => reply(400, { error: 'invalid_field' }));
  await topOnly.controller.start('a', 'create', { name: 'Example', role: 'captain', vendor: 'a' });
  assert.equal(topOnly.controller.current.field, null);
  assert.equal(M.isFormError(topOnly.controller.current), true);
});
test('a window without the board owner token is told which window can act; other refusals keep their copy', async () => {
  assert.equal(M.message('not_board_owner','zh'), '请在起看板的那个窗口操作。');
  assert.equal(M.message('not_board_owner','en'), 'Use the window that started the board.');
  for (const [action, fields] of [['create', {name:'Sample', role:'captain', vendor:'a'}], ['close', {member:'sample'}]]) {
    const {controller} = rig(() => reply(403, {error:'not_board_owner'}));
    await controller.start('a', action, fields);
    assert.equal(controller.current.reason, 'not_board_owner');
    assert.equal(M.isFormError(controller.current), false);
  }
  const {controller} = rig(() => reply(403, {error:'read_only'}));
  await controller.start('a', 'create', {name:'Sample', role:'captain', vendor:'a'});
  assert.equal(controller.current.reason, 'read_only');
});
test('name validation enforces 1-40 chars, alnum/CJK, printable rules and duplicate_name maps to name', async () => {
  assert.equal(M.maxNameLength, 40);
  assert.equal(M.validateName('  ' + '字'.repeat(40) + '  '), null);
  assert.equal(M.validateName('a'.repeat(41)), 'name_too_long');
  assert.equal(M.validateName('!!!@@@###'), 'name_no_alnum');
  assert.equal(M.validateName('A\nB'), 'name_unprintable');
  assert.equal(M.validateName('A\u0007B'), 'name_unprintable');
  assert.equal(M.validateName('测试Codex-1'), null);
  assert.throws(() => M.createBody(options, { name: 'a'.repeat(41), role: 'captain', vendor: 'a' }),
    err => err.message === 'invalid_field' && err.field === 'name' && err.detail === 'name_too_long');
  assert.throws(() => M.createBody(options, { name: '!!!@@@', role: 'captain', vendor: 'a' }),
    err => err.message === 'invalid_field' && err.field === 'name' && err.detail === 'name_no_alnum');
  assert.throws(() => M.createBody(options, { name: 'A\nB', role: 'captain', vendor: 'a' }),
    err => err.message === 'invalid_field' && err.field === 'name' && err.detail === 'name_unprintable');
  assert.match(M.message('duplicate_name', 'zh', 'name'), /同名/);
  assert.match(M.message('duplicate_name', 'en', 'name'), /already exists/i);
  const { controller } = rig(() => reply(409, { error: 'duplicate_name', field: 'name' }));
  await controller.start('a', 'create', { name: 'Sample', role: 'captain', vendor: 'a' });
  assert.equal(controller.current.reason, 'duplicate_name');
  assert.equal(controller.current.field, 'name');
  assert.equal(M.isFormError(controller.current), true);
});
test('MiniMax name validation reserves the suffix in Unicode code points', () => {
  const catalog = {...options, vendors:[{id:'minimax', models:[]}, {id:'codex', models:[]}]};
  const form = {role:'captain', vendor:'minimax'};
  const limit = '𠮷'.repeat(31);
  const code = 'name_too_long_minimax';
  assert.equal(M.createBody(catalog, {...form, name:' ' + limit + ' '}).name, limit);
  assert.deepEqual(M.validateCreate(catalog, {...form, name:limit + 'A'}).errors,
    [{field:'name', code:'invalid_field', detail:code}]);
  assert.equal(M.message(code, 'zh'), 'MiniMax 成员会自动在名字后加「（MiniMax）」，名字最多 31 个字。');
  assert.equal(M.message(code, 'en'), 'MiniMax members automatically get the suffix “（MiniMax）”. Use at most 31 characters.');
  for (const marker of ['minimax','MiniMax','MINIMAX']) {
    const name = '𠮷'.repeat(30) + marker + 'xyz';
    assert.equal(M.validateName(name, 'minimax'), null);
    assert.equal(M.validateName(name + '字', 'minimax'), 'name_too_long');
  }
  assert.equal(M.validateName('𠮷'.repeat(40), 'codex'), null);
  assert.equal(M.validateName('𠮷'.repeat(41), 'codex'), 'name_too_long');
});
test('default_model metadata leaves the submitted MiniMax model and effort unchanged', () => {
  const model = 'minimax-cn-coding-plan/MiniMax-M4';
  const catalog = {...options, vendors:[{id:'minimax', default_model:model,
    models:[{id:'default', efforts:[]}, {id:model, efforts:[]}]}]};
  const form = {name:'Member', role:'captain', vendor:'minimax'};
  for (const choice of ['', 'default', model]) {
    const expected = choice === model ? {...form, model} : form;
    assert.deepEqual(M.createBody(catalog, {...form, model:choice, effort:''}), expected);
  }
});
test('vendor display names match contract and path splitter preserves full path for middle truncation', () => {
  for (const [id, label] of [
    ['claude', 'Claude'], ['codex', 'Codex'], ['glm', 'GLM'], ['minimax', 'MiniMax'],
    ['cursor-agent', 'Cursor'], ['agy', 'agy'], ['opencode', 'OpenCode'], ['custom-cli', 'custom-cli'],
  ]) {
    assert.equal(M.vendorName(id), label);
  }
  const longPath = '/var/tmp/starfix/workspaces/team-alpha/nested-workspace/project-beta';
  const [head, tail] = M.splitPath(longPath);
  assert.equal(head + tail, longPath);
  assert.equal(tail, '/project-beta');
  const hugeTail = '/root/' + 'segment-'.repeat(6) + 'end';
  const [h2, t2] = M.splitPath(hugeTail);
  assert.equal(h2 + t2, hugeTail);
  assert.ok(t2.length <= 22 && h2.length > 0);
  assert.deepEqual(M.splitPath(''), ['', '']);
});
test('motion durations stay in 150-250ms normally, collapse to 0 under reduced motion, and steps advance monotonically', () => {
  for (const kind of ['dialogIn', 'dialogOut', 'row', 'error', 'step']) {
    const normal = M.motionDuration(kind, false);
    assert.ok(normal >= 150 && normal <= 250, `${kind} normal=${normal}`);
    assert.equal(M.motionDuration(kind, true), 0, `${kind} reduced`);
  }
  const pcts = ['register', 'launch', 'ready', 'welcome', 'finish'].map(s => M.stepProgress('create', s).pct);
  assert.deepEqual(pcts, [20, 40, 60, 80, 100]);
  assert.deepEqual(['verify_terminal', 'stop', 'remove'].map(s => M.stepProgress('close', s).pct), [33, 67, 100]);
});
test('iTerm closure refusal explains migration in both languages and stops at the 422',async()=>{
  const {controller,calls}=rig(()=>reply(422,{error:'unsupported_backend',code:'UNSUPPORTED'}));
  await controller.start('a','close',{member:'iterm-sample',confirmation:'single',preview_id:'previous'});
  assert.equal(calls.length,1);
  assert.equal(controller.current.reason,'unsupported_backend');
  assert.equal(M.message(controller.current.reason,'zh'),'暂不支持，先迁入 tmux');
  assert.equal(M.message(controller.current.reason,'en'),'Not supported yet. Move into tmux first.');
});
test('a tmux member still closes with one submit and the original operation id',async()=>{
  const {controller,calls}=rig(n=>n===1?reply(202,{request_id:'job'}):
    reply(200,{request_id:'job',action:'close',member:'tmux-sample',state:'done',code:'OK'}));
  await controller.start('a','close',{member:'tmux-sample',confirmation:'single',preview_id:'preview'});
  assert.deepEqual(calls.map(([url])=>url),['a/member-close','a/member-operation?request_id=job']);
  assert.equal(controller.current.code,'OK');
});
test('lost submit queries original id once per poll, late second click cannot post',async()=>{
  const {controller,calls,refreshed}=rig(n=>{if(n===1)throw Error();return reply(200,{request_id:'job',action:'create',state:'done',code:'OK',member:'sample'});});
  await Promise.all([controller.start('a','create',{name:'example'}),controller.start('a','create',{})]);
  assert.deepEqual(calls.map(c=>c[0]),['a/member-create','a/member-operation?request_id=job']);
  assert.deepEqual(refreshed,['a']);assert.equal(controller.current.code,'OK');
});
test('missing, repeated failures and endless running are bounded without reposting',async()=>{
  for(const [status,reason,reads] of [[404,'no_operation',1],[503,'no_operation',3],[200,'no_operation',4]]){
    const {controller,calls}=rig(n=>n===1?reply(202,{}):reply(status,{action:'close',request_id:'job',member:'sample',state:'running'}),{maxReads:4,maxFailures:3});
    await controller.start('a','close',{member:'sample'});
    assert.equal(controller.current.reason,reason);
    assert.equal(calls.length,reads+1);
    assert.equal(calls.filter(c=>c[1].method==='POST').length,1);
  }
});
test('board switch aborts active read and releases the new board', async()=>{
  let signal;
  const {controller,refreshed}=rig(async(n,url,opts)=>{
    if(n===1){signal=opts.signal;await new Promise(resolve=>signal.addEventListener('abort',resolve));}
    return reply(404,{error:'no_operation'});
  });
  const old=controller.start('a','create',{}); controller.switchBoard('b');
  assert.equal(signal.aborted,true);
  await controller.start('b','create',{});await old;
  assert.equal(controller.current.board,'b');assert.ok(!refreshed.includes('a'));
});
test('sidebar confirms names, cancels without writes and closes children individually in both languages',()=>{
  const script=fileURLToPath(new URL('./member-ops-browser.py',import.meta.url));
  execFileSync('python3',[script],{timeout:90000});
});
test('member web resources contain no private proof fields',()=>{
  for(const file of ['member-ops.js','member-ops-view.js']){
    const s=readFileSync(new URL('../Sources/FleetApp/Resources/web/'+file,import.meta.url),'utf8');
    assert.doesNotMatch(s,/owner_token|x-starfix-owner/i);
  }
});
