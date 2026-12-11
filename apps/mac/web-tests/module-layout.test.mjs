import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import layout from '../Sources/FleetApp/Resources/web/module-layout.js';
import { braces, webSource } from './source-read.mjs';

test('moving snaps either edge to the closest peer edge and shows its guide', () => {
  const neighbor = { x: 180, y: 90, width: 100, height: 40 };
  const result = layout.snapRect({ x: 122, y: 98, width: 60, height: 25 }, 640, 480, [neighbor], false);
  assert.equal(result.rect.x, 112);
  assert.equal(result.guides.x, 172);
  assert.equal(result.rect.y, 97.5);
  assert.equal(result.guides.y, 110);
  assert.equal(result.guides.yCenter, true);
});

test('resizing snaps the far corner and retains the starting corner', () => {
  const result = layout.snapRect({ x: 50, y: 44, width: 589, height: 432 }, 640, 480, [], true);
  assert.deepEqual(result.rect, { x: 50, y: 44, width: 582, height: 428 });
  assert.deepEqual(result.guides, { x: 632, y: 472 });
});

test('drops away from peers allow overlap and stay in the window', () => {
  const peer = { x: 100, y: 120, width: 180, height: 120 };
  const p = { x: 162, y: 159, width: 95, height: 68 };
  assert.deepEqual(layout.snapRect(p, 640, 480, [peer], false), { rect: p, guides: {} });
  assert.equal(layout.snapRect({ ...p, x: -30 }, 640, 480, [], false).rect.x, 0);
});

test('resizing a left edge keeps the right edge and vertical position fixed', () => {
  const r = layout.snapRect({ x: 11, y: 7, width: 149, height: 50 }, 640, 480, [], 'w');
  assert.deepEqual(r.rect, { x: 8, y: 7, width: 152, height: 50 });
});

test('外置连上的聊天框点倒三角展开和收起状态正确且下次打开记住', () => {
  const map = new Map();
  const storage = {
    getItem: (k) => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => map.set(k, String(v)),
  };
  const drawer = layout.createMemberDrawer(storage);
  assert.equal(drawer.joined, false);
  assert.equal(drawer.collapsed, false);
  assert.equal(drawer.expanded, false);

  // Connected above composer: defaults to expanded with downward collapse triangle.
  drawer.sync({ joined: true, edge: 'bottom' });
  assert.equal(drawer.joined, true);
  assert.equal(drawer.collapsed, false);
  assert.equal(drawer.expanded, true);
  assert.equal(drawer.arrow, 'down');

  // Click triangle to collapse: flips arrow up and persists.
  assert.equal(drawer.toggle(), true);
  assert.equal(drawer.collapsed, true);
  assert.equal(drawer.expanded, false);
  assert.equal(drawer.arrow, 'up');

  // Reopen with same storage: remembers collapsed state.
  const reopened = layout.createMemberDrawer(storage);
  reopened.sync({ joined: true, edge: 'bottom' });
  assert.equal(reopened.collapsed, true);
  assert.equal(reopened.expanded, false);
  assert.equal(reopened.arrow, 'up');

  // Click triangle again to expand: flips arrow back down and persists.
  assert.equal(reopened.toggle(), true);
  assert.equal(reopened.collapsed, false);
  assert.equal(reopened.expanded, true);
  assert.equal(reopened.arrow, 'down');

  const reopenedExpanded = layout.createMemberDrawer(storage);
  reopenedExpanded.sync({ joined: true, edge: 'bottom' });
  assert.equal(reopenedExpanded.collapsed, false);
  assert.equal(reopenedExpanded.expanded, true);

  // Connected below composer: arrow points in the drawer motion direction.
  reopenedExpanded.sync({ joined: true, edge: 'top' });
  assert.equal(reopenedExpanded.arrow, 'up');
  reopenedExpanded.toggle();
  assert.equal(reopenedExpanded.arrow, 'down');

  // Unjoined: toggle is a no-op and not collapsed.
  reopenedExpanded.sync({ joined: false });
  assert.equal(reopenedExpanded.collapsed, false);
  assert.equal(reopenedExpanded.expanded, false);
  assert.equal(reopenedExpanded.toggle(), false);
});

test('聊天框连上输入框展开时有分隔线 token，收起和断开时隐藏', () => {
  const map = new Map();
  const storage = {
    getItem: (k) => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => map.set(k, String(v)),
  };
  const drawer = layout.createMemberDrawer(storage);
  assert.equal(drawer.dividerVisible, false);

  drawer.sync({ joined: true, edge: 'bottom' });
  assert.equal(drawer.dividerVisible, true);

  drawer.toggle();
  assert.equal(drawer.dividerVisible, false);

  drawer.toggle();
  assert.equal(drawer.dividerVisible, true);

  drawer.sync({ joined: false });
  assert.equal(drawer.dividerVisible, false);

  const css = readFileSync(new URL('../Sources/FleetApp/Resources/web/module-layout.css', import.meta.url), 'utf8');
  for (const [edge, prop] of [
    ['bottom', 'border-bottom'],
    ['top', 'border-top'],
    ['right', 'border-right'],
    ['left', 'border-left'],
  ]) {
    const pattern = new RegExp(
      `member-joined:not\\(\\.member-collapsed\\)[^{]*\\[data-composer-edge="${edge}"\\][^{]*#memberContent\\s*\\{[^}]*${prop}:\\s*1px\\s+solid\\s+var\\(--line2?\\)`,
    );
    assert.match(css, pattern, `Expected token-based ${prop} divider rule for ${edge} seam`);
  }
});

