'use strict';

(function () {
  async function request(url, options = {}) {
    const handler = window.webkit?.messageHandlers?.boardRequest;
    if (!handler?.postMessage) return fetch(url, options);

    const {signal, method = 'GET'} = options;
    if (signal?.aborted) throw signal.reason;
    const message = {url, method};
    if (options.body !== undefined) message.body = JSON.parse(options.body);
    let abort;
    try {
      const reply = handler.postMessage(message);
      const result = signal ? await Promise.race([reply, new Promise((_, reject) => {
        abort = () => reject(signal.reason);
        signal.addEventListener('abort', abort, {once:true});
      })]) : await reply;
      if (typeof result.imageBase64 === 'string' && typeof result.contentType === 'string') {
        const bytes = Uint8Array.from(atob(result.imageBase64), char => char.charCodeAt(0));
        return new Response(bytes, {status:result.status, headers:{'Content-Type':result.contentType}});
      }
      const body = result.bodyJSON ?? JSON.stringify(result.body);
      return new Response([204,205,304].includes(result.status) ? null : body, {status:result.status});
    } finally {
      if (abort) signal.removeEventListener('abort', abort);
    }
  }
  window.BoardRequest = {fetch:request};
})();
