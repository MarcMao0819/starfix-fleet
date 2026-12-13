import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import switches from '../Sources/FleetApp/Resources/web/switches.js';

const claudeWhy = 'Claude Code 换模型会改掉这台电脑上所有新会话的默认，先不开。'
  + 'Claude Code 换推理强度会改掉这台电脑上所有新会话的默认，先不开';

test('Claude lists model and effort choices while keeping unavailable controls disabled', () => {
  const settings = {
    model: 'recorded-model', effort: 'xhigh', can: { model: false, effort: false, handoff: true }, why: claudeWhy,
  };
  const { model, effort, handoff } = switches.controls({ vendor: 'Claude', settings, autoHandoff: false });
  assert.deepEqual(model.options.map(option => option.label), ['Opus 5.5', 'Sonnet 5.5', 'Haiku 5.5', 'Fable 5.2']);
  assert.deepEqual(effort.options.map(option => option.value), ['low', 'medium', 'high', 'xhigh', 'max']);
  assert.equal(model.valueLabel, 'recorded-model');
  assert.equal(effort.value, 'xhigh');
  assert.equal(effort.valueLabel, '很高');
  assert.equal(model.disabled, true);
  assert.equal(model.title, 'Claude Code 换模型会改掉这台电脑上所有新会话的默认，先不开');
  assert.equal(effort.disabled, true);
  assert.match(effort.title, /所有新会话的默认/);
  assert.equal(handoff.disabled, false);
  assert.equal(handoff.value, false);
  assert.equal(handoff.valueLabel, '关闭');
  assert.equal(handoff.title, '');
});

test('Codex shows the recorded model, stays gray, and says to change it in its own window', () => {
  const settings = {
    model: 'provider-model', effort: null, can: { handoff: false },
    why: '要在它自己的窗口里用 /model 选', why_handoff: '这类会话交接管家管不了',
  };
  const english = switches.controls({ vendor: 'codex', settings, lang: 'en' });
  assert.deepEqual(english.model.options, []);
  assert.equal(english.model.value, 'provider-model');
  assert.equal(english.model.disabled, true);
  assert.equal(english.model.title, 'Use /model in the agent’s own window.');
  assert.equal(english.effort.valueLabel, 'Unknown');
  const chinese = switches.controls({ vendor: 'Codex', settings });
  assert.equal(chinese.model.valueLabel, 'provider-model');
  assert.equal(chinese.model.disabled, true);
  assert.equal(chinese.model.title, '要在它自己的窗口里换');
  assert.equal(chinese.effort.disabled, true);
  assert.equal(chinese.handoff.disabled, true);
  assert.equal(chinese.handoff.note, '这类会话交接管家管不了');
});

test('Cursor and unreadable values show as unknown and stay gray', () => {
  const settings = { model: 'provider-model', effort: 'high', can: {}, why: '要在它自己的窗口里用 /model 选' };
  for (const vendor of ['cursor', 'cursor-agent', 'Cursor']) {
    const { model, effort } = switches.controls({ vendor, settings });
    assert.equal(model.valueLabel, '未知');
    assert.equal(effort.valueLabel, '未知');
    assert.equal(model.disabled, true);
    assert.equal(effort.disabled, true);
  }
  const missing = switches.controls({ vendor: 'Claude' });
  assert.equal(missing.model.valueLabel, '未知');
  assert.equal(missing.effort.valueLabel, '未知');
  assert.equal(missing.model.disabled, true);
});

test('auto handoff stays gray and the reason is a visible note, not only a hover title', () => {
  const settings = {
    can: { model: false, effort: false, handoff: false },
    why: claudeWhy,
    why_handoff: '这类会话交接管家管不了',
  };
  const { model, effort, handoff } = switches.controls({ vendor: 'Claude', settings, autoHandoff: true });
  assert.equal(model.disabled, true);
  assert.match(model.title, /所有新会话的默认/);
  assert.equal(effort.disabled, true);
  assert.match(effort.title, /所有新会话的默认/);
  assert.equal(handoff.disabled, true);
  assert.equal(handoff.value, true);
  assert.equal(handoff.note, '这类会话交接管家管不了');
});

test('settings default to disabled and handoff preserves the unset state', () => {
  const missing = switches.controls();
  assert.equal(missing.model.disabled, true);
  assert.equal(missing.effort.disabled, true);
  assert.equal(missing.handoff.disabled, true);
  assert.equal(missing.handoff.value, null);
  assert.equal(missing.handoff.valueLabel, '未设置（照管家名单）');
  assert.equal(switches.controls({ autoHandoff: true, lang: 'en' }).handoff.valueLabel, 'On');
  assert.equal(switches.controls({ settings: { can: { handoff: false }, why: '成员未登记' } }).handoff.title, '成员未登记');
});

test('handoff shows the steward readback only for eligible members with a known status', () => {
  const settings = { can: { handoff: true } };
  for (const [handoffStatus, copy] of [
    ['watching', '在盯'], ['unwatched', '没在盯'], ['stopped', '交接管家没在跑'],
    ['window_unknown', '上下文窗口不明'],
    [undefined, undefined],
  ]) {
    assert.equal(switches.controls({ settings, handoffStatus }).handoff.status, copy);
  }
  assert.equal(switches.controls({ handoffStatus: 'watching' }).handoff.status, undefined);
  const conflict = switches.controls({ settings, handoffStatus: 'window_unknown', handoffMeter: { window_conflict: true } });
  assert.equal(conflict.handoff.status, '窗口上限冲突，已暂停通知');
  assert.equal(conflict.line.note, conflict.handoff.status);
});

test('英文界面分别显示窗口不明和窗口冲突，交接线说明与状态一致', () => {
  for (const [conflict, text] of [
    [false, 'Context window unknown'],
    [true, 'Context limits disagree. Handoff notices paused.'],
  ]) {
    const controls = switches.controls({
      vendor: 'claude', settings: { can: { handoff: true } }, autoHandoff: true,
      handoffStatus: 'window_unknown', handoffMeter: { window_unknown: true, window_conflict: conflict },
      lang: 'en',
    });
    assert.equal(controls.handoff.status, text);
    assert.equal(controls.line.note, text);
  }
});

