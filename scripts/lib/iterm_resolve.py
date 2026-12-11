"""Match a roster window id to one open iTerm session.

An 8-character id is the same prefix the board already accepts. One open
session with that prefix is the full id. Several, or none, is a mismatch.
Anything else is left for the sender to try as written.
"""
import re
import sys

SHORT = re.compile(r"[0-9a-fA-F]{8}\Z")


def match(saved, sessions):
    if not isinstance(saved, str) or not saved:
        return "gone"
    exact = [sid for sid in sessions if isinstance(sid, str) and sid.casefold() == saved.casefold()]
    if exact:
        return "ok " + exact[0]
    if not SHORT.fullmatch(saved):
        return "keep"
    hits = [sid for sid in sessions if isinstance(sid, str) and sid.casefold().startswith(saved.casefold())]
    if len(hits) == 1:
        return "ok " + hits[0]
    return "mismatch"


def list_ids():
    import iterm2

    found = []

    async def collect(connection):
        layout = await iterm2.rpc.async_list_sessions(connection)
        for item in layout.list_sessions_response.windows:
            window = iterm2.Window.create_from_proto(connection, item)
            if window is None:
                continue
            for tab in window.tabs:
                for session in tab.sessions:
                    if session.session_id:
                        found.append(session.session_id)

    iterm2.run_until_complete(collect)
    return found


def list_ids_applescript():
    import subprocess

    script = (
        'tell application "iTerm2"\n'
        '  set out to ""\n'
        '  repeat with w in windows\n'
        '    repeat with t in tabs of w\n'
        '      repeat with s in sessions of t\n'
        '        set out to out & (id of s) & linefeed\n'
        '      end repeat\n'
        '    end repeat\n'
        '  end repeat\n'
        '  return out\n'
        'end tell'
    )
    proc = subprocess.run(
        ["osascript", "-e", script],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or "osascript failed")
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def collect_session_ids(primary=list_ids, fallback=list_ids_applescript):
    try:
        return primary()
    except Exception:
        return fallback()


if __name__ == "__main__":
    sid = sys.argv[1] if len(sys.argv) > 1 else ""
    if not SHORT.fullmatch(sid):
        print("keep")
        raise SystemExit(0)
    try:
        sessions = collect_session_ids()
    except Exception:
        print("keep")
        raise SystemExit(0)
    print(match(sid, sessions))
