"""Read Cursor transcripts and the local SQLite indexes for agy and OpenCode."""

import json
import os
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote, urlsplit

from sessions.desktop_snapshot import database_copy


def cursor_root():
    return Path.home() / ".cursor" / "projects"


def cursor_slug(directory):
    """Project folder name Cursor uses for a working directory. Leading dots in a folder are dropped."""
    try:
        path = Path(directory).expanduser().resolve()
    except OSError:
        return None
    parts = [part.lstrip(".") for part in path.parts if part not in ("/", "")]
    if not parts or any(not part for part in parts):
        return None
    return "-".join(parts)


def cursor_latest(directory):
    """Newest transcript for this working directory, or None when that project has none."""
    slug = cursor_slug(directory)
    if not slug:
        return None
    folder = cursor_root() / slug / "agent-transcripts"
    if not folder.is_dir():
        return None
    newest, rank = None, (-1, "")
    try:
        children = list(folder.iterdir())
    except OSError:
        return None
    for child in children:
        path = child / (child.name + ".jsonl")
        try:
            resolved = path.resolve(strict=True)
            if cursor_identity(resolved) != (slug, child.name) or not resolved.is_file():
                continue
            modified = resolved.stat().st_mtime_ns
        except OSError:
            continue
        key = (modified, child.name)
        if key > rank:
            rank, newest = key, resolved
    return newest


def agy_root():
    return Path.home() / ".gemini" / "antigravity-cli"


def opencode_database():
    directory = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return directory / "opencode" / "opencode.db"


def database(path):
    # Clone database and pending WAL pages without touching or locking live sidecar files.
    return database_copy(Path(path).resolve())


def decode(value):
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return None


def cursor_directory(project):
    # Cursor replaces path separators with dashes. A dash inside a folder name can
    # make that reversible in more than one way. Require exactly one real directory.
    slug = project.lstrip("-")
    home = Path.home()
    base_slug = home.as_posix().strip("/").replace("/", "-")
    base = home.anchor or "/"
    if slug == base_slug:
        return home
    if slug.startswith(base_slug + "-"):
        base, slug = home, slug[len(base_slug) + 1:]
    todo = [(Path(base), slug)]
    found = []
    while todo and len(found) < 2:
        parent, remaining = todo.pop()
        if not remaining:
            found.append(parent)
            continue
        try:
            for item in parent.iterdir():
                for segment in {item.name, item.name.lstrip(".")} - {""}:
                    if (remaining == segment or remaining.startswith(segment + "-")) and item.is_dir():
                        todo.append((item, remaining[len(segment) + 1:]))
        except OSError:
            continue
    distinct = set(found)
    return next(iter(distinct)) if len(distinct) == 1 else None


def cursor_identity(path):
    try:
        project, directory, sid, filename = path.relative_to(cursor_root().resolve()).parts
    except ValueError:
        return None
    if directory != "agent-transcripts" or filename != sid + ".jsonl":
        return None
    return project, sid


def cursor_rows(paths, cutoff, identifiers, title_line):
    working_directories = {}
    for path in paths:
        try:
            path = path.resolve()
            identity = cursor_identity(path)
            mtime = path.stat().st_mtime
            if identity is None or (cutoff is not None and mtime < cutoff):
                continue
            project, sid = identity
            if identifiers is not None and sid not in identifiers:
                continue
            first, turns, recognized = "", 0, False
            with path.open(encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    message = decode(line)
                    if not isinstance(message, dict) or not isinstance(message.get("message"), dict):
                        continue
                    recognized = True
                    if message.get("role") == "user":
                        body = title_line(message["message"].get("content"))
                        if body:
                            first = first or body
                            turns += 1
            if not recognized:
                continue
            if project not in working_directories:
                working_directories[project] = cursor_directory(project)
            yield {"vendor": "cursor-agent", "session": sid, "cwd": working_directories[project],
                   "modified": mtime, "title": first, "turns": turns, "record_path": path,
                   "entry": "Cursor transcript", "entry_type": "unknown"}
        except (OSError, RuntimeError, ValueError):
            continue


def opencode_rows(path, cutoff, identifiers, title_line):
    with database(path) as connection:
        query = "SELECT id, directory, time_updated, parent_id FROM session"
        params = ()
        if cutoff is not None:
            query += " WHERE time_updated >= ?"
            params = (int(cutoff * 1000),)
        for sid, cwd, modified, parent in connection.execute(query, params):
            if identifiers is not None and sid not in identifiers:
                continue
            first = ""
            turns = 0
            messages = connection.execute(
                "SELECT id, data FROM message WHERE session_id = ? ORDER BY time_created, id", (sid,))
            for message_id, body in messages:
                parsed = decode(body)
                if not isinstance(parsed, dict) or parsed.get("role") != "user":
                    continue
                turns += 1
                if first:
                    continue
                parts = connection.execute(
                    "SELECT data FROM part WHERE message_id = ? ORDER BY time_created, id", (message_id,))
                first = title_line([item for body, in parts if isinstance(item := decode(body), dict)
                                    and not item.get("synthetic") and not item.get("ignored")])
            if not isinstance(modified, (int, float)):
                continue
            yield {"vendor": "opencode", "session": sid, "cwd": cwd, "modified": modified / 1000,
                   "title": first, "turns": turns, "record_path": path,
                   "entry": "OpenCode", "entry_type": "headless" if parent else "unknown"}


def agy_working_directory(value):
    uris = decode(value)
    if not isinstance(uris, list) or len(uris) != 1 or not isinstance(uris[0], str):
        return None
    uri = urlsplit(uris[0])
    if uri.scheme == "file" and uri.netloc in ("", "localhost"):
        return unquote(uri.path)
    return None


def agy_rows(path, cutoff, identifiers, title_line):
    with database(path) as connection:
        for sid, uris, last, parent in connection.execute(
                "SELECT conversation_id, workspace_uris, last_modified_time, parent_conversation_id "
                "FROM conversation_summaries"):
            if identifiers is not None and sid not in identifiers:
                continue
            try:
                modified = datetime.fromisoformat(last.replace("Z", "+00:00")).timestamp()
            except (AttributeError, OSError, ValueError):
                continue
            if cutoff is not None and modified < cutoff:
                continue
            first, turns = "", 0
            chunks = connection.execute(
                "SELECT user_body, user_step_byte_offsets FROM conversations_fts "
                "WHERE conversation_id = ? ORDER BY CAST(chunk_index AS INTEGER)", (sid,))
            for body, raw_offsets in chunks:
                if not isinstance(body, str) or not body.strip():
                    continue
                first = first or title_line(body)
                offsets = decode(raw_offsets)
                turns += max(1, len(offsets)) if isinstance(offsets, list) else 1
            yield {"vendor": "agy", "session": sid, "cwd": agy_working_directory(uris), "modified": modified,
                   "title": first, "turns": turns, "record_path": path, "entry": "Antigravity CLI",
                   "entry_type": "headless" if parent else "cli"}
