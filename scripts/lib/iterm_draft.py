"""What someone has really typed into an iTerm2 session's input line, leaving out greyed-out suggestions.

Claude Code can show a suggested reply in faint text after its prompt marker. Plain screen text cannot tell
it from typed text; iTerm2's Python API reports the faint style of every cell.

Prints EMPTY or DRAFT <first 60 characters>. Exit 0 when the screen was read, 2 when it could not be.
"""

import contextlib
import re
import sys

MARKERS = ("❯", "›", "»")
EDGE = " │┃"
BORDER = re.compile(r"^[\s│┃]*[─━╭╰╮╯]{3,}")


def typed(rows):
    """rows: one list of (text, faint) cells per screen line. The non-faint text after the last prompt, or None."""
    start = None
    for index, cells in enumerate(rows):
        if "".join(text for text, _ in cells).lstrip(EDGE).startswith(MARKERS):
            start = index
    if start is None:
        return None
    lines = []
    for index in range(start, len(rows)):
        whole = "".join(text for text, _ in rows[index])
        if index > start and (BORDER.match(whole) or not whole.strip(EDGE)):
            break
        lines.append("".join(text for text, faint in rows[index] if not faint))
    body = re.sub(r"^[\s│┃]*[❯›»]", "", "\n".join(lines))
    return re.sub(r"[│┃]", "", body).strip()


def logical_screen(contents):
    """Rejoin a terminal's soft-wrapped command without joining distinct prompt lines."""
    parts = []
    for index in range(contents.number_of_lines):
        line = contents.line(index)
        parts.append(line.string)
        if line.hard_eol:
            parts.append('\n')
    return ''.join(parts)


def cells(line):
    found = []
    for x in range(len(line.string) * 2 + 2):
        try:
            text = line.string_at(x)
        except IndexError:
            break
        style = line.style_at(x)
        found.append((text, bool(style is not None and style.faint)))
    return found


def read(session_id):
    import iterm2

    rows = []

    async def run(connection):
        app = await iterm2.async_get_app(connection)
        session = app.get_session_by_id(session_id)
        if session is None:
            return
        contents = await session.async_get_screen_contents()
        rows.extend(cells(contents.line(i)) for i in range(contents.number_of_lines))

    with contextlib.redirect_stdout(sys.stderr):
        iterm2.run_until_complete(run)
    return rows


def main(argv):
    if len(argv) != 2:
        print("USAGE: iterm_draft.py <iTerm2 session id>")
        return 3
    try:
        rows = read(argv[1].split(":")[-1])
    except (Exception, SystemExit) as error:  # iTerm2 not running, API off, module missing
        print(f"UNKNOWN {type(error).__name__}")
        return 2
    text = typed(rows)
    if text is None:
        print("UNKNOWN no-prompt")
        return 2
    print("EMPTY" if not text else "DRAFT " + text.replace("\n", " ")[:60])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
