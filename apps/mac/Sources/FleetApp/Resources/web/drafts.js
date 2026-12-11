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
            drafts.set(pair[0], blank(pair[1]));
          }
        }
      }
    } catch (_) { /* Storage can be unavailable in a web view. */ }

    function persist() {
      try {
        const entries = [];
        for (const [key, draft] of drafts) {
          if (draft.text) entries.push([key, draft.text]);
        }
        if (entries.length) storage().setItem(storageKey, JSON.stringify(entries));
        else storage().removeItem(storageKey);
      } catch (_) { /* Keep the live drafts in memory. */ }
    }

    function get(key) {
      if (!drafts.has(key)) drafts.set(key, blank());
      return drafts.get(key);
    }

    function capture(key, input) {
      const draft = get(key);
      const changed = draft.text !== input.value;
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
      } else if (sent.text) {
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

  if (typeof module !== 'undefined' && module.exports) module.exports = { createStore };
  if (root) root.FleetDrafts = { createStore };
})(typeof window !== 'undefined' ? window : null);
