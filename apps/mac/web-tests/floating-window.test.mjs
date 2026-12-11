import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import floating from '../Sources/FleetApp/Resources/web/floating-window.js';

// 假元素：rules 是它命中的简单选择器，closest 沿父链按逗号拆开匹配。
function element(rules = [], children = [], parent = null) {
  return {
    nodeType: 1,
    rules,
    childNodes: children,
    parentElement: parent,
    closest(selector) {
      for (let node = this; node; node = node.parentElement)
        if (selector.split(',').some((one) => node.rules.includes(one.trim()))) return node;
      return null;
    },
  };
}
const text = (value) => ({ nodeType: 3, textContent: value, parentElement: null });

test('图钉文案中文为主，英文备选', () => {
  assert.equal(floating.pinLabel(false, 'zh'), '保持在前台');
  assert.equal(floating.pinLabel(true, 'zh'), '点一下缩回');
  assert.equal(floating.pinLabel(true, 'en'), 'Click to tuck back in');
});

test('输入框、按钮、链接、可编辑区、纸飞机上按下不拖', () => {
  for (const rule of ['textarea', 'button', 'a', 'input', 'select', '[contenteditable]:not([contenteditable="false"])', '[draggable="true"]', '[class^="pp-"]', '.attach-chip', '[data-float-drag="off"]'])
    assert.equal(floating.isBlankDragTarget(element([rule])), false, rule);
  const inner = element(['b'], [], element(['button']));
  assert.equal(floating.isBlankDragTarget(inner), false, '按钮里的子元素也不拖');
});

test('消息、代码、图片和直接文字不拖；聊天区背景、状态条空隙、边框能拖', () => {
  for (const rule of ['article', '.chat-message', '.msg-group', '.bubble', '.report', '.rp-q', '.matter-item', '.mrow', '.seat-panel', '.member-rules', 'dialog', '.doc-sheet', 'pre', 'code', 'img', 'svg', '.chat-tool'])
    assert.equal(floating.isBlankDragTarget(element([rule])), false, rule);
  assert.equal(floating.isBlankDragTarget(element(['div'], [text(' 有字 ')])), false, '直接文字节点');
  assert.equal(floating.isBlankDragTarget(text('字')), false, '文本节点');
  assert.equal(floating.isBlankDragTarget(element(['nav'], [element(['button'])])), true, '状态条空隙');
  assert.equal(floating.isBlankDragTarget(element(['.chat-transcript'], [element(['article'])])), true, '聊天区背景');
  assert.equal(floating.isBlankDragTarget(element(['body'])), true, '边框/空白');
  assert.equal(floating.isBlankDragTarget(null), false);
});

test('空白处按下不夺焦、内容区能选字', () => {
  const listeners = {}, sent = [];
  const doc = {
    body: { dataset: { module: 'composer' } },
    addEventListener(type, fn) { listeners[type] = fn; },
  };
  const popup = {
    document: doc,
    addEventListener() {},
  };
  popup['web' + 'kit'] = { messageHandlers: { fleet: { postMessage: (m) => sent.push(m.phase) } } };
  floating.attachDrag(popup);

  const blank = element(['body']);
  let downPrevented = false, mousePrevented = false;
  listeners.pointerdown({ button: 0, pointerId: 1, target: blank, screenX: 10, screenY: 10, preventDefault() { downPrevented = true; } });
  listeners.mousedown({ button: 0, target: blank, preventDefault() { mousePrevented = true; } });
  assert.equal(downPrevented, true, '空白处 pointerdown 立即 preventDefault 不夺输入框焦点');
  assert.equal(mousePrevented, true, '空白处 mousedown 立即 preventDefault 不夺输入框焦点');
  listeners.pointermove({ pointerId: 1, screenX: 11, screenY: 11 });
  listeners.pointerup({ pointerId: 1 });
  assert.deepEqual(sent, [], '微移不触发拖窗');

  listeners.pointerdown({ button: 0, pointerId: 2, target: blank, screenX: 10, screenY: 10, preventDefault() {} });
  listeners.pointermove({ pointerId: 2, screenX: 16, screenY: 10 });
  listeners.pointerup({ pointerId: 2 });
  assert.deepEqual(sent, ['start', 'move', 'end'], '空白处拖动正常挪窗');

  for (const rule of ['.bubble', '.msg-group', '.report', '.matter-item', '.mrow', 'dialog', '.doc-sheet']) {
    const content = element([rule]);
    let contentPrevented = false;
    listeners.pointerdown({ button: 0, pointerId: 3, target: content, screenX: 20, screenY: 20, preventDefault() { contentPrevented = true; } });
    listeners.pointermove({ pointerId: 3, screenX: 40, screenY: 20 });
    listeners.pointerup({ pointerId: 3 });
    assert.equal(contentPrevented, false, `${rule} 内容区不拦截选字`);
  }
  assert.deepEqual(sent, ['start', 'move', 'end'], '内容区拖选文字不触发拖窗');
});

