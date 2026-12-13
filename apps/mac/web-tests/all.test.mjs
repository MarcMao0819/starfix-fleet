// node --test apps/mac/web-tests/ 按 package.json 的 main 进来，这里把各组测试都带上。
//
// 一份一份载入，不写成静态 import：静态 import 里一份在载入时抛错，它后面的文件都不会再载入，
// 那一轮等于没跑完，也看不出少了谁。现在载入抛错只登记一条失败的测试（load './x.test.mjs'），
// 其余文件照常载入、照常跑。
//
// 次序和静态 import 不一样，别照「全部载入完才开跑」来想：await import() 一让出事件循环，运行器就把
// 已登记的测试开跑，前一份文件的测试会在后一份文件还在载入的时候跑。所以每个测试文件都要能单独跑，
// 不靠别的文件载入时留下的全局状态。试过在开头挂一个 before 钩子占住并发槽、把测试压到全部载入完之后：
// 不行。根上有测试在跑的时候，带顶层 await 的文件求值结束后 import() 迟迟不落地（node 23.10 实测，
// 挂定时器、immediate 都顶不住），整组卡死。
//
// run.mjs 会设 WEB_TEST_TRACE_FILE：把「正在载入哪份、载入完没完」写进这个文件，整组卡住时它据此报出卡在哪份。
// （不往 stdout 写：运行器卡住时 stdout 里的东西根本转不出来。）
import { appendFileSync } from 'node:fs';
import test from 'node:test';

const files = [
  './fleet.test.mjs',
  './panels.test.mjs',
  './usage.test.mjs',
  './usage-detail.test.mjs',
  './quota-alert.test.mjs',
  './motion.test.mjs',
  './reconcile.test.mjs',
  './dock.test.mjs',
  './dock-rail.test.mjs',
  './rail-status.test.mjs',
  './live-hint.test.mjs',
  './rail-width.test.mjs',
  './model-label.test.mjs',
  './rail-order.test.mjs',
  './compose-enter.test.mjs',
  './new-captain.test.mjs',
  './mention.test.mjs',
  './drafts.test.mjs',
  './report.test.mjs',
  './matters.test.mjs',
  './module-layout.test.mjs',
  './css-fixes.test.mjs',
  './chat.test.mjs',
  './gemini-chatfix.test.mjs',
  './member-chat.test.mjs',
  './desktop-member-view.test.mjs',
  './paper-plane.test.mjs',
  './paper-plane-target.test.mjs',
  './paper-plane-tip.test.mjs',
  './paper-plane-i18n.test.mjs',
  './paper-plane-orbit.test.mjs',
  './send-confirm.test.mjs',
  './recall-i18n.test.mjs',
  './pendingcopy.test.mjs',
  './live-pull.test.mjs',
  './member-rules.test.mjs',
  './webmem.test.mjs',
  './focus.test.mjs',
  './reseat.test.mjs',
  './member-ops.test.mjs',
  './board-request.test.mjs',
  './floating-window.test.mjs',
  './iterm-real.test.mjs',
  './linkpopup.test.mjs',
  './planetopleft.test.mjs',
  './vendor-live.test.mjs',
  './handoffhist.test.mjs',
  './attach.test.mjs',
  './diagnostic-inbox.test.mjs',
  './floating-queue.test.mjs',
  './floating-room-off.test.mjs',
  './keepinput.test.mjs',
  './look2.test.mjs',
  './member-folder.test.mjs',
  './switches.test.mjs',
  './untracked.test.mjs',
  './all-imports.test.mjs',
  './remote-view.test.mjs',
  './remote-peer.test.mjs',
  './transcript-timeout.test.mjs',
  './peer-chat.test.mjs',
  './direct-delivery.test.mjs',
  './owner-room.test.mjs',
  './owner-room-props.test.mjs',
  './topbar-fit.test.mjs',
  './room-bubble.test.mjs',
  './browser-script.test.mjs',
  './composer-queue.test.mjs',
];

const traceFile = process.env.WEB_TEST_TRACE_FILE;
function trace(text) {
  if (!traceFile) return;
  try {
    appendFileSync(traceFile, `${text} ${Date.now()}\n`);
  } catch {
    // 跟踪文件只给 run.mjs 超时时报卡点用，写不进去也不能影响测试本身。
  }
}

for (const file of files) {
  const startedAt = Date.now();
  trace(`LOADING ${file}`);
  try {
    await import(file);
  } catch (error) {
    trace(`FAILED ${file}`);
    test(`load ${file}`, () => {
      throw error;
    });
    continue;
  }
  trace(`LOADED ${file} ${Date.now() - startedAt}ms`);
}
