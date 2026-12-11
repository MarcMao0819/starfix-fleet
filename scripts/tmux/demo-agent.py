#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""演示与测试用的假终端对话进程：支持带括号粘贴、回显输入行、回车提交回显。"""
import codecs
import os
import signal
import sys
import termios
import tty
import unicodedata

PROMPT = '❯ '
PASTE_START = b'\x1b[200~'
PASTE_END = b'\x1b[201~'


def write_out(fd, text):
    os.write(fd, text.encode('utf-8'))


def char_width(ch):
    return 2 if unicodedata.east_asian_width(ch) in ('W', 'F') else 1


def text_width(text):
    return sum(char_width(ch) for ch in text)


def read_escape(in_fd):
    seq = bytearray(b'\x1b')
    nxt = os.read(in_fd, 1)
    if not nxt:
        return bytes(seq)
    seq.extend(nxt)
    if nxt == b'[':
        while True:
            b = os.read(in_fd, 1)
            if not b:
                break
            seq.extend(b)
            code = b[0]
            if 0x40 <= code <= 0x7E:
                break
    elif nxt == b'O':
        b = os.read(in_fd, 1)
        if b:
            seq.extend(b)
    return bytes(seq)


def run():
    in_fd = sys.stdin.fileno()
    out_fd = sys.stdout.fileno()
    is_tty = os.isatty(in_fd)
    old_attrs = None

    def handle_stop(_signum, _frame):
        sys.exit(0)

    signal.signal(signal.SIGTERM, handle_stop)
    signal.signal(signal.SIGHUP, handle_stop)
    if hasattr(signal, 'SIGTTOU'):
        signal.signal(signal.SIGTTOU, signal.SIG_IGN)

    if is_tty:
        old_attrs = termios.tcgetattr(in_fd)
        tty.setraw(in_fd)

    try:
        banner = '⠋ Working\r\n' if '--working' in sys.argv[1:] else ''
        write_out(out_fd, '\x1b[?2004h' + banner + PROMPT)
        decoder = codecs.getincrementaldecoder('utf-8')('replace')
        buf = []
        in_paste = False
        last_was_cr = False

        while True:
            b = os.read(in_fd, 1)
            if not b:
                break

            if b == b'\x1b':
                seq = read_escape(in_fd)
                if seq == PASTE_START:
                    decoder.reset()
                    in_paste = True
                    last_was_cr = False
                elif seq == PASTE_END:
                    tail = decoder.decode(b'', final=True)
                    if tail:
                        buf.append(tail)
                        write_out(out_fd, tail)
                    decoder.reset()
                    in_paste = False
                    last_was_cr = False
                continue

            if in_paste:
                if b == b'\r':
                    buf.append('\n')
                    write_out(out_fd, '\r\n')
                    last_was_cr = True
                elif b == b'\n':
                    if last_was_cr:
                        last_was_cr = False
                    else:
                        buf.append('\n')
                        write_out(out_fd, '\r\n')
                else:
                    last_was_cr = False
                    ch = decoder.decode(b, final=False)
                    if ch:
                        for c in ch:
                            if ord(c) >= 32 or c == '\t':
                                buf.append(c)
                                write_out(out_fd, c)
                continue

            if b == b'\r' or b == b'\n':
                if b == b'\n' and last_was_cr:
                    last_was_cr = False
                    continue
                last_was_cr = (b == b'\r')
                tail = decoder.decode(b'', final=True)
                if tail:
                    buf.append(tail)
                decoder.reset()
                text = ''.join(buf)
                buf.clear()
                if text == '/exit' and '--fleet-import-demo' in sys.argv[1:]:
                    break
                body = ('收到：' + text).replace('\n', '\r\n')
                write_out(out_fd, '\r\n' + body + '\r\n' + PROMPT)
            elif b in (b'\x7f', b'\x08'):
                last_was_cr = False
                decoder.reset()
                if not buf:
                    continue
                removed = buf.pop()
                if removed == '\n':
                    # 退格要能删掉换行，否则自己留下的多行草稿清不掉。光标先回到上一行末尾，再擦掉下面的空行。
                    text = ''.join(buf)
                    if '\n' in text:
                        col = text_width(text.rsplit('\n', 1)[1]) + 1
                    else:
                        col = text_width(PROMPT) + text_width(text) + 1
                    write_out(out_fd, '\x1b[A\x1b[%dG\x1b[J' % col)
                else:
                    write_out(out_fd, '\b \b' * char_width(removed))
            elif b in (b'\x03', b'\x04'):
                break
            else:
                last_was_cr = False
                ch = decoder.decode(b, final=False)
                if ch:
                    for c in ch:
                        if ord(c) >= 32 or c == '\t':
                            buf.append(c)
                            write_out(out_fd, c)
    finally:
        if is_tty and old_attrs is not None:
            try:
                write_out(out_fd, '\x1b[?2004l')
                termios.tcsetattr(in_fd, termios.TCSANOW, old_attrs)
            except OSError:
                pass


if __name__ == '__main__':
    run()