test('状态条图钉随语言切换刷新提示文案，且收回主窗时即时清理图钉节点（不在输入框新增图钉）', async () => {
  const fw = readFileSync(new URL('../Sources/FleetApp/Resources/web/floating-window.js', import.meta.url), 'utf8');
  assert.match(fw, /attributeFilter:\s*\['lang'\]/);
  assert.doesNotMatch(fw, /desktop-settings/);
  const ml = readFileSync(new URL('../Sources/FleetApp/Resources/web/module-layout.js', import.meta.url), 'utf8');
  assert.match(ml, /window\.FleetFloating\?\.ensurePin\?\.\(\)/);
});

test('外置对话模板与侧栏坞提示保留实况厂商及不拼入关闭按钮字符', () => {
  const html = readFileSync(new URL('../Sources/FleetApp/Resources/web/client.html', import.meta.url), 'utf8');
  assert.match(html, /id="desktopMemberMeta"/);
  assert.match(html, /meta:\s*chatting\s*\?\s*memberMeta\.textContent\s*:\s*''/);
  assert.match(html, /reportInput\.placeholder\s*=\s*F\.tr\('回书记一句（发到书记的会话里）',\s*lang\)/);
  const transcripts = readFileSync(new URL('../Sources/FleetApp/Resources/web/member-transcripts.js', import.meta.url), 'utf8');
  assert.match(transcripts, /meta:\s*content\.querySelector\('#desktopMemberMeta'\)/);
  const sidebar = readFileSync(new URL('../Sources/FleetApp/Resources/web/sidebar-members.js', import.meta.url), 'utf8');
  assert.match(sidebar, /title:row\.title\s*\|\|\s*''/);
  assert.doesNotMatch(sidebar, /subtitle\.title\s*=\s*item\.label/);
});

test('聊天室气泡与任务条不触发拖窗，丢指针捕获或页面隐藏会自动发送 end 收尾', () => {
  for (const rule of ['.peer-chat-message', '.chat-bubble', '.owner-room-files', '.owner-room-waiting', '.member-task-strip']) {
    assert.equal(floating.isBlankDragTarget(element([rule])), false, `${rule} 不应触发空白拖窗`);
  }
  const docListeners = {}, popupListeners = {}, sent = [];
  const doc = {
    hidden: false,
    body: { dataset: { module: 'member' } },
    addEventListener(type, fn) { docListeners[type] = fn; },
  };
  const popup = {
    document: doc,
    addEventListener(type, fn) { popupListeners[type] = fn; },
  };
  popup['web' + 'kit'] = { messageHandlers: { fleet: { postMessage: (m) => sent.push(m.phase) } } };
  floating.attachDrag(popup);

  const blank = element(['body']);
  docListeners.pointerdown({ button: 0, pointerId: 5, target: blank, screenX: 10, screenY: 10, preventDefault() {} });
  docListeners.pointermove({ pointerId: 5, screenX: 20, screenY: 10 });
  docListeners.lostpointercapture({ pointerId: 5 });
  assert.deepEqual(sent, ['start', 'move', 'end'], 'lostpointercapture 自动发送 end');

  sent.length = 0;
  docListeners.pointerdown({ button: 0, pointerId: 6, target: blank, screenX: 10, screenY: 10, preventDefault() {} });
  docListeners.pointermove({ pointerId: 6, screenX: 25, screenY: 10 });
  popupListeners.pagehide();
  assert.deepEqual(sent, ['start', 'move', 'end'], 'pagehide 自动发送 end');
});
