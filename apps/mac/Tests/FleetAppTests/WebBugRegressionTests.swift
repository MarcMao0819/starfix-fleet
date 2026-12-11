import AppKit
@testable import FleetApp
import FleetCore
import JavaScriptCore
import Testing

@Suite("Web Bug Regressions")
struct WebBugRegressionTests {
    private static var webDir: URL {
        URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent()
            .deletingLastPathComponent()
            .deletingLastPathComponent()
            .appendingPathComponent("Sources/FleetApp/Resources/web")
    }

    private static func readWeb(_ name: String) throws -> String {
        try String(contentsOf: webDir.appendingPathComponent(name), encoding: .utf8)
    }

    private static func makeContext() throws -> JSContext {
        guard let ctx = JSContext() else {
            Issue.record("Failed to create JSContext")
            throw CancellationError()
        }
        var jsException: String?
        ctx.exceptionHandler = { _, exc in
            jsException = exc?.toString() ?? "Unknown JS error"
        }
        let bootstrap = """
        var globalThis = this;
        globalThis.__consoleErrors = [];
        globalThis.console = {
          error: function() { globalThis.__consoleErrors.push(Array.from(arguments).map(String).join(' ')); },
          warn: function() {},
          log: function() {}
        };
        globalThis.structuredClone = function(v) { return JSON.parse(JSON.stringify(v)); };
        globalThis.CSS = { escape: function(s) { return String(s); } };
        globalThis.requestAnimationFrame = function(cb) { return 1; };
        globalThis.cancelAnimationFrame = function() {};
        globalThis.setTimeout = function() { return 1; };
        globalThis.clearTimeout = function() {};
        globalThis.queueMicrotask = function(fn) { fn(); };
        globalThis.matchMedia = function() { return { matches: false, addEventListener: function() {} }; };
        """
        ctx.evaluateScript(bootstrap)
        ctx.evaluateScript(try Self.readWeb("time-dividers.js"))
        if let jsException {
            Issue.record("Bootstrap JS error: \(jsException)")
        }
        return ctx
    }