test('外置成员树触发的成员操作对话框走 openDialog 独立浮窗并支持异步内容动态调高，且不新增 addMember 模块', () => {
  const tokens = JSON.parse(
    readFileSync(new URL('../Sources/FleetApp/Resources/web/module-tokens.json', import.meta.url), 'utf8'),
  );
  assert.equal(tokens.modules.addMember, undefined);
  const js = readFileSync(new URL('../Sources/FleetApp/Resources/web/module-layout.js', import.meta.url), 'utf8');
  assert.doesNotMatch(js, /addMember/);
  assert.match(js, /post\('resizeDetail',\s*parent\.id/);

  const ops = readFileSync(new URL('../Sources/FleetApp/Resources/web/member-ops-view.js', import.meta.url), 'utf8');
  assert.match(ops, /window\.FleetModules\?\.openDialog\?\.\(source,dialog\)/);
  assert.match(ops, /window\.FleetModules\?\.closeDialog\?\.\(dialog\)/);
});

test('composer-pair 同步补充引用条与 Escape 取消，并在发送日报后立即刷新禁用态', () => {
  const pairJs = readFileSync(new URL('../Sources/FleetApp/Resources/web/composer-pair.js', import.meta.url), 'utf8');
  assert.match(pairJs, /querySelector\('\.supplement-ref'\)/);
  assert.match(pairJs, /new KeyboardEvent\('keydown',\s*\{key:'Escape'/);

  const html = readFileSync(new URL('../Sources/FleetApp/Resources/web/client.html', import.meta.url), 'utf8');
  const fnMatch = html.match(/function paintReport\(\)\s*\{[\s\S]*?if\s*\(stamp\s*===\s*reportStamp\)\s*return;/);
  assert.ok(fnMatch, 'paintReport stamp guard should exist');
  assert.match(fnMatch[0], /reportSend\.disabled\s*=\s*!hasSecretary\s*\|\|\s*!reportInput\.value\.trim\(\);/);
});

test('外置小窗中 ReseatView 与 MemberRules 的确认框转由 openDialog 独立面板承载且不因跨文档重绘误关', () => {
  const reseatJs = readFileSync(new URL('../Sources/FleetApp/Resources/web/reseat-view.js', import.meta.url), 'utf8');
  assert.match(reseatJs, /window\.FleetModules\?\.openDialog\?\.\(trigger,\s*box\)/);
  assert.match(reseatJs, /!confirmation\.hosted\s*&&\s*confirmation\.host\.ownerDocument\s*!==\s*dialog\.ownerDocument/);
  assert.match(reseatJs, /window\.FleetModules\?\.closeDialog\?\.\(box\)/);

  const rulesJs = readFileSync(new URL('../Sources/FleetApp/Resources/web/member-rules.js', import.meta.url), 'utf8');
  assert.match(rulesJs, /window\.FleetModules\?\.openDialog\?\.\(trigger,\s*box\)/);
  assert.match(rulesJs, /window\.FleetModules\?\.closeDialog\?\.\(box\)/);

  const css = readFileSync(new URL('../Sources/FleetApp/Resources/web/module-layout.css', import.meta.url), 'utf8');
  assert.match(css, /\.module-usage-detail dialog\[open\]/);
});

test('外置模块子窗点击自动收起主窗口残留的 workingPop / usagePop 弹层，日报下拉照主窗口径不关', () => {
  const js = readFileSync(new URL('../Sources/FleetApp/Resources/web/module-layout.js', import.meta.url), 'utf8');
  assert.match(js, /window\.FleetModules\.dismissMainPopups\?\.\(\)/);
  const html = readFileSync(new URL('../Sources/FleetApp/Resources/web/client.html', import.meta.url), 'utf8');
  assert.match(html, /window\.FleetModules\.dismissMainPopups\s*=\s*\(\)\s*=>/);
  const dismiss = html.match(/window\.FleetModules\.dismissMainPopups\s*=\s*\(\)\s*=>\s*\{[\s\S]*?\n    \};/);
  assert.ok(dismiss, 'dismissMainPopups body should exist');
  assert.doesNotMatch(dismiss[0], /reportMenu/);
});

test('托管到独立浮窗的对话框按 Esc：成员操作框处理中不关，切座框和提报框照常关；主窗里与父号一致', () => {
  const script = fileURLToPath(new URL('./hosted-dialog-esc-browser.py', import.meta.url));
  execFileSync('python3', [script], { timeout: 90000 });
});

test('外置远程主机模块解除 38% 高度限制与窄主窗 popover 隐藏，点击远程成员走 openDialog 独立浮窗', () => {
  const remoteJs = readFileSync(new URL('../Sources/FleetApp/Resources/web/remote-view.js', import.meta.url), 'utf8');
  const css = readFileSync(new URL('../Sources/FleetApp/Resources/web/module-layout.css', import.meta.url), 'utf8');
  const panelCss = readFileSync(new URL('../Sources/FleetApp/Resources/web/client-panels.css', import.meta.url), 'utf8');
  assert.match(css, /body\.module-pop #remoteHosts\s*\{[\s\S]*?max-height:\s*none;/);
  assert.match(panelCss, /body\.client-page:not\(\.module-pop\) #remoteManage/);

  const opened = [], closed = [], nativeSent = [];
  const listeners = new Map();
  function makeEl(tag, doc) {
    const attrs = new Map();
    const handlers = new Map();
    return {
      tagName: tag.toUpperCase(),
      ownerDocument: doc,
      children: [],
      className: '',
      id: '',
      textContent: '',
      value: '',
      hidden: false,
      open: false,
      get firstChild() { return this.children[0] || null; },
      append(...kids) {
        for (const k of kids) {
          if (k && typeof k === 'object') { k.ownerDocument = this.ownerDocument; this.children.push(k); }
        }
      },
      prepend(...kids) {
        for (const k of [...kids].reverse()) {
          if (k && typeof k === 'object') { k.ownerDocument = this.ownerDocument; this.children.unshift(k); }
        }
      },
      insertBefore(node, ref) {
        node.ownerDocument = this.ownerDocument;
        const idx = this.children.indexOf(ref);
        if (idx >= 0) this.children.splice(idx, 0, node);
        else this.children.push(node);
      },
      replaceChildren(...kids) { this.children = []; this.append(...kids); },
      remove() {},
      setAttribute(k, v) { attrs.set(k, String(v)); },
      removeAttribute(k) { attrs.delete(k); },
      hasAttribute(k) { return attrs.has(k); },
      matches() { return false; },
      hidePopover() {},
      addEventListener(type, fn) { handlers.set(type, fn); },
      click() { handlers.get('click')?.({}); },
      showModal() { this.open = true; },
      close() { this.open = false; handlers.get('close')?.({}); },
      querySelector(sel) {
        if (sel === '.rail-foot') return railFoot;
        return null;
      },
    };
  }
  const mainDoc = { name: 'main', createElement: (t) => makeEl(t, mainDoc) };
  const popupDoc = { name: 'popup', createElement: (t) => makeEl(t, popupDoc) };
  mainDoc.body = makeEl('body', mainDoc);
  const rail = makeEl('aside', mainDoc);
  const membersCol = makeEl('div', mainDoc);
  const railFoot = makeEl('div', mainDoc);
  rail.append(membersCol, railFoot);
  mainDoc.querySelector = (sel) => (sel === '.rail' ? rail : sel === '#membersCol' ? membersCol : null);

  let isNarrow = true;
  const fakeWin = {
    document: mainDoc,
    crypto: { randomUUID: () => 'req-1' },
    webkit: { messageHandlers: { fleet: { postMessage() {} } } },
    matchMedia: () => ({
      get matches() { return isNarrow; },
      addEventListener(type, fn) { listeners.set(type, fn); },
    }),
    Fleet: {
      tr: (s) => s,
      state: { lang: 'zh', board: null, onUpdate: null },
      postNative: (p) => { nativeSent.push(p); return true; },
    },
    FleetModules: {
      openDialog(anchor, dlg) { opened.push({ anchorDoc: anchor.ownerDocument.name, id: dlg.id }); dlg.open = true; return true; },
      closeDialog(dlg) { closed.push(dlg.id); },
    },
  };
  new Function('window', 'document', 'matchMedia', 'crypto', remoteJs)(
    fakeWin, mainDoc, fakeWin.matchMedia, fakeWin.crypto,
  );
  const remoteHosts = rail.children.find((c) => c.id === 'remoteHosts');
  const remoteControls = remoteHosts.children.find((c) => c.id === 'remoteControls');
  // In narrow main window (<720px), #remoteControls uses popover="auto".
  assert.equal(remoteControls.hasAttribute('popover'), true);

  // Detach #remoteHosts into popupDoc while main window remains narrow: popover must be cleared!
  const adopt = (node, doc) => { node.ownerDocument = doc; (node.children || []).forEach((c) => adopt(c, doc)); };
  adopt(remoteHosts, popupDoc);
  fakeWin.FleetRemote.syncLayout();
  assert.equal(remoteControls.hasAttribute('popover'), false);

  // Render remote host & member inside detached #remoteHosts and click member -> routes via openDialog!
  fakeWin.FleetRemote.list([{ id: 'h1', address: 'mac-mini.local' }]);
  fakeWin.FleetRemote.update({ host: 'h1', data: { members: [{ key: 'crew-1', name: '远端舰员', live: 'idle' }] } });
  const hostDetails = remoteControls.children.find((c) => c.tagName === 'DETAILS' && !c.hidden);
  const contentDiv = hostDetails.children[1];
  const memberBtn = contentDiv.children.find((c) => c.className === 'person');
  assert.ok(memberBtn);
  memberBtn.click();
  assert.deepEqual(opened, [{ anchorDoc: 'popup', id: 'remoteRead' }]);

  const remoteDialog = mainDoc.body.children.find((c) => c.id === 'remoteRead');
  remoteDialog.close();
  assert.deepEqual(closed, ['remoteRead']);

  // Return #remoteHosts to narrow main window -> popover="auto" restored.
  adopt(remoteHosts, mainDoc);
  fakeWin.FleetRemote.syncLayout();
  assert.equal(remoteControls.hasAttribute('popover'), true);
});

test('云端确认框在总览/日报外置发话时锚定当前浮动输入框，外部 closeUsage 关闭时结算 Promise 不挂起', async () => {
  const layoutJs = readFileSync(new URL('../Sources/FleetApp/Resources/web/module-layout.js', import.meta.url), 'utf8');
  const memberChatJs = readFileSync(new URL('../Sources/FleetApp/Resources/web/member-chat.js', import.meta.url), 'utf8');
  const bridgeSwift = readFileSync(new URL('../Sources/FleetApp/WebBridge.swift', import.meta.url), 'utf8');
  assert.match(bridgeSwift, /activeComposerAnchor\?\.\(\)/);

  const messages = [];
  function makeDoc(name) {
    const doc = {
      name,
      baseURI: 'file:///web/client.html',
      activeElement: null,
      _focused: false,
      hasFocus() { return this._focused; },
      documentElement: { lang: 'zh-CN', dataset: {}, classList: { add() {} }, hasAttribute: () => false, removeAttribute() {} },
      head: { append() {} },
      styleSheets: [],
      addEventListener() {},
      removeEventListener() {},
      createComment(text) {
        const adopt = (n) => { if (n && typeof n === 'object') { n.ownerDocument = doc; (n.children || []).forEach(adopt); } };
        const m = {
          text, ownerDocument: doc, parentElement: null,
          after(n) { adopt(n); n.parentElement = m.parentElement; },
          replaceWith(n) { adopt(n); n.parentElement = m.parentElement; },
          remove() { m.parentElement = null; },
        };
        return m;
      },
      getElementById(id) { return this.body.querySelector('#' + id); },
      querySelector(sel) {
        if (sel === '.module-slot') return this._slot || null;
        return this.body.querySelector(sel);
      },
      querySelectorAll(sel) { return this.body.querySelectorAll(sel); },
      createElement(tag) {
        const handlers = new Map();
        const classes = new Set();
        const attrs = {};
        const el = {
          tagName: tag.toUpperCase(),
          ownerDocument: doc,
          parentElement: null,
          children: [],
          dataset: {},
          id: '',
          hidden: false,
          open: false,
          returnValue: '',
          textContent: '',
          placeholder: '',
          value: '',
          scrollHeight: 160,
          style: { setProperty() {}, removeProperty() {}, getPropertyValue: () => '' },
          classList: {
            add(...c) { c.forEach((x) => classes.add(x)); },
            remove(...c) { c.forEach((x) => classes.delete(x)); },
            toggle(c, f) { const on = f === undefined ? !classes.has(c) : Boolean(f); if (on) classes.add(c); else classes.delete(c); return on; },
            contains: (c) => classes.has(c),
          },
          get className() { return [...classes].join(' '); },
          set className(v) { classes.clear(); String(v || '').split(/\s+/).filter(Boolean).forEach((c) => classes.add(c)); },
          setAttribute(k, v) { attrs[k] = String(v); },
          getAttribute(k) { return Object.hasOwn(attrs, k) ? attrs[k] : null; },
          removeAttribute(k) { delete attrs[k]; },
          hasAttribute(k) { return Object.hasOwn(attrs, k); },
          before(m) { m.parentElement = this.parentElement; },
          remove() {
            if (this.parentElement) {
              this.parentElement.children = this.parentElement.children.filter((c) => c !== this);
              this.parentElement = null;
            }
          },
          append(...kids) {
            const adopt = (n) => { if (n && typeof n === 'object') { n.ownerDocument = this.ownerDocument; (n.children || []).forEach(adopt); } };
            for (const k of kids) {
              if (k && typeof k === 'object') {
                if (k.parentElement) k.parentElement.children = k.parentElement.children.filter((c) => c !== k);
                adopt(k);
                k.parentElement = this;
                this.children.push(k);
              }
            }
          },
          insertBefore(c) { this.append(c); return c; },
          prepend(...kids) { this.append(...kids); },
          replaceChildren(...kids) { this.children = []; this.append(...kids); },
          addEventListener(type, fn) { handlers.set(type, fn); },
          removeEventListener(type) { handlers.delete(type); },
          show() { this.open = true; },
          showModal() { this.open = true; },
          close() {
            if (!this.open) return;
            this.open = false;
            const fn = handlers.get('close');
            if (fn) { handlers.delete('close'); fn({}); }
          },
          closest(sel) {
            let cur = this;
            while (cur) {
              if (sel === '[id^="home-"]' && String(cur.id || '').startsWith('home-')) return cur;
              if (sel === '.composer' && cur.classList.contains('composer')) return cur;
              cur = cur.parentElement;
            }
            return null;
          },
          querySelector(sel) { return this.querySelectorAll(sel)[0] || null; },
          querySelectorAll(sel) {
            const out = [];
            const walk = (root) => {
              for (const c of root.children || []) {
                if ((sel.startsWith('#') && c.id === sel.slice(1))
                  || (sel.startsWith('.') && c.classList.contains(sel.slice(1)))
                  || (sel === 'textarea' && c.tagName === 'TEXTAREA')
                  || (sel === 'h3' && c.tagName === 'H3')
                  || (sel === '[data-recipient]' && Object.hasOwn(c.dataset, 'recipient'))
                  || (sel === '[data-message]' && Object.hasOwn(c.dataset, 'message'))
                  || (sel === '[value="cancel"]' && c.getAttribute('value') === 'cancel')
                  || (sel === '[value="send"]' && c.getAttribute('value') === 'send')) out.push(c);
                walk(c);
              }
            };
            walk(this);
            return out;
          },
          getBoundingClientRect: () => ({ x: 10, y: 10, width: 400, height: 90 }),
          getClientRects: () => [{ width: 400, height: 90 }],
          animate: () => ({ cancel() {} }),
          focus() {},
        };
        return el;
      },
    };
    doc.body = doc.createElement('body');
    return doc;
  }

  const mainDoc = makeDoc('main');
  const shell = mainDoc.createElement('div');
  shell.id = 'shell';
  mainDoc.body.append(shell);
  for (const prefix of ['say', 'member', 'report']) {
    const comp = mainDoc.createElement('div');
    comp.id = prefix + 'Composer';
    comp.className = 'composer';
    const ta = mainDoc.createElement('textarea');
    ta.id = prefix + 'Input';
    const cright = mainDoc.createElement('div');
    cright.className = 'cright';
    const btn = mainDoc.createElement('button');
    btn.className = 'send-btn';
    cright.append(btn);
    comp.append(ta, cright);
    shell.append(comp);
  }
  const homeInput = mainDoc.createElement('textarea');
  homeInput.id = 'home-sayInput';
  shell.append(homeInput);

  const cloudDlg = mainDoc.createElement('dialog');
  cloudDlg.id = 'cloudSendDialog';
  const h3 = mainDoc.createElement('h3');
  const pRecip = mainDoc.createElement('p'); pRecip.dataset.recipient = '';
  const preMsg = mainDoc.createElement('pre'); preMsg.dataset.message = '';
  const cancelBtn = mainDoc.createElement('button'); cancelBtn.setAttribute('value', 'cancel');
  const sendBtn = mainDoc.createElement('button'); sendBtn.setAttribute('value', 'send');
  cloudDlg.append(h3, pRecip, preMsg, cancelBtn, sendBtn);
  mainDoc.body.append(cloudDlg);

  const popups = [];
  const win = {
    document: mainDoc,
    innerWidth: 1200,
    innerHeight: 800,
    ResizeObserver: class { observe() {} disconnect() {} },
    MutationObserver: class { observe() {} disconnect() {} },
    matchMedia: () => ({ matches: false, addEventListener() {} }),
    webkit: { messageHandlers: { fleet: { postMessage(p) { messages.push(p); } } } },
    FleetModuleTokens: { size: { gap: 8, snap: 10, overlap: 12 }, staleOpacity: 0.6, editTintPercent: 10, color: { light: {}, dark: {} } },
    Fleet: { tr: (s) => s, state: { lang: 'zh', features: {} }, afterComposition: () => false },
    FleetClient: { mountHomeComposer: () => () => {}, dockDetached() {} },
    open() {
      const pDoc = makeDoc('popup-' + popups.length);
      const origReplace = pDoc.body.replaceChildren.bind(pDoc.body);
      pDoc.body.replaceChildren = (...kids) => { origReplace(...kids); if (kids[0]) pDoc._slot = kids[0]; };
      const pop = {
        closed: false, innerWidth: 460, document: pDoc,
        ResizeObserver: win.ResizeObserver, MutationObserver: win.MutationObserver,
        webkit: { messageHandlers: { fleet: { postMessage(p) { messages.push(p); } } } },
        addEventListener() {}, removeEventListener() {},
        getComputedStyle: () => ({ getPropertyValue: () => '', rowGap: '0', paddingTop: '0', paddingBottom: '0', marginTop: '0', marginBottom: '0', minHeight: '24' }),
        close() { this.closed = true; },
      };
      pDoc.defaultView = pop;
      popups.push(pop);
      return pop;
    },
    addEventListener() {},
  };
  const fakeConsole = { error: (_m, _id, err) => { throw err || new Error(_m); } };
  new Function('window', 'document', 'innerWidth', 'innerHeight', 'ResizeObserver', 'MutationObserver', 'matchMedia', 'requestAnimationFrame', 'cancelAnimationFrame', 'setTimeout', 'clearTimeout', 'console', layoutJs)(
    win, mainDoc, 1200, 800, win.ResizeObserver, win.MutationObserver, win.matchMedia, () => 1, () => {}, () => 1, () => {}, fakeConsole,
  );
  const mcMod = { exports: {} };
  new Function('window', 'document', 'module', 'exports', memberChatJs)(win, mainDoc, mcMod, mcMod.exports);

  win.FleetModules.mount();
  win.FleetModules.restore({
    composer: { desktop: true, rect: { x: 0.2, y: 0.6, width: 0.4, height: 0.15 }, layer: 1 },
  });
  // In board mode, detached composer holds #sayComposer while #memberInput stays in mainDoc!
  win.FleetModules.context('board', '云端舰长', 'zh', 'cap-cloud');
  assert.equal(win.FleetModules.find('memberInput').ownerDocument, mainDoc);
  const anchor = win.FleetModules.activeComposerAnchor();
  assert.notEqual(anchor.ownerDocument, mainDoc);

  // If main window #home-* input is focused, anchor stays in mainDoc instead of jumping to desktop orb.
  mainDoc._focused = true;
  mainDoc.activeElement = homeInput;
  assert.equal(win.FleetModules.activeComposerAnchor(), homeInput);
  mainDoc._focused = false;
  mainDoc.activeElement = null;

  // Open cloud confirmation on desktop via activeComposerAnchor, then close externally via closeUsage().
  const pendingConfirm = win.MemberChat.confirmCloud(cloudDlg, '云端舰长', '请检查部署', win.FleetModules.activeComposerAnchor());
  assert.equal(cloudDlg.open, true);
  assert.notEqual(cloudDlg.ownerDocument, mainDoc);

  // External closeUsage() must close the dialog, resolve confirmCloud(false), and return cloudDlg to mainDoc!
  win.FleetModules.closeUsage();
  assert.equal(await pendingConfirm, false);
  assert.equal(cloudDlg.open, false);
  assert.equal(cloudDlg.ownerDocument, mainDoc);

  // Subsequent cloud confirmation must still work (not stuck open)!
  const secondConfirm = win.MemberChat.confirmCloud(cloudDlg, '云端舰长', '第二句', win.FleetModules.activeComposerAnchor());
  assert.equal(cloudDlg.open, true);
  cloudDlg.returnValue = 'send';
  cloudDlg.close();
  assert.equal(await secondConfirm, true);
});

test('主窗口与外置子窗中 reportMenu 和 terminalMore 均支持点击外部或按 Escape 收起并复位 aria-expanded', () => {
  const layoutJs = readFileSync(new URL('../Sources/FleetApp/Resources/web/module-layout.js', import.meta.url), 'utf8');
  const html = readFileSync(new URL('../Sources/FleetApp/Resources/web/client.html', import.meta.url), 'utf8');
  assert.match(layoutJs, /window\.FleetModules\.dismissMenusInDoc\?\.\(doc,\s*e\.target,\s*false\)/);
  assert.match(layoutJs, /window\.FleetModules\.dismissMenusInDoc\?\.\(doc,\s*null,\s*true\)/);
  assert.match(html, /function closeReportMenu\(/);
  assert.match(html, /function closeTerminalMore\(/);
  assert.match(html, /window\.FleetModules\.dismissMenusInDoc\s*=\s*dismissMenusInDoc/);

  // Extract and execute the helpers on mock main & popup documents
  const start = html.indexOf('function closeReportMenu(');
  const end = html.indexOf('document.addEventListener(\'pointerdown\'', start);
  assert.ok(start > 0 && end > start);
  const helperCode = html.slice(start, end);

  const mainDoc = { name: 'main', activeElement: null };
  const popupDoc = { name: 'popup', activeElement: null };
  let triggerFocused = 0, summaryFocused = 0;
  const reportEarlier = {
    ownerDocument: popupDoc,
    attrs: { 'aria-expanded': 'true' },
    setAttribute(k, v) { this.attrs[k] = String(v); },
    focus() { triggerFocused++; },
  };
  const menuItem = { ownerDocument: popupDoc };
  const reportMenu = {
    hidden: false,
    ownerDocument: popupDoc,
    contains(target) { return target === reportMenu || target === menuItem; },
  };
  const summaryEl = { focus() { summaryFocused++; } };
  const moreBtn = {};
  const terminalMore = {
    open: true,
    ownerDocument: mainDoc,
    contains(target) { return target === terminalMore || target === moreBtn; },
    querySelector(sel) { return sel === 'summary' ? summaryEl : null; },
  };
  mainDoc.getElementById = (id) => (id === 'reportEarlier' ? reportEarlier : id === 'terminalMore' ? terminalMore : null);
  const fakeWin = {
    FleetModules: {
      find(id) { return id === 'reportEarlier' ? reportEarlier : id === 'terminalMore' ? terminalMore : null; },
    },
  };
  const { dismissMenusInDoc } = new Function(
    'window', 'document', 'reportMenu',
    `${helperCode}\nreturn { closeReportMenu, closeTerminalMore, dismissMenusInDoc };`,
  )(fakeWin, mainDoc, reportMenu);

  // Clicking inside reportMenu keeps it open; clicking outside in popupDoc closes it & resets aria-expanded
  assert.equal(dismissMenusInDoc(popupDoc, menuItem, false), false);
  assert.equal(reportMenu.hidden, false);
  assert.equal(dismissMenusInDoc(popupDoc, { closest: () => null }, false), true);
  assert.equal(reportMenu.hidden, true);
  assert.equal(reportEarlier.attrs['aria-expanded'], 'false');

  // Escape inside popupDoc while focus is inside reportMenu closes and restores focus to #reportEarlier
  reportMenu.hidden = false;
  reportEarlier.attrs['aria-expanded'] = 'true';
  popupDoc.activeElement = menuItem;
  assert.equal(dismissMenusInDoc(popupDoc, null, true), true);
  assert.equal(reportMenu.hidden, true);
  assert.equal(reportEarlier.attrs['aria-expanded'], 'false');
  assert.equal(triggerFocused, 1);

  // Clicking outside #terminalMore in mainDoc closes it; Escape with focus inside restores summary focus
  assert.equal(dismissMenusInDoc(mainDoc, moreBtn, false), false);
  assert.equal(terminalMore.open, true);
  assert.equal(dismissMenusInDoc(mainDoc, {}, false), true);
  assert.equal(terminalMore.open, false);

  terminalMore.open = true;
  mainDoc.activeElement = moreBtn;
  assert.equal(dismissMenusInDoc(mainDoc, null, true), true);
  assert.equal(terminalMore.open, false);
  assert.equal(summaryFocused, 1);
});

test('外置桌面对话、书记日报与极简模式成员操作优先路由独立浮窗而非强拉隐藏主窗口', () => {
  const html = readFileSync(new URL('../Sources/FleetApp/Resources/web/client.html', import.meta.url), 'utf8');
  const sessionSwift = readFileSync(new URL('../Sources/FleetApp/FleetSession.swift', import.meta.url), 'utf8');
  const windowSwift = readFileSync(new URL('../Sources/FleetApp/ClientWindow.swift', import.meta.url), 'utf8');
  const bridgeSwift = readFileSync(new URL('../Sources/FleetApp/WebBridge.swift', import.meta.url), 'utf8');

  // 1. Desktop member view terminal buttons all route to beside-chat terminalWindow
  assert.match(html, /#desktopKeyWaitTerminal'\)\?\.addEventListener\('click',\s*openDesktopTerminal\)/);
  assert.match(html, /#desktopEmptyTerminal'\)\?\.addEventListener\('click',\s*openDesktopTerminal\)/);
  assert.doesNotMatch(html, /#desktopKeyWaitTerminal'\)\?\.addEventListener\('click',\s*viewMemberTerminal\)/);
  assert.doesNotMatch(html, /#desktopEmptyTerminal'\)\?\.addEventListener\('click',\s*viewMemberTerminal\)/);

  // 2. Menu bar showReport & detached #readDaily reveal floating report panel before falling back to main window
  assert.match(sessionSwift, /client\?\.openReportSurface\(\)/);
  assert.match(windowSwift, /func openReportSurface\(\)[\s\S]*?modules\.revealFloatingModules\(preferring:\s*\["report"\],\s*focus:\s*true\)/);
  assert.match(bridgeSwift, /case "revealReportSurface":[\s\S]*?onRevealReportSurface\?\(\)/);
  assert.match(html, /type:\s*'revealReportSurface'/);

  // 3. Minimal mode drawer member operations anchor to floating surface instead of forcing hidden main window
  assert.match(windowSwift, /request\["floating"\]\s*=\s*"1"/);
  assert.match(html, /if\s*\(data\?\.floating\s*&&\s*!data\.anchor\)/);
});

test('外置收起抽屉隐藏配额/座位/规矩/事项，合体配额扣除告警徽章宽度，playSignal 不跨文档混算坐标', () => {
  const css = readFileSync(new URL('../Sources/FleetApp/Resources/web/module-layout.css', import.meta.url), 'utf8');
  const layoutJs = readFileSync(new URL('../Sources/FleetApp/Resources/web/module-layout.js', import.meta.url), 'utf8');
  const html = readFileSync(new URL('../Sources/FleetApp/Resources/web/client.html', import.meta.url), 'utf8');

  for (const sel of ['#desktopMemberQuota', '#desktopSeat', '#desktopRules', '#desktopMemberMatters']) {
    assert.match(css, new RegExp(`member-joined\\.member-collapsed[\\s\\S]*?${sel}[\\s\\S]*?display:\\s*none\\s*!important`));
  }
  assert.match(css, /body\.module-pop\.quota-joined #quotaModule \.uc-meters\s*\{[^}]*flex:\s*1;[^}]*min-width:\s*0;[^}]*width:\s*auto;/);
  assert.match(layoutJs, /querySelectorAll\(':scope > \.uc-alert, :scope > \.uc-stale'\)/);
  assert.match(layoutJs, /Math\.max\(0,\s*popup\.innerWidth\s*-\s*extraWidth\)/);

  const sigMatch = html.match(/function playSignal\(ev\)\s*\{[\s\S]*?\n  \}/);
  assert.ok(sigMatch, 'playSignal should exist');
  assert.match(sigMatch[0], /targetDoc !== document/);
  assert.match(sigMatch[0], /fromEl\.ownerDocument === document/);
});

test('：书记日报的输入框归浮动输入框模块管——零件表、模板位置、配件、送达标记、收件人占位、上下文', () => {
  const html = webSource('client.html');
  const layoutJs = webSource('module-layout.js');

  // 模板：#reportComposer 在滚动区 #reportContent 外面。原来在里面，外置时跟着日报内容一起被搬走。
  assert.match(html, /<div class="log" id="reportScroll"><\/div>\s*<\/div>\s*<div class="composer-wrap">\s*<div class="composer" id="reportComposer">/);
  // 零件表里登记了它，外置输入框时才一起搬。
  assert.match(layoutJs, /\['composer', '输入框', 'Message', '#sayComposer', '#memberComposer', '#reportComposer'\]/);
  // 配件（发送键、回车那些）给日报输入框也装了一份。
  assert.match(html, /installAccessories\('say'\);\s*installAccessories\('member'\);\s*installAccessories\('report'\);/);
  // 日报的送达结果交给浮动输入框画标记。
  assert.match(html, /window\.FleetModules\?\.delivery\?\.\(reportInput,\s*status\);/);
  // 看日报时上下文是书记：收件人是书记（没认书记时占位说「还没认书记」，不是「先选择收件人」）。
  assert.match(html, /const secKey = R\?\.secretaryKey\?\.\(knownRoster\(\)\);/);
  assert.match(html, /const target = chatting \? \{key: snap\.key, name: snap\.name\} : viewingReport \? sec : main;/);
  assert.match(html, /window\.FleetModules\?\.context\(mode, mode === 'member' \|\| mode === 'board' \|\| mode === 'report' \? target\?\.name : null, lang, target\?\.key\);/);
  assert.match(layoutJs, /: selection === 'report'\s*\? tr\('还没认书记', 'No secretary yet'\)\s*: tr\('先选择收件人', 'Select a recipient'\);/);
  assert.match(layoutJs, /if \(id === 'composer' && b && !b\.popup && \(mode === 'member' \|\| mode === 'board' \|\| mode === 'report'\)\)\s*paintRecipient\(current\(b\)\);/);
});

test('：外置看板里点「查看原文」，原文框开在点它的那个文档的浮窗里；关的时候两边一起收', () => {
  const html = webSource('client.html');
  const layoutJs = webSource('module-layout.js');
  const css = webSource('module-layout.css');

  // 一、真跑 client.html 的 openDocModal／closeDocModal（内联脚本在 node 里起不来，把这两个函数单独拎出来跑）。
  const mainDoc = { name: 'main', activeElement: null };
  const boardDoc = { name: 'board' };
  const sourceSummary = { textContent: '' };
  const parts = {
    docPeople: { textContent: '' },
    docSource: { open: true, hidden: false, querySelector: () => sourceSummary },
  };
  mainDoc.getElementById = id => parts[id] || null;
  const docModal = { hidden: true, ownerDocument: mainDoc, querySelector: () => null };
  const docCloseBtn = { textContent: '', focus() {} };
  const calls = { open: [], close: [] };
  const window = { FleetModules: {
    openDialog: (anchor, node) => calls.open.push([anchor, node]),
    closeDialog: node => calls.close.push(node),
  } };
  const F = { state: { lang: 'zh' }, tr: text => text };
  const chatLog = { ownerDocument: mainDoc };
  const code = `let docTrigger = null;\n${braces(html, html.indexOf('function openDocModal('))}\n${
    braces(html, html.indexOf('function closeDocModal('))}\nreturn { openDocModal, closeDocModal, trigger: () => docTrigger };`;
  const { openDocModal, closeDocModal, trigger } = new Function(
    'F', 'document', 'window', 'chatLog', 'docModal', 'docTitle', 'docPath', 'docBody', 'docCloseBtn', code,
  )(F, mainDoc, window, chatLog, docModal, { textContent: '' }, { textContent: '' }, { textContent: '' }, docCloseBtn);
  const item = { doc: { content: '原文正文', heading: 'DOC-1', path: 'a/b.md' }, text: '一句话', from: '甲', to: '乙' };
  const docBtn = { ownerDocument: boardDoc, querySelector: () => null };
  const boardAnchor = { ownerDocument: boardDoc, querySelector: () => docBtn };

  // 锚在外置看板的文档里：开在那个文档的浮窗里，记下点的那颗按钮。
  openDocModal(item, boardAnchor);
  assert.deepEqual(calls.open, [[boardAnchor, docModal]]);
  assert.equal(docModal.hidden, false);
  assert.equal(trigger(), docBtn, '记下点的那颗按钮，关的时候把焦点还给它');

  // 锚在主窗文档里、或者没给锚点（退回看板聊天记录，在主窗）：不开浮窗。
  calls.open.length = 0;
  openDocModal(item, { ownerDocument: mainDoc, querySelector: () => null });
  openDocModal(item);
  assert.deepEqual(calls.open, [], '主窗里的锚不开浮窗');

  // 没给锚点、看板聊天记录自己在外置文档里：跟着它开。
  chatLog.ownerDocument = boardDoc;
  openDocModal(item);
  assert.deepEqual(calls.open, [[chatLog, docModal]], '没给锚点时跟着看板聊天记录的文档走');
  chatLog.ownerDocument = mainDoc;

  // 关：两边一起收，记下的按钮清掉。
  closeDocModal();
  assert.equal(docModal.hidden, true);
  assert.deepEqual(calls.close, [docModal]);
  assert.equal(trigger(), null);

  // 二、module-layout.js 这头（源码钉，开浮窗要真 window.open）：openDialog 把对话框开在锚所在的文档的浮窗里，
  //     closeDialog 只收这一个；Esc 和浮窗自己走人时都回叫 client.html 收原文框；原文框的浮窗宽 560。
  assert.match(layoutJs, /openDialog\(anchor,\s*node\)\s*\{\s*return openUsage\(anchor,\s*node,\s*true\);\s*\}/);
  assert.match(layoutJs, /closeDialog\(node\)\s*\{\s*if \(usageWindow\?\.node === node\) closeUsage\(\);\s*\}/);
  assert.match(layoutJs, /else if \(node\.id === 'docModal'\) window\.FleetClient\?\.closeDocModal\?\.\(\)/);
  assert.match(layoutJs, /if \(node\?\.id === 'docModal' && !node\.hidden\) window\.FleetClient\?\.closeDocModal\?\.\(\)/);
  assert.match(layoutJs, /const isDocModal = node\.id === 'docModal' \|\| node\.id === 'remoteRead';/);
  assert.match(layoutJs, /\} else if \(isDocModal\) \{\s*detail\.width = 560;/);
  assert.match(html, /closeDocModal\(\) \{ closeDocModal\(\); \},/);
  // 每一处「查看原文」的点击都把点的那颗按钮／那条气泡当锚点传进去（没有光传 item 的）。
  const callArgs = [...html.matchAll(/openDocModal\((item[^)]*)\)/g)].map(match => match[1]);
  assert.ok(callArgs.length >= 2, '模板里有「查看原文」的点击');
  for (const args of callArgs) assert.match(args, /^item, [A-Za-z_$][\w$]*$/, `openDocModal(${args}) 没带锚点`);
  assert.match(css, /body\.client-page\.module-dialog-detail #docModal\s*\{[^}]*position:\s*static;/);
});
