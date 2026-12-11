'use strict';

window.NewMemberParent = {
  connect(container, translate) {
    const doc = container.ownerDocument;
    function field() {
      const label = doc.createElement('label');
      const text = doc.createElement('span');
      const select = doc.createElement('select');
      label.append(text, select);
      container.append(label);
      return {label, text, select};
    }
    function option(value, text) {
      const el = doc.createElement('option');
      el.value = value;
      el.textContent = text;
      return el;
    }
    const role = field(), parent = field();
    role.select.append(option('captain', ''), option('deputy', ''));
    let stamp = '';
    return {
      paint(roster, lang, pending) {
        const t = key => translate(key, lang);
        role.text.textContent = t('角色');
        role.select.options[0].textContent = t('总舰长');
        role.select.options[1].textContent = t('副舰长');
        parent.text.textContent = t('上级总舰长');
        parent.label.hidden = role.select.value !== 'deputy';
        role.select.disabled = parent.select.disabled = !!pending;
        const captains = (roster || []).filter(m => m.role === 'captain');
        const next = JSON.stringify([captains.map(m => [m.key,m.name]),lang]);
        if (stamp !== next) {
          const key = parent.select.value;
          parent.select.replaceChildren(option('', t('请选择上级总舰长')), ...captains.map(m => option(m.key, m.name)));
          if (captains.some(m => m.key === key)) parent.select.value = key;
          stamp = next;
        }
        return role.select.value === 'deputy' && !captains.length ? t('请先创建一位总舰长，再为其添加副舰长。') : '';
      },
      get deputy() { return role.select.value === 'deputy'; },
      get key() { return parent.select.value; },
    };
  },
};