test('watching line names whichever threshold arrives first', () => {
  const settings = { can: { handoff: true } };
  const million = { threshold: { percent: 85, tokens: 400000 }, window: 1000000, tokens: 130003 };
  const narrow = { threshold: { percent: 85, tokens: 400000 }, window: 200000, tokens: 20000 };
  const missing = [
    { threshold: { percent: 85, tokens: 400000 } },
    { threshold: { percent: 85, tokens: 400000 }, used_percentage: 0, tokens: 0 },
    { threshold: { percent: 85, tokens: 400000 }, used_percentage: 13, tokens: 0 },
    { threshold: { percent: 85, tokens: 400000 }, tokens: 130000 },
  ];
  const read = (meter, lang) => switches.controls({
    settings, handoffStatus: 'watching', handoffMeter: meter, lang,
  }).handoff.status;

  assert.equal(read(million), '在盯，用到 40 万（约 40%）交接，现在 13 万');
  assert.equal(read(narrow), '在盯，用到 85%（约 17 万）交接，现在 2 万');
  assert.equal(read(missing[0]), '在盯，用到 40 万或 85% 交接');
  assert.equal(read(missing[1]), '在盯，用到 40 万或 85% 交接，现在 0 万');
  assert.equal(read(missing[2]), '在盯，用到 40 万或 85% 交接，现在 0 万');
  assert.equal(read(missing[3]), '在盯，用到 40 万或 85% 交接，现在 13 万');

  assert.equal(read(million, 'en'), 'Watching, hands off at 400k (about 40%), now 130k');
  assert.equal(read(narrow, 'en'), 'Watching, hands off at 85% (about 170k), now 20k');
  assert.equal(read(missing[0], 'en'), 'Watching, hands off at 400k or 85%');
  assert.equal(switches.controls({ settings, handoffStatus: 'unwatched', handoffMeter: million }).handoff.status, '没在盯');
  assert.equal(switches.controls({ settings, handoffStatus: 'stopped', handoffMeter: million }).handoff.status, '交接管家没在跑');
  assert.equal(switches.controls({
    settings: { can: { handoff: false } }, handoffStatus: 'watching', handoffMeter: million,
  }).handoff.status, undefined);
});

test('opening and closing handoff wait for native replies and a failure retains the board value', () => {
  const messages = [];
  let refreshes = 0;
  const handoff = switches.createHandoff((payload) => messages.push(payload), () => {}, () => refreshes++);
  const settings = { can: { handoff: true } };
  const view = (autoHandoff) => switches.controls({ settings, autoHandoff, handoffChange: handoff.state('lead') }).handoff;
  handoff.change('lead', true, null);
  assert.deepEqual(messages[0], { type: 'setAutoHandoff', key: 'lead', on: true, id: 'handoff-1' });
  assert.equal(view(null).pending, true);
  assert.equal(view(true).value, null);
  handoff.change('lead', false, null);
  assert.equal(messages.length, 1);
  assert.equal(handoff.result('role-1', 'delivered'), false);
  assert.equal(handoff.result('handoff-1', 'delivered'), true);
  assert.equal(refreshes, 1);
  assert.equal(view(true).value, true);
  handoff.change('lead', false, true);
  assert.deepEqual(messages[1], { type: 'setAutoHandoff', key: 'lead', on: false, id: 'handoff-2' });
  assert.equal(handoff.result('handoff-2', 'failed', '成员清单写入失败'), true);
  assert.equal(view(true).value, true);
  assert.equal(view(true).pending, false);
  assert.equal(view(true).feedback, '成员清单写入失败');
  assert.equal(refreshes, 1);
  handoff.change('lead', false, true);
  assert.equal(handoff.result('handoff-3', 'delivered'), true);
  assert.equal(refreshes, 2);
  assert.equal(view(false).value, false);
  assert.equal(view(false).feedback, '');
});

test('messages match the native bridge and carry a caller-provided id', () => {
  assert.deepEqual(switches.message('model', 'lead', 'haiku', 'one'),
    { type: 'setModel', key: 'lead', model: 'haiku', id: 'one' });
  assert.deepEqual(switches.message('model', 'lead', 'claude-fable-5-2[1m]'),
    { type: 'setModel', key: 'lead', model: 'claude-fable-5-2[1m]' });
  assert.deepEqual(switches.message('effort', 'lead', 'medium'),
    { type: 'setEffort', key: 'lead', effort: 'medium' });
  assert.deepEqual(switches.message('handoff', 'worker', false, 'two'),
    { type: 'setAutoHandoff', key: 'worker', on: false, id: 'two' });
  assert.equal(switches.message('model', 'lead', 'haiku\n/exit'), null);
  assert.equal(switches.message('model', 'lead', 'constructor'), null);
  assert.equal(switches.message('model', 'lead', ['haiku']), null);
  assert.equal(switches.message('effort', 'lead', 'extreme'), null);
  assert.equal(switches.message('handoff', 'worker', 'off'), null);
  assert.equal(switches.message('handoff', '', true), null);
});

function page() {
  const document = {};
  document.createElement = (tag) => {
    const node = {
      tag, className: '', textContent: '', value: '', disabled: false, title: '', selected: false, children: [],
      setAttribute() {},
      append(...kids) { this.children.push(...kids); },
      appendChild(kid) { this.children.push(kid); return kid; },
      replaceChildren(...kids) { this.children = [...kids]; },
      addEventListener() {},
    };
    Object.defineProperty(node, 'ownerDocument', { get: () => document });
    return node;
  };
  return {
    document,
    models: document.createElement('div'),
    handoff: document.createElement('div'),
    team: document.createElement('div'),
  };
}

function textOf(node) {
  return `${node.textContent || ''}${(node.children || []).map(textOf).join('')}`;
}

