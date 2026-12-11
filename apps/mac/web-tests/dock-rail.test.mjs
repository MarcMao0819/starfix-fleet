import test from 'node:test';
import assert from 'node:assert/strict';
import dock from '../Sources/FleetApp/Resources/web/dock-rail.js';
import chat from '../Sources/FleetApp/Resources/web/member-chat.js';
import drafts from '../Sources/FleetApp/Resources/web/drafts.js';

const message = (id, role, text, type='text') => ({id,role,text,type});
test('only the final assistant text of the submitted turn appears once idle', () => {
  let now = 100;
  const replies = dock.createReplies(() => now);
  replies.sent('a','new','old');
  const messages = [message('old','assistant','previous'),message('1','user','new'),
    message('2','assistant','started'),message('3','assistant','tool output','tool'),message('4','assistant','finished')];
  replies.observe('a', messages, false);
  assert.deepEqual(replies.items(), []);
  replies.observe('a', messages, true);
  assert.equal(replies.items()[0].text, 'finished');
  now += 4999; assert.equal(replies.items().length, 1);
  replies.hover(true); now += 30000; assert.equal(replies.items().length, 1);
  replies.hover(false); now += 5000; assert.deepEqual(replies.items(), []);
});
test('three newest replies survive surface swaps and replying clears just that recipient', () => {
  const replies = dock.createReplies(() => 0);
  for (const key of ['a','b','c','d']) {
    replies.sent(key,'hello','');
    replies.observe(key,[message('1','user','hello'),message('2','assistant',key)],true);
  }
  assert.deepEqual(replies.items().map(x=>x.key),['d','c','b']);
  replies.sent('c','follow-up','2');
  assert.deepEqual(replies.items().map(x=>x.key),['d','b','a']);
});
test('redirected delivery returns the original draft with attachments without consuming the target draft', () => {
  const store = drafts.createStore(() => ({getItem(){},setItem(){},removeItem(){}}));
  Object.assign(store.get('a'), {text:'for Beta',files:[{path:'sample'}]});
  store.get('b').text = 'saved for later';
  const session = chat.createSession();
  session.open('b','Beta');
  assert.equal(session.compose('for Beta','request',store.take('a'),'a').to,'b');
  const result = session.result('request','failed');
  store.restore(result.origin,result.draft);
  assert.equal(store.get('a').text,'for Beta');
  assert.equal(store.get('a').files.length,1);
  assert.equal(store.get('b').text,'saved for later');
});

test('quota strip reserves room for overflow and sorts pins before usage at every size', () => {
  const providers = Array.from({length:8}, (_,i)=>({name:String(i),value:i*10,icon:true}));
  const {shown, overflow} = dock.quotaFit(providers,400,['6'],['1']);
  assert.deepEqual(shown,['1','7']);
  assert.equal(overflow,6);
  assert.deepEqual(dock.quotaFit(providers,400,[],[],'2').shown,['2','7']);
  assert.equal(dock.quotaFit(providers.slice(0,5),400).shown.length,2);
  assert.equal(dock.quotaFit(providers.slice(0,3),430).shown.length,3);
  const compact = Array.from({length:8}, (_,i)=>({name:'P'+i,value:80-i*5,icon:true,minWidth:89}));
  assert.equal(dock.quotaFit(compact,466,[],[],'P0').shown.length,4);
  assert.equal(dock.quotaFit(compact,466,[],[],'P0').overflow,4);
  assert.equal(dock.quotaFit(compact,560,[],[],'P0').shown.length,5);
  assert.equal(dock.quotaFit(compact,560,[],[],'P0').overflow,3);
});

test('turning bubbles off stops reply tracking including deliveries already in flight', async () => {
  const {readFile} = await import('node:fs/promises');
  const {runInNewContext} = await import('node:vm');
  const source = await readFile(new URL('../Sources/FleetApp/Resources/web/dock-rail.js', import.meta.url), 'utf8');
  const window = {FleetModules:{composerOnDesktop:()=>true, dockMessage(){}}, MemberChat:chat};
  runInNewContext(source, {window, setTimeout, clearTimeout});
  let reads = 0;
  const dock = window.DockRail.connect({page() { reads++; return {messages:[]}; }, roster:()=>({})});
  dock.options({members:false});
  dock.sent('first','a','one');
  dock.result('first','delivered');
  assert.equal(dock.awaiting('a'),true);
  dock.sent('second','b','two');
  dock.options({members:false,bubbles:false});
  const before = reads;
  dock.observe('a',true);
  assert.equal(reads,before);
  assert.equal(dock.awaiting('a'),false);
  dock.options({members:false,bubbles:true});
  dock.result('second','delivered');
  assert.equal(dock.awaiting('b'),false);
  dock.unmount();
});

