import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import secretary from '../Sources/FleetApp/Resources/web/secretary.js';
import switches from '../Sources/FleetApp/Resources/web/switches.js';

function documentFor() {
  const document = {};
  document.createElement = (tag) => {
    const node = {
      tag,
      className: '',
      textContent: '',
      id: '',
      type: '',
      name: '',
      value: '',
      checked: false,
      disabled: false,
      title: '',
      hidden: false,
      dataset: {},
      attrs: {},
      children: [],
      setAttribute(key, value) { this.attrs[key] = value; },
      append(...kids) { this.children.push(...kids); },
      appendChild(kid) { this.children.push(kid); return kid; },
      replaceChildren(...kids) { this.children = [...kids]; },
    };
    Object.defineProperty(node, 'ownerDocument', { get: () => document });
    return node;
  };
  return document;
}

function text(node) {
  return `${node.textContent || ''}${(node.children || []).map(text).join('')}`;
}

function collect(node, bag = []) {
  bag.push(node);
  for (const child of node.children || []) collect(child, bag);
  return bag;
}

const claudeWhy = 'Claude Code 换模型会改掉这台电脑上所有新会话的默认，先不开。'
  + 'Claude Code 换推理强度会改掉这台电脑上所有新会话的默认，先不开';

test('no secretary opens the two-step dialog, and a secretary keeps it closed', () => {
  const people = [{ key: 'lead', name: '主舰长', role: 'captain', vendor: 'Claude' }];
  assert.equal(secretary.shouldAsk(people, false), true);
  assert.equal(secretary.shouldAsk(null, false), false);
  assert.equal(secretary.shouldAsk(people, true), false);
  assert.equal(secretary.hasSecretary([{ key: 'clerk', role: 'secretary' }]), true);
  assert.equal(secretary.shouldAsk([{ key: 'clerk', role: 'secretary' }, ...people], false), false);
  assert.deepEqual(secretary.roster(null, { members: people }), people);
  assert.deepEqual(secretary.roster([], { members: people }), []);

  const document = documentFor();
  const parent = document.createElement('div');
  const choices = secretary.choices(people, [{ key: 'lead', name: '主舰长', vendor: 'Claude', status: '在干活' }]);
  secretary.render(parent, { ask: true, step: 1, choices, selected: 'lead', lang: 'zh' });
  assert.equal(parent.hidden, false);
  assert.match(text(parent), /先认一下书记/);
  assert.match(text(parent), /还没有书记，新开一位/);
  assert.doesNotMatch(text(parent), /让书记开舰长/);

  secretary.render(parent, { ask: true, step: 2, choices, selected: 'lead', lang: 'zh' });
  assert.match(text(parent), /以后舰长、舰员由书记去开/);
  assert.match(text(parent), /新建舰长/);
  assert.doesNotMatch(text(parent), /让书记开舰长/);
  assert.equal(collect(parent).some((node) => node.name === 'sec'), false);

  secretary.render(parent, { ask: false, lang: 'zh' });
  assert.equal(parent.hidden, true);
  assert.equal(text(parent), '');
});

test('picking someone sends a role change, and opening a new secretary uses the existing path', () => {
  assert.deepEqual(secretary.roleMessage('one', 'lead'), {
    type: 'setRole', id: 'one', key: 'lead', role: 'secretary',
  });
  assert.equal(secretary.roleMessage('one', 'new'), null);
  assert.equal(secretary.roleMessage('', 'lead'), null);
  assert.deepEqual(secretary.openMessage(), { type: 'newSecretary' });
});

test('the three switches render gray, with the handoff reason in the text', () => {
  const document = documentFor();
  const models = document.createElement('div');
  const handoff = document.createElement('div');
  const controls = switches.controls({
    vendor: 'Claude',
    settings: {
      model: 'recorded-model', effort: 'high',
      can: { model: false, effort: false, handoff: false },
      why: claudeWhy,
      why_handoff: '这类会话交接管家管不了',
    },
    autoHandoff: false,
  });
  switches.render({ models, handoff }, controls);
  const buttons = collect(models).filter((node) => node.tag === 'button');
  assert.equal(buttons.length, 2);
  assert.equal(buttons.every((button) => button.disabled), true);
  assert.match(buttons[0].title, /所有新会话的默认/);
  assert.match(buttons[1].title, /所有新会话的默认/);
  const note = collect(handoff).find((node) => node.textContent === '这类会话交接管家管不了');
  const input = collect(handoff).find((node) => node.tag === 'input');
  assert.equal(input.disabled, true);
  assert.equal(note.className, 'switch-note');
});

test('the client connects handoff and role replies and keeps the new-captain button', () => {
  const page = readFileSync(new URL('../Sources/FleetApp/Resources/web/client.html', import.meta.url), 'utf8');
  const role = readFileSync(new URL('../Sources/FleetApp/Resources/web/secretary.js', import.meta.url), 'utf8');
  assert.match(page, /handoff\.change\(snap\.key, on, controls\.handoff\.value\)/);
  assert.match(page, /handoffMeter: member\?\.handoff_meter/);
  assert.match(page, /handoff\?\.result\(id, status, reason\)/);
  assert.match(page, /secretary\.js/);
  assert.match(page, /roleMessage/);
  assert.match(role, /type: 'setRole'/);
  assert.match(page, /id="newCaptainBtn"/);
  assert.match(page, /type: 'newCaptain'/);
});