test('the handoff line is selectable while watching and visibly gray until then', () => {
  const settings = { can: { handoff: true } };
  const steps = ['', '20', '30', '40', '50', '60', '70', '80', '90'];
  const watching = switches.controls({ settings, handoffStatus: 'watching', handoffPercent: 40 });
  assert.equal(watching.line.disabled, false);
  assert.equal(watching.line.note, '');
  assert.equal(watching.line.value, '40');
  assert.deepEqual(watching.line.options.map((option) => option.value), steps);
  assert.equal(watching.line.options[0].label, '跟全队');

  const odd = switches.controls({ settings, handoffStatus: 'watching', handoffPercent: 15 }).line;
  assert.ok(odd.options.some((option) => option.value === '15' && option.label === '15%'));

  const host = page();
  switches.render({ models: host.models, handoff: host.handoff }, watching, () => {}, () => {});
  const open = host.handoff.children.find((node) => node.className === 'handoff-line');
  assert.equal(open.children.find((node) => node.tag === 'select').disabled, false);
  assert.equal(textOf(open).includes('先打开自动交接'), false);

  for (const handoffStatus of ['unwatched', 'stopped', undefined]) {
    const gray = switches.controls({ settings, handoffStatus }).line;
    assert.equal(gray.disabled, true);
    assert.equal(gray.note, '管家暂时没接上');
    const grayHost = page();
    switches.render({ models: grayHost.models, handoff: grayHost.handoff },
      switches.controls({ settings, handoffStatus }), () => {}, () => {});
    const field = grayHost.handoff.children.find((node) => node.className === 'handoff-line');
    assert.equal(field.children.find((node) => node.tag === 'select').disabled, true);
    assert.match(textOf(field), /管家暂时没接上/);
    assert.equal(textOf(field).includes('先打开自动交接'), false);
  }

  const english = switches.controls({ settings, handoffStatus: 'stopped', lang: 'en' }).line;
  assert.equal(english.note, 'The steward has not picked it up yet');
  assert.equal(english.options[0].label, 'Follow the fleet');
  assert.equal(switches.controls({
    settings: { can: { handoff: false } }, handoffStatus: 'watching', handoffPercent: 40,
  }).line, null);
  assert.equal(switches.controls({ handoffStatus: 'watching' }).line, null);
});

test('the gray handoff line asks to turn the switch on only while it is off', () => {
  const settings = { can: { handoff: true } };
  for (const [lang, openFirst, notPicked, unsetNote] of [
    ['zh', '先打开自动交接', '开关已开，管家暂时没接上', '管家暂时没接上'],
    ['en', 'Turn on auto handoff first', 'Auto handoff is on; the steward has not picked it up yet',
      'The steward has not picked it up yet'],
  ]) {
    for (const handoffStatus of ['unwatched', 'stopped']) {
      const on = switches.controls({ settings, autoHandoff: true, handoffStatus, lang });
      assert.equal(on.line.disabled, true);
      assert.equal(on.line.note, notPicked, `${lang} ${handoffStatus} on`);
      assert.equal(on.line.title, notPicked);
      const host = page();
      switches.render({ models: host.models, handoff: host.handoff }, on, () => {}, () => {});
      const field = host.handoff.children.find((node) => node.className === 'handoff-line');
      assert.equal(textOf(field).includes(openFirst), false);
      assert.equal(textOf(field).includes(notPicked), true);

      const off = switches.controls({ settings, autoHandoff: false, handoffStatus, lang });
      assert.equal(off.line.note, openFirst, `${lang} ${handoffStatus} off`);
      assert.equal(off.line.title, openFirst);

      // Unset leaves it to the steward's list, which is not the same as off.
      for (const unset of [{}, { autoHandoff: null }]) {
        const neutral = switches.controls({ settings, ...unset, handoffStatus, lang });
        assert.equal(neutral.line.note, unsetNote, `${lang} ${handoffStatus} ${JSON.stringify(unset)}`);
        assert.equal(neutral.line.title, unsetNote);
        const unsetHost = page();
        switches.render({ models: unsetHost.models, handoff: unsetHost.handoff }, neutral, () => {}, () => {});
        const unsetField = unsetHost.handoff.children.find((node) => node.className === 'handoff-line');
        assert.equal(textOf(unsetField).includes(unsetNote), true);
        assert.equal(textOf(unsetField).includes(openFirst), false);
        assert.equal(textOf(unsetField).includes(notPicked), false);
      }
    }
  }
});

test('percent-only echo and the idle line come from this person', () => {
  const settings = { can: { handoff: true } };
  const only = {
    threshold: { percent: 40 },
    tokens: 130000,
    window: 1000000,
    idle_trigger: { idle_minutes: 52, min_tokens: 200000, max_idle_minutes: 90 },
  };
  const view = switches.controls({ settings, handoffStatus: 'watching', handoffMeter: only });
  assert.equal(view.handoff.status, '在盯，用到 40% 交接，现在 13%');
  assert.equal(view.handoff.idle, '闲置 52 分钟、用量过 20 万也会交接');
  const english = switches.controls({ settings, handoffStatus: 'watching', handoffMeter: only, lang: 'en' });
  assert.equal(english.handoff.status, 'Watching, hands off at 40%, now 13%');
  assert.equal(english.handoff.idle, 'Also hands off after 52 min idle if usage is over 200k');
  assert.equal(switches.controls({
    settings, handoffStatus: 'watching', handoffMeter: { threshold: { percent: 40 } },
  }).handoff.status, '在盯，用到 40% 交接');
  assert.equal(switches.controls({
    settings, handoffStatus: 'watching',
    handoffMeter: { threshold: { percent: 85, tokens: 400000 }, used_percentage: 13, tokens: 130003 },
  }).handoff.idle, '');
  assert.equal(switches.controls({
    settings, handoffStatus: 'unwatched', handoffMeter: only,
  }).handoff.idle, undefined);
});