test('toggleQuota opens and closes the quota grid on repeated clicks', async () => {
  const {readFile} = await import('node:fs/promises');
  const {runInNewContext} = await import('node:vm');
  const source = await readFile(new URL('../Sources/FleetApp/Resources/web/dock-rail.js', import.meta.url), 'utf8');
  const posted = [];
  const doc = {
    body: {
      dataset: {}, style: {}, offsetHeight: 80,
      replaceChildren() {}, append() {}, querySelector() { return null; }, addEventListener() {},
    },
    createElement() { return { className: '', style: {}, textContent: '', append() {} }; },
  };
  const popup = { closed: false, document: doc, addEventListener() {}, close() { this.closed = true; } };
  const window = {
    FleetModules: { composerOnDesktop: () => true, dockMessage: m => posted.push(m), dockPopup: () => popup, composerWidth: () => 520 },
    MemberChat: chat,
  };
  runInNewContext(source, {window, setTimeout, clearTimeout});
  const dock = window.DockRail.connect({
    page: () => ({ messages: [] }), roster: () => [], quotas: () => [{ name: 'Claude', week: 72 }],
    questions: () => [], renderQuestions() {},
  });
  assert.equal(dock.toggleQuota(), true);
  assert.equal(dock.mode, 'quota');
  assert.equal(posted.filter(m => m.mode).at(-1).mode, 'quota');
  assert.equal(dock.toggleQuota(), true);
  assert.equal(dock.mode, '');
  assert.equal(posted.filter(m => m.mode).at(-1).mode, 'hidden');
  dock.unmount();
});

function createFakePopup() {
  const listeners = new Map();
  class FakeEl {
    constructor(tag = 'div') {
      this.tagName = tag.toUpperCase();
      this.className = '';
      this.classList = {
        _set: new Set(),
        add: (...c) => c.forEach(x => this.classList._set.add(x)),
        remove: (...c) => c.forEach(x => this.classList._set.delete(x)),
        contains: x => this.classList._set.has(x),
      };
      this.dataset = {};
      this.style = {};
      this.attrs = {};
      this.children = [];
      this.parentNode = null;
      this.textContent = '';
      this.offsetWidth = 220;
      this.offsetHeight = 48;
      this.offsetLeft = 0;
      this.offsetTop = 0;
      this.scrollHeight = 160;
      this.scrollTop = 0;
    }
    setAttribute(k, v) { this.attrs[k] = String(v); }
    getAttribute(k) { return this.attrs[k] ?? null; }
    append(...nodes) {
      for (const n of nodes) {
        if (n.parentNode) n.parentNode.children = n.parentNode.children.filter(c => c !== n);
        n.parentNode = this;
        this.children.push(n);
      }
    }
    insertBefore(node, ref) {
      if (node.parentNode) node.parentNode.children = node.parentNode.children.filter(c => c !== node);
      node.parentNode = this;
      const idx = ref ? this.children.indexOf(ref) : -1;
      if (idx < 0) this.children.push(node);
      else this.children.splice(idx, 0, node);
      return node;
    }
    replaceChildren(...nodes) {
      for (const c of this.children) c.parentNode = null;
      this.children = [];
      this.append(...nodes);
    }
    remove() {
      if (this.parentNode) this.parentNode.children = this.parentNode.children.filter(c => c !== this);
      this.parentNode = null;
    }
    addEventListener(type, fn) {
      const list = listeners.get(type) || [];
      list.push(fn);
      listeners.set(type, list);
    }
    querySelector(sel) {
      const wantClass = sel.startsWith('.') ? sel.slice(1) : null;
      for (const child of this.children) {
        if (wantClass && (child.className.split(/\s+/).includes(wantClass) || child.classList.contains(wantClass))) return child;
        if (!wantClass && child.tagName.toLowerCase() === sel.toLowerCase()) return child;
        const nested = child.querySelector(sel);
        if (nested) return nested;
      }
      return null;
    }
    animate() { return { onfinish: null }; }
    click() { this.onclick?.(); }
  }
  const body = new FakeEl('body');
  const doc = {
    body,
    scrollingElement: body,
    documentElement: body,
    createElement: tag => new FakeEl(tag),
  };
  return {
    closed: false,
    document: doc,
    getComputedStyle: () => ({ rowGap: '5px' }),
    addEventListener(type, fn) { body.addEventListener(type, fn); },
    requestAnimationFrame(fn) { fn(); },
    close() { this.closed = true; },
    FakeEl,
  };
}

