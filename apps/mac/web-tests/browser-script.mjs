import { execFileSync } from 'node:child_process';
import { closeSync, mkdtempSync, openSync, readSync, rmdirSync, unlinkSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { StringDecoder } from 'node:string_decoder';
import { fileURLToPath } from 'node:url';

function reportOutput(t, fd) {
  const buffer = Buffer.alloc(64 * 1024);
  const decoder = new StringDecoder('utf8');
  // 子进程写完时文件偏移在末尾，从头按块读取，跨块的字符留到下一块解码。
  let position = 0;
  let size;
  while ((size = readSync(fd, buffer, 0, buffer.length, position)) > 0) {
    t.diagnostic(decoder.write(buffer.subarray(0, size)));
    position += size;
  }
  const tail = decoder.end();
  if (tail) t.diagnostic(tail);
}

// node --test 在标准输出上传二进制测试结果。脚本直接往同一描述符打印，
// 文本可能插进尚未写完的结果。每次调用独占一个文件，也避开同步管道的缓冲上限。
export function runBrowserScript(t, name) {
  const script = fileURLToPath(new URL(name, import.meta.url));
  const errors = [];
  function attempt(action) {
    try {
      return action();
    } catch (error) {
      errors.push(error);
    }
  }

  // 外层超时可能直接结束工作进程。启动 Python 前就删掉路径，最后一个描述符关闭时回收内容。
  const dir = mkdtempSync(join(tmpdir(), 'browser-script-'));
  const path = join(dir, 'stdout');
  const fd = attempt(() => openSync(path, 'wx+', 0o600));
  if (fd !== undefined) attempt(() => unlinkSync(path));
  attempt(() => rmdirSync(dir));
  if (fd !== undefined) {
    if (!errors.length) {
      attempt(() => execFileSync('python3', [script], {
        timeout: 120000, stdio: ['ignore', fd, 'inherit'],
      }));
      attempt(() => reportOutput(t, fd));
    }
    attempt(() => closeSync(fd));
  }

  // 直接抛回首次错误，保留脚本的退出码、超时和信号。后续故障附在同一错误上。
  if (errors.length) {
    const [primary, ...others] = errors;
    if (others.length === 1) primary.cause = others[0];
    if (others.length > 1) primary.cause = new AggregateError(others, '诊断回读或清理失败');
    throw primary;
  }
}
