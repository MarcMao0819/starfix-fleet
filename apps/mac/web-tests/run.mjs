#!/usr/bin/env node
// 网页测试整组的入口，带整体超时：node apps/mac/web-tests/run.mjs
//
// 跑的还是 `node --test --test-reporter=tap apps/mac/web-tests/`（按 package.json 的 main 进 all.test.mjs），
// 输出原样转出来，本脚本自己的话只写 stderr。到点没跑完（默认 600 秒，WEB_TEST_TIMEOUT 改，单位秒）
// 就把整组杀掉、退出码 124，并打出最后在载入的文件、最后开始而没出结果的测试、TAP 最后一行。
// 兜的是两种卡死：
//   1. 运行器自己在收尾时空转：子进程 stdout 里留了不完整的帧，主进程一个核跑满、再不出 TAP，
//      Ctrl-C 没用，只能 kill -9（node 23.10 实测）。
//   2. 某份文件载入时、或某条测试里不返回。
// 「正在载入哪份」从 all.test.mjs 写的跟踪文件（WEB_TEST_TRACE_FILE）里拿，不从 TAP 里拿：第 1 种卡死时 TAP 已经不转出来了。
import { execFileSync, spawn } from 'node:child_process';
import { mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';
import { fileURLToPath } from 'node:url';

const EXIT_TIMEOUT = 124;
const DEFAULT_TIMEOUT_SECONDS = 600;

const here = dirname(fileURLToPath(import.meta.url));
const repo = resolve(here, '../../..');
const rawTimeout = process.env.WEB_TEST_TIMEOUT ?? String(DEFAULT_TIMEOUT_SECONDS);
const timeoutSeconds = Number(rawTimeout);
if (!Number.isInteger(timeoutSeconds) || timeoutSeconds <= 0) {
  process.stderr.write(`WEB_TEST_TIMEOUT 要填正整数秒，现在的是「${rawTimeout}」。\n`);
  process.exit(2);
}

const traceDir = mkdtempSync(join(tmpdir(), 'web-tests-trace-'));
const traceFile = join(traceDir, 'load.log');
const startedAt = Date.now();
const progress = { lastLine: '', lastOutputAt: startedAt, stack: [] };
let timedOut = false;

const child = spawn(
  process.execPath,
  ['--test', '--test-reporter=tap', ...process.argv.slice(2), 'apps/mac/web-tests/'],
  {
    cwd: repo,
    detached: process.platform !== 'win32',
    stdio: ['ignore', 'pipe', 'pipe'],
    env: { ...process.env, WEB_TEST_TRACE_FILE: traceFile },
  },
);

function takeLine(line) {
  const now = Date.now();
  progress.lastLine = line;
  progress.lastOutputAt = now;
  const subtest = /^(\s*)# Subtest: (.*)$/.exec(line);
  if (subtest) {
    progress.stack.push({ indent: subtest[1].length, name: subtest[2], at: now });
    return;
  }
  const result = /^(\s*)(?:not ok|ok) \d+ - /.exec(line);
  if (result) {
    // 缩进相同的 ok / not ok 行结束掉它和更里层开始的测试。
    const indent = result[1].length;
    progress.stack = progress.stack.filter((entry) => entry.indent < indent);
  }
}

let pending = '';
function feed(chunk) {
  pending += chunk;
  let index = pending.indexOf('\n');
  while (index !== -1) {
    const line = pending.slice(0, index);
    pending = pending.slice(index + 1);
    takeLine(line);
    index = pending.indexOf('\n');
  }
}
child.stdout.on('data', (chunk) => {
  process.stdout.write(chunk);
  feed(chunk.toString('utf8'));
});
child.stderr.on('data', (chunk) => process.stderr.write(chunk));

function readTrace() {
  const loading = [];
  const failed = [];
  let loaded = 0;
  try {
    for (const line of readFileSync(traceFile, 'utf8').split('\n')) {
      const [kind, file, at] = line.split(' ');
      if (kind === 'LOADING') loading.push({ file, at: Number(at) });
      else if (kind === 'LOADED') { loading.pop(); loaded += 1; }
      else if (kind === 'FAILED') { loading.pop(); failed.push(file); }
    }
  } catch {
    // 跟踪文件还没写出来（子进程没起来）就按空的报。
  }
  return { loading, loaded, failed };
}

function clock(epochMs) {
  return new Date(epochMs).toLocaleTimeString('zh-CN', { hour12: false, timeZone: 'Asia/Singapore' });
}

function processes() {
  const columns = '-o pid=,stat=,pcpu=,etime=,command=';
  let launcher;
  try {
    launcher = execFileSync('ps', [columns, '-p', String(child.pid)], { encoding: 'utf8' }).trim();
  } catch {
    return { text: '  运行器：已经不在。', launcherRunningAlone: false };
  }
  const children = [];
  try {
    for (const pid of execFileSync('pgrep', ['-P', String(child.pid)], { encoding: 'utf8' }).trim().split('\n').filter(Boolean)) {
      children.push(execFileSync('ps', [columns, '-p', pid], { encoding: 'utf8' }).trim());
    }
  } catch {
    // pgrep 在没有子进程时退出码是 1。
  }
  return {
    text: [`  运行器：${launcher}`, `  测试子进程：${children.length ? `\n  ${children.join('\n  ')}` : '无（已经退出）'}`].join('\n'),
    launcherRunningAlone: children.length === 0 && launcher.split(/\s+/)[1]?.startsWith('R') === true,
  };
}

function describe() {
  const trace = readTrace();
  const now = Date.now();
  const current = trace.loading.at(-1);
  const test = progress.stack.at(-1);
  const procs = processes();
  const lines = [
    `web-tests 整组超时：已跑 ${Math.round((now - startedAt) / 1000)} 秒（上限 ${timeoutSeconds} 秒，WEB_TEST_TIMEOUT 可改）。`,
    `  正在载入的文件：${current ? `${current.file}（${clock(current.at)} 开始，还没载入完）` : '无'}`,
    `  已载入完成：${trace.loaded} 份；载入即抛错：${trace.failed.length ? trace.failed.join('、') : '无'}`,
    `  最后开始、还没出结果的测试：${test ? `${test.name}（${clock(test.at)}）` : '无'}`,
    `  TAP 最后一行：${progress.lastLine || '（没有输出）'}；已 ${Math.round((now - progress.lastOutputAt) / 1000)} 秒没有新输出。`,
    procs.text,
  ];
  if (procs.launcherRunningAlone) {
    lines.push('  运行器自己还在跑、测试子进程已经退出：像是运行器收尾时空转（见本文件头注第 1 条）。');
  }
  return lines.join('\n');
}

function killGroup() {
  try {
    if (process.platform === 'win32') child.kill('SIGKILL');
    else process.kill(-child.pid, 'SIGKILL');
  } catch {
    // 整组已经没了。
  }
}

function finish(code) {
  // 不直接 process.exit：stdout、stderr 接的是管子时还有没写完的，让它们写完再退。
  rmSync(traceDir, { recursive: true, force: true });
  process.exitCode = code;
  setTimeout(() => process.exit(code), 5000).unref();
}

const timer = setTimeout(() => {
  timedOut = true;
  process.stderr.write(`${describe()}\n已强制结束整组（SIGKILL 进程组，夹具子进程一起）。\n`);
  killGroup();
  void delay(2000).then(() => finish(EXIT_TIMEOUT));
}, timeoutSeconds * 1000);

child.on('error', (error) => {
  clearTimeout(timer);
  process.stderr.write(`web-tests 没起来：${error.message}\n`);
  finish(1);
});

child.on('exit', (code, signal) => {
  clearTimeout(timer);
  if (timedOut) {
    finish(EXIT_TIMEOUT);
    return;
  }
  const trace = readTrace();
  const seconds = Math.round((Date.now() - startedAt) / 1000);
  const failed = trace.failed.length ? `，载入即抛错 ${trace.failed.length} 份（${trace.failed.join('、')}）` : '';
  process.stderr.write(
    `web-tests 整组结束：退出码 ${code ?? signal}，用时 ${seconds} 秒；载入完成 ${trace.loaded} 份${failed}。\n`,
  );
  finish(code ?? 1);
});

for (const [signal, code] of [['SIGINT', 130], ['SIGTERM', 143]]) {
  process.on(signal, () => {
    clearTimeout(timer);
    process.stderr.write(`web-tests 整组被 ${signal} 打断，已强制结束整组。\n`);
    killGroup();
    finish(code);
  });
}