test('clicking a bubble switches member, opens conversation without hiding top member bar or moving layout, and second click collapses and restores', async () => {
  const {readFile} = await import('node:fs/promises');
  const {runInNewContext} = await import('node:vm');
  const source = await readFile(new URL('../Sources/FleetApp/Resources/web/dock-rail.js', import.meta.url), 'utf8');
  const posted = [];
  const popups = {};
  const revealed = [];
  let detachedChat = false;
  let current = { mode: 'member', key: 'crew-a', name: '舰员甲' };
  const selectedLog = [];
  const restoredLog = [];
  const window = {
    FleetModules: {
      composerOnDesktop: () => true,
      dockMessage: m => posted.push(m),
      dockPopup: kind => {
        const key = kind || 'detail';
        popups[key] = createFakePopup();
        return popups[key];
      },
      composerWidth: () => 500,
      memberOnDesktop: () => detachedChat,
      memberChatExpanded: () => false,
      revealModule: id => revealed.push(id),
    },
    MemberChat: chat,
  };
  class FakeResizeObserver { observe() {} disconnect() {} }
  runInNewContext(source, {window, ResizeObserver: FakeResizeObserver, setTimeout, clearTimeout});

  const transcripts = {
    'crew-a': { messages: [message('a1', 'user', '甲任务'), message('a2', 'assistant', '甲完成了')] },
    'crew-b': { messages: [message('b0', 'assistant', '历史消息')] },
  };
  const dock = window.DockRail.connect({
    page: key => transcripts[key] || { messages: [] },
    name: key => key === 'crew-b' ? '舰员乙' : '舰员甲',
    label: s => s,
    replyGroup(item) {
      const el = popups.bubbles.document.createElement('article');
      el.textContent = item.text;
      return el;
    },
    select: key => { selectedLog.push(key); current = { mode: 'member', key, name: key === 'crew-b' ? '舰员乙' : '舰员甲' }; },
    current: () => ({ ...current }),
    restore: prev => { restoredLog.push(prev); current = { ...prev }; },
    typingReply: () => true,
    roster: () => [{ key: 'crew-a' }, { key: 'crew-b' }],
    quotas: () => [],
    questions: () => [],
    renderQuestions() {},
  });

  dock.mount();
  dock.side('top');
  assert.equal(posted.filter(m => 'membersVisible' in m).at(-1).membersVisible, true);

  // Trigger a bubble from crew-b while viewing crew-a.
  dock.sent('req-1', 'crew-b', '你好乙', true);
  dock.result('req-1', 'delivered');
  transcripts['crew-b'].messages.push(message('b1', 'user', '你好乙'), message('b2', 'assistant', '乙回复完了'));
  dock.observe('crew-b', true);
  dock.paint();

  const bubble = popups.bubbles.document.body.children.find(n => n.dataset.key === 'crew-b');
  assert.ok(bubble, 'bubble for crew-b should exist');

  // Case 1: Chat panel NOT detached on desktop + member bar on top.
  // Clicking bubble selects crew-b, opens conversation popup with heading + scrollable message container, and keeps top member bar visible.
  bubble.click();
  assert.equal(selectedLog.at(-1), 'crew-b');
  assert.equal(dock.mode, 'conversation');
  const afterOpen = posted.filter(m => m.mode).at(-1);
  assert.equal(afterOpen.mode, 'conversation');
  assert.equal(afterOpen.membersVisible, true, 'top member bar must stay visible when clicking bubble');
  assert.ok(popups.detail.document.body.querySelector('.dock-heading'), 'conversation popup has heading');
  assert.ok(popups.detail.document.body.querySelector('.dock-messages'), 'conversation popup separates scrollable messages container');

  // Second click on the same bubble collapses conversation, keeps member bar visible, and restores prior selection.
  bubble.click();
  assert.equal(dock.mode, '');
  const afterClose = posted.filter(m => m.mode).at(-1);
  assert.equal(afterClose.mode, 'members');
  assert.equal(afterClose.membersVisible, true, 'member bar must remain visible after collapsing bubble');
  assert.equal(restoredLog.at(-1)?.key, 'crew-a', 'second click restores prior member');

  // Reopening the same member after a new reply must scroll to the newest bottom (not stale scrollTop).
  const convBoxBefore = popups.detail.document.body.querySelector('.dock-messages');
  convBoxBefore.scrollTop = 12;
  transcripts['crew-b'].messages.push(message('b3', 'user', '再来一条'), message('b4', 'assistant', '最新回复'));
  bubble.click();
  const convBoxReopened = popups.detail.document.body.querySelector('.dock-messages');
  assert.equal(convBoxReopened.scrollTop, convBoxReopened.scrollHeight, 'reopening same member after close scrolls to newest message');
  bubble.click();
  assert.equal(dock.mode, '');

  // Case 2: Chat panel IS detached on desktop (composer + chat box detached).
  // Clicking bubble must NOT open duplicate dock conversation popup; only switch member & reveal detached chat, and second click restores prior member.
  detachedChat = true;
  current = { mode: 'member', key: 'crew-a', name: '舰员甲' };
  const detailPostsBefore = posted.filter(m => m.mode === 'conversation').length;
  bubble.click();
  assert.equal(selectedLog.at(-1), 'crew-b');
  assert.equal(dock.mode, '', 'must not open duplicate dock conversation when desktop chat panel is detached');
  assert.equal(posted.filter(m => m.mode === 'conversation').length, detailPostsBefore);
  assert.equal(revealed.at(-1), 'member');
  assert.equal(posted.filter(m => 'membersVisible' in m).at(-1).membersVisible, true);

  // Second click restores crew-a without hiding member bar.
  bubble.click();
  assert.equal(restoredLog.at(-1)?.key, 'crew-a');
  assert.equal(dock.mode, '');
  assert.equal(posted.filter(m => 'membersVisible' in m).at(-1).membersVisible, true);

  dock.unmount();
});

