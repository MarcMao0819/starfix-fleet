import assert from 'node:assert/strict';
import test from 'node:test';
import drafts from '../Sources/FleetApp/Resources/web/drafts.js';
import memberChat from '../Sources/FleetApp/Resources/web/member-chat.js';

function storage() {
  const data = new Map();
  return () => ({
    getItem: key => data.get(key),
    setItem: (key, value) => data.set(key, value),
    removeItem: key => data.delete(key),
  });
}

const input = (value, start = value.length, end = start) => ({
  value, selectionStart: start, selectionEnd: end, selectionDirection: 'backward',
});

test('switching people preserves text, selection and attachment-only drafts', () => {
  const store = drafts.createStore(storage());
  store.capture('a', input('first message', 2, 5));
  assert.equal(store.get('b').text, '');
  assert.equal(store.has('b'), false);
  store.get('b').files.push({ name: 'demo.pdf' });
  assert.equal(store.has('b'), true);
  assert.deepEqual(store.get('a'), {
    text: 'first message', start: 2, end: 5, direction: 'backward', files: [],
  });
});

test('the board and member reopen separately with only their text', () => {
  const disk = storage();
  const store = drafts.createStore(disk);
  store.capture('', input('board'));
  store.capture('captain', input('direct'));
  store.get('captain').files.push({ name: 'notes.pdf' });
  const reopened = drafts.createStore(disk);
  assert.equal(reopened.get('').text, 'board');
  assert.equal(reopened.get('captain').text, 'direct');
  assert.deepEqual(reopened.get('captain').files, []);
});

test('a roster update removes departed drafts from memory and disk', () => {
  const disk = storage();
  const store = drafts.createStore(disk);
  store.capture('a', input('departing'));
  store.capture('b', input('staying'));
  const file = { name: 'test.txt' };
  store.get('a').files.push(file);
  const released = [];
  store.retain(new Set(['b']), files => released.push(...files));
  assert.deepEqual(released, [file]);
  assert.equal(store.has('a'), false);
  const reopened = drafts.createStore(disk);
  assert.equal(reopened.has('a'), false);
  assert.equal(reopened.get('b').text, 'staying');
});

test('denied storage keeps the live drafts usable', () => {
  const store = drafts.createStore(() => { throw new Error('disabled'); });
  store.capture('a', input('hello'));
  const sent = store.take('a');
  assert.equal(store.has('a'), false);
  store.restore('a', sent);
  assert.equal(store.get('a').text, 'hello');
});

test('late and overlapping deliveries keep their recipient and can restore only once', () => {
  const session = memberChat.createSession();
  session.open('a');
  session.compose('one', '1');
  session.compose('two', '2');
  session.open('b');
  session.compose('three', '3');
  for (const [id, text, status] of [['2', 'two', 'draft-present'], ['1', 'one', 'busy']]) {
    const outcome = session.result(id, status);
    assert.equal(outcome.key, 'a');
    assert.equal(outcome.restore, text);
    assert.equal(session.result(id, status).matched, false);
    assert.equal(session.snapshot().noteStatus, 'sending');
  }
  assert.equal(session.open('a').noteStatus, 'draft-present');
  session.retain(new Set(['a']), () => {});
  assert.equal(session.result('3', 'failed').matched, false);
});

test('restoring a failed send keeps the newer text, selection and files', () => {
  const store = drafts.createStore(storage());
  store.capture('a', input('original'));
  store.get('a').files.push({ name: 'first' });
  const sent = store.take('a');
  store.capture('a', input('still typing', 1, 3));
  store.get('a').files.push({ name: 'second' });
  store.restore('a', sent);
  assert.deepEqual(store.get('a'), {
    text: 'still typing\noriginal', start: 1, end: 3, direction: 'backward',
    files: [{ name: 'second' }, { name: 'first' }],
  });
});

test('成员草稿记住编辑时的通道，重画、重开或迟到回填都不能改投', () => {
  const disk = storage();
  const store = drafts.createStore(disk);
  store.capture('a', input('给聊天室'), 'room');
  store.capture('a', input('给聊天室'));
  const reopened = drafts.createStore(disk);
  assert.equal(reopened.get('a').channel, 'room');
  const sent = reopened.take('a');
  reopened.restore('a', sent);
  assert.equal(reopened.get('a').channel, 'room');
  reopened.capture('a', input('给对话'), 'conversation');
  reopened.restore('a', sent);
  assert.equal(reopened.get('a').channel, 'mixed');
  reopened.capture('a', input('改好后发送'), 'conversation');
  assert.equal(reopened.get('a').channel, 'conversation');
  reopened.capture('a', input(''), 'conversation');
  assert.equal(reopened.get('a').channel, undefined);
});
