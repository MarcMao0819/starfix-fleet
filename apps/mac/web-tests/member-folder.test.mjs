import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { runInNewContext } from 'node:vm';

const root = new URL('../Sources/FleetApp/Resources/web/', import.meta.url);
const client = readFileSync(new URL('client.html', root), 'utf8');
const chat = readFileSync(new URL('client-chat.css', root), 'utf8');
const icons = readFileSync(new URL('icons.css', root), 'utf8');
const fleetSource = readFileSync(new URL('fleet.js', root), 'utf8');

function fleet() {
  const window = {};
  runInNewContext(fleetSource, { window });
  return window.Fleet;
}

test('Gemini desktop members get a work-folder row in the ⋯ menu; other members never do', () => {
  assert.match(client, /id="terminalCwdAction" hidden/);
  assert.match(client, /id="terminalCwdNote" hidden/);
  assert.match(client, /id="terminalCwdError" hidden/);
  assert.match(client, /m\.key === snap\.key && m\.backend === 'gemini-desktop'/);
  assert.match(client, /setHidden\(cwdAction, !gemini\)/);
  assert.match(client, /setHidden\(cwdNote, !gemini\)/);
  assert.match(client, /setHidden\(more, separate\.hidden && !gemini\)/);
  // 菜单里第一个按钮仍是「单独窗口」，那一行文案照旧往它上面写。
  assert.match(client, /id="terminalSeparateAction"><\/button><button type="button" class="btn cwd-action"/);
  assert.match(client, /setText\(more\.querySelector\('button'\), separate\.textContent\)/);
  // 菜单里那项只是「单独窗口」的镜像：Gemini 没有终端，镜像也不露面。
  assert.match(client, /setHidden\(window\.FleetModules\.find\('terminalSeparateAction'\), separate\.hidden\)/);
});

test('the folder note is the exact sentence and every new string has an English term', () => {
  const note = 'Gemini 自己能不能读写这个文件夹，要在 Gemini 设置里连接这个文件夹（或它的上层文件夹）';
  assert.ok(client.includes(`F.tr('${note}', lang)`));
  const F = fleet();
  assert.equal(F.tr(note, 'zh'), note);
  assert.match(F.tr(note, 'en'), /connecting this folder \(or a parent folder\) in Gemini.s settings/);
  for (const zh of ['更多设置', '工作文件夹：', '未设置', '正在保存…', '没改成，再试一次', '工作目录不存在，请重新选择文件夹']) {
    assert.notEqual(F.tr(zh, 'en'), zh, zh);
    assert.equal(F.tr(zh, 'zh'), zh);
  }
  assert.equal(F.tr('更多终端操作', 'en'), 'More terminal actions');
});

test('clicking the row posts pickFolder, waits for the native result, and shows errors in place', () => {
  assert.match(client, /type: 'pickFolder', id: 'cwd-' \+ member\.key, key: member\.key/);
  assert.match(client, /if \(!member \|\| cwdSavingKey\) return;/);
  assert.match(client, /cwdSavingKey = member\.key;/);
  assert.match(client, /cwdResult\(reply\) \{/);
  assert.match(client, /cwdErrorKey = failed \? key : '';/);
  assert.match(client, /cwdErrorText = failed \? \(reply\?\.error \|\| F\.tr\('没改成，再试一次', F\.state\.lang\)\) : '';/);
  assert.match(client, /const failed = Boolean\(gemini\) && cwdErrorKey === snap\.key \? cwdErrorText : '';/);
});

test('the menu stays visible for Gemini members at every width and a long path can shrink', () => {
  assert.match(chat, /#terminalMore\.has-cwd:not\(\[hidden\]\) \{ display: block; \}/);
  assert.match(chat, /\.terminal-menu \.cwd-path \{[^}]*text-overflow: ellipsis/);
  assert.match(chat, /\.terminal-menu \.cwd-action::before \{[^}]*var\(--i-folder\)/);
  assert.match(chat, /\.terminal-menu-note \{[^}]*font-size: 11\.5px/);
  assert.match(icons, /--i-folder: url\("data:image\/svg\+xml/);
});
