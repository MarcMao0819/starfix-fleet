'use strict';

// Both surfaces consume the selected member's live store and share the polling session.
// Only the DOM, history scroll position and presentation belong to an individual view.
window.MemberTranscripts = {
  create({ main, chat, lang, page, covered, loadBefore, setText, setHidden, recipient, deliveries, paintDelivery }) {
    const home = { el: main };
    let panel = null;
    let status = null;
    let visible = false;
    const limit = window.MemberLive.KEEP * 2;
    const surfaces = () => panel ? [home, panel] : [home];
    const paused = surface => surface === home && panel && covered();
    const deliveryPainter = typeof paintDelivery === 'function' ? paintDelivery : undefined;

    function syncPending(surface, pending) {
      const key = typeof recipient === 'function' ? recipient() : '';
      const rows = key && typeof deliveries === 'function' ? deliveries(key) : [];
      chat().syncPending(surface.el, pending, lang(), rows, deliveryPainter, key);
    }

    function clear(surface) {
      const old = surface.el;
      chat()?.disposeTranscript(old);
      const el = old.ownerDocument.createElement('div');
      el.id = old.id;
      el.className = 'member-transcript';
      el.hidden = !visible;
      old.replaceWith(el);
      surface.el = el;
      surface.ready = false;
      surface.hasPending = false;
    }

    function paint(surface, incoming, initial = false) {
      const renderer = chat();
      if (!renderer) return;
      if (paused(surface)) {
        if (initial || incoming.messages.length || surface.hasPending || incoming.pending?.length) {
          surface.dirty = true;
        }
        return;
      }
      surface.dirty = false;
      if (!initial && renderer.viewingHistory(surface.el)) return;
      if (initial || !surface.ready || renderer.recordCount(surface.el) + incoming.messages.length > limit) {
        const snapshot = page();
        if (surface.ready) clear(surface);
        if (!snapshot) return;
        incoming = snapshot;
        renderer.configureTranscript(surface.el, {
          dialogueOnly: surface === panel,
          retainDetails: false,
          before: snapshot.before,
          older: snapshot.older,
          recordCreated: snapshot.record_created,
          loadBefore,
          reason: window.MemberChat.reasonText(snapshot.reason, lang()),
          limit,
          latest: () => {
            paint(surface, { messages: [] }, true);
            if (status && visible) renderer.setTranscriptActivity(surface.el, status, lang());
          },
        }, lang());
        surface.ready = true;
      }
      renderer.appendMessages(surface.el, incoming.messages, lang());
      surface.hasPending = Boolean(incoming.pending?.length);
      syncPending(surface, incoming.pending);
    }

    function visibility() {
      if (paused(home)) {
        if (home.ready) chat()?.pauseTranscript(home.el);
      } else if (visible && (home.dirty || !home.ready)) {
        paint(home, { messages: [] }, true);
      }
      if (!paused(home) && home.ready && visible && status) {
        chat().setTranscriptActivity(home.el, status, lang());
      }
    }

    return {
      reset() {
        status = null;
        visible = false;
        for (const surface of surfaces()) clear(surface);
      },
      desktop(content) {
        if (panel) chat()?.disposeTranscript(panel.el);
        panel = content ? {
          el: content.querySelector('#memberTranscript'),
          name: content.querySelector('#memberName'),
          badge: content.querySelector('#memberState'),
          meta: content.querySelector('#desktopMemberMeta'),
          location: content.querySelector('#desktopMemberLocation'),
          readOnly: content.querySelector('#desktopReadOnlyStatus'),
          keyWait: content.querySelector('#desktopKeyWait'),
          keyWaitText: content.querySelector('#desktopKeyWaitText'),
          keyWaitTerminal: content.querySelector('#desktopKeyWaitTerminal'),
          empty: content.querySelector('#memberEmpty'),
          reason: content.querySelector('#memberReason'),
          emptyTerminal: content.querySelector('#desktopEmptyTerminal'),
        } : null;
        if (panel) paint(panel, { messages: [] });
        visibility();
      },
      visibility,
      receipts(pending) {
        for (const surface of surfaces()) {
          if (surface.ready && !paused(surface) && !chat().viewingHistory(surface.el)) {
            syncPending(surface, pending);
          }
        }
      },
      update(incoming, initial) {
        for (const surface of surfaces()) paint(surface, incoming, initial);
      },
      show(value, { name, state, status, meta = '', reason, location = '', readOnly = '', keyWait = false, keyWaitText = '', terminalLabel = '', showEmptyTerminal = false }) {
        visible = value;
        if (panel) {
          setText(panel.name, name);
          setHidden(panel.badge, !state);
          if (panel.badge.dataset.state !== state) panel.badge.dataset.state = state;
          setText(panel.badge, status);
          setHidden(panel.meta, !meta);
          setText(panel.meta, meta);
          setHidden(panel.location, !location);
          setText(panel.location, location);
          setHidden(panel.readOnly, !readOnly);
          setText(panel.readOnly, readOnly);
          setHidden(panel.keyWait, !keyWait);
          setText(panel.keyWaitText, keyWaitText);
          setText(panel.keyWaitTerminal, terminalLabel);
          setHidden(panel.empty, !reason);
          setText(panel.reason, reason);
          setHidden(panel.emptyTerminal, !showEmptyTerminal);
          setText(panel.emptyTerminal, terminalLabel);
        }
        for (const surface of surfaces()) setHidden(surface.el, !visible);
      },
      activity(value) {
        status = value;
        for (const surface of surfaces()) {
          if (surface.ready && visible && !paused(surface)) chat().setTranscriptActivity(surface.el, status, lang());
        }
      },
    };
  },
};