test('member bar never hides itself on close/side/bubble/questions/feedback, respects user setting, and hides only on unmount', async () => {
  const {readFile} = await import('node:fs/promises');
  const {runInNewContext} = await import('node:vm');
  const source = await readFile(new URL('../Sources/FleetApp/Resources/web/dock-rail.js', import.meta.url), 'utf8');
  const posted = [];
  const timers = [];
  const fakeSetTimeout = (fn, ms) => { const id = timers.length + 1; timers.push({ id, fn, ms, cleared: false }); return id; };
  const fakeClearTimeout = id => { const t = timers.find(x => x.id === id); if (t) t.cleared = true; };
  const detailPopup = createFakePopup();
  const window = {
    FleetModules: {
      composerOnDesktop: () => true,
      dockMessage: m => posted.push(m),
      dockPopup: () => detailPopup,
      composerWidth: () => 500,
    },
    MemberChat: chat,
  };
  class FakeResizeObserver { observe() {} disconnect() {} }
  runInNewContext(source, {window, ResizeObserver: FakeResizeObserver, setTimeout: fakeSetTimeout, clearTimeout: fakeClearTimeout});

  const dock = window.DockRail.connect({
    page: () => ({ messages: [] }),
    name: k => k,
    label: s => s,
    roster: () => [{ key: 'crew-a' }],
    quotas: () => [{ name: 'Claude', week: 50 }],
    questions: () => [],
    renderQuestions() {},
    typingReply: () => true,
  });

  // Mounting floating composer makes member bar visible immediately.
  dock.mount();
  assert.equal(posted.filter(m => 'membersVisible' in m).at(-1).membersVisible, true);

  // Switching side to top, opening quota/questions, closing, and letting delivery feedback timer fire must NOT hide member bar.
  dock.side('top');
  assert.equal(posted.filter(m => 'membersVisible' in m).at(-1).membersVisible, true);
  dock.show('quota');
  assert.equal(posted.filter(m => 'membersVisible' in m).at(-1).membersVisible, true);
  dock.close();
  assert.equal(posted.filter(m => 'membersVisible' in m).at(-1).membersVisible, true);

  dock.sent('s1', 'crew-a', 'hello', true);
  dock.result('s1', 'delivered');
  for (const t of timers) if (!t.cleared) t.fn();
  assert.equal(posted.filter(m => 'membersVisible' in m).at(-1).membersVisible, true, 'delivery feedback expiry must not hide member bar');

  // Respect explicit user preference disabling member bar, and restore when re-enabled.
  dock.options({ members: false });
  assert.equal(posted.filter(m => 'membersVisible' in m).at(-1).membersVisible, false);
  dock.options({ members: true });
  assert.equal(posted.filter(m => 'membersVisible' in m).at(-1).membersVisible, true);

  // Unmounting (composer returned/closed) clears member bar.
  dock.unmount();
});