test('the fleet control names people who keep their own line', () => {
  const control = switches.team({ names: ['甲', '乙'] });
  assert.equal(control.value, '');
  assert.equal(control.options[0].label, '管家按模型默认');
  assert.equal(control.note, '只管 Claude 成员。这几位有自己的线，不跟着变：甲、乙');
  const english = switches.team({ percent: 30, names: ['A', 'B'], lang: 'en' });
  assert.equal(english.value, '30');
  assert.equal(english.options[0].label, 'Steward defaults by model');
  assert.equal(english.note, 'Applies to Claude members only. These people keep their own line: A, B');
  assert.equal(switches.team({ names: [] }).note, '只管 Claude 成员');
  assert.equal(switches.team({ names: ['  ', 4] }).note, '只管 Claude 成员');
  assert.equal(/[\u3400-\u9fff]/.test(english.note), false);

  const host = page();
  switches.renderTeam(host.team, control, () => {});
  assert.match(textOf(host.team), /这几位有自己的线，不跟着变：甲、乙/);
  assert.equal(host.team.children[0].children.find((node) => node.tag === 'select').disabled, false);
});

test('saving a line waits for the steward threshold, and a failure returns the previous choice', () => {
  const messages = [];
  let refreshes = 0;
  const settings = { can: { handoff: true } };
  const line = switches.createSetting('line', (payload) => {
    messages.push(payload);
    return true;
  }, () => {}, () => refreshes++);
  const before = { percent: 85, tokens: 400000 };
  line.change('lead', 40, null, switches.lineKey(before));
  assert.deepEqual(messages[0], { type: 'setHandoffPercent', key: 'lead', percent: 40, id: 'line-1' });
  const saving = switches.controls({
    settings, handoffStatus: 'watching', lineChange: line.state('lead'),
  }).line;
  assert.equal(saving.disabled, true);
  assert.equal(saving.value, '');
  assert.equal(saving.note, '');
  assert.equal(saving.feedback, '正在保存…');
  line.change('lead', 50, null, switches.lineKey(before));
  assert.equal(messages.length, 1);
  assert.equal(line.result('line-1', 'delivered'), true);
  assert.equal(refreshes, 1);
  const saved = switches.controls({
    settings, handoffStatus: 'watching', handoffPercent: 40, lineChange: line.state('lead'),
  }).line;
  assert.equal(saved.disabled, false);
  assert.equal(saved.value, '40');
  assert.equal(saved.feedback, '已保存，约 1 分钟内生效');
  assert.equal(line.settle('lead', switches.lineKey(before)), false);
  assert.equal(saved.feedback, '已保存，约 1 分钟内生效');
  assert.equal(line.settle('lead', switches.lineKey({ percent: 40 })), true);
  assert.equal(line.state('lead'), undefined);

  line.change('lead', null, 40, switches.lineKey({ percent: 40 }));
  assert.equal(messages[1].percent, null);
  assert.equal(messages[1].type, 'setHandoffPercent');
  assert.equal(line.result('line-2', 'failed', '成员清单写入失败'), true);
  const failed = switches.controls({
    settings, handoffStatus: 'watching', handoffPercent: 40, lineChange: line.state('lead'),
  }).line;
  assert.equal(failed.value, '40');
  assert.equal(failed.feedback, '成员清单写入失败');

  const offline = switches.createSetting('line', () => false, () => {}, () => {});
  offline.change('lead', 40, 30, switches.lineKey(before));
  const dropped = switches.controls({
    settings, handoffStatus: 'watching', handoffPercent: 30, lineChange: offline.state('lead'),
  }).line;
  assert.equal(dropped.value, '30');
  assert.match(dropped.feedback, /连不上 Starfix/);
});

test('the fleet line stays on the saved notice until a watched threshold changes', () => {
  const messages = [];
  const team = switches.createSetting('team', (payload) => {
    messages.push(payload);
    return true;
  }, () => {}, () => {});
  const board = { members: [{ key: 'a', handoff_meter: { threshold: { percent: 85, tokens: 400000 } } }] };
  team.change('team', 50, null, switches.boardLineSnapshot(board));
  assert.deepEqual(messages[0], { type: 'setTeamHandoffPercent', percent: 50, id: 'team-1' });
  assert.equal(team.result('other', 'delivered'), false);
  assert.equal(team.result('team-1', 'delivered'), true);
  const pending = switches.team({ percent: 50, names: ['自己的线'], change: team.state('team') });
  assert.equal(pending.value, '50');
  assert.equal(pending.feedback, '已保存，约 1 分钟内生效');
  assert.equal(pending.note, '只管 Claude 成员。这几位有自己的线，不跟着变：自己的线');
  const english = switches.team({ percent: 50, change: team.state('team'), lang: 'en' });
  assert.equal(english.feedback, 'Saved. It takes effect within about a minute.');
  assert.equal(team.settle('team', switches.boardLineSnapshot(board)), false);
  board.members[0].handoff_meter.used_percentage = 20;
  assert.equal(team.settle('team', switches.boardLineSnapshot(board)), false);
  board.members[0].handoff_meter.threshold = { percent: 50 };
  assert.equal(team.settle('team', switches.boardLineSnapshot(board)), true);
  assert.equal(team.state('team'), undefined);
});

test('the same API is available to a plain browser script', () => {
  const window = {};
  const script = readFileSync(new URL('../Sources/FleetApp/Resources/web/switches.js', import.meta.url), 'utf8');
  runInNewContext(script, { window });
  assert.equal(window.FleetSwitches.controls({ lang: 'en' }).model.label, 'Model');
  assert.equal(window.FleetSwitches.message('handoff', 'worker', true).on, true);
});

