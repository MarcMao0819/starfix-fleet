'use strict';

(function () {
  const labels = { common: '通用薄层', own: '专属说明', private: '私有战例', shared: '公共战例' };
  const destination = '$FLEET_HOME/shared/公共战例集/候选/';
  const results = {
    delivered: '已复制候选战例，审核消息已送达书记。',
    queued: '已复制候选战例，审核消息已排队。',
    'no-secretary': '已复制候选战例，尚未设置书记。',
    failed: '已复制候选战例，通知书记失败。',
    'bad-case': '战例无效或已移走，请重新打开规矩面板。',
    not_board_owner: '请在起看板的那个窗口操作。',
    unknown: '未能确认提报结果，请先核对候选目录。',
  };

  function endpoint(board, api) {
    return board?.endsWith('/api/board') ? board.slice(0, -5) + api : '';
  }

  function shortPath(path) {
    if (typeof path !== 'string') return '';
    const fleet = path.match(/^\/.*?\/(captains\/[^/]+\/.*|shared\/公共战例集(?:\/.*)?)$/);
    if (fleet) return '$FLEET_HOME/' + fleet[1];
    return path.replace(/^\/(?:Users|home)\/[^/]+(?=\/)/, '~');
  }

  function format(text, values) {
    return text.replace(/\{(\w+)\}/g, (token, key) => values[key] ?? token);
  }

  function signature(layers) {
    if (!Array.isArray(layers)) return '';
    return layers
      .filter(layer => layer && Object.hasOwn(labels, layer.kind))
      .map(layer => [
        layer.kind,
        layer.exists ? '1' : '0',
        typeof layer.path === 'string' ? layer.path : '',
        Number.isInteger(layer.lines) ? layer.lines : '',
        Number.isInteger(layer.count) ? layer.count : '',
      ].join('\0'))
      .join('\n');
  }

  const REFRESH_INTERVAL_MS = 60000; // 非端口：毫秒

  function connect(panel, fetcher, tr, activity = {pending:new Set(), observers:new Set()}, options = null) {
    const onSignature = typeof options === 'function' ? options : options?.onSignature;
    const onOpen = typeof options === 'object' ? options?.onOpen : null;
    const now = typeof options === 'object' && typeof options?.now === 'function' ? options.now : () => Date.now();
    const refreshIntervalMs = typeof options === 'object' && Number.isFinite(options?.refreshIntervalMs) ? options.refreshIntervalMs : REFRESH_INTERVAL_MS;
    const loadedAt = new Map();
    const loadKey = (board, key) => JSON.stringify([board || '', key || '']);
    const doc = panel.ownerDocument;
    const summary = doc.createElement('summary');
    const content = doc.createElement('div');
    content.className = 'rules-content';
    panel.append(summary, content);
    let context, request = 0, layers, notice, dialog;
    const {pending, observers} = activity;
    function changed(board, key, result) {
      if (context?.board !== board || context.key !== key) return;
      if (result) notice = results[result];
      render();
    }
    observers.add(changed);
    const t = text => tr(text, context.lang);
    function add(parent, tag, text, className) {
      const el = doc.createElement(tag);
      if (text) el.textContent = text;
      if (className) el.className = className;
      parent.appendChild(el);
      return el;
    }

    function confirmCase(item, trigger) {
      if (dialog?.open) return;
      const {key, name, board} = context;
      const token = JSON.stringify([board, key, item]);
      if (pending.has(token)) return;
      const box = doc.createElement('dialog');
      dialog = box;
      box.className = 'rules-confirm';
      box.setAttribute('aria-label', t('提报书记审核'));
      add(box, 'h3', t('提报书记审核'));
      add(box, 'p', format(t('将复制到 {path}'), {path: destination}));
      add(box, 'p', t('给书记的消息'));
      add(box, 'blockquote', format(t('【战例提报】{name}（{key}）提报《{file}》，候选在 {path}，请审核；通过请归入公共战例集 INDEX。'),
        {name: name || key, key, file: item, path: t('<候选路径>')}));
      const actions = add(box, 'div', '', 'rules-actions');
      const cancel = add(actions, 'button', t('取消'), 'btn');
      const submit = add(actions, 'button', t('确认提报'), 'btn primary');
      const dismiss = () => box.close();
      let hosted = false;
      box.addEventListener('close', () => {
        if (hosted && typeof window !== 'undefined') window.FleetModules?.closeDialog?.(box);
        box.remove();
        if (dialog === box) dialog = null;
        if (trigger.isConnected && !trigger.disabled) trigger.focus();
      }, {once:true});
      cancel.onclick = dismiss;
      submit.onclick = async () => {
        if (pending.has(token) || !box.open) return;
        pending.add(token);
        submit.disabled = trigger.disabled = true;
        dismiss();
        for (const notify of observers) notify(board, key);
        let result = 'unknown';
        try {
          const response = await fetcher(endpoint(board, 'case-propose'), {
            method: 'POST', signal: AbortSignal.timeout(15000), headers: {'Content-Type':'application/json'}, body: JSON.stringify({member:key, case:item}),
          });
          const data = await response.json();
          if (response.status === 400 && data.error === 'bad-case') result = 'bad-case';
          else if (response.status === 403 && data.error === 'not_board_owner') result = data.error;
          else if (response.ok && ['delivered','queued','no-secretary','failed'].includes(data.delivery)) result = data.delivery;
        } catch { /* The server may already have copied the file. */ }
        pending.delete(token);
        for (const notify of observers) notify(board, key, result);
      };
      panel.appendChild(box);
      const detached = typeof window !== 'undefined'
        && Boolean(window.document && doc !== window.document && !doc.body?.classList?.contains?.('module-usage-detail'));
      if (detached && window.FleetModules?.openDialog?.(trigger, box)) {
        hosted = true;
      } else {
        box.showModal();
      }
      cancel.focus();
    }

    function quantity(n, unit) {
      return format(t((n === 1 ? '1 ' : '{n} ') + unit), {n});
    }

    function render() {
      content.replaceChildren();
      for (const layer of layers || []) {
        if (!Object.hasOwn(labels, layer.kind)) continue;
        const section = add(content, 'section', '', 'rules-layer');
        if (!layer.exists) section.classList.add('missing');
        add(section, 'strong', t(labels[layer.kind]));
        const amounts = [];
        if (!layer.exists) amounts.push(t('没有'));
        else {
          if (Number.isInteger(layer.lines)) amounts.push(quantity(layer.lines, '行'));
          if (Number.isInteger(layer.count)) amounts.push(quantity(layer.count, '条'));
        }
        add(section, 'span', amounts.join(' · '), 'rules-count');
        add(section, 'code', shortPath(layer.path));
        if (!layer.exists) continue;
        if (layer.kind === 'own' && layer.warn === 'over-200') {
          add(section, 'p', t('超过 200 行，建议把细节下沉到战例集'), 'rules-warning');
        }
        if (layer.kind === 'private') for (const item of layer.items || []) {
          const row = add(section, 'div', '', 'rules-case');
          add(row, 'span', item.name);
          if (Number.isInteger(item.lines)) add(row, 'small', quantity(item.lines, '行'));
          const button = add(row, 'button', t('提报书记审核'), 'btn');
          button.disabled = pending.has(JSON.stringify([context.board, context.key, item.name]));
          button.onclick = () => confirmCase(item.name, button);
        }
      }
      if (notice) add(content, 'p', t(notice), 'rules-status').setAttribute('role', 'status');
    }

    async function load() {
      const version = ++request;
      const memberKey = context.key;
      const url = endpoint(context.board, 'member-rules');
      loadedAt.set(loadKey(context.board, memberKey), now());
      layers = null;
      notice = url ? '正在读取规矩…' : '暂时读不到分层规矩。';
      render();
      if (!url) {
        onSignature?.(memberKey, '');
        return;
      }
      try {
        const response = await fetcher(url + '?member=' + encodeURIComponent(memberKey), {cache:'no-store', signal: AbortSignal.timeout(10000)});
        const data = await response.json();
        if (version !== request) return;
        if (response.status === 404 && data.error === 'no-member') {
          notice = '清单里没有这个人';
          onSignature?.(memberKey, '');
        } else if (response.ok && data.member === memberKey && Array.isArray(data.layers)) {
          layers = data.layers;
          notice = '';
          onSignature?.(memberKey, signature(layers));
        } else {
          notice = '暂时读不到分层规矩。';
          onSignature?.(memberKey, '');
        }
      } catch {
        if (version !== request) return;
        notice = '暂时读不到分层规矩。';
        onSignature?.(memberKey, '');
      }
      render();
    }

    panel.addEventListener('toggle', () => {
      if (!panel.open || !context?.key) return undefined;
      if (layers) onOpen?.(context.key, signature(layers));
      return load();
    });
    function update(key, name, board, lang) {
      if (context && context.key === key && context.board === board && context.lang === lang && context.name === name) return;
      const changed = !context || context.key !== key || context.board !== board;
      context = {key, name, board, lang};
      if (dialog?.open) dialog.close();
      summary.textContent = t('分层规矩');
      panel.hidden = !key;
      if (changed) {
        request++;
        layers = notice = null;
        if (key && (panel.open || onSignature)) { load(); return; }
      }
      render();
    }
    update.refresh = () => {
      if (!context?.key || (!panel.open && !onSignature)) return undefined;
      const last = loadedAt.get(loadKey(context.board, context.key));
      if (last !== undefined && now() - last < refreshIntervalMs) return undefined;
      return load();
    };
    update.disconnect = () => {
      request++;
      if (dialog?.open) dialog.close();
      observers.delete(changed);
    };
    return update;
  }

  if (typeof module !== 'undefined') module.exports = {connect, shortPath, endpoint, signature};
  if (typeof window !== 'undefined') window.MemberRules = {connect, endpoint, signature};
})();
