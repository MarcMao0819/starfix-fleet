import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { createRequire } from 'node:module';
import { runInNewContext } from 'node:vm';

const require = createRequire(import.meta.url);
const { compose, filesFrom, createTray, LIMIT } = require('../Sources/FleetApp/Resources/web/attach.js');
const { Fleet } = require('../Sources/FleetApp/Resources/web/fleet.js');

// A small DOM double: enough for the tray to render chips and listen for paste and drop.
class Node {
  constructor(document, tag) {
    this.ownerDocument = document;
    this.tag = tag;
    this.children = [];
    this.attributes = {};
    this.events = {};
    this.hidden = false;
    this.className = '';
    this.parentNode = null;
    const classes = new Set();
    this.classList = { add: name => classes.add(name), remove: name => classes.delete(name), contains: name => classes.has(name) };
  }

  append(...children) { for (const c of children) { if (c && typeof c === "object") c.parentNode = this; } this.children.push(...children); }
  contains(other) { if (!other) return false; if (other === this) return true; return this.children.some(c => c && typeof c === "object" && (c === other || (typeof c.contains === "function" && c.contains(other)))); }
  remove() { if (this.parentNode && Array.isArray(this.parentNode.children)) { const i = this.parentNode.children.indexOf(this); if (i >= 0) this.parentNode.children.splice(i, 1); this.parentNode = null; } }
  replaceChildren(...children) { this.children = children; }
  insertBefore(node, before) {
    node.parentNode = this;
    this.children.splice(Math.max(0, this.children.indexOf(before)), 0, node);
  }
  set textContent(text) { this.children = [text]; }
  get textContent() { return this.children.map(child => typeof child === 'string' ? child : child.textContent).join(''); }
  setAttribute(key, value) { this.attributes[key] = value; }
  addEventListener(event, handler) { this.events[event] = handler; }
  focus() {}
}

function fixture(post = () => true) {
  const document = { createElement: tag => new Node(document, tag) };
  const form = document.createElement('form');
  const well = document.createElement('div');
  const input = document.createElement('textarea');
  form.append(well);
  well.parentNode = form;
  const sent = [];
  const tray = createTray({ input, well, post: message => { sent.push(message); return post(message); } });
  return { input, well, tray, sent };
}

function file(name, type, size = 4) {
  return { name, type, size, body: 'x'.repeat(Math.min(size, 8)) };
}

function paste(input, files) {
  let prevented = false;
  input.events.paste({
    clipboardData: { items: files.map(f => ({ kind: 'file', getAsFile: () => f })), files },
    preventDefault: () => { prevented = true; },
  });
  return prevented;
}

const settle = () => new Promise(resolve => setTimeout(resolve, 0));

globalThis.FileReader = class {
  readAsDataURL(f) {
    this.result = `data:${f.type || 'application/octet-stream'};base64,${Buffer.from(f.body).toString('base64')}`;
    setTimeout(() => this.onload(), 0);
  }
};

test('message keeps the text first and one saved path per line', () => {
  const items = [
    { image: true, path: '/fleet/attachments/day/图片.png' },
    { image: false, path: '/fleet/attachments/day/notes.pdf' },
    { image: true, path: '' },
  ];
  assert.equal(compose('  看这张  ', items),
    '看这张\n\n[图片] /fleet/attachments/day/图片.png\n[文件] /fleet/attachments/day/notes.pdf');
  assert.equal(compose('', items.slice(0, 1), 'en'), '[Image] /fleet/attachments/day/图片.png');
  assert.equal(compose('only text', []), 'only text');
});

test('files come from clipboard items, or from the file list when there are none', () => {
  const picture = file('a.png', 'image/png');
  assert.deepEqual(filesFrom({ items: [{ kind: 'string' }, { kind: 'file', getAsFile: () => picture }] }), [picture]);
  assert.deepEqual(filesFrom({ items: [{ kind: 'string' }], files: [picture] }), [picture]);
  assert.deepEqual(filesFrom(null), []);
});

test('a pasted picture is saved by the app and then rides along', async () => {
  const { input, tray, sent } = fixture();
  assert.equal(tray.element.hidden, true);
  assert.equal(paste(input, [file('shot.png', 'image/png')]), true);
  await settle();
  await settle();
  assert.equal(sent.length, 1);
  assert.equal(sent[0].type, 'saveAttachment');
  assert.equal(sent[0].mime, 'image/png');
  assert.equal(Buffer.from(sent[0].data, 'base64').toString(), 'xxxx');
  assert.equal(tray.element.hidden, false);
  assert.equal(tray.saving(), true);
  assert.match(tray.element.textContent, /存着/);
  assert.equal(tray.receive({ id: sent[0].id, path: '/fleet/attachments/day/shot.png' }), true);
  assert.equal(tray.saving(), false);
  assert.deepEqual(tray.ready().map(a => a.path), ['/fleet/attachments/day/shot.png']);
  assert.equal(tray.receive({ id: 'unknown', path: '/x' }), false);
  tray.clear();
  assert.equal(tray.element.hidden, true);
  assert.deepEqual(tray.ready(), []);
});

test('plain-text paste is left to the input', () => {
  const { input, sent } = fixture();
  assert.equal(paste(input, []), false);
  assert.equal(sent.length, 0);
});