test('steward own-line members report own line instead of Follow the fleet so all three views agree', () => {
  const settings = { can: { handoff: true } };
  const customMeter = { threshold: { percent: 70, tokens: 600000 }, used_percentage: 20, tokens: 200000 };
  const ownZh = switches.controls({
    settings, handoffStatus: 'watching', handoffMeter: customMeter,
    teamHandoffPercent: 75, handoffFixed: ['蓝图舰长'], memberName: '蓝图舰长', lang: 'zh',
  });
  assert.equal(ownZh.line.ownLine, true);
  assert.equal(ownZh.line.value, '');
  assert.equal(ownZh.line.options[0].label, '自己的线（不跟全队）');

  const ownEn = switches.controls({
    settings, handoffStatus: 'watching', handoffMeter: customMeter,
    teamHandoffPercent: 75, handoffFixed: ['蓝图舰长'], memberName: '蓝图舰长', lang: 'en',
  });
  assert.equal(ownEn.line.ownLine, true);
  assert.equal(ownEn.line.options[0].label, 'Own line (not following fleet)');

  // Following fleet line (75%) -> shows 跟全队.
  const following = switches.controls({
    settings, handoffStatus: 'watching', handoffMeter: { threshold: { percent: 75 }, used_percentage: 20 },
    teamHandoffPercent: 75, handoffFixed: ['蓝图舰长'], memberName: '书记', lang: 'zh',
  });
  assert.equal(following.line.ownLine, false);
  assert.equal(following.line.options[0].label, '跟全队');

  // Following steward default (85% / 400k) when fleet percent is unset -> shows 跟全队.
  const followDefault = switches.controls({
    settings, handoffStatus: 'watching', handoffMeter: { threshold: { percent: 85, tokens: 400000 } },
    lang: 'zh',
  });
  assert.equal(followDefault.line.ownLine, false);
  assert.equal(followDefault.line.options[0].label, '跟全队');

  // Explicit Starfix percent override keeps 跟全队 as the clear/reset choice.
  const picked = switches.controls({
    settings, handoffStatus: 'watching', handoffPercent: 50, handoffMeter: { threshold: { percent: 50 } },
    teamHandoffPercent: 75, lang: 'zh',
  });
  assert.equal(picked.line.ownLine, false);
  assert.equal(picked.line.value, '50');
  assert.equal(picked.line.options[0].label, '跟全队');
});

test('only values taken from the Codex configuration carry a default label', () => {
  const settings = {model: 'from-record', effort: 'high', default_fields: ['effort']};
  for (const [lang, expected] of [['zh', '高（默认设置）'], ['en', 'High (default setting)']]) {
    const {model, effort} = switches.controls({vendor: 'Codex', settings, lang});
    assert.equal(model.valueLabel, 'from-record');
    assert.equal(effort.valueLabel, expected);
  }
});

test('Fable watching line ignores the statusline percentage', () => {
  const settings = { can: { handoff: true } };
  const read = meter => switches.controls({
    settings, handoffStatus: 'watching', handoffMeter: meter, lang: 'zh',
  }).handoff.status;
  const sample = { window: 1000000, threshold: { percent: 40 }, tokens: 200000, used_percentage: 50 };
  assert.equal(read(sample), '在盯，用到 40% 交接，现在 20%');
  assert.equal(read({ ...sample, tokens: 410000, used_percentage: 99 }), '在盯，用到 40% 交接，现在 41%');
  assert.equal(read({ ...sample, window: null }), '在盯，用到 40% 交接，现在 20 万');
});

test('watching line uses explicit window for zero and live usage, estimated markers, and swap mode', () => {
  const settings = { can: { handoff: true } };
  const read = (meter, lang) => switches.controls({
    settings, handoffStatus: 'watching', handoffMeter: meter, lang,
  }).handoff.status;

  const agyZero = { window: 1000000, threshold: { percent: 80, tokens: 150000 }, tokens: 0, used_percentage: 0 };
  assert.equal(read(agyZero, 'zh'), '在盯，用到 15 万（约 15%）交接，现在 0 万');
  assert.equal(read(agyZero, 'en'), 'Watching, hands off at 150k (about 15%), now 0k');

  const agyZeroPctOnly = { window: 1000000, threshold: { percent: 80, tokens: 150000 }, used_percentage: 0 };
  assert.equal(read(agyZeroPctOnly, 'zh'), '在盯，用到 15 万（约 15%）交接');
  assert.equal(read(agyZeroPctOnly, 'en'), 'Watching, hands off at 150k (about 15%)');

  const agyLive = { window: 1000000, threshold: { percent: 80, tokens: 150000 }, tokens: 90000 };
  assert.equal(read(agyLive, 'zh'), '在盯，用到 15 万（约 15%）交接，现在 9 万');
  assert.equal(read(agyLive, 'en'), 'Watching, hands off at 150k (about 15%), now 90k');

  const agyNoUsage = { window: 1000000, threshold: { percent: 80, tokens: 150000 }, estimated: true };
  assert.equal(read(agyNoUsage, 'zh'), '在盯，用到 15 万或 80% 交接');
  assert.equal(read(agyNoUsage, 'en'), 'Watching, hands off at 150k or 80%');

  const narrowZero = { window: 200000, threshold: { percent: 75, tokens: 400000 }, tokens: 0 };
  assert.equal(read(narrowZero, 'zh'), '在盯，用到 75%（约 15 万）交接，现在 0 万');
  assert.equal(read(narrowZero, 'en'), 'Watching, hands off at 75% (about 150k), now 0k');

  const estimatedTokens = {
    window: 1000000, threshold: { percent: 80, tokens: 150000 }, tokens: 90000, estimated: true,
  };
  assert.equal(read(estimatedTokens, 'zh'), '在盯，用到 15 万或 80% 交接，现在约 9 万（估算）');
  assert.equal(read(estimatedTokens, 'en'), 'Watching, hands off at 150k or 80%, now est. 90k');

  const estimatedPercent = { threshold: { percent: 75 }, window: 200000, tokens: 84000, estimated: true };
  assert.equal(read(estimatedPercent, 'zh'), '在盯，用到 75% 交接，现在约 42%（估算）');
  assert.equal(read(estimatedPercent, 'en'), 'Watching, hands off at 75%, now est. 42%');

  const tokensOnlyNoWindow = { threshold: { tokens: 150000 }, tokens: 90000 };
  assert.equal(read(tokensOnlyNoWindow, 'zh'), '在盯，用到 15 万交接，现在 9 万');
  assert.equal(read(tokensOnlyNoWindow, 'en'), 'Watching, hands off at 150k, now 90k');

  const tokensOnlyEstimated = { threshold: { tokens: 150000 }, tokens: 0, estimated: true };
  assert.equal(read(tokensOnlyEstimated, 'zh'), '在盯，用到 15 万交接，现在约 0 万（估算）');
  assert.equal(read(tokensOnlyEstimated, 'en'), 'Watching, hands off at 150k, now est. 0k');

  const percentWithWindowTokens = { window: 200000, threshold: { percent: 75 }, tokens: 60000 };
  assert.equal(read(percentWithWindowTokens, 'zh'), '在盯，用到 75% 交接，现在 30%');
  assert.equal(read(percentWithWindowTokens, 'en'), 'Watching, hands off at 75%, now 30%');

  const swapAgy = {
    window: 1000000, threshold: { percent: 80, tokens: 150000 }, tokens: 90000,
    vendor: 'agy', roster_vendor: 'claude', swap_mode: true,
  };
  assert.equal(read(swapAgy, 'zh'), '在盯，用到 15 万（约 15%）交接，现在 9 万（顶班按 agy 盯）');
  assert.equal(read(swapAgy, 'en'), 'Watching, hands off at 150k (about 15%), now 90k (swap: agy)');

  const swapEstimated = { ...swapAgy, estimated: true };
  assert.equal(read(swapEstimated, 'zh'), '在盯，用到 15 万或 80% 交接，现在约 9 万（估算）（顶班按 agy 盯）');
  assert.equal(read(swapEstimated, 'en'), 'Watching, hands off at 150k or 80%, now est. 90k (swap: agy)');

  const swapBlankVendor = {
    window: 1000000, threshold: { percent: 80, tokens: 150000 }, tokens: 0,
    vendor: '  ', swap_mode: true,
  };
  assert.equal(read(swapBlankVendor, 'zh'), '在盯，用到 15 万（约 15%）交接，现在 0 万（顶班）');
  assert.equal(read(swapBlankVendor, 'en'), 'Watching, hands off at 150k (about 15%), now 0k (swap)');
});

