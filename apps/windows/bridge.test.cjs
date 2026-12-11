const test = require('node:test');
const assert = require('node:assert/strict');
const {nativeMessage} = require('./bridge');

test('a failed GET reports offline or completes the original transcript request', () => {
  let offline = false;
  const replies = [];
  const fleet = {receiveTranscript: (...args) => replies.push(args)};
  nativeMessage({type:'fetchBoard'}, fleet, () => { offline = true; });
  nativeMessage({type:'fetchTranscript', id:'page'}, fleet);
  assert.equal(offline, true);
  assert.deepEqual(replies, [['page', null]]);
});

test('window notifications have no side effects', () => {
  for (const type of ['ready', 'memberOpened', 'setLang', 'fetchUsage']) nativeMessage({type});
});

test('all write, native-only and unknown messages fail closed', () => {
  for (const type of ['say', 'saveAttachment', 'setAutoHandoff', 'setHandoffPercent', 'setTeamHandoffPercent',
    'matterAck', 'matterAnswer', 'sendQueuedNow', 'setModel', 'setEffort', 'setRole', 'newSecretary', 'newCaptain', 'importFleet', 'openTerminal', 'unknown']) {
    assert.throws(() => nativeMessage({type}), /Read-only/);
  }
});
