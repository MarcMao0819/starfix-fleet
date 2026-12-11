"""Serve one sender through one iTerm API connection for the entire delivery."""
import asyncio
import contextlib
import sys

import iterm2

from agy_composer import can_send_now as agy_can_send_now, inspect as agy_box
from claude_composer import can_send_now, clear_picker as claude_clear_picker, inspect as claude_box
from codex_composer import inspect as codex_box
from iterm_draft import cells, logical_screen


async def serve(connection):
    output = sys.__stdout__.buffer

    def reply(value):
        output.write(value.replace("\0", " ").encode() + b"\0")
        output.flush()

    app = await iterm2.async_get_app(connection)
    session = app.get_session_by_id(sys.argv[1])
    if session is None:
        return
    reply("READY")
    rows = []
    while True:
        request = await asyncio.to_thread(sys.stdin.buffer.readline)
        if not request:
            return
        command = request.decode().rstrip("\n")
        if command in ("tail", "logical-tail"):
            screen = await session.async_get_screen_contents()
            rows = [cells(screen.line(i)) for i in range(screen.number_of_lines)]
            reply(logical_screen(screen) if command == "logical-tail" else
                  "\n".join(screen.line(i).string for i in range(screen.number_of_lines)))
        elif command == "cursor-frame":
            screen = await session.async_get_screen_contents()
            cursor = screen.cursor_coord
            lines = "\n".join(screen.line(i).string for i in range(screen.number_of_lines))
            reply(f"{cursor.x} {cursor.y}\n{lines}")
        elif command in ("claude", "codex", "agy"):
            if command == "claude":
                state, body = claude_box(rows, monochrome=not any(faint for row in rows for _, faint in row))
            elif command == "agy":
                state, body = agy_box(rows, monochrome=not any(faint for row in rows for _, faint in row))
            else:
                state, body = codex_box(rows)
            reply(state + "\n" + body)
        elif command == "claude-clear-picker":
            reply("OK" if claude_clear_picker(rows, "/clear") else "NO")
        elif command == "tty":
            reply(await session.async_get_variable("tty") or "")
        elif command.startswith(("paste ", "literal ", "send-now ", "send-now-agy ")):
            size = int(command.split()[1])
            data = await asyncio.to_thread(sys.stdin.buffer.read, size)
            if len(data) != size:
                return
            if command.startswith(("send-now ", "send-now-agy ")):
                screen = await session.async_get_screen_contents()
                current = [cells(screen.line(i)) for i in range(screen.number_of_lines)]
                monochrome = not any(f for row in current for _, f in row)
                if command.startswith("send-now-agy "):
                    ok = agy_can_send_now(current, data.decode(), monochrome=monochrome)
                    shortcut = "\x1bm"
                else:
                    ok = can_send_now(current, data.decode(), monochrome=monochrome)
                    shortcut = "\x1b[13;5u"
                if ok:
                    await session.async_send_text(shortcut, suppress_broadcast=True)
                    reply("SEND_NOW_REQUESTED")
                else:
                    reply("QUEUE_CHANGED")
                continue
            text = data.decode()
            if not command.startswith("literal "):
                text = "\x1b[200~" + text + "\x1b[201~"
            await session.async_send_text(text, suppress_broadcast=True)
            reply("STEP1_OK")
        elif command in ("enter", "tab"):
            await session.async_send_text("\t" if command == "tab" else "\r", suppress_broadcast=True)
            reply("STEP2_OK")
        elif command == "interrupt":
            await session.async_send_text("\x03", suppress_broadcast=True)
            reply("OK")
        elif command.startswith("erase "):
            await session.async_send_text("\x7f" * int(command.split()[1]), suppress_broadcast=True)
            reply("OK")
        else:
            return


if __name__ == "__main__":
    from isolation_guard import check_iterm, iterm2_origin
    if check_iterm("iterm_channel.py", sys.argv[1] if len(sys.argv) > 1 else "", osascript=None,
                   iterm2=iterm2_origin()):
        sys.exit(4)
    with contextlib.redirect_stdout(sys.stderr):
        iterm2.run_until_complete(serve)
