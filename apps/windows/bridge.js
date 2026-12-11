'use strict';

// The shared page already reads board, usage, report and transcripts with fetch.
// Its native fallback runs after a failed GET. Never turn that into a second request.
function nativeMessage(message, fleet, offline) {
  switch (message.type) {
    case 'ready':
    case 'memberOpened':
    case 'setLang':
    case 'fetchUsage':
      return;
    case 'fetchBoard':
      offline();
      return;
    case 'fetchTranscript':
      fleet.receiveTranscript(message.id, null);
      return;
    default:
      // postNative catches rejection and returns false to the composer.
      throw new Error('Read-only client');
  }
}

function attachWindow() {
  document.title = 'Starfix';
  const fleet = window.Fleet;
  const notice = document.createElement('span');
  notice.setAttribute('role', 'status');
  notice.hidden = true;
  document.querySelector('.command-right').prepend(notice);
  const hints = Array.from(document.querySelectorAll('.composer-wrap'), (wrap) => {
    wrap.querySelector('.composer').inert = true;
    const hint = document.createElement('div');
    hint.className = 'hint window-hint';
    wrap.append(hint);
    return hint;
  });
  const disabled = '.composer input, .composer textarea, .composer button, .rail-foot button, .head-acts button, .view-terminal, .rp-q button, .matter-page button, .matter-page input';
  const title = document.getElementById('clientTitle');
  const lock = () => {
    if (title.textContent !== 'Starfix') title.textContent = 'Starfix';
    for (const control of document.querySelectorAll(disabled)) {
      if (!control.disabled) control.disabled = true;
    }
  };
  document.querySelector('.rail-foot').inert = true;
  document.querySelector('#first').inert = true;
  const observer = new MutationObserver(lock);
  observer.observe(document.querySelector('#shell'), {childList: true, subtree: true, attributes: true, attributeFilter: ['disabled']});
  // Only change enabled controls, so the observer settles after one pass.
  const paint = fleet.state.onUpdate;
  let previous;
  fleet.state.onUpdate = () => {
    const board = fleet.state.board;
    if (board && previous !== board) {
      previous = board;
      fleet.state.members = Array.isArray(board.members) ? board.members : [];
      notice.hidden = true;
    }
    paint();
    const english = fleet.state.lang === 'en';
    const hint = english ? 'Read only · The host has no send interface yet.' : '只读 · 主机还没开放发送接口';
    for (const node of hints) if (node.textContent !== hint) node.textContent = hint;
    notice.textContent = english ? 'Board offline · Check the SSH tunnel' : '看板已断开，请检查主机和 SSH 转发';
    lock();
  };
  window.webkit = {messageHandlers: {fleet: {postMessage: (msg) => nativeMessage(msg, fleet, () => { notice.hidden = false; })}}};
  fleet.state.onUpdate();
  fleet.setBoard(window.location.origin);
}

if (typeof module !== 'undefined') module.exports = {nativeMessage};
if (typeof window !== 'undefined') window.addEventListener('DOMContentLoaded', attachWindow, {once: true});
