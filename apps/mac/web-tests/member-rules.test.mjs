import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import test from 'node:test';
import {readFileSync} from 'node:fs';
import {fileURLToPath} from 'node:url';
import {runInNewContext} from 'node:vm';
import rules from '../Sources/FleetApp/Resources/web/member-rules.js';
import {Fleet, memberGroups, memberView} from '../Sources/FleetApp/Resources/web/fleet.js';

const data = {
  member: 'second',
  layers: [
    {kind:'common', exists:true, lines:96, path:'~/.claude/CLAUDE.md'},
    {kind:'own', exists:true, lines:212, warn:'over-200', path:'$FLEET_HOME/captains/second/CLAUDE.md'},
    {kind:'private', exists:true, count:1, path:'$FLEET_HOME/captains/second/战例集', items:[{name:'example.md', lines:40}]},
    {kind:'shared', exists:false, path:'$FLEET_HOME/shared/公共战例集/INDEX.md'},
  ],
};
const response = (data, status=200) => ({ok:status === 200, status, json:async () => data});

class Element {
  constructor(tag, doc) {
    this.tag = tag;
    this.ownerDocument = doc;
    this.children = [];
    this.events = {};
    this.attrs = {};
    this.textContent = '';
    this.className = '';
    this.classList = {add: word => { this.className += ' ' + word; }};
  }
  append(...els) { for (const el of els) this.appendChild(el); }
  appendChild(el) { this.children.push(el); el.parent = this; }
  replaceChildren() { this.children = []; }
  addEventListener(event, handler) { this.events[event] = handler; }
  setAttribute(key, value) { this.attrs[key] = value; }
  focus() { this.ownerDocument.activeElement = this; }
  showModal() { this.open = true; }
  close() { this.open = false; this.events.close?.(); }
  remove() { this.parent.children = this.parent.children.filter(child => child !== this); }
  all() { return [this, ...this.children.flatMap(el => el.all())]; }
  text() { return this.all().map(el => el.textContent).join(' '); }
  find(tag) { return this.all().find(el => el.tag === tag); }
}

function setup(fetcher, lang='zh') {
  const doc = {createElement(tag) { return new Element(tag, this); }};
  const panel = doc.createElement('details');
  const update = rules.connect(panel, fetcher, Fleet.tr);
  update('second', 'Optics', '/board/api/board', lang);
  panel.open = true;
  return {panel, update, open:() => panel.events.toggle()};
}

