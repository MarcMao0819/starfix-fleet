'use strict';

(function (root) {
  const MODELS = {
    opus: 'Opus 5.5',
    sonnet: 'Sonnet 5.5',
    haiku: 'Haiku 5.5',
    'claude-fable-5-2[1m]': 'Fable 5.2',
  };
  const EFFORTS = ['low', 'medium', 'high', 'xhigh', 'max'];

  function capital(word) {
    return word ? word[0].toUpperCase() + word.slice(1) : '';
  }

  // 会话记录里记的是模型的内部名字（claude-opus-5-5、gpt-5.2-codex），界面上写成人话（Opus 5.5、GPT-5.2 Codex）。
  // 认不出来的照原样显示，不猜。
  function modelLabel(raw) {
    const id = typeof raw === 'string' ? raw.trim() : '';
    if (!id) return '';
    if (Object.hasOwn(MODELS, id)) return MODELS[id];
    const bare = id.replace(/\[[^\]]*\]$/, '');
    if (Object.hasOwn(MODELS, bare)) return MODELS[bare];
    let hit = /^claude-([a-z]+)-(\d+)(?:-(\d{1,2}))?(?:-\d{6,})?$/i.exec(bare);
    if (hit) return `${capital(hit[1])} ${hit[2]}${hit[3] ? `.${hit[3]}` : ''}`;
    hit = /^claude-(\d+)(?:-(\d{1,2}))?-([a-z]+)(?:-\d{6,})?$/i.exec(bare);
    if (hit) return `${capital(hit[3])} ${hit[1]}${hit[2] ? `.${hit[2]}` : ''}`;
    hit = /^gpt-(\d[\w.]*)(?:-([a-z][\w-]*))?$/i.exec(bare);
    if (hit) return `GPT-${hit[1]}${hit[2] ? ` ${hit[2].split('-').map(capital).join(' ')}` : ''}`;
    return id;
  }
  const WHY_MODEL = 'Claude Code 换模型会改掉这台电脑上所有新会话的默认，先不开';
  const WHY_EFFORT = 'Claude Code 换推理强度会改掉这台电脑上所有新会话的默认，先不开';
  const WHY_TERMINAL = '要在它自己的窗口里用 /model 选';
  const WHY_HANDOFF = '这类会话交接管家管不了';

  const WORDS = {
    zh: {
      model: '模型', effort: '推理强度', handoff: '自动交接',
      on: '开启', off: '关闭', unknown: '未知', unset: '未设置（照管家名单）', unavailable: '暂时不能在这里修改',
      unwatched: '没在盯', stopped: '交接管家没在跑',
      windowUnknown: '上下文窗口不明', windowConflict: '窗口上限冲突，已暂停通知',
      line: '交接线', follow: '跟全队', ownLine: '自己的线（不跟全队）', openFirst: '先打开自动交接',
      notPicked: '开关已开，管家暂时没接上', unsetNotPicked: '管家暂时没接上',
      lineSaved: '已保存，约 1 分钟内生效',
      team: '全队交接线', teamDefault: '管家按模型默认', teamScope: '只管 Claude 成员',
      vendorDefault: '跟本家默认',
      saving: '正在保存…', failed: '自动交接设置保存失败', offline: '连不上 Starfix，自动交接设置未保存',
      efforts: ['低', '中', '高', '很高', '最大'], minimal: '最低',
      whyModel: WHY_MODEL, whyEffort: WHY_EFFORT, whyTerminal: '要在它自己的窗口里换', whyHandoff: WHY_HANDOFF,
    },
    en: {
      model: 'Model', effort: 'Reasoning effort', handoff: 'Auto handoff',
      on: 'On', off: 'Off', unknown: 'Unknown', unset: 'Not set (use the steward’s list)', unavailable: 'Unavailable here',
      unwatched: 'Not watching', stopped: 'Handoff steward is stopped',
      windowUnknown: 'Context window unknown', windowConflict: 'Context limits disagree. Handoff notices paused.',
      line: 'Handoff line', follow: 'Follow the fleet', ownLine: 'Own line (not following fleet)', openFirst: 'Turn on auto handoff first',
      notPicked: 'Auto handoff is on; the steward has not picked it up yet',
      unsetNotPicked: 'The steward has not picked it up yet',
      lineSaved: 'Saved. It takes effect within about a minute.',
      team: 'Fleet handoff line', teamDefault: 'Steward defaults by model',
      teamScope: 'Applies to Claude members only',
      vendorDefault: 'Vendor default',
      saving: 'Saving…', failed: 'Could not save auto handoff', offline: 'Starfix is unavailable. The setting was not saved.',
      efforts: ['Low', 'Medium', 'High', 'Extra high', 'Maximum'], minimal: 'Minimal',
      whyModel: 'Changing the Claude Code model also changes the default for new sessions on this computer.',
      whyEffort: 'Changing Claude Code effort also changes the default for new sessions on this computer.',
      whyTerminal: 'Use /model in the agent’s own window.',
      whyHandoff: 'The handoff steward cannot manage this session.',
    },
  };

  function unavailable(kind, reason, words) {
    if (typeof reason !== 'string' || !reason) return words.unavailable;
    if (reason === WHY_TERMINAL) return words.whyTerminal;
    if (reason === WHY_HANDOFF) return words.whyHandoff;
    if (kind === 'model' && reason.includes(WHY_MODEL)) return words.whyModel;
    if (kind === 'effort' && reason.includes(WHY_EFFORT)) return words.whyEffort;
    return reason;
  }

  // 推理强度也写成人话；别家工具记的档位只要是这几个词就照样翻。
  function effortLabel(value, words) {
    if (value === 'minimal') return words.minimal;
    const index = EFFORTS.indexOf(value);
    return index < 0 ? value : words.efforts[index];
  }

  function chip(doc, item) {
    const button = doc.createElement('button');
    button.type = 'button';
    button.className = 'chip';
    button.disabled = Boolean(item.disabled);
    if (item.disabled) button.setAttribute('aria-disabled', 'true');
    if (item.title) button.title = item.title;
    const name = doc.createElement('span');
    name.textContent = item.label;
    const value = doc.createElement('b');
    value.textContent = item.valueLabel == null ? '' : String(item.valueLabel);
    button.append(name, value);
    return button;
  }

  function toggle(doc, item, onChange) {
    const label = doc.createElement('label');
    label.className = 'toggle';
    if (item.title) label.title = item.title;
    const input = doc.createElement('input');
    input.type = 'checkbox';
    input.disabled = item.disabled || item.pending;
    input.checked = item.value === true;
    input.setAttribute('role', 'switch');
    input.setAttribute('aria-label', item.label);
    if (onChange && !input.disabled) input.addEventListener('change', () => {
      const on = input.checked;
      input.checked = item.value === true;
      onChange(on);
    });
    const track = doc.createElement('span');
    track.className = 'sw';
    track.setAttribute('aria-hidden', 'true');
    const name = doc.createElement('span');
    name.textContent = item.label;
    const value = doc.createElement('small');
    value.className = 'switch-note';
    value.textContent = item.valueLabel;
    label.append(input, track, name, value);
    for (const [copy, className] of [[item.note, 'switch-note'], [item.status, 'switch-note switch-status'],
      [item.idle, 'switch-note'], [item.feedback, 'switch-note switch-feedback']]) {
      if (!copy) continue;
      const note = doc.createElement('small');
      note.className = className;
      if (copy === item.feedback) note.setAttribute('role', 'status');
      note.textContent = copy;
      label.appendChild(note);
    }
    return label;
  }

  const LINE_STEPS = [20, 30, 40, 50, 60, 70, 80, 90];

  function lineOptions(words, teamDefault, current, ownLine = false, emptyLabel) {
    const fallback = teamDefault ? words.teamDefault : (ownLine ? words.ownLine : words.follow);
    if (emptyLabel == null) emptyLabel = fallback;
    const options = [{ value: '', label: emptyLabel }];
    const steps = LINE_STEPS.map((step) => ({ value: String(step), label: `${step}%` }));
    if (current && !steps.some((option) => option.value === current)) {
      steps.push({ value: current, label: `${current}%` });
      steps.sort((a, b) => Number(a.value) - Number(b.value));
    }
    return options.concat(steps);
  }

  function lineField(doc, item, onChange, className) {
    const label = doc.createElement('label');
    label.className = className;
    const name = doc.createElement('span');
    name.textContent = item.label;
    const select = doc.createElement('select');
    select.disabled = Boolean(item.disabled);
    if (item.title) select.title = item.title;
    for (const option of item.options) {
      const node = doc.createElement('option');
      node.value = option.value;
      node.textContent = option.label;
      if (option.value === item.value) node.selected = true;
      select.appendChild(node);
    }
    if (onChange && !select.disabled) select.addEventListener('change', () => {
      const raw = select.value;
      select.value = item.value;
      onChange(raw === '' ? null : Number(raw));
    });
    label.append(name, select);
    for (const [copy, role] of [[item.note, ''], [item.feedback, 'status']]) {
      if (!copy) continue;
      const note = doc.createElement('small');
      note.className = 'switch-note';
      if (role) note.setAttribute('role', role);
      note.textContent = copy;
      label.appendChild(note);
    }
    return label;
  }

  function render(targets, controls, changeHandoff, changeLine) {
    const models = targets && targets.models;
    const handoff = targets && targets.handoff;
    if (!models || !handoff || !controls) return;
    const doc = models.ownerDocument;
    models.replaceChildren(chip(doc, controls.model), chip(doc, controls.effort));
    const nodes = [toggle(doc, controls.handoff, changeHandoff)];
    if (controls.line) nodes.push(lineField(doc, controls.line, changeLine, 'handoff-line'));
    handoff.replaceChildren(...nodes);
  }

  function renderTeam(host, control, onChange) {
    if (!host || !control) return;
    host.className = 'team-line';
    host.replaceChildren(lineField(host.ownerDocument, control, onChange, 'handoff-line'));
  }

  function plainNumber(value) {
    return typeof value === 'number' && Number.isFinite(value) && value >= 0 ? value : null;
  }

  // 用量百分比按 0–100 计。
  function roundText(value, unit) {
    const scaled = value / unit;
    const whole = Math.round(scaled);
    if (Math.abs(scaled - whole) < 0.05) return String(whole);
    return (Math.round(scaled * 10) / 10).toFixed(1);
  }

  function nowTokensText(tokens, unit, english, estimated) {
    const now = roundText(tokens, unit);
    if (english) return estimated ? `, now est. ${now}k` : `, now ${now}k`;
    return estimated ? `，现在约 ${now} 万（估算）` : `，现在 ${now} 万`;
  }

  function nowPercentText(percent, english, estimated) {
    const now = roundText(percent, 1);
    if (english) return estimated ? `, now est. ${now}%` : `, now ${now}%`;
    return estimated ? `，现在约 ${now}%（估算）` : `，现在 ${now}%`;
  }

  function swapSuffix(meter, english) {
    if (!meter || meter.swap_mode !== true) return '';
    const vendor = typeof meter.vendor === 'string' ? meter.vendor.trim() : '';
    if (english) return vendor ? ` (swap: ${vendor})` : ' (swap)';
    return vendor ? `（顶班按 ${vendor} 盯）` : '（顶班）';
  }

  function watchingLine(meter, lang) {
    const english = lang === 'en';
    const unit = english ? 1000 : 10000;
    const threshold = meter && meter.threshold;
    const limitPercent = plainNumber(threshold && threshold.percent);
    const limitTokens = plainNumber(threshold && threshold.tokens);
    const usedTokens = plainNumber(meter && meter.tokens);
    const explicitWindow = plainNumber(meter && meter.window);
    const estimated = Boolean(meter && meter.estimated === true);
    const usedPercent = usedTokens != null && explicitWindow > 0 ? usedTokens * 100 / explicitWindow : null;
    const windowTokens = !estimated && explicitWindow > 0 ? explicitWindow : null;
    const suffix = swapSuffix(meter, english);
    const size = (tokens) => roundText(tokens, unit);

    if (limitPercent != null && limitTokens == null) {
      const pct = roundText(limitPercent, 1);
      const base = english ? `Watching, hands off at ${pct}%` : `在盯，用到 ${pct}% 交接`;
      if (usedPercent != null) return base + nowPercentText(usedPercent, english, estimated) + suffix;
      if (usedTokens != null) return base + nowTokensText(usedTokens, unit, english, estimated) + suffix;
      return base + suffix;
    }

    if (windowTokens && (limitTokens != null || limitPercent != null)) {
      const atPercent = limitPercent == null ? null : windowTokens * limitPercent / 100;
      const tokensFirst = limitTokens != null && (atPercent == null || limitTokens <= atPercent);
      const usage = usedTokens == null ? '' : nowTokensText(usedTokens, unit, english, estimated);
      if (tokensFirst) {
        const line = size(limitTokens);
        const pct = roundText(limitTokens * 100 / windowTokens, 1);
        const base = english
          ? `Watching, hands off at ${line}k (about ${pct}%)`
          : `在盯，用到 ${line} 万（约 ${pct}%）交接`;
        return base + usage + suffix;
      }
      const line = size(atPercent);
      const pct = roundText(limitPercent, 1);
      const base = english
        ? `Watching, hands off at ${pct}% (about ${line}k)`
        : `在盯，用到 ${pct}%（约 ${line} 万）交接`;
      return base + usage + suffix;
    }

    const line = limitTokens == null ? null : size(limitTokens);
    const pct = limitPercent == null ? null : roundText(limitPercent, 1);
    if (line != null && pct != null) {
      const base = english
        ? `Watching, hands off at ${line}k or ${pct}%`
        : `在盯，用到 ${line} 万或 ${pct}% 交接`;
      const usage = usedTokens == null ? '' : nowTokensText(usedTokens, unit, english, estimated);
      return base + usage + suffix;
    }
    if (line != null) {
      const base = english ? `Watching, hands off at ${line}k` : `在盯，用到 ${line} 万交接`;
      if (usedTokens != null) return base + nowTokensText(usedTokens, unit, english, estimated) + suffix;
      return base + suffix;
    }
    if (pct != null) return (english ? `Watching, hands off at ${pct}%` : `在盯，用到 ${pct}% 交接`) + suffix;
    return (english ? 'Watching' : '在盯') + suffix;
  }

  function idleText(meter, lang) {
    const idle = meter && meter.idle_trigger;
    const minutes = plainNumber(idle && idle.idle_minutes);
    const tokens = plainNumber(idle && idle.min_tokens);
    if (minutes == null || tokens == null) return '';
    const english = lang === 'en';
    const wait = roundText(minutes, 1);
    const size = roundText(tokens, english ? 1000 : 10000);
    return english
      ? `Also hands off after ${wait} min idle if usage is over ${size}k`
      : `闲置 ${wait} 分钟、用量过 ${size} 万也会交接`;
  }

  function lineKey(threshold) {
    const percent = plainNumber(threshold && threshold.percent);
    const tokens = plainNumber(threshold && threshold.tokens);
    const text = (value) => (value == null ? '' : String(Math.round(value)));
    return `${text(percent)}:${text(tokens)}`;
  }

  function boardLineSnapshot(board) {
    const members = Array.isArray(board && board.members) ? board.members : [];
    return members.map((member) => {
      const meter = member && member.handoff_meter;
      return `${member && member.key}:${lineKey(meter && meter.threshold)}`;
    }).join('|');
  }

  function shownPercent(change, stored) {
    if (change && change.saved) return change.next == null ? '' : String(change.next);
    if (change && (change.id || change.failed || change.offline)) {
      return change.previous == null ? '' : String(change.previous);
    }
    return stored == null ? '' : String(stored);
  }

  function settingFeedback(change, words) {
    if (!change) return '';
    if (change.id) return words.saving;
    if (change.saved) return words.lineSaved;
    if (change.offline) return words.offline;
    if (change.failed) return change.error || words.failed;
    return '';
  }

  function pickedNumber(value) {
    return value === '' ? null : Number(value);
  }

  // 看板成员行 handoff_effective。缺字段或 source 认不出时当没升级，空项照旧。
  function effectiveSource(value) {
    const source = value && typeof value === 'object' ? value.source : '';
    return source === 'team' || source === 'vendor_default' || source === 'member' ? source : '';
  }

  function vendorDefaultLabel(words, effective, english) {
    const percent = plainNumber(effective && effective.percent);
    const tokens = plainNumber(effective && effective.tokens);
    const pct = percent == null ? '' : `${roundText(percent, 1)}%`;
    const tok = tokens == null || tokens === 0 ? '' : (english
      ? `${roundText(tokens, 1000)}k tokens`
      : `${roundText(tokens, 10000)} 万 token`);
    const detail = pct && tok ? (english ? `${pct} + ${tok}` : `${pct}＋${tok}`) : (pct || tok);
    if (!detail) return words.vendorDefault;
    return english ? `${words.vendorDefault} (${detail})` : `${words.vendorDefault}（${detail}）`;
  }

  function validFallback(fallback) {
    if (!fallback || typeof fallback !== 'object') return false;
    if (fallback.source !== 'team' && fallback.source !== 'vendor_default') return false;
    const { percent, tokens } = fallback;
    const validPercent = Number.isInteger(percent) && percent >= 1 && percent <= 100;
    const validTokens = Number.isInteger(tokens) && tokens > 0;
    if (percent !== null && !validPercent) return false;
    if (tokens !== null && !validTokens) return false;
    return validPercent || validTokens;
  }

  function emptyFollowLabel(words, ownLine, effective, english) {
    const source = effectiveSource(effective);
    if (source === 'vendor_default') return vendorDefaultLabel(words, effective, english);
    if (source === 'team') return words.follow;
    if (source === 'member') {
      const fallback = effective && effective.fallback;
      if (validFallback(fallback)) {
        if (fallback.source === 'vendor_default') return vendorDefaultLabel(words, fallback, english);
        if (fallback.source === 'team') return words.follow;
      }
    }
    return ownLine ? words.ownLine : words.follow;
  }

  // 与看板 server.py 的 own_line / own_line_names 保持同一口径：未在清单单独选百分比，但该成员有独立交接线（不跟全队）。
  // 暂停自动交接时下拉禁用，但仍按已保存的线显示，不因没在盯就退回「跟全队」。
  function isStewardOwnLine({
    handoffPercent, handoffTokens, handoffMeter, handoffFixed, memberName, memberKey, lineChange,
  }) {
    if (lineChange && (lineChange.id || lineChange.saved)) return false;
    if (handoffPercent != null) return false;
    if (handoffMeter && typeof handoffMeter.own_line === 'boolean') {
      return handoffMeter.own_line;
    }
    if (Number.isInteger(handoffTokens) && handoffTokens > 0) {
      return true;
    }
    if (Array.isArray(handoffFixed)) {
      const name = typeof memberName === 'string' ? memberName.trim() : '';
      const key = typeof memberKey === 'string' ? memberKey.trim() : '';
      return Boolean((name && handoffFixed.includes(name)) || (key && handoffFixed.includes(key)));
    }
    return false;
  }

  // settings comes from /api/transcript; autoHandoff is the member's auto_handoff from /api/board.
  function controls({
    vendor, settings, autoHandoff, handoffStatus, handoffMeter, handoffPercent, handoffTokens,
    handoffEffective, handoffFixed, memberName, memberKey, handoffChange, lineChange, lang,
  } = {}) {
    const words = lang === 'en' ? WORDS.en : WORDS.zh;
    const isClaude = /^(claude|claude code)$/i.test(vendor || '');
    const isCursor = /cursor/i.test(vendor || '');
    const current = settings || {};
    const can = current.can || {};

    function control(kind, value, options, emptyLabel) {
      const disabled = can[kind] !== true;
      const named = kind === 'model' ? (modelLabel(value) || value) : kind === 'effort' ? effortLabel(value, words) : value;
      const recorded = options.find(option => option.value === value)?.label ?? named ?? emptyLabel;
      const shown = current.default_fields?.includes(kind)
        ? (lang === 'en' ? recorded + ' (default setting)' : recorded + '（默认设置）') : recorded;
      return {
        label: words[kind], value, options, disabled,
        valueLabel: (kind !== 'handoff' && isCursor) ? words.unknown : shown,
        title: disabled ? unavailable(kind, current.why, words) : '',
        note: '',
      };
    }

    const pending = Boolean(handoffChange?.id);
    const saved = pending ? handoffChange.previous : autoHandoff;
    const handoff = control('handoff', typeof saved === 'boolean' ? saved : null,
      [{ value: true, label: words.on }, { value: false, label: words.off }], words.unset);
    if (handoff.disabled && typeof current.why_handoff === 'string' && current.why_handoff) {
      handoff.title = unavailable('handoff', current.why_handoff, words);
      handoff.note = handoff.title;
    }
    if (!handoff.disabled && handoffStatus === 'watching') {
      handoff.status = watchingLine(handoffMeter, lang);
      handoff.idle = idleText(handoffMeter, lang);
    } else if (!handoff.disabled && handoffStatus === 'window_unknown') {
      handoff.status = (handoffMeter?.window_conflict ? words.windowConflict : words.windowUnknown) || words.unknown;
    } else if (!handoff.disabled && (handoffStatus === 'unwatched' || handoffStatus === 'stopped')) {
      handoff.status = words[handoffStatus];
    }
    handoff.pending = pending;
    handoff.feedback = pending ? words.saving
      : handoffChange?.error || (handoffChange?.offline ? words.offline : handoffChange?.failed ? words.failed : '');

    let line = null;
    if (can.handoff === true) {
      const value = shownPercent(lineChange, handoffPercent);
      const watching = handoffStatus === 'watching';
      // Unset leaves it to the steward's list, so only a saved "off" asks to turn the switch on.
      const why = watching ? '' : handoffStatus === 'window_unknown' ? handoff.status : saved === false ? words.openFirst
        : saved === true ? words.notPicked : words.unsetNotPicked;
      const ownLine = isStewardOwnLine({
        handoffPercent, handoffTokens, handoffMeter, handoffFixed, memberName, memberKey, lineChange,
      });
      line = {
        label: words.line, value, picked: pickedNumber(value), ownLine,
        options: lineOptions(words, false, value, ownLine,
          emptyFollowLabel(words, ownLine, handoffEffective, lang === 'en')),
        disabled: !watching || Boolean(lineChange?.id),
        title: why,
        note: why,
        feedback: settingFeedback(lineChange, words),
      };
    }

    return {
      model: control('model', current.model ?? null, isClaude
        ? Object.entries(MODELS).map(([value, label]) => ({ value, label })) : [], words.unknown),
      effort: control('effort', current.effort ?? null, isClaude
        ? EFFORTS.map((value, index) => ({ value, label: words.efforts[index] })) : [], words.unknown),
      handoff, line,
    };
  }

  function team({ percent, names, change, lang } = {}) {
    const words = lang === 'en' ? WORDS.en : WORDS.zh;
    const value = shownPercent(change, percent);
    const list = Array.isArray(names) ? names.filter((name) => typeof name === 'string' && name.trim()) : [];
    return {
      label: words.team, value, picked: pickedNumber(value),
      options: lineOptions(words, true, value),
      note: list.length ? (lang === 'en'
        ? `${words.teamScope}. These people keep their own line: ${list.join(', ')}`
        : `${words.teamScope}。这几位有自己的线，不跟着变：${list.join('、')}`) : words.teamScope,
      feedback: settingFeedback(change, words),
    };
  }

  // The caller supplies an id to match window.__onFleetSwitchResult(id, status, reason).
  function percentPayload(value) {
    if (value === null) return { percent: null };
    if (Number.isInteger(value) && value >= 10 && value <= 95) return { percent: value };
    return null;
  }

  function message(kind, key, value, id) {
    if (kind === 'team') {
      const percent = percentPayload(value);
      if (!percent) return null;
      const change = { type: 'setTeamHandoffPercent', ...percent };
      return typeof id === 'string' ? { ...change, id } : change;
    }
    if (typeof key !== 'string' || !key.trim()) return null;
    let change;
    if (kind === 'model' && typeof value === 'string' && Object.hasOwn(MODELS, value)) {
      change = { type: 'setModel', model: value };
    } else if (kind === 'effort' && EFFORTS.includes(value)) {
      change = { type: 'setEffort', effort: value };
    } else if (kind === 'handoff' && typeof value === 'boolean') {
      change = { type: 'setAutoHandoff', on: value };
    } else if (kind === 'line') {
      const percent = percentPayload(value);
      if (!percent) return null;
      change = { type: 'setHandoffPercent', ...percent };
    } else {
      return null;
    }
    return typeof id === 'string' ? { ...change, key, id } : { ...change, key };
  }

  function createHandoff(post, repaint, refresh) {
    const changes = new Map();
    let seq = 0;
    return {
      state(key) { return changes.get(key); },
      change(key, on, previous) {
        if (changes.get(key)?.id) return;
        const id = `handoff-${++seq}`;
        const payload = message('handoff', key, on, id);
        if (!payload) return;
        changes.set(key, { id, previous });
        if (!post(payload)) changes.set(key, { offline: true });
        repaint();
      },
      result(id, status, reason) {
        for (const [key, change] of changes) {
          if (change.id !== id || !id) continue;
          if (status === 'delivered') {
            changes.delete(key);
            refresh();
          } else {
            changes.set(key, { failed: true, error: typeof reason === 'string' ? reason : '' });
          }
          repaint();
          return true;
        }
        return false;
      },
    };
  }

  function createSetting(kind, post, repaint, refresh) {
    const changes = new Map();
    let seq = 0;
    const slot = (key) => (kind === 'team' ? '' : key);
    return {
      state(key) { return changes.get(slot(key)); },
      change(key, value, previous, snapshot) {
        const idKey = slot(key);
        if (kind !== 'team' && (typeof key !== 'string' || !key)) return;
        if (changes.get(idKey)?.id) return;
        const id = `${kind}-${++seq}`;
        const payload = message(kind, kind === 'team' ? 'team' : key, value, id);
        if (!payload) return;
        changes.set(idKey, { id, previous, next: value, snapshot: snapshot || '' });
        if (!post(payload)) changes.set(idKey, { failed: true, offline: true, previous, error: '' });
        repaint();
      },
      result(id, status, reason) {
        for (const [key, change] of changes) {
          if (change.id !== id || !id) continue;
          if (status === 'delivered') {
            changes.set(key, {
              saved: true, previous: change.previous, next: change.next, snapshot: change.snapshot,
            });
            if (refresh) refresh();
          } else {
            changes.set(key, {
              failed: true, previous: change.previous,
              error: typeof reason === 'string' ? reason : '',
            });
          }
          repaint();
          return true;
        }
        return false;
      },
      settle(key, snapshot) {
        const idKey = slot(key);
        const change = changes.get(idKey);
        if (!change || !change.saved) return false;
        if ((snapshot || '') !== (change.snapshot || '')) {
          changes.delete(idKey);
          return true;
        }
        return false;
      },
    };
  }

  const api = {
    controls, team, message, render, renderTeam, createHandoff, createSetting, lineKey, boardLineSnapshot, modelLabel,
  };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  if (root) root.FleetSwitches = api;
})(typeof window !== 'undefined' ? window : null);