test('own-line detection drops the hardcoded 85:400000 default and respects own_line and handoffTokens', () => {
  const settings = { can: { handoff: true } };

  // agy following model default (150k) with explicit own_line: false is not flagged as own line.
  const agyDefault = switches.controls({
    settings, handoffStatus: 'watching',
    handoffMeter: { window: 1000000, threshold: { percent: 80, tokens: 150000 }, tokens: 0, own_line: false },
    teamHandoffPercent: 80, lang: 'zh',
  });
  assert.equal(agyDefault.line.ownLine, false);
  assert.equal(agyDefault.line.options[0].label, '跟全队');

  // Even without explicit own_line, a non-85:400000 model default does not falsely become own line.
  const narrowDefault = switches.controls({
    settings, handoffStatus: 'watching',
    handoffMeter: { window: 200000, threshold: { percent: 75, tokens: 150000 }, tokens: 0 },
    lang: 'en',
  });
  assert.equal(narrowDefault.line.ownLine, false);
  assert.equal(narrowDefault.line.options[0].label, 'Follow the fleet');

  // Explicit own_line: true marks own line in both languages.
  for (const [lang, label] of [['zh', '自己的线（不跟全队）'], ['en', 'Own line (not following fleet)']]) {
    const custom = switches.controls({
      settings, handoffStatus: 'watching',
      handoffMeter: { window: 1000000, threshold: { tokens: 120000 }, tokens: 50000, own_line: true },
      lang,
    });
    assert.equal(custom.line.ownLine, true);
    assert.equal(custom.line.options[0].label, label);
  }

  // Member-level handoffTokens fallback marks own line when own_line is omitted.
  const tokenOwn = switches.controls({
    settings, handoffStatus: 'watching', handoffTokens: 150000,
    handoffMeter: { window: 1000000, threshold: { tokens: 150000 }, tokens: 30000 },
    lang: 'zh',
  });
  assert.equal(tokenOwn.line.ownLine, true);
  assert.equal(tokenOwn.line.options[0].label, '自己的线（不跟全队）');

  // Non-positive or invalid handoffTokens does not mark own line.
  const invalidTokens = switches.controls({
    settings, handoffStatus: 'watching', handoffTokens: 0,
    handoffMeter: { window: 1000000, threshold: { tokens: 150000 }, tokens: 30000 },
    lang: 'zh',
  });
  assert.equal(invalidTokens.line.ownLine, false);

  // Explicit handoffPercent still keeps 跟全队 as the clear choice even if own_line is true.
  const withPercent = switches.controls({
    settings, handoffStatus: 'watching', handoffPercent: 60, handoffTokens: 150000,
    handoffMeter: { window: 1000000, threshold: { percent: 60, tokens: 150000 }, own_line: true },
    lang: 'zh',
  });
  assert.equal(withPercent.line.ownLine, false);
  assert.equal(withPercent.line.value, '60');
  assert.equal(withPercent.line.options[0].label, '跟全队');

  // client.html forwards member.handoff_tokens into FleetSwitches.controls.
  const pageHtml = readFileSync(new URL('../Sources/FleetApp/Resources/web/client.html', import.meta.url), 'utf8');
  assert.match(pageHtml, /handoffTokens:\s*member\?\.handoff_tokens/);
});