for (const lang of ['zh','en']) {
  const en = lang === 'en';
  test(lang + ' renders every rule layer, its metadata, warning and missing state', async () => {
    const ui = setup(async url => {
      assert.equal(url, '/board/api/member-rules?member=second');
      return response(data);
    }, lang);
    await ui.open();
    const sections = ui.panel.all().filter(el => el.tag === 'section');
    assert.deepEqual(sections.map(el => el.find('strong').textContent),
      en ? ['Common rules','Member guide','Private case log','Shared case log'] : ['通用薄层','专属说明','私有战例','公共战例']);
    assert.equal(sections[1].find('p').className, 'rules-warning');
    assert.equal(sections[1].find('p').textContent, en ? 'Over 200 lines — move details into the case log' : '超过 200 行，建议把细节下沉到战例集');
    assert.match(sections[2].text(), en ? /40 lines/ : /40 行/);
    assert.match(sections[3].className, /missing/);
    assert.match(sections[3].text(), en ? /None/ : /没有/);
  });

  for (const [delivery, zh, english] of [
    ['delivered','审核消息已送达书记','secretary received'],
    ['queued','审核消息已排队','request is queued'],
    ['no-secretary','尚未设置书记','No secretary'],
    ['failed','通知书记失败','Delivery to the secretary failed'],
    ['bad-case','战例无效或已移走','Invalid or missing'],
    ['not_board_owner','请在起看板的那个窗口操作。','Use the window that started the board.'],
  ]) {
    test(lang + ' confirms the exact case, prevents duplicate submission and reports ' + delivery, async () => {
      let finish, posts = 0;
      const ui = setup(async (url, options) => {
        if (options.method !== 'POST') return response(data);
        assert.equal(url, '/board/api/case-propose');
        assert.deepEqual(JSON.parse(options.body), {member:'second',case:'example.md'});
        posts++;
        return new Promise(resolve => { finish = resolve; });
      }, lang);
      await ui.open();
      const trigger = ui.panel.find('button');
      assert.equal(trigger.textContent, en ? 'Submit for review' : '提报书记审核');
      trigger.onclick();
      let box = ui.panel.find('dialog');
      assert.ok(box.open);
      assert.match(box.text(), /\$FLEET_HOME\/shared\/公共战例集\/候选\//);
      assert.equal(box.find('blockquote').textContent, en
        ? '[Case submission] Optics (second) submitted “example.md”. The candidate is at <candidate path>. Please review it and add it to the shared case log INDEX if approved.'
        : '【战例提报】Optics（second）提报《example.md》，候选在 <候选路径>，请审核；通过请归入公共战例集 INDEX。');
      box.find('button').onclick();
      assert.equal(posts, 0);
      trigger.onclick();
      box = ui.panel.find('dialog');
      const confirm = box.all().filter(el => el.tag === 'button').at(-1);
      const done = confirm.onclick();
      await confirm.onclick();
      trigger.onclick();
      assert.equal(posts, 1);
      assert.ok(trigger.disabled);
      assert.ok(!ui.panel.find('dialog'));
      finish(delivery === 'bad-case' ? response({error:delivery},400)
        : delivery === 'not_board_owner' ? response({error:delivery},403) : response({delivery}));
      await done;
      assert.ok(!ui.panel.find('button').disabled);
      assert.ok(ui.panel.text().includes(en ? english : zh));
    });
  }

  test(lang + ' shows one line for missing member, missing endpoint and network failure', async () => {
    for (const [fetcher, missing] of [
      [async () => response({error:'no-member'},404), true],
      [async () => response({},404), false],
      [async () => { throw Error('offline'); }, false],
    ]) {
      const ui = setup(fetcher, lang);
      await ui.open();
      assert.equal(ui.panel.all().filter(el => el.attrs.role === 'status').length, 1);
      assert.equal(ui.panel.find('p').textContent, missing ? (en ? 'This member is not on the roster.' : '清单里没有这个人') :
        (en ? 'Member rules are currently unavailable.' : '暂时读不到分层规矩。'));
    }
  });
}

test('a stale lookup cannot replace the next member', async () => {
  let finish;
  const ui = setup(async url => url.includes('second') ? new Promise(resolve => { finish = resolve; }) : response({error:'no-member'},404));
  const old = ui.open();
  ui.update('other','Other','/board/api/board','en');
  finish(response(data));
  await old;
  assert.equal(ui.panel.find('p').textContent, 'This member is not on the roster.');
});

test('old two-level rosters retain their fallback and ordering, new orphan branches keep their children', () => {
  const member = (key,role,captain) => ({key,name:key,role,captain});
  const roster = [member('lead','captain'),member('one','crew','lead'),member('lost','crew','missing')];
  roster[0].main = true;
  const group = () => memberGroups(memberView({},roster));
  assert.deepEqual(group().cells.map(c => [c.lead.key,c.crew.map(n => n.key)]), [['lead',['one','lost']]]);
  roster.push(member('second','deputy','lead'),member('two','crew','second'),member('orphan','deputy','gone'),member('three','crew','orphan'));
  const tree = group();
  assert.deepEqual(tree.cells.map(c => c.lead.key), ['lead']);
  assert.deepEqual(tree.cells[0].crew.map(n => n.key), ['one','second']);
  assert.deepEqual(tree.unassigned.crew.map(n => n.key).sort(), ['lost','orphan']);
  assert.deepEqual(tree.deputies.get('orphan').crew.map(n => n.key), ['three']);
  assert.deepEqual(tree.deputies.get('second').crew.map(n => n.key), ['two']);
});

test('docked members respect both collapsible ancestors', () => {
  const window = {};
  runInNewContext(readFileSync(new URL('../Sources/FleetApp/Resources/web/sidebar-members.js',import.meta.url),'utf8'), {window});
  const group = (parent, open) => ({dataset:{},parentElement:{closest:()=>parent},classList:{contains:()=>open},querySelector:()=>null});
  for (const outer of [true,false]) for (const inner of [true,false]) {
    const deputy = group(group(null,outer),inner);
    const row = lead => ({dataset:{key:'member'},classList:{contains:word=>word==='lead'&&lead},closest:()=>deputy,querySelector:()=>null});
    const rows = window.SidebarMembers.snapshot({querySelectorAll:()=>[row(true),row(false)]});
    assert.equal(rows[0].visible,outer);
    assert.equal(rows[1].visible,outer&&inner);
  }
});

const reviewRoster = [
  ['lead','captain'], ['dep','deputy','lead'], ['worker','crew','dep'],
  ['other','captain'], ['b','crew','other'], ['orphan','deputy','missing'], ['lost','crew','orphan'],
].map(([key,role,captain]) => ({key,name:key,role,captain,main:key==='lead'}));

test('captain and unassigned groups report blocked and asking descendants in either roster order', () => {
  for (const roster of [reviewRoster, [...reviewRoster].reverse()]) {
    const board = {crew:[{role:'worker',status:'卡住'},{role:'lost',status:'卡住'}]};
    let tree = memberGroups(memberView(board,roster));
    assert.equal(tree.cells.find(c=>c.lead.key==='lead').need,'blocked');
    assert.equal(tree.unassigned.need,'blocked');
    board.questions = ['worker','lost'].map(key=>({source:'terminal',asker_key:key,unanswered:true,question:'Continue?'}));
    tree = memberGroups(memberView(board,roster));
    assert.equal(tree.cells.find(c=>c.lead.key==='lead').need,'asking');
    assert.equal(tree.cells.find(c=>c.lead.key==='lead').lead.state,'asking');
    assert.equal(tree.unassigned.need,'asking');
  }
});

test('usage on a grandchild ranks its captain above a more frequently used direct team', () => {
  const tree = memberGroups(memberView({},reviewRoster), {worker:100,b:5});
  assert.deepEqual(tree.cells.map(c=>c.lead.key), ['lead','other']);
});

test('keyless legacy roster matches the original captain cell', () => {
  const members = [{name:'舰长'},{name:'舰员甲'}];
  const tree = memberGroups(memberView({},members));
  assert.deepEqual(tree.cells.map(cell=>[cell.lead.name,cell.crew.map(n=>n.name)]), [['舰长',['舰员甲']]]);
});

for (const lang of ['zh','en']) {
  test(lang + ' case rows omit noninteger line counts', async () => {
    const items = [undefined,'4',1.5,0].map((lines,i)=>({name:i+'.md',lines}));
    const ui = setup(async()=>response({member:'second',layers:[{kind:'private',exists:true,items}]}),lang);
    await ui.open();
    assert.deepEqual(ui.panel.all().filter(n=>n.tag==='small').map(n=>n.textContent), [lang==='en'?'0 lines':'0 行']);
  });
  test(lang + ' missing submitter name falls back to the member key', async () => {
    const ui = setup(async()=>response(data),lang);
    ui.update('second',undefined,'/board/api/board',lang);
    await ui.open();
    ui.panel.find('button').onclick();
    const message = ui.panel.find('blockquote').textContent;
    assert.ok(message.includes(lang==='en'?'second (second)':'second（second）'),message);
  });
}

test('a captain’s screen guess yields to a confirmed grandchild task or session', () => {
  const board = {members:[{key:'lead',live:'idle',live_basis:'screen'},{key:'worker',live:'busy'}]};
  const lead = () => memberView(board,reviewRoster).find(n=>n.key==='lead');
  assert.equal(lead().state,'working');
  board.crew = [{role:'worker', others:[{id:'t'}]}];
  board.questions = [{unanswered:true,tasks:['t']}];
  assert.equal(lead().state,'asking');
});

test('rules.signature reflects layer kind, path, exists, lines and count, and stays empty when unavailable', () => {
  assert.equal(rules.signature(null), '');
  assert.equal(rules.signature([]), '');
  const base = rules.signature(data.layers);
  assert.ok(base.length > 0);
  assert.equal(rules.signature(structuredClone(data.layers)), base);
  const changedLines = structuredClone(data.layers);
  changedLines[1].lines = 213;
  assert.notEqual(rules.signature(changedLines), base);
  const changedCount = structuredClone(data.layers);
  changedCount[2].count = 2;
  assert.notEqual(rules.signature(changedCount), base);
  const changedPath = structuredClone(data.layers);
  changedPath[0].path = '~/.claude/OTHER.md';
  assert.notEqual(rules.signature(changedPath), base);
});

test('connect loads rules while collapsed when onSignature is set, throttles refresh to 60s, and emits empty string on error', async () => {
  const seen = [];
  let mode = 'ok', clock = 1000, fetches = 0;
  const doc = {createElement(tag) { return new Element(tag, this); }};
  const panel = doc.createElement('details');
  const update = rules.connect(panel, async () => {
    fetches++;
    return mode === 'ok' ? response(data) : response({}, 500);
  }, Fleet.tr, {pending:new Set(), observers:new Set()}, {
    now: () => clock,
    onSignature(key, sig) { seen.push([key, sig]); },
  });
  update('second', 'Optics', '/board/api/board', 'zh');
  await new Promise(resolve => setTimeout(resolve, 0));
  assert.equal(fetches, 1);
  assert.equal(seen.length, 1);
  assert.equal(seen[0][0], 'second');
  assert.equal(seen[0][1], rules.signature(data.layers));
  for (let i = 0; i < 10; i++) {
    clock += 5000;
    await update.refresh();
  }
  assert.equal(fetches, 1);
  clock += 15000;
  mode = 'err';
  await update.refresh();
  assert.equal(fetches, 2);
  assert.deepEqual(seen[1], ['second', '']);
  panel.open = true;
  mode = 'ok';
  await panel.events.toggle();
  assert.equal(fetches, 3);
  assert.equal(seen[2][1], rules.signature(data.layers));
});

test('main-window info drawer orange dot tracks unread member rules in zh and en', () => {
  const script = fileURLToPath(new URL('./rules-dot-browser.py', import.meta.url));
  execFileSync('python3', [script], {timeout: 120000, stdio: 'inherit'});
});
