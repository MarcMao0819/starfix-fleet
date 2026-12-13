/* Shared by the installed owner page and its offline preview. */
window.FleetMatters = (() => {
  const tr = key => window.Fleet?.tr(key, window.Fleet.state.lang) ?? key;
  function el(tag, label, cls) {
    const n = document.createElement(tag);
    if (label != null) n.textContent = label;
    if (cls) n.className = cls;
    return n;
  }
  function button(label, action, cls = 'tool-btn') {
    const n = el('button', label, cls);
    n.type = 'button';
    n.onclick = action;
    return n;
  }
  function section(label, count, extra = '') {
    const box = el('section', null, 'rp-sec ' + extra);
    const head = el('h4', label);
    head.append(el('span', count, 'n'));
    box.append(head);
    return box;
  }
  function details(title, key) {
    const n = el('details');
    n.dataset.matter = key;
    n.append(el('summary', title, 'matter-summary'));
    return n;
  }
  const accepted = status => status === 'delivered' || status === 'queued' || status === 'filed';
  const submitAnswer = new WeakMap();
  function question(q, actions) {
    const box = el('article', null, 'rp-q');
    box.dataset.question = q.id;
    box.append(el('div', q.title, 'q'), el('div', q.who || tr('提问人待核对'), 'from'));
    if (q.detail) {
      const d = details(tr('展开详情'), 'detail-' + q.id);
      d.append(el('p', q.detail));
      box.append(d);
    }
    if (q.answer) {
      const a = q.answer;
      const timestamp = /^\d{4}-\d{2}-\d{2}T/.test(a.at) ? new Date(a.at).toLocaleString(window.Fleet?.state.lang === 'en' ? 'en' : 'zh-CN',{month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit'}) : a.at;
      const receipt = el('div', null, 'rp-answer');
      const summary = a.dismissed
        ? tr(a.text || '负责人关掉了') + (timestamp ? ' · ' + timestamp : '')
        : tr('已答：') + a.text + (timestamp ? ' · ' + timestamp : '');
      receipt.append(el('p', summary));
      const sent = Object.entries(a.targets || {});
      const labels = {delivered:'已送到', queued:'已排队', failed:'没送到', unconfirmed:'送达未确认', sending:'发送中'};
      const file = {filed:'已记书记文件', failed:'书记文件写入失败', sending:'正在写书记文件'};
      let firstFailure;
      for (const [key, status] of sent) {
        const label = key === '@secretary-file' ? tr(file[status] || '书记文件写入未确认')
          : tr(labels[status] || '送达未确认') + ' · ' + (actions.name(key) || tr('收件人待核对'));
        const row = el('p', label, 'matter-delivery');
        row.dataset.status = status;
        receipt.append(row);
        if (!accepted(status) && status !== 'sending' && !firstFailure) firstFailure = row;
      }
      if (firstFailure && !sent.some(([, s]) => s === 'sending')) {
        firstFailure.append(button(tr('重送'), () => actions.answer(q, a.text, true)));
        if (actions.dismissMatter) firstFailure.append(button(tr('不用答了'), () => actions.dismissMatter(q), 'tool-btn matter-dismiss'));
      }
      box.append(receipt);
      if (a.previous) box.append(el('p', tr('上次已送到的答案：') + a.previous.text, 'matter-meta'));
      if (!q.archivedOnly && actions.edit && !sent.some(([, s]) => !accepted(s))) box.append(button(tr('改答案'), () => actions.edit(q)));
      if (!actions.editing || actions.editing !== q.id) return box;
    }
    if (q.recommend) box.append(el('p', q.recommend, 'matter-meta'));
    const options = el('div', null, 'opts');
    for (const value of q.options || []) options.append(button(value, () => actions.answer(q, value, false), ''));
    box.append(options);
    const custom = details(tr('自己写一句'), 'custom-' + q.id);
    custom.className = 'custom-answer';
    const field = el('input'); field.maxLength = 2000; field.placeholder = tr('写下你的答案'); field.setAttribute('aria-label', field.placeholder);
    submitAnswer.set(field, text => actions.answer(q, text, false));
    const send = button(tr('发送答案'), () => {
      const text = field.value.trim();
      if (text) submitAnswer.get(field)(text);
    });
    window.Fleet?.bindEnterToSend(field, () => send.click());
    custom.append(field, send); box.append(custom);
    if (!q.answer && actions.dismissMatter) {
      const foot = el('div', null, 'matter-foot');
      foot.append(button(tr('不用答了'), () => actions.dismissMatter(q), 'tool-btn matter-dismiss'));
      box.append(foot);
    }
    return box;
  }
  // A terminal question can only be answered in that terminal. Dismissing it stays on this machine.
  function terminal(q, actions) {
    const card = el('article', null, 'rp-q');
    card.dataset.question = q.qid;
    card.append(el('div', q.question, 'q'), el('div', q.who + ' · ' + tr('终端里问的'), 'from'));
    if (q.options.length) card.append(el('p', q.options.join(' / '), 'matter-meta'));
    const tools = el('div', null, 'opts');
    tools.append(button(tr('看终端'), () => actions.openTerminal(q)), button(tr('不用答了'), () => actions.dismiss(q)));
    card.append(tools);
    return card;
  }
  function item(row) {
    const n = el('div', null, 'matter-item');
    const title = el('p', row.title, 'matter-title');
    n.append(title);
    const facts = el('p', null, 'matter-facts');
    if (row.role) facts.append(el('span', row.role));
    if (row.status) {
      const tone = row.status === '卡住' ? ' is-blocked' : row.status === '等人' ? ' is-waiting' : '';
      facts.append(el('span', tr(row.status), 'matter-status' + tone));
    }
    if (row.due) {
      const due = row.due + ' ' + tr(row.overdue ? '过期' : '到期');
      facts.append(el('span', due, row.overdue ? 'matter-due is-overdue' : 'matter-due'));
    }
    if (facts.firstChild) n.append(facts);
    if (row.next) {
      const step = el('p', null, 'matter-step');
      step.append(el('span', tr('下一步'), 'matter-step-label'), el('span', row.next));
      n.append(step);
    }
    if (row.reviewPending) {
      const badge = el('small', tr('有更新，待书记核'), 'matter-review-pending');
      const clock = row.releasedAt?.match(/T(\d\d:\d\d)/)?.[1];
      badge.title = clock
        ? tr('显示的是 {time} 放行时的内容').replace('{time}', clock)
        : tr('显示的是上次放行时的内容，旧记录未记时刻');
      title.append(badge);
    }
    return n;
  }
  function line(group) {
    const heading = [el('b', group.name), el('small', tr('在跟') + ' ' + group.active, 'matter-count')];
    for (const [key, label] of [['waiting', '等人'], ['blocked', '卡住'], ['overdue', '过期']]) {
      if (group[key] > 0) heading.push(el('small', tr(label) + ' ' + group[key], 'matter-count is-' + key));
    }
    if (group.summaryOnly) {
      const row = el('div', null, 'matter-line matter-summary');
      row.append(...heading);
      return row;
    }
    const d = details('', 'line-' + group.id); d.className = 'matter-line';
    d.firstChild.append(...heading);
    const others = [];
    for (const row of group.items) {
      if (row.priority) d.append(item(row)); else others.push(row);
    }
    if (!group.items.some(r => r.priority)) d.append(el('p', tr('没有卡住、等人或过期的事'), 'matter-meta'));
    if (others.length) {
      const rest = details(tr('其他事项') + ' (' + others.length + ')', 'others-' + group.id);
      rest.append(...others.map(item)); d.append(rest);
    }
    return d;
  }
  function updateAnswers(root, draw) {
    const fields = new Map([...root.querySelectorAll('.custom-answer input')].map(field =>
      [field.parentElement.dataset.matter, field]));
    const active = root.ownerDocument.activeElement;
    const edited = active?.closest('.custom-answer');
    const staging = root.ownerDocument.createElement('div');
    draw(staging);
    let replacement;
    for (const field of staging.querySelectorAll('.custom-answer input')) {
      const old = fields.get(field.parentElement.dataset.matter);
      if (!old) continue;
      field.value = old.value;
      field.parentElement.open = old.parentElement.open;
      if (old === active) {
        replacement = field.parentElement;
        submitAnswer.set(old, submitAnswer.get(field));
      }
    }
    const lineage = (node, stop) => {
      const tags = [];
      for (; node && node !== stop; node = node.parentElement) tags.push(node.tagName);
      return tags.join('/');
    };
    if (!replacement || !root.contains(edited) || lineage(edited, root) !== lineage(replacement, staging)) {
      const selection = replacement && [active.selectionStart, active.selectionEnd, active.selectionDirection];
      const scroller = replacement && root.closest('.log');
      const offset = scroller?.scrollTop;
      const left = active?.scrollLeft;
      root.replaceChildren(...staging.childNodes);
      if (replacement) {
        for (let parent = replacement; parent && parent !== root; parent = parent.parentElement) {
          if (parent.matches('details') && !parent.open) parent.open = true;
        }
        const field = replacement.querySelector('input');
        field.focus({preventScroll:true});
        field.setSelectionRange(...selection);
        field.scrollLeft = left;
        if (scroller) scroller.scrollTop = offset;
      }
      return;
    }
    // Leave the editor and every ancestor attached, including in a detached WebView.
    let live = edited, fresh = replacement;
    while (live !== root && fresh !== staging) {
      const parent = live.parentNode, source = fresh.parentNode;
      window.Fleet.replaceAround(live, fresh);
      live = parent;
      fresh = source;
    }
  }
  function render(root, model, actions) {
    const previousCount = Number(root.dataset.answered || 0);
    const opened = new Set([...root.querySelectorAll('details[open]')].map(n => n.dataset.matter));
    const sections = [];
    const open = model.questions.filter(q => !q.answer);
    const terminalQuestions = model.terminalQuestions || [];
    const asks = section(tr('等你定'), open.length + terminalQuestions.length, 'asks');
    for (const q of terminalQuestions) asks.append(terminal(q, actions));
    for (const q of open) asks.append(question(q, actions));
    if (!open.length && !terminalQuestions.length) asks.append(el('p', tr('暂时没有等你定的题'), 'matter-meta'));
    for (const q of model.questions.filter(q => q.answer && Object.values(q.answer.targets || {}).some(s => !accepted(s)))) asks.append(question(q, actions));
    const answered = model.questions.filter(q => q.answer && Object.values(q.answer.targets || {}).every(s => accepted(s)));
    if (answered.length) {
      const archive = details(tr('已答') + ' (' + answered.length + ')', 'answered');
      archive.append(...answered.map(q => question(q, actions))); asks.append(archive);
    }
    sections.push(asks);
    const alerts = section(tr('要你知道'), model.alerts.length);
    for (const alert of model.alerts) {
      const row = el('div', null, 'matter-alert');
      row.append(el('span', alert.title), button(tr('知道了'), () => actions.ack(alert))); alerts.append(row);
    }
    if (!model.alerts.length) alerts.append(el('p', tr('提醒已看完'), 'matter-meta'));
    sections.push(alerts);
    if (model.lines) {
      const lines = section(tr('各线手上的事'), model.lines.length);
      lines.append(...model.lines.map(line));
      const n = model.withheldCount;
      if (n > 0) {
        const note = n === 1 ? tr('另有 1 件质量和注册类的事不在这里显示，见书记的飞书日结')
          : tr('另有 {n} 件质量和注册类的事不在这里显示，见书记的飞书日结').replace('{n}', n);
        lines.append(el('p', note, 'matter-meta'));
      }
      sections.push(lines);
    }
    if (model.secretary?.items.length) sections.push(line(model.secretary));
    updateAnswers(root, staging => {
      staging.append(...sections);
      for (const d of staging.querySelectorAll('details')) {
        d.open = opened.has(d.dataset.matter) || (d.dataset.matter === 'answered' && answered.length > previousCount);
      }
    });
    root.dataset.answered = String(answered.length);
  }
  return { updateAnswers, render, line, question, terminal };
})();