test('all seven vendors and swap windows enable handoff when can.handoff is true and keep gray reason when false', () => {
  const vendors = ['claude', 'codex', 'glm', 'minimax', 'agy', 'cursor-agent', 'opencode'];
  const allowed = { model: 'demo-model', effort: 'high', can: { model: false, effort: false, handoff: true } };
  const blocked = {
    model: 'demo-model', effort: 'high', can: { model: false, effort: false, handoff: false },
    why_handoff: '这类会话交接管家管不了',
  };

  for (const vendor of vendors) {
    for (const lang of ['zh', 'en']) {
      const enabled = switches.controls({
        vendor, settings: allowed, autoHandoff: true, handoffStatus: 'watching',
        handoffMeter: { window: 200000, threshold: { percent: 75, tokens: 150000 }, tokens: 0, vendor, own_line: false },
        lang,
      });
      assert.equal(enabled.handoff.disabled, false, `${vendor} (${lang}) should allow handoff`);
      assert.equal(enabled.handoff.note, '');
      assert.equal(enabled.handoff.title, '');
      assert.ok(enabled.line && enabled.line.disabled === false, `${vendor} (${lang}) should enable line picker`);

      const disabled = switches.controls({
        vendor, settings: blocked, autoHandoff: false, handoffStatus: 'unwatched', lang,
      });
      assert.equal(disabled.handoff.disabled, true);
      assert.equal(disabled.handoff.note, lang === 'en'
        ? 'The handoff steward cannot manage this session.' : '这类会话交接管家管不了');
      assert.equal(disabled.line, null);
    }
  }

  for (const [lang, expected] of [
    ['zh', '在盯，用到 15 万（约 15%）交接，现在 0 万（顶班按 agy 盯）'],
    ['en', 'Watching, hands off at 150k (about 15%), now 0k (swap: agy)'],
  ]) {
    const swap = switches.controls({
      vendor: 'claude', settings: allowed, autoHandoff: true, handoffStatus: 'watching',
      handoffMeter: {
        window: 1000000, threshold: { percent: 80, tokens: 150000 }, tokens: 0,
        vendor: 'agy', roster_vendor: 'claude', swap_mode: true, own_line: false,
      },
      lang,
    });
    assert.equal(swap.handoff.disabled, false);
    assert.equal(swap.handoff.note, '');
    assert.equal(swap.handoff.status, expected);
    assert.equal(swap.line.disabled, false);
    assert.equal(swap.line.ownLine, false);
  }
});

test('pausing auto handoff keeps showing the saved own line in the disabled picker', () => {
  const settings = { can: { handoff: true } };
  const saved = { handoffTokens: 120000, handoffFixed: ['记录员乙'], memberName: '记录员乙', memberKey: 'b' };
  const watchingMeter = { window: 200000, threshold: { tokens: 120000 }, tokens: 60000, estimated: true };
  for (const [lang, own, openFirst] of [
    ['zh', '自己的线（不跟全队）', '先打开自动交接'],
    ['en', 'Own line (not following fleet)', 'Turn on auto handoff first'],
  ]) {
    const watching = switches.controls({
      vendor: 'cursor-agent', settings, autoHandoff: true, handoffStatus: 'watching', handoffMeter: watchingMeter,
      ...saved, lang,
    });
    assert.equal(watching.line.disabled, false);
    assert.equal(watching.line.ownLine, true, `${lang} watching`);
    assert.equal(watching.line.options[0].label, own);

    const paused = switches.controls({
      vendor: 'cursor-agent', settings, autoHandoff: false, handoffStatus: 'unwatched', ...saved, lang,
    });
    assert.equal(paused.line.disabled, true);
    assert.equal(paused.line.note, openFirst);
    assert.equal(paused.line.value, '');
    assert.equal(paused.line.ownLine, true, `${lang} paused`);
    assert.equal(paused.line.options[0].label, own);
    const host = page();
    switches.render({ models: host.models, handoff: host.handoff }, paused, () => {}, () => {});
    const field = host.handoff.children.find((node) => node.className === 'handoff-line');
    const select = field.children.find((node) => node.tag === 'select');
    assert.equal(select.disabled, true);
    assert.equal(select.children.find((node) => node.selected)?.textContent, own);

    const fixedOnly = switches.controls({
      vendor: 'cursor-agent', settings, autoHandoff: false, handoffStatus: 'unwatched',
      handoffFixed: ['记录员乙'], memberName: '记录员乙', memberKey: 'b', lang,
    });
    assert.equal(fixedOnly.line.disabled, true);
    assert.equal(fixedOnly.line.options[0].label, own);

    const resumed = switches.controls({
      vendor: 'cursor-agent', settings, autoHandoff: true, handoffStatus: 'watching', handoffMeter: watchingMeter,
      ...saved, lang,
    });
    assert.equal(resumed.line.disabled, false);
    assert.equal(resumed.line.ownLine, true, `${lang} resumed`);
    assert.equal(resumed.line.options[0].label, own);
  }
});

