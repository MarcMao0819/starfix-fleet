"""Mirror visible Fleet previews over a single local iTerm2 API connection."""
import asyncio
import contextlib
import json
import sys


def rgb(color):
    return (round(color.red) << 16) | (round(color.green) << 8) | round(color.blue)


def palette(profile, variant=""):
    def read(key, fallback):
        color = getattr(profile, key + variant, None) or getattr(profile, key, None)
        return rgb(color) if color is not None else fallback

    basic = [0x000000, 0x800000, 0x008000, 0x808000, 0x000080, 0x800080, 0x008080, 0xc0c0c0,
             0x808080, 0xff0000, 0x00ff00, 0xffff00, 0x0000ff, 0xff00ff, 0x00ffff, 0xffffff]
    ansi = [read(f"ansi_{i}_color", value) for i, value in enumerate(basic)]
    levels = [0, 95, 135, 175, 215, 255]
    ansi.extend((r << 16) | (g << 8) | b for r in levels for g in levels for b in levels)
    ansi.extend(0x010101 * (8 + i * 10) for i in range(24))
    return ansi, read("foreground_color", 0xffffff), read("background_color", 0x000000)


def resolve(color, ansi, default, opposite):
    if color is not None:
        if color.is_rgb:
            return rgb(color.rgb)
        if color.is_standard and 0 <= color.standard < len(ansi):
            return ansi[color.standard]
        if color.is_alternate and color.alternate.name == "REVERSED_DEFAULT":
            return opposite
    return default


def line_runs(line, theme):
    ansi, fg, bg = theme
    runs = []
    x = 0
    while True:
        try:
            char = line.string_at(x)
        except IndexError:
            return runs
        style = line.style_at(x)
        ink, paper, bold = fg, bg, False
        if style:
            ink = resolve(style.fg_color, ansi, fg, bg)
            paper = resolve(style.bg_color, ansi, bg, fg)
            if style.inverse:
                ink, paper = paper, ink
            bold = style.bold
            if style.invisible:
                ink = paper
        if not runs or (ink, paper, bold) != last:
            last = (ink, paper, bold)
            runs.append(dict(fg=ink, bg=paper, bold=bold, cells=[]))
        # Empty strings occupy a source cell too (e.g. the second half of 中).
        runs[-1]["cells"].append(char.replace("\0", " "))
        x += 1


def emit(token, **value):
    print(json.dumps(dict(token=token, **value), ensure_ascii=False, separators=(",", ":")),
          file=sys.__stdout__, flush=True)


class Subscription:
    def __init__(self, session, token):
        self.session = session
        self.token = token
        self.drawn = asyncio.Event()
        self.theme = None

    async def stream(self):
        import iterm2
        changed = asyncio.Event()
        changed.set()

        async def update(_connection, _message):
            changed.set()

        conn = self.session.connection
        opening = asyncio.create_task(iterm2.notifications.async_subscribe_to_screen_update_notification(
            conn, update, self.session.session_id))
        try:
            subscription = await asyncio.shield(opening)
        except asyncio.CancelledError:
            # A quick switch may beat the subscribe reply. Claim its handle before leaving.
            subscription = await opening
            await iterm2.notifications.async_unsubscribe(conn, subscription)
            raise
        try:
            profile = await self.session.async_get_profile()
            variant = ""
            if getattr(profile, "use_separate_colors_for_light_and_dark_mode", False) is True:
                app = await iterm2.async_get_app(conn)
                variant = "_dark" if "dark" in await app.async_get_theme() else "_light"
            self.theme = palette(profile, variant)
            info = await self.session.async_get_line_info()
            while True:
                await changed.wait()
                changed.clear()
                screen = await self.session.async_get_screen_contents()
                top = screen.windowed_coord_range.coordRange.start.y
                self.drawn.clear()
                emit(self.token, kind="screen", top=top, floor=info.overflow,
                     bg=self.theme[2], cursorX=screen.cursor_coord.x, cursorY=screen.cursor_coord.y - top,
                     rows=[line_runs(screen.line(y), self.theme) for y in range(screen.number_of_lines)])
                # Coalesce changes while AppKit paints, including the final change in a burst.
                await self.drawn.wait()
        finally:
            await iterm2.notifications.async_unsubscribe(conn, subscription)

    async def history(self, first):
        import iterm2
        if self.theme is None:
            return
        async with iterm2.Transaction(self.session.connection):
            info = await self.session.async_get_line_info()
            start = max(info.overflow, first)
            end = min(first + 128, info.overflow + info.scrollback_buffer_height)
            lines = await self.session.async_get_contents(start, end - start) if end > start else []
        emit(self.token, kind="history", top=start, floor=info.overflow,
             rows=[line_runs(line, self.theme) for line in lines])


def resolve_session(app, wanted):
    if not isinstance(wanted, str) or not wanted.strip():
        return None
    direct = app.get_session_by_id(wanted)
    if direct is not None:
        return direct
    needle = wanted.strip().rsplit(":", 1)[-1].casefold()
    if not needle:
        return None
    exact, prefix = [], []
    for window in getattr(app, "windows", None) or ():
        for tab in getattr(window, "tabs", None) or ():
            for session in getattr(tab, "sessions", None) or ():
                sid = getattr(session, "session_id", None)
                if not isinstance(sid, str) or not sid:
                    continue
                core = sid.rsplit(":", 1)[-1].casefold()
                if core == needle:
                    exact.append(session)
                elif len(needle) >= 8 and core.startswith(needle):
                    prefix.append(session)
    if len(exact) == 1:
        return exact[0]
    if not exact and len(prefix) == 1:
        return prefix[0]
    return None


async def serve(connection):
    import iterm2
    app = await iterm2.async_get_app(connection)
    subscriptions = {}

    async def watch(sub):
        try:
            await sub.stream()
        except Exception:
            emit(sub.token, kind="unavailable")

    async def stop(token):
        pair = subscriptions.pop(token, None)
        if pair:
            pair[1].cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await pair[1]

    try:
        while raw := await asyncio.to_thread(sys.stdin.buffer.readline):
            request = json.loads(raw)
            token, op = request["token"], request["op"]
            if op == "stop":
                await stop(token)
            elif op == "watch":
                await stop(token)
                session = resolve_session(app, request.get("session"))
                if session is None:
                    emit(token, kind="unavailable")
                    continue
                sub = Subscription(session, token)
                subscriptions[token] = sub, asyncio.create_task(watch(sub))
            elif token in subscriptions:
                sub, task = subscriptions[token]
                if task.done():
                    continue
                try:
                    if op == "input":
                        await sub.session.async_send_text(request["text"], suppress_broadcast=True)
                    elif op == "drawn":
                        sub.drawn.set()
                    elif op == "history":
                        await sub.history(request["first"])
                except Exception:
                    await stop(token)
                    emit(token, kind="unavailable")
    finally:
        for token in list(subscriptions):
            await stop(token)


if __name__ == "__main__":
    import iterm2
    with contextlib.redirect_stdout(sys.stderr):
        iterm2.run_until_complete(serve)