test('too large, refused or failed saves say so and are not sent', async () => {
  const big = fixture();
  paste(big.input, [file('huge.mov', 'video/quicktime', LIMIT + 1)]);
  await settle();
  assert.equal(big.sent.length, 0);
  assert.match(big.tray.element.textContent, /太大了/);
  assert.equal(big.tray.saving(), false);

  const refused = fixture(() => false);
  paste(refused.input, [file('a.txt', 'text/plain')]);
  await settle();
  await settle();
  assert.match(refused.tray.element.textContent, /没存上/);
  assert.deepEqual(refused.tray.ready(), []);

  const failed = fixture();
  paste(failed.input, [file('b.txt', 'text/plain')]);
  await settle();
  await settle();
  failed.tray.receive({ id: failed.sent[0].id, error: 'failed' });
  assert.match(failed.tray.element.textContent, /没存上/);
  assert.equal(failed.tray.saving(), false);
});

test('dropping files onto the input area adds them', async () => {
  const { well, tray, sent } = fixture();
  let prevented = false;
  well.events.dragover({ dataTransfer: { types: ['Files'] }, preventDefault: () => { prevented = true; } });
  assert.equal(prevented, true);
  assert.equal(well.classList.contains('dropping'), true);
  well.events.drop({ dataTransfer: { files: [file('c.pdf', 'application/pdf')] }, preventDefault() {} });
  assert.equal(well.classList.contains('dropping'), false);
  await settle();
  await settle();
  assert.equal(sent.length, 1);
  assert.equal(tray.element.hidden, false);
});

test('a batch of attachments stays with its original tray through delayed reads and replies', async () => {
  const { tray, sent } = fixture();
  const a = [];
  const b = [];
  tray.show(a);
  const reading = tray.add([file('one.txt', 'text/plain'), file('two.txt', 'text/plain')]);
  tray.show(b);
  await reading;
  assert.equal(sent.length, 2);
  for (const msg of sent) tray.receive({ id: msg.id, path: '/demo/' + msg.name });
  assert.equal(tray.element.hidden, true);
  assert.deepEqual(b, []);
  tray.show(a);
  assert.deepEqual(tray.ready().map(item => item.name), ['one.txt', 'two.txt']);
  assert.equal(tray.saving(), false);
});

test('dragleave inside well children keeps dropping class and mountView unmount removes cloned tray', () => {
  const { input, well, tray } = fixture();
  well.append(input);
  well.events.dragover({ dataTransfer: { types: ['Files'] }, preventDefault() {} });
  assert.equal(well.classList.contains('dropping'), true);
  well.events.dragleave({ relatedTarget: input });
  assert.equal(well.classList.contains('dropping'), true, 'entering child input should not clear dropping');
  well.events.dragleave({ relatedTarget: null });
  assert.equal(well.classList.contains('dropping'), false);

  const doc2 = well.ownerDocument;
  const form2 = doc2.createElement('form');
  const well2 = doc2.createElement('div');
  const input2 = doc2.createElement('textarea');
  form2.append(well2);
  const unmount = tray.mountView(input2, well2);
  assert.equal(form2.children.length, 2, 'mounted cloned tray inserted before well2');
  unmount();
  assert.equal(form2.children.length, 1, 'unmounting cloned view removes tray element from DOM');
});

test('orb file drop on report page with detached composer returns false without throwing and shows zh/en rejection hint', () => {
  const html = readFileSync(new URL('../Sources/FleetApp/Resources/web/client.html', import.meta.url), 'utf8');
  const reserveMatch = html.match(/reserveDroppedFiles\(files\) \{[\s\S]*?\n    \},/);
  const rejectedMatch = html.match(/dropRejected\(\) \{[\s\S]*?\n    \},/);
  assert.ok(reserveMatch, 'reserveDroppedFiles must exist in client.html');
  assert.ok(rejectedMatch, 'dropRejected must exist in client.html');
  assert.doesNotMatch(reserveMatch[0], /\breportTray\b/);

  const mainDoc = {};
  const memberInput = { ownerDocument: mainDoc, getClientRects: () => [] };
  const sayInput = { ownerDocument: mainDoc, getClientRects: () => [] };
  const memberReserved = [];
  const sayReserved = [];
  const sayNote = { textContent: '' };
  const matterNotice = { hidden: true, textContent: '' };
  const ctx = {
    document: mainDoc,
    memberInput,
    sayInput,
    memberTray: { reserve: files => memberReserved.push(files) },
    sayTray: { reserve: files => sayReserved.push(files) },
    sayNote,
    matterNotice,
    viewingMatters: false,
    viewingReport: true,
    boundMember: '',
    window: { FleetModules: { composerOnDesktop: () => true } },
    F: { tr: Fleet.tr, state: { lang: 'zh' } },
  };
  const bridge = runInNewContext(`({ ${reserveMatch[0]}\n${rejectedMatch[0]} })`, ctx);
  const dropped = [file('shot.png', 'image/png')];

  assert.equal(bridge.reserveDroppedFiles(dropped), false);
  ctx.boundMember = 'cap';
  assert.equal(bridge.reserveDroppedFiles(dropped), false);
  assert.equal(memberReserved.length, 0);
  assert.equal(sayReserved.length, 0);

  bridge.dropRejected();
  assert.equal(sayNote.textContent, '请先切到具体成员再拖入文件');
  assert.equal(sayNote.textContent.includes('日报'), false);
  assert.equal(matterNotice.hidden, true);

  ctx.F.state.lang = 'en';
  bridge.dropRejected();
  assert.equal(sayNote.textContent, 'Switch to a person before dropping files');
  assert.doesNotMatch(sayNote.textContent, /daily report/i);

  // Detached composer fallback still works off the report page.
  ctx.viewingReport = false;
  ctx.boundMember = 'cap';
  assert.equal(bridge.reserveDroppedFiles(dropped), true);
  assert.deepEqual(memberReserved, [dropped]);
  assert.equal(sayReserved.length, 0);

  ctx.boundMember = '';
  assert.equal(bridge.reserveDroppedFiles(dropped), true);
  assert.deepEqual(sayReserved, [dropped]);
});
