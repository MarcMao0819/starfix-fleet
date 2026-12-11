// 测试用的最小假 DOM：成员行（renderMemberRows）和额度告警（usage.js）真正用到的那几样。
// 原来写在 vendor-live.test.mjs 里，额度告警测试也要用，挪到这里两边共用。
export class El {
  constructor(doc, name, text = '') {
    this.ownerDocument = doc;
    this.name = name;
    this.cls = '';
    this.attrs = {};
    this.children = [];
    this.parentNode = null;
    this._text = text;
    this.style = {};
    this.dataset = {};
    this.title = '';
    this.listeners = {};
  }
  get parentElement() { return this.parentNode; }
  get classList() {
    const el = this;
    const parts = () => el.cls.split(' ').filter(Boolean);
    return {
      contains: (name) => parts().includes(name),
      toggle(name, on) {
        const has = parts().includes(name);
        const want = on === undefined ? !has : Boolean(on);
        if (want && !has) el.cls = [...parts(), name].join(' ');
        if (!want && has) el.cls = parts().filter((part) => part !== name).join(' ');
        return want;
      },
      add(name) { this.toggle(name, true); },
      remove(name) { this.toggle(name, false); },
    };
  }
  addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
  // 跟浏览器一样：置灰的按钮点了不触发。
  click() { if (!this.disabled) for (const fn of this.listeners.click || []) fn({ type: 'click', target: this }); }
  // 按 class 找全部后代，测试断言用。
  all(cls) {
    return this.children.flatMap((child) => [...(child.cls.split(' ').includes(cls) ? [child] : []), ...child.all(cls)]);
  }
  get className() { return this.cls; }
  set className(v) { this.cls = v; }
  get textContent() { return this.children.length ? this.children.map((c) => c.textContent).join('') : this._text; }
  set textContent(v) { this.replaceChildren(); this._text = String(v); }
  setAttribute(k, v) { this.attrs[k] = String(v); if (k === 'class') this.cls = String(v); }
  getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; }
  removeAttribute(k) { delete this.attrs[k]; }
  appendChild(node) { return this.insertBefore(node, null); }
  insertBefore(node, ref) {
    node.remove();
    const at = ref ? this.children.indexOf(ref) : -1;
    if (at < 0) this.children.push(node); else this.children.splice(at, 0, node);
    node.parentNode = this;
    return node;
  }
  get firstChild() { return this.children[0] || null; }
  get nextSibling() {
    if (!this.parentNode) return null;
    const list = this.parentNode.children;
    return list[list.indexOf(this) + 1] || null;
  }
  remove() {
    if (!this.parentNode) return;
    this.parentNode.children.splice(this.parentNode.children.indexOf(this), 1);
    this.parentNode = null;
  }
  replaceChildren(...nodes) {
    for (const child of [...this.children]) child.remove();
    this._text = '';
    for (const node of nodes) this.appendChild(node);
  }
  querySelector(sel) {
    const byClass = sel.startsWith('.');
    for (const child of this.children) {
      if (byClass ? child.cls.split(' ').includes(sel.slice(1)) : child.name === sel) return child;
      const hit = child.querySelector(sel);
      if (hit) return hit;
    }
    return null;
  }
}
export class Doc {
  createElement(tag) { return new El(this, tag); }
  createElementNS(_ns, tag) { return new El(this, tag); }
  createTextNode(text) { return new El(this, '#text', text); }
}