    @Test(": detached status opens workingPop on desktop, keeps hover tooltip, and dismisses cleanly")
    func detachedStatusWorkingPopAndHoverTooltip() throws {
        let ctx = try Self.makeContext()
        var jsError: String?
        ctx.exceptionHandler = { _, exc in
            jsError = exc?.toString()
        }

        let clientHTML = try Self.readWeb("client.html")
        let scripts: [String] = try [
            "report.js",
            "member-chat.js",
            "drafts.js",
            "dock-rail.js",
            "secretary.js",
            "member-transcripts.js",
            "fleet.js",
            "module-layout.js",
        ].map(Self.readWeb)

        guard let scriptStart = clientHTML.range(of: "<script>\n(function () {"),
              let livePullRange = clientHTML.range(of: "  livePull = window.MemberLive.createPuller(", range: scriptStart.upperBound..<clientHTML.endIndex)
        else {
            Issue.record("Could not locate inline script in client.html")
            return
        }
        let inlinePrefix = String(clientHTML[scriptStart.upperBound..<livePullRange.lowerBound])

        for (idx, src) in scripts.enumerated() {
            ctx.setObject(src, forKeyedSubscript: "__src_\(idx)" as NSString)
        }
        ctx.setObject(inlinePrefix, forKeyedSubscript: "__inlinePrefix" as NSString)

        let harness = #"""
        (function() {
          const messages = [];
          function makeDoc(name) {
            const elements = new Map();
            const doc = {
              name,
              baseURI: 'file:///web/client.html',
              documentElement: { lang: 'zh-CN', dataset: {}, classList: { add() {}, toggle() {}, remove() {} }, hasAttribute() { return false; }, removeAttribute() {} },
              head: { append() {}, appendChild() {} },
              body: null,
              styleSheets: [],
              addEventListener() {},
              removeEventListener() {},
              importNode(node) {
                const clone = (src) => {
                  if (!src) return null;
                  const copy = doc.createElement(src.tagName || 'div');
                  copy.id = src.id || '';
                  copy.hidden = Boolean(src.hidden);
                  copy.textContent = src.textContent || '';
                  for (const c of src._classes || []) copy.classList.add(c);
                  for (const [k, v] of Object.entries(src.dataset || {})) copy.dataset[k] = v;
                  for (const [k, v] of Object.entries(src.attributes || {})) copy.attributes[k] = v;
                  for (const child of src.children || []) copy.append(clone(child));
                  return copy;
                };
                if (node && node.firstElementChild && !node.tagName) {
                  return { firstElementChild: clone(node.firstElementChild) };
                }
                return clone(node);
              },
              createComment(text) {
                const adoptToDoc = (node) => {
                  if (!node || typeof node !== 'object') return;
                  node.ownerDocument = doc;
                  for (const sub of node.children || []) adoptToDoc(sub);
                };
                const marker = {
                  nodeType: 8,
                  text,
                  ownerDocument: doc,
                  parentElement: null,
                  after(n) { adoptToDoc(n); n.parentElement = marker.parentElement; },
                  replaceWith(n) { adoptToDoc(n); n.parentElement = marker.parentElement; }
                };
                return marker;
              },
              createTextNode(textContent) { return { textContent: String(textContent), ownerDocument: doc }; },
              createElementNS(_ns, tag) { return this.createElement(tag); },
              getElementById(id) {
                const found = doc.body?.querySelector?.('#' + id);
                if (found) return found;
                if (!elements.has(id)) {
                  const el = this.createElement('div');
                  el.id = id;
                  doc.body?.append(el);
                  elements.set(id, el);
                }
                return elements.get(id);
              },
              querySelector(sel) {
                if (sel === '.module-slot') return this._slot || null;
                if (sel && sel.startsWith('#')) return this.getElementById(sel.slice(1));
                return doc.body?.querySelector?.(sel) || null;
              },
              querySelectorAll(sel) { return doc.body?.querySelectorAll?.(sel) || []; },
              createElement(tag = 'div') {
                const handlers = new Map();
                const classes = new Set();
                const styleStore = {};
                const matchSingle = (node, s) => {
                  if (!node || !node.tagName) return false;
                  const attrMatch = s.match(/^\[([a-zA-Z0-9_-]+)(?:="([^"]*)")?\]$/);
                  if (attrMatch) {
                    const [, k, v] = attrMatch;
                    const camel = k.startsWith('data-') ? k.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase()) : '';
                    const actual = camel ? node.dataset?.[camel] : node.getAttribute?.(k);
                    return v === undefined ? actual != null : String(actual) === v;
                  }
                  if (s.startsWith('#')) return node.id === s.slice(1);
                  if (s.startsWith('.')) return node.classList?.contains(s.slice(1));
                  return node.tagName.toLowerCase() === s.toLowerCase();
                };
                const el = {
                  tagName: String(tag).toUpperCase(),
                  ownerDocument: doc,
                  parentElement: null,
                  children: [],
                  childNodes: [],
                  _classes: classes,
                  get className() { return [...classes].join(' '); },
                  set className(v) {
                    classes.clear();
                    String(v || '').split(/\s+/).filter(Boolean).forEach(c => classes.add(c));
                    this.attributes['class'] = String(v || '');
                  },
                  dataset: {},
                  attributes: {},
                  textContent: '',
                  title: '',
                  value: '',
                  hidden: false,
                  open: false,
                  scrollHeight: 112,
                  style: new Proxy(styleStore, {
                    set(t, k, v) { t[k] = v; return true; },
                    get(t, k) {
                      if (k === 'setProperty') return (p, v) => { t[p] = v; };
                      if (k === 'getPropertyValue') return (p) => t[p] || '';
                      if (k === 'removeProperty') return (p) => { delete t[p]; };
                      return t[k] || '';
                    }
                  }),
                  classList: {
                    add(...c) { c.forEach(x => classes.add(x)); },
                    remove(...c) { c.forEach(x => classes.delete(x)); },
                    toggle(c, force) {
                      const on = force === undefined ? !classes.has(c) : Boolean(force);
                      if (on) classes.add(c); else classes.delete(c);
                      return on;
                    },
                    contains(c) { return classes.has(c); }
                  },
                  addEventListener(type, fn) { handlers.set(type, fn); },
                  removeEventListener(type) { handlers.delete(type); },
                  fire(type, event = {}) { handlers.get(type)?.(event); },
                  before(marker) { marker.parentElement = this.parentElement; },
                  remove() {
                    if (this.parentElement) {
                      this.parentElement.children = this.parentElement.children.filter(c => c !== this);
                      this.parentElement.childNodes = this.parentElement.childNodes.filter(c => c !== this);
                      this.parentElement = null;
                    }
                  },
                  replaceWith(other) {
                    if (other && this.parentElement) {
                      other.ownerDocument = this.ownerDocument;
                      other.parentElement = this.parentElement;
                    }
                  },
                  append(...kids) {
                    const targetDoc = this.ownerDocument || doc;
                    const adopt = (node) => {
                      if (!node || typeof node !== 'object') return;
                      node.ownerDocument = targetDoc;
                      for (const sub of node.children || []) adopt(sub);
                    };
                    for (const k of kids) {
                      if (k && typeof k === 'object' && k.tagName) {
                        if (k.parentElement && k.parentElement !== this) {
                          k.parentElement.children = k.parentElement.children.filter(c => c !== k);
                        }
                        adopt(k);
                        k.parentElement = this;
                        this.children.push(k);
                      }
                      this.childNodes.push(k);
                    }
                  },
                  appendChild(child) { this.append(child); return child; },
                  insertBefore(child, _ref) { this.append(child); return child; },
                  prepend(...kids) {
                    const targetDoc = this.ownerDocument || doc;
                    for (const k of [...kids].reverse()) {
                      if (k && typeof k === 'object' && k.tagName) {
                        k.ownerDocument = targetDoc;
                        k.parentElement = this;
                        this.children.unshift(k);
                      }
                      this.childNodes.unshift(k);
                    }
                  },
                  replaceChildren(...kids) {
                    this.children = [];
                    this.childNodes = [];
                    this.append(...kids);
                  },
                  setAttribute(k, v) {
                    this.attributes[k] = String(v);
                    if (k === 'class') {
                      classes.clear();
                      String(v).split(/\s+/).filter(Boolean).forEach(c => classes.add(c));
                    }
                  },
                  getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attributes, k) ? this.attributes[k] : null; },
                  removeAttribute(k) { delete this.attributes[k]; },
                  hasAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attributes, k); },
                  closest(sel) {
                    let cur = this;
                    while (cur) {
                      if (matchSingle(cur, sel)) return cur;
                      cur = cur.parentElement;
                    }
                    return null;
                  },
                  querySelector(sel) {
                    return this.querySelectorAll(sel)[0] || null;
                  },
                  querySelectorAll(sel) {
                    const out = [];
                    const parts = String(sel || '').trim().split(/\s+/).filter(Boolean);
                    const walk = (root) => {
                      for (const child of root.children || []) {
                        if (parts.length === 1 && matchSingle(child, parts[0])) out.push(child);
                        else if (parts.length === 2 && matchSingle(child, parts[1])) {
                          let p = child.parentElement;
                          while (p && p !== this.parentElement) {
                            if (matchSingle(p, parts[0])) { out.push(child); break; }
                            p = p.parentElement;
                          }
                        }
                        walk(child);
                      }
                    };
                    walk(this);
                    return out;
                  },
                  getBoundingClientRect() { return { x: 20, y: 10, left: 20, top: 10, right: 160, bottom: 34, width: 140, height: 24 }; },
                  getClientRects() { return [{ width: 140, height: 24 }]; },
                  showModal() { this.open = true; },
                  show() { this.open = true; },
                  close() { this.open = false; },
                  focus() {},
                  setSelectionRange() {},
                };
                return el;
              }
            };
            doc.body = doc.createElement('body');
            return doc;
          }

          const document = makeDoc('main');
          // Set up desktopMemberView template like client.html
          const tpl = document.getElementById('desktopMemberView');
          const tplRoot = document.createElement('div');
          tplRoot.id = 'memberContent';
          const tplBar = document.createElement('div');
          tplBar.id = 'memberBar';
          const tplName = document.createElement('span');
          tplName.id = 'memberName';
          const tplState = document.createElement('span');
          tplState.id = 'memberState';
          const tplTermBtn = document.createElement('button');
          tplTermBtn.id = 'desktopViewTerminal';
          tplBar.append(tplName, tplState, tplTermBtn);
          const tplEmpty = document.createElement('div');
          tplEmpty.id = 'memberEmpty';
          const tplReason = document.createElement('p');
          tplReason.id = 'memberReason';
          tplEmpty.append(tplReason);
          const tplTranscript = document.createElement('div');
          tplTranscript.id = 'memberTranscript';
          tplRoot.append(tplBar, tplEmpty, tplTranscript);
          tpl.content = { firstElementChild: tplRoot };

          const popups = [];
          const window = {
            document,
            innerWidth: 1200,
            innerHeight: 800,
            localStorage: { getItem() { return null; }, setItem() {} },
            ResizeObserver: class { observe() {} disconnect() {} },
            MutationObserver: class { observe() {} disconnect() {} },
            webkit: {
              messageHandlers: {
                fleet: { postMessage(p) { messages.push(structuredClone(p)); } }
              }
            },
            open() {
              const pDoc = makeDoc('popup-' + popups.length);
              const slot = pDoc.createElement('div');
              slot._isSlot = true;
              pDoc._slot = slot;
              const origReplace = pDoc.body.replaceChildren.bind(pDoc.body);
              pDoc.body.replaceChildren = (...kids) => {
                origReplace(...kids);
                if (kids[0]) pDoc._slot = kids[0];
              };
              const pop = {
                closed: false,
                innerWidth: 280,
                document: pDoc,
                webkit: {
                  messageHandlers: {
                    fleet: { postMessage(p) { messages.push({ ...structuredClone(p), __popupIndex: popups.indexOf(pop) }); } }
                  }
                },
                addEventListener() {},
                removeEventListener() {},
                getComputedStyle() { return { getPropertyValue() { return ''; }, rowGap: '0', paddingTop: '0', paddingBottom: '0', marginTop: '0', marginBottom: '0', minHeight: '24' }; },
                close() { this.closed = true; }
              };
              pDoc.defaultView = pop;
              popups.push(pop);
              return pop;
            },
            addEventListener() {},
            matchMedia() { return { matches: false, addEventListener() {} }; },
            PlaneClient: { connect: () => ({ sent() {}, result() {}, observe() {}, recallResult() {}, refresh() {}, setCovered() {}, feed() {}, withFeed: u => u, leave() {}, stay() {}, dockDetached() {} }) },
            MemberLive: { createStore: () => ({ openFromCache: (s, k, n) => ({ opened: s.open(k, n), page: null, result: { ignored: true } }), asPage: () => null, slot: () => ({ pending: [] }) }) },
            FleetAttach: { createTray: () => ({ show() {}, ready: () => [], saving: () => false, release() {}, receive: () => false }) },
            FleetRailWidth: { attach: () => ({ reset() {} }) },
          };
          globalThis.window = window;
          globalThis.document = document;
          globalThis.innerWidth = 1200;
          globalThis.innerHeight = 800;
          globalThis.ResizeObserver = window.ResizeObserver;
          globalThis.MutationObserver = window.MutationObserver;

          const runModule = (code) => {
            const module = { exports: {} };
            const fn = new Function('window', 'document', 'module', 'exports', code);
            fn(window, document, module, module.exports);
            return module.exports;
          };
          window.FleetReport = runModule(__src_0);
          window.MemberChat = runModule(__src_1);
          window.FleetDrafts = runModule(__src_2);
          window.DockRail = runModule(__src_3);
          window.Secretary = runModule(__src_4);
          runModule(__src_5);
          runModule(__src_6);
          window.FleetModuleTokens = { size: { gap: 8, snap: 10, overlap: 12 }, staleOpacity: 0.6, editTintPercent: 12, color: { light: {}, dark: {} } };
          runModule(__src_7);

          window.Fleet.state.members = [
            { key: 'cap-1', name: '舰长一', role: 'captain', live: 'busy' },
            { key: 'crew-2', name: '舰员二', role: 'crew', captain: 'cap-1' }
          ];
          window.Fleet.state.lang = 'zh';

          const pulseEl = document.getElementById('pulse');
          const workingPopEl = document.getElementById('workingPop');

          const clientFn = new Function('window', 'document', '(function () {' + __inlinePrefix + '\nwindow.__paintPulse = paintPulse;\n})();');
          clientFn(window, document);
          window.FleetModules.mount();

          // Detach status and member onto desktop
          window.FleetModules.restore({
            status: { desktop: true, rect: { x: 0.1, y: 0.1, width: 0.15, height: 0.04 }, layer: 1 },
            member: { desktop: true, rect: { x: 0.2, y: 0.2, width: 0.4, height: 0.5 }, layer: 2 }
          });

          const nodes = window.Fleet.memberView({}, window.Fleet.state.members);
          window.__paintPulse(nodes, 'zh');

          const pill = pulseEl.children.find(c => c.dataset.jump === 'working');
          const detachedPulse = pulseEl.ownerDocument !== document;
          const hoverTitleWhenDetached = pill ? pill.title : '';

          // Click detached working pill -> should open workingPop in a usageDetail popup
          pulseEl.fire('click', { target: pill, stopPropagation() {} });
          const workingPopDetached = workingPopEl.ownerDocument !== document;
          const usageDetailMsg = messages.find(m => m.type === 'moduleLayout' && m.command === 'usageDetail' && m.id === 'status');

          // Click member item inside detached workingPop -> should reveal/focus detached member without 'present'
          const listBox = workingPopEl.children.find(c => c.classList.contains('working-pop-list'));
          const firstItem = listBox ? listBox.children[0] : null;
          messages.length = 0;
          if (firstItem) firstItem.fire('click');
          const closedBackToMain = workingPopEl.ownerDocument === document && workingPopEl.hidden === true;
          const revealedMember = messages.some(m => m.type === 'moduleLayout' && m.command === 'revealPanel' && m.id === 'member');
          const focusedMember = messages.some(m => m.type === 'moduleLayout' && m.command === 'focusPanel' && m.id === 'member');
          const forcedMainPresent = messages.some(m => m.type === 'moduleLayout' && m.command === 'present');

          // Re-open workingPop and test dismissUsage()
          pulseEl.fire('click', { target: pill, stopPropagation() {} });
          window.FleetModules.dismissUsage();
          const dismissedCleanly = workingPopEl.hidden === true && workingPopEl.ownerDocument === document;

          // Bring status back to main window -> hover title should clear so .working-tooltip is not duplicated
          window.FleetModules.restore({});
          const titleClearedOnMain = pill ? pill.title === '' : false;

          return {
            consoleErrors: globalThis.__consoleErrors.join(' | '),
            detachedPulse,
            hoverTitleWhenDetached,
            workingPopDetached,
            hasUsageDetailMsg: Boolean(usageDetailMsg),
            usageDetailWidth: usageDetailMsg?.width || 0,
            closedBackToMain,
            revealedMember,
            focusedMember,
            forcedMainPresent,
            dismissedCleanly,
            titleClearedOnMain
          };
        })();
        """#

        guard let result = ctx.evaluateScript(harness)?.toDictionary() else {
            Issue.record("JS harness returned nil; jsError=\(jsError ?? "none")")
            return
        }
        #expect(jsError == nil, "Unexpected JS error: \(jsError ?? "")")
        #expect((result["consoleErrors"] as? String ?? "").isEmpty)
        #expect(result["detachedPulse"] as? Bool == true)
        let hoverTitle = result["hoverTitleWhenDetached"] as? String ?? ""
        #expect(hoverTitle.contains("清单里在干活 1 位"))
        #expect(hoverTitle.contains("看不出忙闲的成员：舰员二"))
        #expect(result["workingPopDetached"] as? Bool == true)
        #expect(result["hasUsageDetailMsg"] as? Bool == true)
        #expect((result["usageDetailWidth"] as? Double ?? 0) == 280)
        #expect(result["closedBackToMain"] as? Bool == true)
        #expect(result["revealedMember"] as? Bool == true)
        #expect(result["focusedMember"] as? Bool == true)
        #expect(result["forcedMainPresent"] as? Bool == false)
        #expect(result["dismissedCleanly"] as? Bool == true)
        #expect(result["titleClearedOnMain"] as? Bool == true)
    }

    @Test(": failed provider icon falls back to monogram in both SVG avatar and quota badge")
    func providerIconLoadErrorFallsBackToMonogram() throws {
        let ctx = try Self.makeContext()
        var jsError: String?
        ctx.exceptionHandler = { _, exc in
            jsError = exc?.toString()
        }

        let fleetSrc = try Self.readWeb("fleet.js")
        let moduleLayoutSrc = try Self.readWeb("module-layout.js")
        let dockRailSrc = try Self.readWeb("dock-rail.js")
        ctx.setObject(fleetSrc, forKeyedSubscript: "__fleetSrc" as NSString)
        ctx.setObject(moduleLayoutSrc, forKeyedSubscript: "__moduleLayoutSrc" as NSString)
        ctx.setObject(dockRailSrc, forKeyedSubscript: "__dockRailSrc" as NSString)

        let harness = #"""
        (function() {
          function makeNode(doc, tag) {
            const handlers = new Map();
            const classes = new Set();
            const attrs = {};
            const styleStore = {};
            const node = {
              tagName: String(tag).toUpperCase(),
              ownerDocument: doc,
              parentElement: null,
              children: [],
              childNodes: [],
              dataset: {},
              attributes: attrs,
              textContent: '',
              hidden: false,
              style: new Proxy(styleStore, {
                set(t, k, v) { t[k] = v; return true; },
                get(t, k) {
                  if (k === 'setProperty') return (p, v) => { t[p] = v; };
                  if (k === 'getPropertyValue') return (p) => t[p] || '';
                  if (k === 'removeProperty') return (p) => { delete t[p]; };
                  return t[k] || '';
                }
              }),
              get className() { return [...classes].join(' '); },
              set className(v) {
                classes.clear();
                String(v || '').split(/\s+/).filter(Boolean).forEach(c => classes.add(c));
                attrs['class'] = String(v || '');
              },
              classList: {
                add(...c) { c.forEach(x => classes.add(x)); },
                remove(...c) { c.forEach(x => classes.delete(x)); },
                toggle(c, force) {
                  const on = force === undefined ? !classes.has(c) : Boolean(force);
                  if (on) classes.add(c); else classes.delete(c);
                  return on;
                },
                contains(c) { return classes.has(c); }
              },
              addEventListener(type, fn) { handlers.set(type, fn); },
              fire(type, ev = {}) { handlers.get(type)?.(ev); },
              setAttribute(k, v) {
                attrs[k] = String(v);
                if (k === 'class') this.className = v;
              },
              getAttribute(k) { return Object.prototype.hasOwnProperty.call(attrs, k) ? attrs[k] : null; },
              removeAttribute(k) { delete attrs[k]; },
              hasAttribute(k) { return Object.prototype.hasOwnProperty.call(attrs, k); },
              append(...kids) {
                for (const k of kids) {
                  if (k && typeof k === 'object') {
                    k.parentElement = this;
                    k.ownerDocument = this.ownerDocument;
                    this.children.push(k);
                  }
                  this.childNodes.push(k);
                }
              },
              appendChild(c) { this.append(c); return c; },
              prepend(...kids) {
                for (const k of [...kids].reverse()) {
                  if (k && typeof k === 'object') {
                    k.parentElement = this;
                    k.ownerDocument = this.ownerDocument;
                    this.children.unshift(k);
                  }
                  this.childNodes.unshift(k);
                }
              },
              remove() {
                if (this.parentElement) {
                  this.parentElement.children = this.parentElement.children.filter(c => c !== this);
                  this.parentElement.childNodes = this.parentElement.childNodes.filter(c => c !== this);
                  this.parentElement = null;
                }
              },
              replaceWith(other) {
                if (!this.parentElement) return;
                const p = this.parentElement;
                const idx = p.children.indexOf(this);
                if (idx >= 0) {
                  other.parentElement = p;
                  other.ownerDocument = p.ownerDocument;
                  p.children.splice(idx, 1, other);
                  this.parentElement = null;
                }
              },
              querySelector(sel) {
                const walk = (root) => {
                  for (const c of root.children || []) {
                    if (sel.startsWith('.') && c.classList?.contains(sel.slice(1))) return c;
                    if (sel.startsWith('#') && c.id === sel.slice(1)) return c;
                    if (c.tagName?.toLowerCase() === sel.toLowerCase()) return c;
                    const hit = walk(c);
                    if (hit) return hit;
                  }
                  return null;
                };
                return walk(this);
              },
              querySelectorAll(sel) {
                const out = [];
                const walk = (root) => {
                  for (const c of root.children || []) {
                    if (sel.startsWith('.') && c.classList?.contains(sel.slice(1))) out.push(c);
                    walk(c);
                  }
                };
                walk(this);
                return out;
              },
            };
            return node;
          }

          const doc = {
            baseURI: 'file:///web/client.html',
            createElement(tag) { return makeNode(doc, tag); },
            createElementNS(_ns, tag) { return makeNode(doc, tag); },
          };
          const window = { document: doc, addEventListener() {} };
          globalThis.window = window;
          globalThis.document = doc;
          const m = { exports: {} };
          new Function('window', 'document', 'module', 'exports', __fleetSrc)(window, doc, m, m.exports);

          const node = { name: '舰员丙', mono: '丙', displayVendor: 'Cursor', state: 'idle', isOwner: false, isCaptain: false };
          const svg = window.Fleet.miniAvatarSvg(doc, node, 14, 'zh');
          const monoBefore = svg.querySelector('.mono')?.textContent || '';
          const iconBefore = svg.querySelector('.provider-icon');
          if (iconBefore) iconBefore.fire('error');
          const monoAfterError = svg.querySelector('.mono')?.textContent || '';
          const iconAfterError = Boolean(svg.querySelector('.provider-icon'));

          // Subsequent syncAvatar calls must keep the monogram and not re-insert the failed icon.
          window.Fleet.syncAvatar(svg, node, 'zh');
          const monoAfterSync = svg.querySelector('.mono')?.textContent || '';
          const iconAfterSync = Boolean(svg.querySelector('.provider-icon'));

          // English mode keeps localized initial fallback too.
          window.Fleet.syncAvatar(svg, { ...node, name: 'Cursor Crew' }, 'en');
          const monoEnAfterSync = svg.querySelector('.mono')?.textContent || '';

          return {
            hadIconBefore: Boolean(iconBefore),
            monoBefore,
            monoAfterError,
            iconAfterError,
            monoAfterSync,
            iconAfterSync,
            monoEnAfterSync
          };
        })();
        """#

        guard let result = ctx.evaluateScript(harness)?.toDictionary() else {
            Issue.record("JS harness returned nil; jsError=\(jsError ?? "none")")
            return
        }
        #expect(jsError == nil, "Unexpected JS error: \(jsError ?? "")")
        #expect(result["hadIconBefore"] as? Bool == true)
        #expect(result["monoBefore"] as? String == "")
        #expect(result["monoAfterError"] as? String == "丙")
        #expect(result["iconAfterError"] as? Bool == false)
        #expect(result["monoAfterSync"] as? String == "丙")
        #expect(result["iconAfterSync"] as? Bool == false)
        #expect(result["monoEnAfterSync"] as? String == "C")
    }

    @Test(": detached composer adopts #reportComposer in report mode without graying out or duplicating")
    func detachedComposerHandlesReportMode() throws {
        let ctx = try Self.makeContext()
        var jsError: String?
        ctx.exceptionHandler = { _, exc in
            jsError = exc?.toString()
        }

        let clientHTML = try Self.readWeb("client.html")
        // Verify #reportComposer is outside #reportContent so detaching report never duplicates composer.
        guard let reportContentStart = clientHTML.range(of: "<div class=\"workspace-content\" id=\"reportContent\">"),
              let reportPaneEnd = clientHTML.range(of: "</section>", range: reportContentStart.upperBound..<clientHTML.endIndex)
        else {
            Issue.record("Could not locate #reportContent in client.html")
            return
        }
        let reportSection = String(clientHTML[reportContentStart.upperBound..<reportPaneEnd.lowerBound])
        guard let scrollIdx = reportSection.range(of: "id=\"reportScroll\""),
              let composerIdx = reportSection.range(of: "id=\"reportComposer\"")
        else {
            Issue.record("Could not locate #reportScroll or #reportComposer in #reportPane")
            return
        }
        let betweenScrollAndComposer = String(reportSection[scrollIdx.upperBound..<composerIdx.lowerBound])
        #expect(betweenScrollAndComposer.contains("</div>\n      </div>\n      <div class=\"composer-wrap\">"),
                "#reportComposer must sit outside #reportContent as a sibling .composer-wrap")

        let scripts: [String] = try [
            "report.js",
            "member-chat.js",
            "drafts.js",
            "dock-rail.js",
            "secretary.js",
            "member-transcripts.js",
            "fleet.js",
            "module-layout.js",
        ].map(Self.readWeb)

        guard let scriptStart = clientHTML.range(of: "<script>\n(function () {"),
              let livePullRange = clientHTML.range(of: "  livePull = window.MemberLive.createPuller(", range: scriptStart.upperBound..<clientHTML.endIndex)
        else {
            Issue.record("Could not locate inline script in client.html")
            return
        }
        let inlinePrefix = String(clientHTML[scriptStart.upperBound..<livePullRange.lowerBound])
        for (idx, src) in scripts.enumerated() {
            ctx.setObject(src, forKeyedSubscript: "__src_\(idx)" as NSString)
        }
        ctx.setObject(inlinePrefix, forKeyedSubscript: "__inlinePrefix" as NSString)

        let harness = #"""
        (function() {
          function makeDoc(name) {
            const elements = new Map();
            const doc = {
              name,
              baseURI: 'file:///web/client.html',
              documentElement: { lang: 'zh-CN', dataset: {}, classList: { add() {}, toggle() {}, remove() {} }, hasAttribute() { return false; }, removeAttribute() {} },
              head: { append() {}, appendChild() {} },
              body: null,
              styleSheets: [],
              addEventListener() {},
              removeEventListener() {},
              createComment(text) {
                const adopt = (n) => { if (n && typeof n === 'object') { n.ownerDocument = doc; (n.children || []).forEach(adopt); } };
                const m = { nodeType: 8, text, ownerDocument: doc, parentElement: null, after(n) { adopt(n); n.parentElement = m.parentElement; }, replaceWith(n) { adopt(n); n.parentElement = m.parentElement; } };
                return m;
              },
              createTextNode(textContent) { return { textContent: String(textContent), ownerDocument: doc }; },
              createElementNS(_ns, tag) { return this.createElement(tag); },
              getElementById(id) {
                const found = doc.body?.querySelector?.('#' + id);
                if (found) return found;
                if (!elements.has(id)) {
                  const el = this.createElement('div');
                  el.id = id;
                  doc.body?.append(el);
                  elements.set(id, el);
                }
                return elements.get(id);
              },
              querySelector(sel) {
                if (sel === '.module-slot') return this._slot || null;
                if (sel && sel.startsWith('#')) return this.getElementById(sel.slice(1));
                return doc.body?.querySelector?.(sel) || null;
              },
              querySelectorAll(sel) { return doc.body?.querySelectorAll?.(sel) || []; },
              createElement(tag = 'div') {
                const handlers = new Map();
                const classes = new Set();
                const styleStore = {};
                const matchSingle = (node, s) => {
                  if (!node || !node.tagName) return false;
                  if (s.startsWith('#')) return node.id === s.slice(1);
                  if (s.startsWith('.')) return node.classList?.contains(s.slice(1));
                  return node.tagName.toLowerCase() === s.toLowerCase();
                };
                const el = {
                  tagName: String(tag).toUpperCase(),
                  ownerDocument: doc,
                  parentElement: null,
                  children: [],
                  childNodes: [],
                  get className() { return [...classes].join(' '); },
                  set className(v) {
                    classes.clear();
                    String(v || '').split(/\s+/).filter(Boolean).forEach(c => classes.add(c));
                    this.attributes['class'] = String(v || '');
                  },
                  dataset: {},
                  attributes: {},
                  textContent: '',
                  placeholder: '',
                  value: '',
                  hidden: false,
                  open: false,
                  readOnly: false,
                  scrollHeight: 60,
                  style: new Proxy(styleStore, {
                    set(t, k, v) { t[k] = v; return true; },
                    get(t, k) {
                      if (k === 'setProperty') return (p, v) => { t[p] = v; };
                      if (k === 'getPropertyValue') return (p) => t[p] || '';
                      if (k === 'removeProperty') return (p) => { delete t[p]; };
                      return t[k] || '';
                    }
                  }),
                  classList: {
                    add(...c) { c.forEach(x => classes.add(x)); },
                    remove(...c) { c.forEach(x => classes.delete(x)); },
                    toggle(c, force) {
                      const on = force === undefined ? !classes.has(c) : Boolean(force);
                      if (on) classes.add(c); else classes.delete(c);
                      return on;
                    },
                    contains(c) { return classes.has(c); }
                  },
                  addEventListener(type, fn) { handlers.set(type, fn); },
                  removeEventListener(type) { handlers.delete(type); },
                  fire(type, ev = {}) { handlers.get(type)?.(ev); },
                  before(m) { m.parentElement = this.parentElement; },
                  after(other) {
                    if (other && this.parentElement) {
                      other.ownerDocument = this.ownerDocument;
                      other.parentElement = this.parentElement;
                      this.parentElement.children.push(other);
                    }
                  },
                  remove() {
                    if (this.parentElement) {
                      this.parentElement.children = this.parentElement.children.filter(c => c !== this);
                      this.parentElement = null;
                    }
                  },
                  replaceWith() {},
                  append(...kids) {
                    const targetDoc = this.ownerDocument || doc;
                    const adopt = (n) => { if (n && typeof n === 'object') { n.ownerDocument = targetDoc; (n.children || []).forEach(adopt); } };
                    for (const k of kids) {
                      if (k && typeof k === 'object' && k.tagName) {
                        if (k.parentElement && k.parentElement !== this) k.parentElement.children = k.parentElement.children.filter(c => c !== k);
                        adopt(k);
                        k.parentElement = this;
                        this.children.push(k);
                      }
                      this.childNodes.push(k);
                    }
                  },
                  appendChild(c) { this.append(c); return c; },
                  insertBefore(c) { this.append(c); return c; },
                  prepend(...kids) {
                    const targetDoc = this.ownerDocument || doc;
                    for (const k of [...kids].reverse()) {
                      if (k && typeof k === 'object' && k.tagName) { k.ownerDocument = targetDoc; k.parentElement = this; this.children.unshift(k); }
                      this.childNodes.unshift(k);
                    }
                  },
                  replaceChildren(...kids) { this.children = []; this.childNodes = []; this.append(...kids); },
                  setAttribute(k, v) { this.attributes[k] = String(v); if (k === 'class') this.className = v; },
                  getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attributes, k) ? this.attributes[k] : null; },
                  removeAttribute(k) { delete this.attributes[k]; },
                  hasAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attributes, k); },
                  closest(sel) {
                    let cur = this;
                    while (cur) { if (matchSingle(cur, sel)) return cur; cur = cur.parentElement; }
                    return null;
                  },
                  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; },
                  querySelectorAll(sel) {
                    const out = [];
                    const clean = String(sel || '').replace(/>/g, ' ').trim();
                    const parts = clean.split(/\s+/).filter(Boolean);
                    const walk = (root) => {
                      for (const c of root.children || []) {
                        if (parts.length === 1 && matchSingle(c, parts[0])) out.push(c);
                        else if (parts.length === 2 && matchSingle(c, parts[1])) {
                          let p = c.parentElement;
                          while (p && p !== this.parentElement) { if (matchSingle(p, parts[0])) { out.push(c); break; } p = p.parentElement; }
                        }
                        walk(c);
                      }
                    };
                    walk(this);
                    return out;
                  },
                  getBoundingClientRect() { return { x: 10, y: 10, left: 10, top: 10, right: 410, bottom: 110, width: 400, height: 100 }; },
                  getClientRects() { return [{ width: 400, height: 100 }]; },
                  animate() { return { cancel() {} }; },
                  focus() {},
                  setSelectionRange() {},
                };
                return el;
              }
            };
            doc.body = doc.createElement('body');
            return doc;
          }

          const document = makeDoc('main');
          // Build the three composers with textarea & .cright/.send-btn
          for (const prefix of ['say', 'member', 'report']) {
            const wrap = document.createElement('div');
            wrap.className = 'composer-wrap';
            const comp = document.createElement('div');
            comp.id = prefix + 'Composer';
            comp.className = 'composer';
            const well = document.createElement('div');
            well.id = prefix + 'Well';
            well.className = 'composer-well';
            const ta = document.createElement('textarea');
            ta.id = prefix + 'Input';
            ta.className = 'composer-input';
            const cbar = document.createElement('div');
            cbar.className = 'cbar';
            const cright = document.createElement('div');
            cright.className = 'cright';
            const btn = document.createElement('button');
            btn.id = prefix === 'say' ? 'sendBtn' : prefix + 'Send';
            btn.className = 'send-btn';
            cright.append(btn);
            cbar.append(cright);
            well.append(ta, cbar);
            comp.append(well);
            const note = document.createElement('span');
            note.id = prefix + 'Note';
            note.className = 'note';
            wrap.append(comp, note);
            document.body.append(wrap);
          }

          const popups = [];
          const window = {
            document,
            innerWidth: 1200,
            innerHeight: 800,
            localStorage: { getItem() { return null; }, setItem() {} },
            ResizeObserver: class { observe() {} disconnect() {} },
            MutationObserver: class { observe() {} disconnect() {} },
            webkit: { messageHandlers: { fleet: { postMessage() {} } } },
            open() {
              const pDoc = makeDoc('popup-' + popups.length);
              const origReplace = pDoc.body.replaceChildren.bind(pDoc.body);
              pDoc.body.replaceChildren = (...kids) => { origReplace(...kids); if (kids[0]) pDoc._slot = kids[0]; };
              const pop = {
                closed: false, innerWidth: 460, document: pDoc,
                webkit: { messageHandlers: { fleet: { postMessage() {} } } },
                addEventListener() {}, removeEventListener() {},
                getComputedStyle() { return { getPropertyValue() { return ''; }, rowGap: '0', paddingTop: '0', paddingBottom: '0', marginTop: '0', marginBottom: '0', minHeight: '24' }; },
                close() { this.closed = true; }
              };
              pDoc.defaultView = pop;
              popups.push(pop);
              return pop;
            },
            addEventListener() {},
            matchMedia() { return { matches: false, addEventListener() {} }; },
            PlaneClient: { connect: () => ({ sent() {}, result() {}, observe() {}, recallResult() {}, refresh() {}, setCovered() {}, feed() {}, withFeed: u => u, leave() {}, stay() {}, dockDetached() {} }) },
            MemberLive: { createStore: () => ({ openFromCache: (s, k, n) => ({ opened: s.open(k, n), page: null, result: { ignored: true } }), asPage: () => null, slot: () => ({ pending: [] }) }) },
            FleetAttach: { createTray: () => ({ show() {}, ready: () => [], saving: () => false, release() {}, receive: () => false }) },
            FleetRailWidth: { attach: () => ({ reset() {} }) },
          };
          globalThis.window = window;
          globalThis.document = document;
          globalThis.innerWidth = 1200;
          globalThis.innerHeight = 800;
          globalThis.ResizeObserver = window.ResizeObserver;
          globalThis.MutationObserver = window.MutationObserver;

          const runModule = (code) => {
            const module = { exports: {} };
            new Function('window', 'document', 'module', 'exports', code)(window, document, module, module.exports);
            return module.exports;
          };
          window.FleetReport = runModule(__src_0);
          window.MemberChat = runModule(__src_1);
          window.FleetDrafts = runModule(__src_2);
          window.DockRail = runModule(__src_3);
          window.Secretary = runModule(__src_4);
          runModule(__src_5);
          runModule(__src_6);
          window.FleetModuleTokens = { size: { gap: 8, snap: 10, overlap: 12 }, staleOpacity: 0.6, editTintPercent: 12, color: { light: {}, dark: {} } };
          runModule(__src_7);

          window.Fleet.state.members = [
            { key: 'sec-1', name: '演示书记', role: 'secretary', live: 'idle' },
            { key: 'cap-1', name: '主舰长', role: 'captain', main: true, live: 'idle' }
          ];
          window.Fleet.state.lang = 'zh';

          new Function('window', 'document', '(function () {' + __inlinePrefix + '\n})();')(window, document);
          window.FleetModules.mount();
          window.FleetModules.restore({
            composer: { desktop: true, rect: { x: 0.2, y: 0.6, width: 0.4, height: 0.15 }, layer: 1 }
          });

          const reportComposer = document.getElementById('reportComposer');
          const reportInput = document.getElementById('reportInput');
          window.FleetClient.showReport();

          const composerPopup = popups[0];
          const unavailableInReport = composerPopup ? composerPopup.document.body.classList.contains('module-unavailable') : true;
          const reportComposerMountedInPopup = reportComposer.ownerDocument === composerPopup?.document;
          const placeholderInReport = reportInput.placeholder || '';

          return {
            unavailableInReport,
            reportComposerMountedInPopup,
            placeholderInReport
          };
        })();
        """#

        guard let result = ctx.evaluateScript(harness)?.toDictionary() else {
            Issue.record("JS harness returned nil; jsError=\(jsError ?? "none")")
            return
        }
        #expect(jsError == nil, "Unexpected JS error: \(jsError ?? "")")
        #expect(result["unavailableInReport"] as? Bool == false)
        #expect(result["reportComposerMountedInPopup"] as? Bool == true)
        #expect((result["placeholderInReport"] as? String ?? "").contains("演示书记"))
    }

    @Test(": detached board opens docModal in a floating dialog without presenting main window")
    func detachedBoardOpensDocModalOnDesktop() throws {
        let ctx = try Self.makeContext()
        var jsError: String?
        ctx.exceptionHandler = { _, exc in
            jsError = exc?.toString()
        }

        let clientHTML = try Self.readWeb("client.html")
        let scripts: [String] = try [
            "report.js",
            "member-chat.js",
            "drafts.js",
            "dock-rail.js",
            "secretary.js",
            "member-transcripts.js",
            "fleet.js",
            "module-layout.js",
        ].map(Self.readWeb)

        guard let scriptStart = clientHTML.range(of: "<script>\n(function () {"),
              let livePullRange = clientHTML.range(of: "  livePull = window.MemberLive.createPuller(", range: scriptStart.upperBound..<clientHTML.endIndex)
        else {
            Issue.record("Could not locate inline script in client.html")
            return
        }
        let inlinePrefix = String(clientHTML[scriptStart.upperBound..<livePullRange.lowerBound])
        for (idx, src) in scripts.enumerated() {
            ctx.setObject(src, forKeyedSubscript: "__src_\(idx)" as NSString)
        }
        ctx.setObject(inlinePrefix, forKeyedSubscript: "__inlinePrefix" as NSString)

        let harness = #"""
        (function() {
          const messages = [];
          function makeDoc(name) {
            const elements = new Map();
            const doc = {
              name,
              baseURI: 'file:///web/client.html',
              documentElement: { lang: 'zh-CN', dataset: {}, classList: { add() {}, toggle() {}, remove() {} }, hasAttribute() { return false; }, removeAttribute() {} },
              head: { append() {}, appendChild() {} },
              body: null,
              styleSheets: [],
              addEventListener() {},
              removeEventListener() {},
              createComment(text) {
                const adopt = (n) => { if (n && typeof n === 'object') { n.ownerDocument = doc; (n.children || []).forEach(adopt); } };
                const m = { nodeType: 8, text, ownerDocument: doc, parentElement: null, after(n) { adopt(n); n.parentElement = m.parentElement; }, replaceWith(n) { adopt(n); n.parentElement = m.parentElement; } };
                return m;
              },
              createTextNode(textContent) { return { textContent: String(textContent), ownerDocument: doc }; },
              createElementNS(_ns, tag) { return this.createElement(tag); },
              getElementById(id) {
                const found = doc.body?.querySelector?.('#' + id);
                if (found) return found;
                if (!elements.has(id)) {
                  const el = this.createElement('div');
                  el.id = id;
                  doc.body?.append(el);
                  elements.set(id, el);
                }
                return elements.get(id);
              },
              querySelector(sel) {
                if (sel === '.module-slot') return this._slot || null;
                if (sel && sel.startsWith('#')) return this.getElementById(sel.slice(1));
                return doc.body?.querySelector?.(sel) || null;
              },
              querySelectorAll(sel) { return doc.body?.querySelectorAll?.(sel) || []; },
              createElement(tag = 'div') {
                const handlers = new Map();
                const classes = new Set();
                const styleStore = {};
                const matchSingle = (node, s) => {
                  if (!node || !node.tagName) return false;
                  if (s.startsWith('#')) return node.id === s.slice(1);
                  if (s.startsWith('.')) return node.classList?.contains(s.slice(1));
                  return node.tagName.toLowerCase() === s.toLowerCase();
                };
                const el = {
                  tagName: String(tag).toUpperCase(),
                  ownerDocument: doc,
                  parentElement: null,
                  children: [],
                  childNodes: [],
                  get className() { return [...classes].join(' '); },
                  set className(v) {
                    classes.clear();
                    String(v || '').split(/\s+/).filter(Boolean).forEach(c => classes.add(c));
                    this.attributes['class'] = String(v || '');
                  },
                  dataset: {},
                  attributes: {},
                  textContent: '',
                  value: '',
                  hidden: false,
                  open: false,
                  scrollHeight: 260,
                  style: new Proxy(styleStore, {
                    set(t, k, v) { t[k] = v; return true; },
                    get(t, k) {
                      if (k === 'setProperty') return (p, v) => { t[p] = v; };
                      if (k === 'getPropertyValue') return (p) => t[p] || '';
                      if (k === 'removeProperty') return (p) => { delete t[p]; };
                      return t[k] || '';
                    }
                  }),
                  classList: {
                    add(...c) { c.forEach(x => classes.add(x)); },
                    remove(...c) { c.forEach(x => classes.delete(x)); },
                    toggle(c, force) {
                      const on = force === undefined ? !classes.has(c) : Boolean(force);
                      if (on) classes.add(c); else classes.delete(c);
                      return on;
                    },
                    contains(c) { return classes.has(c); }
                  },
                  addEventListener(type, fn) { handlers.set(type, fn); },
                  removeEventListener(type) { handlers.delete(type); },
                  fire(type, ev = {}) { handlers.get(type)?.(ev); },
                  before(m) { m.parentElement = this.parentElement; },
                  remove() {
                    if (this.parentElement) {
                      this.parentElement.children = this.parentElement.children.filter(c => c !== this);
                      this.parentElement = null;
                    }
                  },
                  replaceWith() {},
                  append(...kids) {
                    const targetDoc = this.ownerDocument || doc;
                    const adopt = (n) => { if (n && typeof n === 'object') { n.ownerDocument = targetDoc; (n.children || []).forEach(adopt); } };
                    for (const k of kids) {
                      if (k && typeof k === 'object' && k.tagName) {
                        if (k.parentElement && k.parentElement !== this) k.parentElement.children = k.parentElement.children.filter(c => c !== k);
                        adopt(k);
                        k.parentElement = this;
                        this.children.push(k);
                      }
                      this.childNodes.push(k);
                    }
                  },
                  appendChild(c) { this.append(c); return c; },
                  insertBefore(c) { this.append(c); return c; },
                  prepend(...kids) {
                    const targetDoc = this.ownerDocument || doc;
                    for (const k of [...kids].reverse()) {
                      if (k && typeof k === 'object' && k.tagName) { k.ownerDocument = targetDoc; k.parentElement = this; this.children.unshift(k); }
                      this.childNodes.unshift(k);
                    }
                  },
                  replaceChildren(...kids) { this.children = []; this.childNodes = []; this.append(...kids); },
                  setAttribute(k, v) { this.attributes[k] = String(v); if (k === 'class') this.className = v; },
                  getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attributes, k) ? this.attributes[k] : null; },
                  removeAttribute(k) { delete this.attributes[k]; },
                  hasAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attributes, k); },
                  closest(sel) { let cur = this; while (cur) { if (matchSingle(cur, sel)) return cur; cur = cur.parentElement; } return null; },
                  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; },
                  querySelectorAll(sel) {
                    const out = [];
                    const walk = (root) => {
                      for (const c of root.children || []) {
                        if (matchSingle(c, sel)) out.push(c);
                        walk(c);
                      }
                    };
                    walk(this);
                    return out;
                  },
                  getBoundingClientRect() { return { x: 10, y: 10, left: 10, top: 10, right: 410, bottom: 310, width: 400, height: 300 }; },
                  getClientRects() { return [{ width: 400, height: 300 }]; },
                };
                return el;
              }
            };
            doc.body = doc.createElement('body');
            return doc;
          }

          const document = makeDoc('main');
          const boardContent = document.getElementById('boardContent');
          const chatLog = document.getElementById('chatLog');
          boardContent.append(chatLog);

          const docModal = document.getElementById('docModal');
          docModal.hidden = true;
          const docPeople = document.createElement('div');
          docPeople.id = 'docPeople';
          const docSource = document.createElement('details');
          docSource.id = 'docSource';
          const docSummary = document.createElement('summary');
          docSource.append(docSummary);
          const docCloseBtn = document.getElementById('docCloseBtn');
          docModal.append(docPeople, docSource, docCloseBtn);

          const popups = [];
          const window = {
            document,
            innerWidth: 1200,
            innerHeight: 800,
            localStorage: { getItem() { return null; }, setItem() {} },
            ResizeObserver: class { observe() {} disconnect() {} },
            MutationObserver: class { observe() {} disconnect() {} },
            webkit: { messageHandlers: { fleet: { postMessage(p) { messages.push(structuredClone(p)); } } } },
            open() {
              const pDoc = makeDoc('popup-' + popups.length);
              const origReplace = pDoc.body.replaceChildren.bind(pDoc.body);
              pDoc.body.replaceChildren = (...kids) => { origReplace(...kids); if (kids[0]) pDoc._slot = kids[0]; };
              const keyHandlers = [];
              const pop = {
                closed: false, innerWidth: 560, document: pDoc,
                webkit: { messageHandlers: { fleet: { postMessage(p) { messages.push(structuredClone(p)); } } } },
                addEventListener(type, fn) { if (type === 'keydown') keyHandlers.push(fn); },
                removeEventListener() {},
                fireKey(key) { keyHandlers.forEach(fn => fn({ key })); },
                getComputedStyle() { return { getPropertyValue() { return ''; } }; },
                close() { this.closed = true; }
              };
              pDoc.defaultView = pop;
              popups.push(pop);
              return pop;
            },
            addEventListener() {},
            matchMedia() { return { matches: false, addEventListener() {} }; },
            PlaneClient: { connect: () => ({ sent() {}, result() {}, observe() {}, recallResult() {}, refresh() {}, setCovered() {}, feed() {}, withFeed: u => u, leave() {}, stay() {}, dockDetached() {} }) },
            MemberLive: { createStore: () => ({ openFromCache: (s, k, n) => ({ opened: s.open(k, n), page: null, result: { ignored: true } }), asPage: () => null, slot: () => ({ pending: [] }) }) },
            FleetAttach: { createTray: () => ({ show() {}, ready: () => [], saving: () => false, release() {}, receive: () => false }) },
            FleetRailWidth: { attach: () => ({ reset() {} }) },
          };
          globalThis.window = window;
          globalThis.document = document;
          globalThis.innerWidth = 1200;
          globalThis.innerHeight = 800;
          globalThis.ResizeObserver = window.ResizeObserver;
          globalThis.MutationObserver = window.MutationObserver;

          const runModule = (code) => {
            const module = { exports: {} };
            new Function('window', 'document', 'module', 'exports', code)(window, document, module, module.exports);
            return module.exports;
          };
          window.FleetReport = runModule(__src_0);
          window.MemberChat = runModule(__src_1);
          window.FleetDrafts = runModule(__src_2);
          window.DockRail = runModule(__src_3);
          window.Secretary = runModule(__src_4);
          runModule(__src_5);
          runModule(__src_6);
          window.FleetModuleTokens = { size: { gap: 8, snap: 10, overlap: 12 }, staleOpacity: 0.6, editTintPercent: 12, color: { light: {}, dark: {} } };
          runModule(__src_7);

          new Function('window', 'document', '(function () {' + __inlinePrefix + '\nwindow.__makeBubble = makeBubble;\n})();')(window, document);
          window.FleetModules.mount();
          window.FleetModules.restore({
            board: { desktop: true, rect: { x: 0.1, y: 0.1, width: 0.4, height: 0.5 }, layer: 1 }
          });

          const item = {
            id: 'ex-1', kind: 'task', from: '舰长', to: '舰员甲', text: '任务书 T-1',
            doc: { heading: '舰长 → 舰员甲', path: 'tasks/T-1.md', content: '全文内容' }
          };
          const bubble = window.__makeBubble(item, 'zh');
          chatLog.append(bubble);
          const docBtn = bubble.querySelector('.doc-btn');

          messages.length = 0;
          docBtn.fire('click', { stopPropagation() {} });
          const docModalDetached = docModal.ownerDocument !== document;
          const dialogMsg = messages.find(m => m.type === 'moduleLayout' && m.command === 'usageDetail' && m.id === 'board' && m.dialog === true);
          const presentedMain = messages.some(m => m.type === 'moduleLayout' && m.command === 'present');

          // Closing via button restores docModal to main document and hides it.
          docCloseBtn.fire('click');
          const closedCleanly = docModal.hidden === true && docModal.ownerDocument === document;

          // Opening again and pressing Escape inside dialog popup also closes cleanly.
          docBtn.fire('click', { stopPropagation() {} });
          const latestPopup = popups[popups.length - 1];
          latestPopup.fireKey('Escape');
          const escapedCleanly = docModal.hidden === true && docModal.ownerDocument === document;

          return {
            docModalDetached,
            hasDialogMsg: Boolean(dialogMsg),
            presentedMain,
            closedCleanly,
            escapedCleanly
          };
        })();
        """#

        guard let result = ctx.evaluateScript(harness)?.toDictionary() else {
            Issue.record("JS harness returned nil; jsError=\(jsError ?? "none")")
            return
        }
        #expect(jsError == nil, "Unexpected JS error: \(jsError ?? "")")
        #expect(result["docModalDetached"] as? Bool == true)
        #expect(result["hasDialogMsg"] as? Bool == true)
        #expect(result["presentedMain"] as? Bool == false)
        #expect(result["closedCleanly"] as? Bool == true)
        #expect(result["escapedCleanly"] as? Bool == true)
    }

    @Test(": desktopMemberView includes keyWait, readOnlyStatus, location, emptyTerminal, and memberMatters without duplicate IDs")
    func desktopMemberViewIncludesMissingControls() throws {
        let html = try Self.readWeb("client.html")
        let templateStart = try #require(html.range(of: "<template id=\"desktopMemberView\">")?.lowerBound)
        let templateEnd = try #require(html.range(of: "</template>", range: templateStart..<html.endIndex)?.upperBound)
        let templateHTML = String(html[templateStart..<templateEnd])

        #expect(templateHTML.contains("id=\"desktopViewTerminal\""))
        #expect(templateHTML.contains("id=\"desktopKeyWait\""))
        #expect(templateHTML.contains("id=\"desktopKeyWaitText\""))
        #expect(templateHTML.contains("id=\"desktopKeyWaitTerminal\""))
        #expect(templateHTML.contains("id=\"desktopReadOnlyStatus\""))
        #expect(templateHTML.contains("id=\"desktopMemberLocation\""))
        #expect(templateHTML.contains("id=\"desktopEmptyTerminal\""))
        #expect(templateHTML.contains("id=\"desktopMemberMatters\""))

        // Verify MemberTranscripts keeps dialogueOnly=true for detached panel and syncs new fields.
        let ctx = try #require(JSContext())
        var jsError: String?
        ctx.exceptionHandler = { _, exc in jsError = exc?.toString() }
        ctx.evaluateScript("var window = this; window.MemberLive = { KEEP: 50 }; window.MemberChat = { reasonText: (r) => r || '' };")
        ctx.evaluateScript(try Self.readWeb("member-transcripts.js"))

        let harness = #"""
        (function () {
          function makeEl(id) {
            return {
              id,
              hidden: true,
              textContent: '',
              dataset: {},
              ownerDocument: { createElement: () => makeEl('div') },
              replaceWith() {}
            };
          }
          const els = {};
          for (const id of [
            'memberTranscript', 'memberName', 'memberState', 'desktopMemberLocation',
            'desktopReadOnlyStatus', 'desktopKeyWait', 'desktopKeyWaitText',
            'desktopKeyWaitTerminal', 'memberEmpty', 'memberReason', 'desktopEmptyTerminal'
          ]) els[id] = makeEl(id);
          const content = { querySelector: (sel) => els[sel.replace(/^#/, '')] || null };
          let desktopDialogueOnly = null;
          const transcripts = window.MemberTranscripts.create({
            main: makeEl('memberTranscript'),
            chat: () => ({
              disposeTranscript() {},
              viewingHistory: () => false,
              recordCount: () => 0,
              configureTranscript(el, opts) { if (el === els.memberTranscript) desktopDialogueOnly = opts.dialogueOnly; },
              appendMessages() {},
              syncPending() {},
              pauseTranscript() {},
              setTranscriptActivity() {}
            }),
            lang: () => 'zh',
            page: () => ({ messages: [], pending: [], before: null, reason: '' }),
            covered: () => false,
            loadBefore: () => Promise.resolve({}),
            setText: (el, v) => { if (el) el.textContent = v == null ? '' : String(v); },
            setHidden: (el, h) => { if (el) el.hidden = Boolean(h); }
          });
          transcripts.desktop(content);
          transcripts.show(false, {
            name: 'Cursor 员',
            state: 'idle',
            status: '空闲',
            reason: '还没有对话',
            location: '本地',
            readOnly: '只读 · 请到 Cursor 桌面版回复',
            keyWait: true,
            keyWaitText: '它在终端里等你按键',
            terminalLabel: '看终端',
            showEmptyTerminal: true
          });
          return {
            desktopDialogueOnly,
            locationVisible: !els.desktopMemberLocation.hidden && els.desktopMemberLocation.textContent === '本地',
            readOnlyVisible: !els.desktopReadOnlyStatus.hidden && els.desktopReadOnlyStatus.textContent.includes('只读'),
            keyWaitVisible: !els.desktopKeyWait.hidden && els.desktopKeyWaitText.textContent.includes('等你按键'),
            emptyTerminalVisible: !els.desktopEmptyTerminal.hidden && els.desktopEmptyTerminal.textContent === '看终端'
          };
        })();
        """#

        guard let result = ctx.evaluateScript(harness)?.toDictionary() else {
            Issue.record("JS harness returned nil; jsError=\(jsError ?? "none")")
            return
        }
        #expect(jsError == nil, "Unexpected JS error: \(jsError ?? "")")
        #expect(result["desktopDialogueOnly"] as? Bool == true)
        #expect(result["locationVisible"] as? Bool == true)
        #expect(result["readOnlyVisible"] as? Bool == true)
        #expect(result["keyWaitVisible"] as? Bool == true)
        #expect(result["emptyTerminalVisible"] as? Bool == true)
    }

    @Test(": open dropdown menus inside detached modules relax clip-path and overflow clipping")
    func openDropdownRelaxesModulePopClipping() throws {
        let css = try Self.readWeb("module-layout.css")
        #expect(css.contains(".module-pop:has(#terminalMore[open], #reportMenu:not([hidden]))"))
        #expect(css.contains("clip-path: none;"))
        #expect(css.contains("overflow: visible;"))
    }

    @Test("time dividers appear before first message and across >=5m or day gaps in main chat, detached chat, and board timeline")
    func chatAndTimelineTimeDividers() throws {
        let ctx = try #require(JSContext())
        var jsError: String?
        ctx.exceptionHandler = { _, exc in jsError = exc?.toString() }

        let fleetJS = try Self.readWeb("fleet.js")
        // Strip ESM `export` keywords in chat.js so JSContext can evaluate it directly.
        let chatJS = try Self.readWeb("chat.js")
            .replacingOccurrences(of: "import './time-dividers.js';", with: "")
            .replacingOccurrences(of: "\nexport const ", with: "\nconst ")
            .replacingOccurrences(of: "\nexport function ", with: "\nfunction ")
            .replacingOccurrences(of: "\nexport async function ", with: "\nasync function ")
            // `export { name, ... };` lists (ROOMBUBBLE added one) are a syntax error in a classic script.
            .replacingOccurrences(of: #"\nexport \{[^}]*\};?"#, with: "\n", options: .regularExpression)
        let clientHTML = try Self.readWeb("client.html")
        let chatCSS = try Self.readWeb("chat.css")
        let clientChatCSS = try Self.readWeb("client-chat.css")

        #expect(clientHTML.contains("className = 'log-time-sep'"))
        #expect(chatCSS.contains(".chat-time-sep"))
        #expect(clientChatCSS.contains(".log-time-sep"))

        ctx.evaluateScript("var window = this; var document = { documentElement: {} };")
        ctx.evaluateScript(try Self.readWeb("time-dividers.js"))
        ctx.evaluateScript(fleetJS)
        ctx.evaluateScript(chatJS)

        let harness = #"""
        (function () {
          const now = new Date(2026, 10, 29, 15, 30, 0);
          const today = new Date(2026, 10, 29, 14, 5, 0).getTime();
          const yesterday = new Date(2026, 10, 28, 14, 5, 0).getTime();
          const earlier = new Date(2026, 10, 26, 9, 8, 0).getTime();

          const fmt = {
            zhToday: window.Fleet.formatTimeDivider(today, 'zh', now),
            zhYesterday: window.Fleet.formatTimeDivider(yesterday, 'zh', now),
            zhEarlier: window.Fleet.formatTimeDivider(earlier, 'zh', now),
            enToday: window.Fleet.formatTimeDivider(today, 'en', now),
            enYesterday: window.Fleet.formatTimeDivider(yesterday, 'en', now),
            enEarlier: window.Fleet.formatTimeDivider(earlier, 'en', now),
            firstNeedsDivider: window.Fleet.shouldInsertTimeDivider(null, today),
            underFiveMin: window.Fleet.shouldInsertTimeDivider(today, today + 4 * 60 * 1000),
            exactFiveMin: window.Fleet.shouldInsertTimeDivider(today, today + 5 * 60 * 1000),
          };

          function makeEl(tag, doc) {
            const el = {
              tagName: String(tag || 'div').toUpperCase(),
              className: '',
              textContent: '',
              hidden: false,
              dataset: {},
              attrs: {},
              children: [],
              scrollTop: 0,
              scrollHeight: 100,
              clientHeight: 100,
              ownerDocument: doc,
              classList: { add() {}, remove() {}, toggle() {}, contains: () => false },
              setAttribute(k, v) { this.attrs[k] = String(v); },
              addEventListener() {},
              append(...nodes) {
                for (const n of nodes) {
                  if (n && n.__fragment) { this.children.push(...n.children); continue; }
                  this.children.push(n);
                }
              },
              prepend(n) {
                if (n && n.__fragment) this.children.unshift(...n.children);
                else this.children.unshift(n);
              },
              replaceChildren(...nodes) { this.children = [...nodes]; },
              remove() {}
            };
            return el;
          }
          const doc = {
            defaultView: {},
            createElement(tag) { return makeEl(tag, doc); },
            createDocumentFragment() { return { __fragment: true, children: [], append(...n) { this.children.push(...n); } }; }
          };

          const base = new Date(2026, 10, 29, 10, 0, 0).getTime();
          const msgs = [
            { id: 'm1', role: 'user', type: 'text', text: '第一句', time: base },
            { id: 'm2', role: 'assistant', type: 'text', text: '3分钟后回复', time: base + 3 * 60 * 1000 },
            { id: 'm3', role: 'user', type: 'text', text: '又过了6分钟', time: base + 9 * 60 * 1000 },
          ];

          // Main window transcript (dialogueOnly = false)
          const mainHost = makeEl('div', doc);
          window.FleetChat.configureTranscript(mainHost, { dialogueOnly: false }, 'zh');
          window.FleetChat.appendMessages(mainHost, msgs, 'zh');
          const mainItems = mainHost.children.find(c => c.className === 'chat-items').children;
          const mainSeps = mainItems.filter(c => c.className === 'chat-time-sep');

          // Detached floating transcript (dialogueOnly = true)
          const deskHost = makeEl('div', doc);
          window.FleetChat.configureTranscript(deskHost, { dialogueOnly: true }, 'zh');
          window.FleetChat.appendMessages(deskHost, [
            msgs[0],
            { id: 't1', role: 'assistant', type: 'thinking', text: '隐藏思考', time: base + 1 * 60 * 1000 },
            msgs[1],
            msgs[2],
          ], 'zh');
          const deskItems = deskHost.children.find(c => c.className === 'chat-items').children;
          const deskSeps = deskItems.filter(c => c.className === 'chat-time-sep');

          return {
            fmt,
            mainSepCount: mainSeps.length,
            mainFirstIsSep: mainItems[0]?.className === 'chat-time-sep',
            deskSepCount: deskSeps.length,
            deskFirstIsSep: deskItems[0]?.className === 'chat-time-sep',
          };
        })();
        """#

        guard let result = ctx.evaluateScript(harness)?.toDictionary(),
              let fmt = result["fmt"] as? [String: Any] else {
            Issue.record("JS harness returned nil; jsError=\(jsError ?? "none")")
            return
        }
        #expect(jsError == nil, "Unexpected JS error: \(jsError ?? "")")
        #expect(fmt["zhToday"] as? String == "14:05")
        #expect(fmt["zhYesterday"] as? String == "昨天 14:05")
        #expect(fmt["zhEarlier"] as? String == "11-26 09:08")
        #expect(fmt["enToday"] as? String == "14:05")
        #expect(fmt["enYesterday"] as? String == "Yesterday 14:05")
        #expect(fmt["enEarlier"] as? String == "Nov 26 09:08")
        #expect(fmt["firstNeedsDivider"] as? Bool == true)
        #expect(fmt["underFiveMin"] as? Bool == false)
        #expect(fmt["exactFiveMin"] as? Bool == true)
        #expect(result["mainSepCount"] as? Int == 2)
        #expect(result["mainFirstIsSep"] as? Bool == true)
        #expect(result["deskSepCount"] as? Int == 2)
        #expect(result["deskFirstIsSep"] as? Bool == true)
    }

    @Test("pending-question indicators do not run infinite CSS animations or TimelineView loops")
    func pendingQuestionIndicatorsDoNotSpinInfinitely() throws {
        let fleetCSS = try Self.readWeb("fleet.css")
        let clientCSS = try Self.readWeb("client.css")
        let drawerSwift = try String(
            contentsOf: Self.webDir
                .deletingLastPathComponent()
                .deletingLastPathComponent()
                .appendingPathComponent("MemberDrawer.swift"),
            encoding: .utf8
        )

        #expect(!fleetCSS.contains(".av.asking .halo { stroke: var(--ask); animation: pulse 1.8s ease-out infinite; }"))
        #expect(!fleetCSS.contains(".av.blocked .halo { animation: pulse 1.8s ease-out infinite; }"))
        #expect(!fleetCSS.contains(".cap-chip.asking .cap-dot { background: var(--ask); animation: breathe 1.6s ease-in-out infinite; }"))
        #expect(!fleetCSS.contains(".tdot.blink { animation: breathe 1.8s ease-in-out infinite; }"))
        #expect(!clientCSS.contains("body.client-page .av.asking .halo { animation: client-halo 2s ease-out infinite; }"))

        let peekRange = try #require(drawerSwift.range(of: "private struct PeekDot: View"))
        let flowRange = try #require(drawerSwift.range(of: "private struct FlowRow: Layout", range: peekRange.upperBound..<drawerSwift.endIndex))
        let peekBody = String(drawerSwift[peekRange.lowerBound..<flowRange.lowerBound])
        #expect(!peekBody.contains("TimelineView"))
    }
}
