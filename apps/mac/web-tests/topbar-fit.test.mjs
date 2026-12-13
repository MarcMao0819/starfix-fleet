import test from 'node:test';
import { runBrowserScript } from './browser-script.mjs';

test('顶栏在五种宽度和中英两种语言里互不重叠', (t) => {
  runBrowserScript(t, './topbar-fit-browser.py');
});
