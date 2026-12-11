import assert from 'node:assert/strict';
import test from 'node:test';

import switches from '../Sources/FleetApp/Resources/web/switches.js';

test('模型的内部名字写成人话，认不出来的照原样', () => {
  const cases = {
    opus: 'Opus 5.5',
    'claude-opus-5-5': 'Opus 5.5',
    'claude-fable-5-2': 'Fable 5.2',
    'claude-fable-5-2[1m]': 'Fable 5.2',
    'claude-sonnet-5-5-20261001': 'Sonnet 5.5',
    'claude-haiku-5-5[1m]': 'Haiku 5.5',
    'claude-opus-5': 'Opus 5',
    'claude-3-5-sonnet-20241022': 'Sonnet 3.5',
    'gpt-5.2-codex': 'GPT-5.2 Codex',
    'gpt-5': 'GPT-5',
    'recorded-model': 'recorded-model',
    o3: 'o3',
  };
  for (const [raw, shown] of Object.entries(cases)) assert.equal(switches.modelLabel(raw), shown, raw);
  assert.equal(switches.modelLabel(''), '');
  assert.equal(switches.modelLabel(null), '');
  assert.equal(switches.modelLabel(undefined), '');
});

test('输入区的模型、推理强度显示的是人话，不是内部名字', () => {
  const claude = switches.controls({ vendor: 'Claude', settings: { model: 'claude-opus-5-5', effort: 'xhigh', can: {} } });
  assert.equal(claude.model.valueLabel, 'Opus 5.5');
  assert.equal(claude.model.value, 'claude-opus-5-5', '发给原生的值不动');
  assert.equal(claude.effort.valueLabel, '很高');
  const codex = switches.controls({ vendor: 'Codex', settings: { model: 'gpt-5.2-codex', effort: 'high', can: {} } });
  assert.equal(codex.model.valueLabel, 'GPT-5.2 Codex');
  assert.equal(codex.effort.valueLabel, '高');
  assert.equal(switches.controls({ vendor: 'Codex', settings: { effort: 'minimal', can: {} } }).effort.valueLabel, '最低');
  assert.equal(switches.controls({ vendor: 'Codex', settings: { effort: 'high', can: {} }, lang: 'en' }).effort.valueLabel, 'High');
  assert.equal(switches.controls({ vendor: 'Codex', settings: { effort: 'turbo', can: {} } }).effort.valueLabel, 'turbo', '不认识的档位照原样');
  assert.equal(switches.controls({ vendor: 'Codex', settings: { model: null, effort: null, can: {} } }).model.valueLabel, '未知');
});
