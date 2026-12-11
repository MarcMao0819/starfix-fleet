'use strict';
// The one-use browser profile keeps this launch credential across page navigation.
// Only authenticated same-origin API requests carry it, never links or remote forwards.
(() => {
  if (location.hash && /^#[A-Za-z0-9_-]{43}$/.test(location.hash)) {
    sessionStorage.setItem('starfix-window', location.hash.slice(1));
    history.replaceState(null, '', location.pathname);
  }
  const key = sessionStorage.getItem('starfix-window');
  if (!key) return;
  const original = window.fetch.bind(window);
  window.fetch = (input, options = {}) => {
    const url = new URL(input instanceof Request ? input.url : input, location.href);
    if (url.origin !== location.origin || !url.pathname.startsWith('/api/')) return original(input, options);
    const headers = new Headers(options.headers || (input instanceof Request ? input.headers : undefined));
    headers.set('X-Starfix-Window', key);
    return original(input, {...options, headers, redirect:'error'});
  };
})();
