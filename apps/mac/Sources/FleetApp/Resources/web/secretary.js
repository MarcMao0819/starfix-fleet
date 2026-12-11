'use strict';

(function (root) {
  const WORDS = {
    zh: {
      step1: '第 1 步，共 2 步',
      step2: '第 2 步，共 2 步',
      title: '先认一下书记',
      body: '书记管全队：替你开舰长、派舰员，每晚交一份日报。一支舰队只认一位书记。下面是这台电脑上正开着的会话。',
      create: '还没有书记，新开一位',
      createHint: '开一个新会话，带好书记的规矩，自己登记进来',
      later: '稍后再说',
      pick: '就是它',
      laterTitle: '以后舰长、舰员由书记去开',
      laterBody: '你跟书记说要做什么，它定开一位舰长还是派个舰员；开好的自己登记进来，左栏里会出现。左下角的「新建舰长」还留着，你也能直接开。',
      done: '好了',
      offline: '这会儿改不了，下次打开再认。',
      failed: '没改成',
    },
    en: {
      step1: 'Step 1 of 2',
      step2: 'Step 2 of 2',
      title: 'Name a secretary first',
      body: 'The secretary runs the fleet: opens captains, assigns crew, and files a report each evening. A fleet has one secretary. These are the sessions open on this computer.',
      create: 'No secretary yet. Open a new one',
      createHint: 'Opens a new session with the secretary briefing. They register themselves.',
      later: 'Not now',
      pick: 'This one',
      laterTitle: 'Captains and crew are opened by the secretary',
      laterBody: 'You tell the secretary what to do. They decide whether to open a captain or assign crew. New people register themselves and show up in the left column. New captain stays at the bottom left.',
      done: 'Done',
      offline: 'Can’t change it right now. It will ask again the next time you open Starfix.',
      failed: 'It was not changed',
    },
  };

  function words(lang) {
    return lang === 'en' ? WORDS.en : WORDS.zh;
  }

  function hasSecretary(members) {
    return Array.isArray(members) && members.some((member) => member && member.role === 'secretary');
  }

  // Native roster wins once it has arrived. Until then, use the board roster. Null means still unknown.
  function roster(nativeMembers, board) {
    if (Array.isArray(nativeMembers)) return nativeMembers;
    const listed = board && board.members;
    return Array.isArray(listed) ? listed : null;
  }

  function shouldAsk(members, dismissed) {
    return !dismissed && Array.isArray(members) && !hasSecretary(members);
  }

  // 名字和状态是 memberView 给的中文原词，显示前照界面语言翻一遍（跟坞里头像提示一个办法）；中文照原样。
  function choices(members, nodes, lang, tr) {
    const view = new Map((nodes || []).filter((node) => node && node.key).map((node) => [node.key, node]));
    const text = typeof tr === 'function' ? (value) => tr(value, lang) : (value) => value;
    return (members || []).filter((member) => member && typeof member.key === 'string' && member.key && member.role !== 'secretary').map((member) => {
      const node = view.get(member.key);
      const name = text((node && node.name) || member.name || member.key);
      const vendor = node?.displayVendor || member.display_vendor || node?.vendor || member.vendor || '';
      const status = text((node && node.status) || '');
      return { key: member.key, name, detail: [vendor, status].filter(Boolean).join(' · ') };
    });
  }

  function roleMessage(id, key) {
    if (typeof id !== 'string' || !id || typeof key !== 'string' || !key.trim() || key === 'new') return null;
    return { type: 'setRole', id, key, role: 'secretary' };
  }

  function openMessage() {
    return { type: 'newSecretary' };
  }

  function element(doc, tag, className, text) {
    const node = doc.createElement(tag);
    if (className) node.className = className;
    if (text) node.textContent = text;
    return node;
  }

  function row(doc, value, selected, title, detail, mark, avatar) {
    const label = element(doc, 'label');
    const input = element(doc, 'input');
    input.type = 'radio';
    input.name = 'sec';
    input.value = value;
    input.checked = value === selected;
    label.appendChild(input);
    if (typeof avatar === 'function') {
      const face = element(doc, 'span', 'pick-face');
      avatar(face);
      label.appendChild(face);
    } else if (mark) {
      const plus = element(doc, 'span', 'av add', mark);
      plus.setAttribute('aria-hidden', 'true');
      label.appendChild(plus);
    }
    const text = element(doc, 'span');
    text.appendChild(element(doc, 'b', '', title));
    if (detail) {
      text.appendChild(doc.createElement('br'));
      text.appendChild(element(doc, 'small', '', detail));
    }
    label.appendChild(text);
    return label;
  }

  function render(parent, model) {
    const doc = parent.ownerDocument;
    if (!model || !model.ask) {
      if (!parent.hidden) parent.hidden = true;
      const kids = parent.childNodes ?? parent.children;
      if (!kids || kids.length) parent.replaceChildren();
      return;
    }
    parent.replaceChildren();
    const copy = words(model.lang);
    const step = model.step === 2 ? 2 : 1;
    parent.hidden = false;
    const card = element(doc, 'div', 'first-card');
    card.setAttribute('role', 'dialog');
    card.setAttribute('aria-modal', 'true');
    card.setAttribute('aria-label', step === 2 ? copy.laterTitle : copy.title);
    card.appendChild(element(doc, 'div', 'fr-step', step === 2 ? copy.step2 : copy.step1));
    const heading = element(doc, 'h3', '', step === 2 ? copy.laterTitle : copy.title);
    heading.id = 'firstTitle';
    card.appendChild(heading);
    card.appendChild(element(doc, 'p', '', step === 2 ? copy.laterBody : copy.body));
    if (step === 1) {
      const pick = element(doc, 'div', 'pick');
      for (const choice of model.choices || []) {
        pick.appendChild(row(doc, choice.key, model.selected, choice.name, choice.detail, null, (face) => {
          if (typeof model.avatar === 'function') model.avatar(choice, face);
        }));
      }
      pick.appendChild(row(doc, 'new', model.selected, copy.create, copy.createHint, '+'));
      card.appendChild(pick);
    }
    if (model.error) card.appendChild(element(doc, 'p', 'first-error', model.error));
    const acts = element(doc, 'div', 'first-acts');
    const later = element(doc, 'button', 'btn', copy.later);
    later.type = 'button';
    later.dataset.act = 'later';
    acts.appendChild(later);
    const confirm = element(doc, 'button', 'btn primary', step === 1 ? copy.pick : copy.done);
    confirm.type = 'button';
    confirm.dataset.act = step === 1 ? 'next' : 'done';
    acts.appendChild(confirm);
    card.appendChild(acts);
    parent.appendChild(card);
  }

  const api = { words, hasSecretary, roster, shouldAsk, choices, roleMessage, openMessage, render };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  if (root) root.Secretary = api;
})(typeof window !== 'undefined' ? window : null);
