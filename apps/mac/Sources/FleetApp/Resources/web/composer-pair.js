'use strict';

// The desktop editor stays bound to the client. The main editor uses that same
// input/draft pipeline; only the initiating control launches a delivery.
window.FleetComposerPair = (() => {
  let pair;
  const origins = new Map();
  const lastReceipt = new WeakMap();

  function remember(id, input) {
    origins.set(id, input.ownerDocument === document);
    if (origins.size > 200) origins.delete(origins.keys().next().value);
  }

  function mount(node, marker, {tray, submit, bindPick, bindSend}) {
    const original = node.querySelector('textarea');
    const well = document.importNode(node.querySelector('.composer-well'), true);
    const box = document.createElement('div');
    box.className = 'composer';
    const origQuote = node.querySelector('.supplement-ref');
    let homeQuote, quoteObserver;
    if (origQuote) {
      homeQuote = document.importNode(origQuote, true);
      const homeCancel = homeQuote.querySelector('button');
      if (homeCancel) homeCancel.addEventListener('click', () => origQuote.querySelector('button')?.click());
      box.append(homeQuote);
      const syncQuote = () => {
        homeQuote.hidden = origQuote.hidden;
        const origText = origQuote.querySelector('span');
        const homeText = homeQuote.querySelector('span');
        if (origText && homeText && homeText.textContent !== origText.textContent) {
          homeText.textContent = origText.textContent;
        }
        const origBtn = origQuote.querySelector('button');
        if (origBtn && homeCancel) {
          const aria = origBtn.getAttribute('aria-label');
          if (aria !== null) homeCancel.setAttribute('aria-label', aria);
        }
      };
      quoteObserver = new MutationObserver(syncQuote);
      quoteObserver.observe(origQuote, {attributes:true, childList:true, characterData:true, subtree:true});
      syncQuote();
    }
    box.append(well);
    marker.after(box);
    well.querySelectorAll('.module-to-chip, .ctx-chip, .note').forEach(el => el.remove());
    // Native file-panel retry looks up the picker ID in the originating document.
    for (const el of [well, ...well.querySelectorAll('[id]:not(input[type=file])')]) {
      el.id = 'home-' + el.id;
    }
    const input = well.querySelector('textarea');
    const send = well.querySelector('.send-btn');
    const originalSend = node.querySelector('.send-btn');
    const releaseTray = tray?.mountView(input, well);
    for (const picker of well.querySelectorAll('input[type=file]')) {
      bindPick(picker.previousElementSibling, picker, tray);
    }

    const note = node.querySelector('.note');
    const deskSeat = document.createComment('desktop receipt');
    const homeSeat = document.createComment('main receipt');
    const status = document.createElement('span');
    status.setAttribute('role', 'status');
    note.before(deskSeat);
    send.before(homeSeat, status);
    function placeReceipt(atHome) {
      const activeSeat = atHome ? homeSeat : deskSeat;
      if (activeSeat.nextSibling !== note) {
        activeSeat.after(note);
        (atHome ? deskSeat : homeSeat).after(status);
      }
    }
    function syncStatus() {
      status.className = note.className;
      status.textContent = note.querySelector('button[data-retry]')
        ? window.Fleet.tr('没送到', window.Fleet.state.lang)
        : note.textContent;
    }
    const receipts = new MutationObserver(syncStatus);
    receipts.observe(note, {attributes:true, childList:true, characterData:true, subtree:true});
    syncStatus();

    function copyValue(from, to) {
      if (to.value !== from.value) {
        to.value = from.value;
        to.setSelectionRange(from.selectionStart, from.selectionEnd, from.selectionDirection);
      }
    }
    function syncValue() {
      copyValue(original, input);
      input.style.height = 'auto';
      input.style.height = input.scrollHeight + 'px';
    }
    input.addEventListener('input', () => {
      copyValue(input, original);
      original.dispatchEvent(new Event('input', {bubbles:true}));
      send.disabled = originalSend.disabled;
    });
    input.addEventListener('keydown', event => {
      if (event.isComposing || event.keyCode === 229 || event.key !== 'Escape') return;
      const forwarded = new KeyboardEvent('keydown', {key:'Escape', bubbles:true, cancelable:true});
      if (!original.dispatchEvent(forwarded)) event.preventDefault();
    });
    const sendHere = () => { if (!originalSend.disabled) submit(input); };
    if (bindSend) bindSend(send, sendHere);
    else send.addEventListener('click', sendHere);
    window.Fleet.bindEnterToSend(input, sendHere);

    const controls = [...well.querySelectorAll('textarea,button')].filter(el => el.id);
    const peers = controls.map(el => [el, node.querySelector('#' + el.id.slice(5))]);
    const attrs = ['disabled','readonly','placeholder','aria-label','title','hidden'];
    function syncControls() {
      box.hidden = node.hidden;
      for (const [el, peer] of peers) {
        for (const name of attrs) {
          const value = peer.getAttribute(name);
          if (value === null) el.removeAttribute(name);
          else el.setAttribute(name, value);
        }
      }
    }
    const changes = new MutationObserver(syncControls);
    for (const el of [node, ...peers.map(([, peer]) => peer)]) {
      changes.observe(el, {attributes:true, attributeFilter:attrs});
    }
    syncControls();
    syncValue();
    placeReceipt(origins.get(lastReceipt.get(note)) === true);
    pair = {original, input, note, syncValue, placeReceipt};
    return () => {
      changes.disconnect();
      receipts.disconnect();
      quoteObserver?.disconnect();
      placeReceipt(false);
      deskSeat.remove();
      releaseTray?.();
      box.remove();
      pair = null;
    };
  }

  return {
    mount, remember,
    homeInput(input) { return pair?.original === input ? pair.input : null; },
    syncValue(input) { if (pair?.original === input) pair.syncValue(); },
    source(input, id) { return pair?.original === input && origins.get(id) ? pair.input : input; },
    receipt(note, id) {
      lastReceipt.set(note, id);
      if (pair?.note === note) pair.placeReceipt(origins.get(id) === true);
    },
  };
})();