test('外置聊天框展开时新回复不弹气泡，收起时照常弹气泡', async () => {
  const {readFile} = await import('node:fs/promises');
  const {runInNewContext} = await import('node:vm');
  const source = await readFile(new URL('../Sources/FleetApp/Resources/web/dock-rail.js', import.meta.url), 'utf8');
  const posted = [];
  let expanded = true;
  let bubblePopupOpens = 0;
  let currentBubblePopup = null;
  function makeBubblePopup() {
    const children = [];
    const body = {
      children,
      style: {},
      addEventListener() {},
      append(node) { children.push(node); },
      insertBefore(node, before) {
        const idx = children.indexOf(node);
        if (idx >= 0) children.splice(idx, 1);
        const at = before ? children.indexOf(before) : children.length;
        children.splice(at < 0 ? children.length : at, 0, node);
      },
    };
    const popup = {
      closed: false,
      document: { body },
      getComputedStyle: () => ({ rowGap: '5px' }),
      close() { this.closed = true; },
    };
    currentBubblePopup = popup;
    return popup;
  }
  const ResizeObserverStub = class { observe() {} disconnect() {} };
  const window = {
    FleetModules: {
      composerOnDesktop: () => true,
      memberChatExpanded: () => expanded,
      dockMessage: (m) => posted.push(m),
      dockPopup: (kind) => {
        if (kind === 'bubbles') {
          bubblePopupOpens += 1;
          return makeBubblePopup();
        }
        return null;
      },
      composerWidth: () => 520,
    },
    MemberChat: chat,
  };
  runInNewContext(source, {window, setTimeout, clearTimeout, ResizeObserver: ResizeObserverStub});
  let messages = [];
  const dock = window.DockRail.connect({
    page: () => ({ messages }),
    roster: () => [],
    replyGroup: (item) => ({
      classList: { add() {} },
      dataset: {},
      style: {},
      offsetWidth: 210,
      offsetHeight: 48,
      setAttribute() {},
      remove() {
        const idx = currentBubblePopup?.document.body.children.indexOf(this) ?? -1;
        if (idx >= 0) currentBubblePopup.document.body.children.splice(idx, 1);
      },
      animate() { return { onfinish: null }; },
      text: item.text,
    }),
    select() {},
  });
  dock.options({ members: false, bubbles: true });

  // 1. While expanded, a new reply does NOT pop up a bubble.
  dock.sent('say-1', 'a', '你好');
  dock.result('say-1', 'delivered');
  messages = [message('u1', 'user', '你好'), message('a1', 'assistant', '展开时的回复')];
  dock.observe('a', true);
  dock.paint();
  assert.equal(bubblePopupOpens, 0);

  // 2. Collapsing afterward must not retroactively pop up the already-seen reply.
  expanded = false;
  dock.paint();
  assert.equal(bubblePopupOpens, 0);

  // 3. While collapsed, a new reply pops up a bubble normally.
  dock.sent('say-2', 'a', '再来一条');
  dock.result('say-2', 'delivered');
  messages = [
    ...messages,
    message('u2', 'user', '再来一条'),
    message('a2', 'assistant', '收起后的回复'),
  ];
  dock.observe('a', true);
  dock.paint();
  assert.equal(bubblePopupOpens, 1);
  assert.equal(currentBubblePopup.document.body.children.length, 1);
  assert.equal(currentBubblePopup.document.body.children[0].dataset.reply, '收起后的回复');
  const shownSize = posted.filter((m) => m.bubbleSize).at(-1).bubbleSize;
  assert.deepEqual({ width: shownSize.width, height: shownSize.height }, { width: 210, height: 48 });

  // 4. Re-expanding closes the active bubble popup and zeroes its size.
  expanded = true;
  dock.paint();
  assert.equal(currentBubblePopup.closed, true);
  const hiddenSize = posted.filter((m) => m.bubbleSize).at(-1).bubbleSize;
  assert.deepEqual({ width: hiddenSize.width, height: hiddenSize.height }, { width: 0, height: 0 });
  dock.unmount();
});
