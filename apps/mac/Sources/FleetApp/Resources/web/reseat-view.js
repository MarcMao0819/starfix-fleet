'use strict';

(function () {
  const S = window.ClaudeSeats;
  function add(parent, tag, text, cls) {
    const node = parent.ownerDocument.createElement(tag);
    if (text) node.textContent = text;
    if (cls) node.className = cls;
    parent.append(node);
    return node;
  }
  function button(parent, text, click, primary = false) {
    const node = add(parent, 'button', text, primary ? 'btn primary' : 'btn');
    node.type = 'button';
    node.onclick = click;
    return node;
  }
  function setSeatData(host, name, value) {
    if (!host?.dataset) return;
    if (value) host.dataset[name] = value;
    else delete host.dataset[name];
  }
  function connect(F, memberHost, onChange) {
    const tr = text => F.tr(text, F.state.lang);
    const selected = new Set();
    let key, desktop, batch, board, dialog, confirmation, target = 'pro';
    const operation = S.controller({fetcher:window.BoardRequest.fetch, endpoint:window.MemberRules.endpoint,
      change:() => { paint(); onChange?.(); }, refresh:url => { if (url === F.state.boardUrl) F.refreshBoard(); }});
    let previousSnapshot;
    F.state.onBoardChange = () => {
      previousSnapshot = F.state.board;
      paint();
    };
    function rows() {
      if (previousSnapshot !== F.state.board) previousSnapshot = undefined;
      return S.roster(previousSnapshot ? null : F.state.board, F.state.members);
    }
    const reasonText = row => tr(S.known(S.reasons, row.reason) || S.reasons.unavailable);
    function migration(parent, reason) {
      if (reason !== 'binding_required' && reason !== 'unsupported_backend') return;
      button(parent, tr('迁入 tmux'), () => F.postNative({type:'importFleet'}));
    }
    function options(parent, value, update) {
      const select = add(parent, 'select');
      select.setAttribute('aria-label', tr('目标座位'));
      for (const seat of ['main','pro']) add(select, 'option', tr(S.seatName(seat))).value = seat;
      select.value = value;
      select.onchange = () => update(select.value);
      return select;
    }
    function confirm(selection, seat, trigger, host) {
      const source = host === batch ? 'quota' : host === desktop ? 'desktop' : 'member';
      if (!selection.length || operation.current?.busy || dialog?.open) return;
      const doc = trigger.ownerDocument;
      const url = F.state.boardUrl;
      const detached = Boolean(
        window.document && doc !== window.document && !doc.body?.classList?.contains?.('module-usage-detail'),
      );
      const mountBody = (detached && window.document?.body) ? window.document.body : doc.body;
      const box = dialog = add(mountBody, 'dialog', '', 'rules-confirm seat-confirm');
      let hosted = false;
      confirmation = {url, rows:selection, lang:F.state.lang, host, source, hosted:false};
      box.setAttribute('aria-label', tr('确认切座'));
      add(box, 'h3', tr('确认切座'));
      const list = add(box, 'ul');
      for (const line of S.confirmLines(selection, seat, tr)) add(list, 'li', line);
      add(box, 'p', tr('会等它空闲后退出再用原会话续上'));
      const actions = add(box, 'div', '', 'rules-actions');
      const cancel = button(actions, tr('取消'), () => box.close());
      button(actions, tr('确认切座'), () => {
        if (!box.open || operation.current?.busy) return;
        box.close();
        selected.clear();
        operation.start(url, selection, seat, source);
      }, true);
      box.addEventListener('close', () => {
        if (hosted) window.FleetModules?.closeDialog?.(box);
        box.remove();
        if (dialog === box) dialog = confirmation = null;
        if (trigger.isConnected && !trigger.disabled) trigger.focus();
      }, {once:true});
      // Hosted boxes are non-modal: let Escape reach the panel, which sends `cancel` and closes.
      box.onkeydown = event => { if (event.key === 'Escape' && !hosted) event.stopPropagation(); };
      box.onclick = event => event.stopPropagation();
      if (detached && window.FleetModules?.openDialog?.(trigger, box)) {
        hosted = true;
        confirmation.hosted = true;
      } else {
        if (box.parentElement !== doc.body) doc.body.append(box);
        box.showModal();
      }
      cancel.focus();
    }
    function results(parent, op, memberKey) {
      if (!op) return;
      const group = add(parent, 'div', '', 'seat-results');
      group.setAttribute('role','status');
      if (op.notice) add(group, 'p', tr(op.notice));
      const interrupted = !op.busy && op.notice;
      const rows = memberKey ? op.results.filter(row => row.member === memberKey) : op.results;
      if (interrupted && !rows.some(row => row.state === 'done' || row.state === 'unverified')) return;
      const totals = S.counts(rows);
      const unverified = rows.filter(row => row.state === 'unverified').length;
      const summary = tr('成功 {ok} · 已在目标座 {already} · 跳过 {skipped} · 失败 {failed}');
      const parts = [summary.replace(/\{(\w+)\}/g, (_, field) => totals[field])];
      if (unverified) parts.push(tr('待核实 {n}').replace('{n}', unverified));
      add(group, 'strong', parts.join(' · '));
      const names = new Map(op.members.map(m => [m.key, m.name]));
      for (const row of rows) {
        const line = add(group, 'div', '', 'seat-result');
        add(line, 'b', names.get(row.member));
        const words = S.resultText(row).map(tr);
        if (row.state === 'done') words.push(tr(S.seatName(row.seat)));
        add(line, 'span', [...new Set(words)].join(' · '));
        migration(line, row.reason);
      }
      if (totals.ok) add(group, 'p', tr('检查是否需要重挂定时或监听'));
    }
    function single(host, row, op, locked) {
      if (!host) return;
      const source = host === desktop ? 'desktop' : 'member';
      const result = op?.source === source && op.members.some(m => m.key === row?.key) ? op : null;
      const stamp = JSON.stringify([board, F.state.lang, row, result, locked]);
      if (stamp === host.__seatStamp) return;
      host.__seatStamp = stamp;
      host.replaceChildren();
      host.hidden = !row;
      if (!row) {
        setSeatData(host, 'seatPending', '');
        setSeatData(host, 'seatUnverified', '');
        setSeatData(host, 'seatResultId', '');
        return;
      }
      const unverified = row.seat === null;
      const resultId = result && !result.busy && result.request_id ? String(result.request_id) : '';
      setSeatData(host, 'seatUnverified', unverified ? '1' : '');
      setSeatData(host, 'seatResultId', resultId);
      setSeatData(host, 'seatPending', unverified || resultId ? '1' : '');
      const controls = add(host, 'div', '', 'seat-controls');
      add(controls, 'span', tr(S.seatName(row.seat)), 'seat-badge');
      let seat = row.seat === 'pro' ? 'main' : 'pro';
      let go;
      if (row.seat === null && row.can) options(controls, seat, next => {
        seat = next; go.textContent = tr(next === 'pro' ? '切到 2 号' : '切到主号');
      }).disabled = locked;
      go = button(controls, tr(row.can || row.seat ? (seat === 'pro' ? '切到 2 号' : '切到主号') : '切座'),
        () => confirm([row], seat, go, host));
      go.disabled = !row.can || locked;
      if (!row.can) add(controls, 'span', reasonText(row), 'seat-reason');
      migration(controls, row.reason);
      results(host, result, row.key);
    }
    function batchPanel(all, op, locked) {
      if (!batch?.isConnected) return;
      const stamp = JSON.stringify([board, F.state.lang, all, op, locked]);
      if (stamp === batch.__seatStamp) return;
      batch.__seatStamp = stamp;
      batch.replaceChildren();
      batch.hidden = !all.length && !op;
      if (batch.hidden) return;
      add(batch, 'h3', tr('Claude 成员座位'));
      const list = add(batch, 'div', '', 'seat-list');
      let go;
      for (const row of all) {
        const entry = add(list, 'div', '', 'seat-entry');
        const label = add(entry, 'label');
        const box = add(label, 'input');
        box.type = 'checkbox';
        box.value = row.key;
        box.disabled = !row.can || locked;
        box.checked = selected.has(row.key);
        box.onchange = () => {
          if (box.checked) selected.add(row.key);
          else selected.delete(row.key);
          go.disabled = !selected.size || locked;
        };
        add(label, 'span', row.name);
        add(label, 'span', tr(S.seatName(row.seat)), 'seat-badge');
        if (!row.can) add(entry, 'small', reasonText(row), 'seat-reason');
        migration(entry, row.reason);
      }
      const actions = add(batch, 'div', '', 'seat-controls');
      add(actions, 'span', tr('目标座位'));
      options(actions, target, next => { target = next; }).disabled = locked;
      go = button(actions, tr('切换所选成员'), () => confirm(all.filter(row => selected.has(row.key)), target, go, batch), true);
      go.disabled = !selected.size || locked;
      results(batch, op);
    }
    function paint() {
      if (board !== F.state.boardUrl) {
        board = F.state.boardUrl;
        selected.clear();
        operation.switchBoard(board);
      }
      const all = rows();
      if (!window.MemberRules.endpoint(board, 'reseat')) {
        for (const row of all) { row.can = false; if (row.reason !== 'legacy') row.reason = 'read_only'; }
      }
      const eligible = new Map(all.filter(r => r.can).map(r => [r.key,r]));
      for (const key of selected) if (!eligible.has(key)) selected.delete(key);
      if (dialog?.open && (confirmation.url !== board || confirmation.lang !== F.state.lang ||
          confirmation.rows.some(r => eligible.get(r.key)?.seat !== r.seat || !eligible.has(r.key)) ||
          !confirmation.host.isConnected || confirmation.host.closest('[hidden]') ||
          (!confirmation.hosted && confirmation.host.ownerDocument !== dialog.ownerDocument) ||
          (confirmation.source !== 'quota' && confirmation.rows[0].key !== key) ||
          (confirmation.source === 'desktop' && confirmation.host !== desktop))) dialog.close();
      const op = operation.current?.board === board ? operation.current : null;
      const row = all.find(r => r.key === key);
      const locked = Boolean(op?.busy);
      single(memberHost, row, op, locked);
      single(desktop, row, op, locked);
      batchPanel(all, op?.source === 'quota' ? op : null, locked);
    }
    return {
      member(memberKey) { key = memberKey; paint(); },
      desktop(host) { desktop = host; paint(); },
      batch(host) {
        if (!host) {
          if (dialog?.open && confirmation.source === 'quota') dialog.close();
          return;
        }
        if (!batch || batch.ownerDocument !== host.ownerDocument) batch = host.ownerDocument.createElement('section');
        batch.className = 'seat-panel';
        if (batch.parentNode !== host) host.append(batch);
        paint();
      },
    };
  }
  window.ReseatView = {connect};
})();
