import assert from 'node:assert/strict';
import test from 'node:test';

import { memberGroups, memberView, setRailUsage, Fleet } from '../Sources/FleetApp/Resources/web/fleet.js';

function lead(key, rank, state) {
  return { id: key, key, lead: true, rank, state, isOwner: false, captainKey: '' };
}

function crew(key, captainKey, state) {
  return { id: key, key, lead: false, state, captainKey, isOwner: false };
}

test('左栏层不变：干活的排本层最前，其次按次数，舰员也一样', () => {
  const nodes = [
    { id: 'owner', isOwner: true, lead: false, state: 'idle' },
    lead('sec-b', '书记', 'idle'),
    lead('sec-a', '书记', 'working'),
    lead('low', '舰长', 'working'),
    lead('high', '舰长', 'idle'),
    lead('mid', '舰长', 'idle'),
    crew('crew-busy', 'high', 'working'),
    crew('crew-often', 'high', 'idle'),
    crew('crew-rare', 'high', 'idle'),
  ];
  const usage = {
    high: 1, 'crew-often': 6, 'crew-rare': 1, mid: 2, low: 0, 'sec-b': 4, 'sec-a': 0,
  };
  const groups = memberGroups(nodes, usage);
  assert.equal(groups.owner.id, 'owner');
  assert.deepEqual(groups.cells.map((cell) => cell.lead.key), ['sec-a', 'sec-b', 'low', 'high', 'mid']);
  assert.deepEqual(groups.cells.find((cell) => cell.lead.key === 'high').crew.map((node) => node.key),
    ['crew-busy', 'crew-often', 'crew-rare']);
});

test('没人在干活、也没有次数时，左栏保持原来的顺序', () => {
  const nodes = [
    lead('sec-b', '书记', 'idle'),
    lead('sec-a', '书记', 'idle'),
    lead('low', '舰长', 'idle'),
    lead('high', '舰长', 'idle'),
    crew('crew-often', 'high', 'idle'),
    crew('crew-rare', 'high', 'idle'),
  ];
  const groups = memberGroups(nodes);
  assert.deepEqual(groups.cells.map((cell) => cell.lead.key), ['sec-b', 'sec-a', 'low', 'high']);
  assert.deepEqual(groups.cells[3].crew.map((node) => node.key), ['crew-often', 'crew-rare']);
});

test('次数一样时留着清单里的先后', () => {
  const nodes = [
    lead('helm', '舰长', 'idle'),
    lead('prod', '舰长', 'idle'),
  ];
  const groups = memberGroups(nodes, { helm: 3, prod: 3 });
  assert.deepEqual(groups.cells.map((cell) => cell.lead.key), ['helm', 'prod']);
});

test('舰长的次数算上名下舰员，干活的舰长仍排在用得更多但闲着的前面', () => {
  const members = [
    { key: 'clerk', name: '书记', role: 'secretary' },
    { key: 'helm', name: '主舰长', role: 'captain', main: true },
    { key: 'prod', name: '生产舰长', role: 'captain', live: 'busy' },
    { key: 'qa', name: '测试舰长', role: 'captain' },
    { key: 'hand', name: '常客', role: 'crew', captain: 'helm' },
    { key: 'rush', name: '赶工', role: 'crew', captain: 'helm', live: 'busy' },
  ];
  const groups = memberGroups(memberView({ questions: [], crew: [] }, members), {
    qa: 9, helm: 1, hand: 4, prod: 0, rush: 0,
  });
  assert.deepEqual(groups.cells.map((cell) => cell.lead.key), ['clerk', 'helm', 'prod', 'qa']);
  assert.equal(groups.cells[1].lead.state, 'working');
  assert.equal(groups.cells[2].lead.state, 'working');
  assert.deepEqual(groups.cells[1].crew.map((node) => node.key), ['rush', 'hand']);
});

test('同一份次数再推一次不换对象', () => {
  const saved = Fleet.state.railUsage;
  try {
    setRailUsage({ helm: 2, prod: 1 });
    const frozen = Fleet.state.railUsage;
    assert.deepEqual(frozen, { helm: 2, prod: 1 });
    setRailUsage({ prod: 1, helm: 2 });
    assert.equal(Fleet.state.railUsage, frozen);
  } finally {
    Fleet.state.railUsage = saved;
  }
});
