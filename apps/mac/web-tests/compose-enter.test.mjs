import assert from 'node:assert/strict';
import test from 'node:test';

import { bindEnterToSend, COMPOSE_ENTER_MS } from '../Sources/FleetApp/Resources/web/fleet.js';

function fakeInput() {
  const listeners = new Map();
  return {
    addEventListener(type, fn) {
      const list = listeners.get(type) || [];
      list.push(fn);
      listeners.set(type, list);
    },
    fire(type, event) {
      for (const fn of listeners.get(type) || []) fn(event);
    },
  };
}

function harness() {
  let now = 1000;
  const input = fakeInput();
  const sent = [];
  bindEnterToSend(input, () => sent.push(now), () => now);
  return { input, sent, at(ms) { now = ms; } };
}

function enter(extra) {
  const event = { key: 'Enter', keyCode: 13, isComposing: false, shiftKey: false, prevented: false, ...extra };
  event.preventDefault = () => { event.prevented = true; };
  return event;
}

test('组字中按回车不发送', () => {
  const box = harness();
  box.input.fire('compositionstart');
  const event = enter({ keyCode: 229, isComposing: true });
  box.input.fire('keydown', event);
  assert.equal(box.sent.length, 0);
  assert.equal(event.prevented, false);
});

test('组字结束那一下回车不发送', () => {
  const box = harness();
  box.input.fire('compositionstart');
  box.input.fire('compositionend');
  const ime = enter({ keyCode: 229, isComposing: false });
  box.input.fire('keydown', ime);
  assert.equal(box.sent.length, 0);
  assert.equal(ime.prevented, false);
  const follow = enter({ keyCode: 13, isComposing: false });
  box.input.fire('keydown', follow);
  assert.equal(box.sent.length, 0, '结束后极短时间内的回车仍算上屏');
  assert.equal(follow.prevented, false);
  box.at(1000 + COMPOSE_ENTER_MS);
  const later = enter();
  box.input.fire('keydown', later);
  assert.deepEqual(box.sent, [1000 + COMPOSE_ENTER_MS]);
});

test('不组字时回车发送，Shift+回车不发送', () => {
  const box = harness();
  const event = enter();
  box.input.fire('keydown', event);
  assert.deepEqual(box.sent, [1000]);
  assert.equal(event.prevented, true);
  const shifted = enter({ shiftKey: true });
  box.input.fire('keydown', shifted);
  assert.equal(box.sent.length, 1);
  assert.equal(shifted.prevented, false);
});
