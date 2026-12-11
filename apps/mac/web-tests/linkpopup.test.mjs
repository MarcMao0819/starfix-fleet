import assert from 'node:assert/strict';
import test from 'node:test';
import { renderTranscript } from '../Sources/FleetApp/Resources/web/chat.js';

class Node {
  constructor(document, tag) {
    this.ownerDocument = document;
    this.tag = tag;
    this.children = [];
    this.attributes = {};
    this.dataset = {};
    this.events = {};
    this.hidden = false;
    this.scrollTop = 0;
    this.clientHeight = 70;
    this.classList = { add: name => { this.className = name; } };
  }

  append(...children) { this.children.push(...children); }
  prepend(node) { this.children.unshift(...node.children); }
  replaceChildren(...children) { this.children = children; }
  get lastElementChild() { return this.children.at(-1); }
  set textContent(text) { this.children = [text]; }
  get textContent() { return this.children.map(child => typeof child === 'string' ? child : child.textContent).join(''); }
  get scrollHeight() { return this.all(node => node.tag === 'article').length * 48; }
  setAttribute(key, value) { this.attributes[key] = value; }
  addEventListener(event, handler) { this.events[event] = handler; }
  all(predicate) {
    const found = predicate(this) ? [this] : [];
    for (const child of this.children) {
      if (child instanceof Node) found.push(...child.all(predicate));
    }
    return found;
  }
  find(tag) { return this.all(node => node.tag === tag)[0]; }
}

function fixture() {
  const document = {
    createElement: tag => new Node(document, tag),
    createDocumentFragment: () => new Node(document, 'fragment'),
    defaultView: {},
  };
  const el = document.createElement('section');
  Object.defineProperty(el, 'scrollTop', {
    get: () => el.top || 0,
    set: value => { el.top = Math.max(0, Math.min(value, el.scrollHeight - el.clientHeight)); },
  });
  return el;
}

test('non-openable local path links render plain text with title instead of raw markdown brackets', () => {
  const el = fixture();
  const body = [
    '详见 [回执](/tmp/x.md)，另见 [**校验** `sha`](~/docs/check.md)、[说明](./notes.md)、[上层](../plan.md)、[本地](file:///tmp/a.md) 以及 [空格](</tmp/my report.md>)。',
  ].join('');
  renderTranscript(el, [{ id: 'm1', type: 'text', role: 'assistant', text: body }], 'zh');

  assert.equal(el.all(node => node.tag === 'a').length, 0);
  const article = el.find('article');
  assert.doesNotMatch(article.textContent, /\[|\]\(/);

  const spans = article.all(node => node.tag === 'span' && typeof node.attributes.title === 'string');
  assert.deepEqual(
    spans.map(node => [node.textContent, node.attributes.title]),
    [
      ['回执', '/tmp/x.md'],
      ['校验 sha', '~/docs/check.md'],
      ['说明', './notes.md'],
      ['上层', '../plan.md'],
      ['本地', 'file:///tmp/a.md'],
      ['空格', '/tmp/my report.md'],
    ],
  );
  assert.equal(spans[1].find('strong').textContent, '校验');
  assert.equal(spans[1].find('code').textContent, 'sha');
});

test('http(s), mailto, fragment and verified fleet-delivery links stay unchanged while unsafe schemes stay literal', () => {
  const el = fixture();
  const htmlFile = '/tmp/preview-demo.html';
  const htmlMd = `[打开本地 HTML](${htmlFile})`;
  const prefix = '报告：';
  const suffix = '，参考 [文档](https://example.test/doc) [联系](mailto:dev@example.test) [章节](#part-1) [回执](/tmp/x.md) [拒1](javascript:alert) [拒2](//evil.test/x.md) [拒3](fleet-delivery:/tmp/spoof.html)';
  const body = prefix + htmlMd + suffix;
  const start = Array.from(prefix).length;
  const files = [{ start, end: start + htmlMd.length, label: '打开本地 HTML', path: htmlFile }];

  renderTranscript(el, [{ id: 'm2', type: 'text', role: 'assistant', text: body, files }], 'zh');

  const links = el.all(node => node.tag === 'a');
  assert.deepEqual(
    links.map(node => [node.textContent, node.attributes.href, node.attributes.title ?? null]),
    [
      ['打开本地 HTML', 'fleet-delivery:' + encodeURIComponent(htmlFile), htmlFile],
      ['文档', 'https://example.test/doc', null],
      ['联系', 'mailto:dev@example.test', null],
      ['章节', '#part-1', null],
    ],
  );

  const localSpans = el.all(node => node.tag === 'span' && node.attributes.title === '/tmp/x.md');
  assert.equal(localSpans.length, 1);
  assert.equal(localSpans[0].textContent, '回执');

  const text = el.find('article').textContent;
  assert.match(text, /\[拒1\]\(javascript:alert\)/);
  assert.match(text, /\[拒2\]\(\/\/evil\.test\/x\.md\)/);
  assert.match(text, /\[拒3\]\(fleet-delivery:\/tmp\/spoof\.html\)/);
});
