'use strict';

(function (root) {
  const storageKey = 'fleet.composer-drafts.v1';

  function blank(text = '') {
    return { text, start: text.length, end: text.length, direction: 'none', files: [] };
  }

  // The empty key belongs to the board composer. Member keys come from the roster.
  function createStore(storage) {
    const drafts = new Map();
    try {
      const entries = JSON.parse(storage().getItem(storageKey));
      if (Array.isArray(entries)) {
        for (const pair of entries) {
          if (Array.isArray(pair) && typeof pair[0] === 'string' && typeof pair[1] === 'string' && pair[1]) {
            const draft = blank(pair[1]);
            if (['room', 'conversation', 'mixed'].includes(pair[2])) draft.channel = pair[2];
            drafts.set(pair[0], draft);
          }
        }
      }
    } catch (_) { /* Storage can be unavailable in a web view. */ }

    function persist() {
      try {
        const entries = [];
        for (const [key, draft] of drafts) {
          if (draft.text) entries.push(draft.channel ? [key, draft.text, draft.channel] : [key, draft.text]);
        }
        if (entries.length) storage().setItem(storageKey, JSON.stringify(entries));
        else storage().removeItem(storageKey);
      } catch (_) { /* Keep the live drafts in memory. */ }
    }

    function get(key) {
      if (!drafts.has(key)) drafts.set(key, blank());
      return drafts.get(key);
    }

    function capture(key, input, channel) {
      const draft = get(key);
      // 只有编辑时传入通道。切人前保存选区时，不能把旧稿认成当前通道的新稿。
      const changed = draft.text !== input.value || (channel && channel !== draft.channel);
      if (!input.value) delete draft.channel;
      else if (channel) draft.channel = channel;
      draft.text = input.value;
      draft.start = input.selectionStart;
      draft.end = input.selectionEnd;
      draft.direction = input.selectionDirection;
      if (changed) persist();
    }

    function take(key) {
      const draft = get(key);
      drafts.delete(key);
      if (draft.text) persist();
      return draft;
    }

    function restore(key, sent) {
      const current = get(key);
      if (!current.text) {
        Object.assign(current, { text: sent.text, start: sent.start, end: sent.end, direction: sent.direction });
        if (sent.channel) current.channel = sent.channel;
      } else if (sent.text) {
        if (sent.channel && sent.channel !== current.channel) current.channel = 'mixed';
        current.text += '\n' + sent.text;
      }
      current.files.push(...sent.files);
      persist();
    }

    function retain(keys, release) {
      let changed = false;
      for (const [key, draft] of drafts) {
        if (!key || keys.has(key)) continue;
        release(draft.files);
        drafts.delete(key);
        changed = changed || Boolean(draft.text);
      }
      if (changed) persist();
    }

    function has(key) {
      const draft = drafts.get(key);
      return Boolean(draft && (draft.text || draft.files.length));
    }

    return { get, capture, take, restore, retain, has };
  }

  function bindSend(button, snapshot, submit) {
    let pressed, cancelledPointer = false;
    function clear() {
      pressed?.events.abort();
      pressed?.observer.disconnect();
      pressed = null;
    }
    function cancel() {
      // 按住时切换焦点也会失焦。丢掉旧稿，但不能把同一次松开当作新点击。
      cancelledPointer = pressed?.pointer;
      clear();
    }
    function remember(event) {
      if (event.type === 'pointerdown' && event.button !== 0) return;
      clear();
      cancelledPointer = false;
      // 浮窗与主窗会移交同一个按钮，只监听按下时所在的文档。
      const doc = button.ownerDocument;
      const events = new AbortController();
      const options = {capture: true, signal: events.signal};
      const observer = new MutationObserver(() => { if (button.disabled) cancel(); });
      const current = {draft: snapshot(), pointer: event.type === 'pointerdown', events, observer};
      pressed = current;
      observer.observe(button, {attributes: true, attributeFilter: ['disabled']});
      button.addEventListener('blur', cancel, options);
      doc.defaultView.addEventListener('blur', cancel, {signal: events.signal});
      doc.addEventListener('pointercancel', clear, options);
      // 拖出松开时不会触发 click。正常点击先消费快照，再清理未消费的那次按下。
      doc.addEventListener('pointerup', () => {
        setTimeout(() => { if (pressed === current) clear(); }, 0);
      }, options);
    }
    button.addEventListener('pointerdown', remember);
    button.addEventListener('keydown', event => {
      if (!event.repeat && (event.key === ' ' || event.key === 'Enter')) remember(event);
    });
    button.addEventListener('click', event => {
      const draft = pressed?.draft;
      const cancelled = cancelledPointer && event.isTrusted && event.detail > 0;
      clear();
      cancelledPointer = false;
      submit(draft, cancelled);
    });
  }

  if (typeof module !== 'undefined' && module.exports) module.exports = { createStore, bindSend };
  if (root) root.FleetDrafts = { createStore, bindSend };
})(typeof window !== 'undefined' ? window : null);