test('the empty handoff choice names the effective line and where it came from', () => {
  const settings = { can: { handoff: true } };
  const watching = { settings, handoffStatus: 'watching' };
  const label = (extra) => switches.controls({ ...watching, ...extra }).line.options[0].label;
  const han = /[\u3400-\u9fff]/;

  assert.equal(label({
    vendor: 'glm', lang: 'zh',
    handoffEffective: { percent: 75, tokens: null, source: 'vendor_default' },
  }), '跟本家默认（75%）');
  assert.equal(label({
    vendor: 'glm', lang: 'en',
    handoffEffective: { percent: 75, tokens: null, source: 'vendor_default' },
  }), 'Vendor default (75%)');
  assert.equal(label({
    vendor: 'agy', lang: 'zh',
    handoffEffective: { percent: null, tokens: 150000, source: 'vendor_default' },
  }), '跟本家默认（15 万 token）');
  assert.equal(label({
    vendor: 'agy', lang: 'en',
    handoffEffective: { percent: null, tokens: 150000, source: 'vendor_default' },
  }), 'Vendor default (150k tokens)');
  assert.equal(han.test(label({
    vendor: 'agy', lang: 'en',
    handoffEffective: { percent: null, tokens: 150000, source: 'vendor_default' },
  })), false);
  assert.equal(label({
    vendor: 'codex', lang: 'en',
    handoffEffective: { percent: 75, tokens: 150000, source: 'vendor_default' },
  }), 'Vendor default (75% + 150k tokens)');
  assert.equal(han.test(label({
    vendor: 'codex', lang: 'en',
    handoffEffective: { percent: 75, tokens: 150000, source: 'vendor_default' },
  })), false);
  assert.equal(label({
    vendor: 'codex', lang: 'zh',
    handoffEffective: { percent: 75, tokens: 150000, source: 'vendor_default' },
  }), '跟本家默认（75%＋15 万 token）');

  assert.equal(label({
    vendor: 'claude', lang: 'zh', handoffPercent: 40,
    handoffEffective: { percent: 40, tokens: 150000, source: 'team' },
  }), '跟全队');
  assert.equal(label({
    vendor: 'claude', lang: 'en', handoffPercent: 40,
    handoffEffective: { percent: 40, tokens: 150000, source: 'team' },
  }), 'Follow the fleet');
  // 来源是全队时，即便旧的「自己的线」判断为真，空项仍写跟全队。
  assert.equal(label({
    vendor: 'claude', lang: 'zh',
    handoffMeter: { threshold: { tokens: 120000 }, own_line: true },
    handoffEffective: { percent: 40, tokens: null, source: 'team' },
  }), '跟全队');

  const memberMeter = { threshold: { tokens: 120000 }, own_line: true };
  assert.equal(label({
    vendor: 'glm', lang: 'zh', handoffMeter: memberMeter,
    handoffEffective: { percent: 80, tokens: null, source: 'member' },
  }), '自己的线（不跟全队）');
  assert.equal(label({
    vendor: 'glm', lang: 'en', handoffMeter: memberMeter,
    handoffEffective: { percent: 80, tokens: null, source: 'member' },
  }), 'Own line (not following fleet)');
  assert.equal(label({
    vendor: 'glm', lang: 'zh', handoffPercent: 80,
    handoffEffective: { percent: 80, tokens: null, source: 'member' },
  }), '跟全队');

  assert.equal(label({ vendor: 'glm', lang: 'zh', handoffMeter: { threshold: { percent: 75 } } }), '跟全队');
  assert.equal(label({
    vendor: 'cursor-agent', lang: 'zh', handoffTokens: 150000,
    handoffMeter: { threshold: { tokens: 150000 }, own_line: true },
  }), '自己的线（不跟全队）');
  assert.equal(label({ vendor: 'agy', lang: 'en' }), 'Follow the fleet');
  assert.equal(han.test(label({ vendor: 'agy', lang: 'en' })), false);
  assert.equal(switches.team({ lang: 'en' }).note, 'Applies to Claude members only');
  assert.equal(han.test(switches.team({ lang: 'en' }).note), false);

  const pageHtml = readFileSync(new URL('../Sources/FleetApp/Resources/web/client.html', import.meta.url), 'utf8');
  assert.match(pageHtml, /handoffEffective:\s*member\?\.handoff_effective/);
});

test('member-override empty choice follows effective fallback when present and keeps old behavior otherwise', () => {
  const settings = { can: { handoff: true } };
  const watching = { settings, handoffStatus: 'watching' };
  const label = (extra) => switches.controls({ ...watching, ...extra }).line.options[0].label;

  assert.equal(label({
    vendor: 'glm', lang: 'zh', handoffPercent: 80,
    handoffEffective: {
      percent: 80, tokens: null, source: 'member',
      fallback: { percent: 75, tokens: null, source: 'vendor_default' },
    },
  }), '跟本家默认（75%）');
  assert.equal(label({
    vendor: 'glm', lang: 'en', handoffPercent: 80,
    handoffEffective: {
      percent: 80, tokens: null, source: 'member',
      fallback: { percent: 75, tokens: null, source: 'vendor_default' },
    },
  }), 'Vendor default (75%)');
  assert.equal(label({
    vendor: 'claude', lang: 'zh', handoffPercent: 55,
    handoffEffective: {
      percent: 55, tokens: null, source: 'member',
      fallback: { percent: 40, tokens: null, source: 'team' },
    },
  }), '跟全队');
  assert.equal(label({
    vendor: 'claude', lang: 'en', handoffPercent: 55,
    handoffEffective: {
      percent: 55, tokens: null, source: 'member',
      fallback: { percent: 40, tokens: null, source: 'team' },
    },
  }), 'Follow the fleet');
  assert.equal(label({
    vendor: 'glm', lang: 'zh', handoffPercent: 80,
    handoffEffective: { percent: 80, tokens: null, source: 'member' },
  }), '跟全队');
  assert.equal(label({
    vendor: 'glm', lang: 'zh', handoffPercent: 80,
    handoffEffective: {
      percent: 80, tokens: null, source: 'member',
      fallback: { percent: 75, tokens: null, source: 'unknown' },
    },
  }), '跟全队');
  // Clearing handoff_percent while handoff_tokens stays set omits fallback; picker keeps legacy behavior.
  assert.equal(label({
    vendor: 'glm', lang: 'zh', handoffTokens: 180000,
    handoffMeter: { threshold: { tokens: 180000 }, own_line: true },
    handoffEffective: { percent: null, tokens: 180000, source: 'member' },
  }), '自己的线（不跟全队）');
  assert.equal(label({
    vendor: 'glm', lang: 'en', handoffTokens: 180000,
    handoffMeter: { threshold: { tokens: 180000 }, own_line: true },
    handoffEffective: { percent: null, tokens: 180000, source: 'member' },
  }), 'Own line (not following fleet)');
  // Valid token-only fallback (e.g. agy) still formats as vendor default.
  assert.equal(label({
    vendor: 'agy', lang: 'zh', handoffPercent: 55,
    handoffEffective: {
      percent: 55, tokens: 150000, source: 'member',
      fallback: { percent: null, tokens: 150000, source: 'vendor_default' },
    },
  }), '跟本家默认（15 万 token）');
  // Malformed fallback (string percent, fractional percent, missing percent, invalid tokens) is ignored.
  for (const bad of [
    { percent: 'abc', tokens: null, source: 'vendor_default' },
    { percent: 75.5, tokens: null, source: 'vendor_default' },
    { tokens: null, source: 'vendor_default' },
    { percent: null, tokens: null, source: 'vendor_default' },
    { percent: 0, tokens: null, source: 'vendor_default' },
    { percent: 101, tokens: null, source: 'vendor_default' },
    { percent: 75, tokens: '150000', source: 'vendor_default' },
    { percent: 75, tokens: 0, source: 'vendor_default' },
    { percent: 75, tokens: 150.5, source: 'vendor_default' },
  ]) {
    assert.equal(label({
      vendor: 'glm', lang: 'zh', handoffPercent: 80,
      handoffEffective: { percent: 80, tokens: null, source: 'member', fallback: bad },
    }), '跟全队');
  }
});
