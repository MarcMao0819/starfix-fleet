"""The secretary's daily report: one JSON file per day under <fleet home>/reports/, named YYYY-MM-DD.json.

The secretary writes the file; the board only reads it, keeps the known fields and gives the client one shape.
"""

import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path
from functools import lru_cache
from urllib.parse import parse_qs

if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from steward._fleet_paths import fleet_root, own_override, readable, same_dir  # noqa: E402

DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
REPLY_DAY = re.compile(r"^【负责人(?:答|改答案) 日报 (\d{4}-\d{2}-\d{2})】")
STATES = {"working", "ask", "block", "done", "idle"}
EARLIER = 30
TEXT = 2000
ITEMS = 50


def text(value, limit=TEXT):
    return value.strip()[:limit] if isinstance(value, str) and value.strip() else ""


def people(rows, with_state):
    found = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or not text(row.get("what")):
            continue
        item = {"member": text(row.get("member"), 200) or None, "who": text(row.get("who"), 200),
                "what": text(row.get("what")), "note": text(row.get("note"), 200)}
        if with_state:
            item["state"] = row.get("state") if row.get("state") in STATES else "idle"
        found.append(item)
    return found[:ITEMS]


def questions(rows):
    found = []
    for index, row in enumerate(rows if isinstance(rows, list) else []):
        if not isinstance(row, dict) or not text(row.get("question")):
            continue
        options = [text(option, 200) for option in row.get("options") or [] if text(option, 200)]
        found.append({"id": text(row.get("id"), 100) or f"q{index + 1}", "question": text(row.get("question")),
                      "from": text(row.get("from"), 400), "options": options[:8]})
    return found[:ITEMS]


def shape(data, day, stamp, earlier):
    data = data if isinstance(data, dict) else {}
    at = data.get("at")
    at = at if isinstance(at, (int, float)) and not isinstance(at, bool) and at > 0 else stamp
    return {
        "available": True, "date": day, "at": int(at), "summary": text(data.get("summary")),
        "asks": questions(data.get("asks")), "done": people(data.get("done"), False),
        "flying": people(data.get("flying"), True),
        "tomorrow": [text(item) for item in data.get("tomorrow") or [] if text(item)][:ITEMS],
        "earlier": earlier,
    }


def days(folder):
    try:
        names = os.listdir(folder)
    except OSError:
        return []
    return sorted((name[:-5] for name in names if name.endswith(".json") and DAY.fullmatch(name[:-5])), reverse=True)


def parse_query(query):
    params = parse_qs(query, keep_blank_values=True, max_num_fields=4)
    day = params.get("date", [None])
    if len(day) != 1 or (day[0] is not None and not DAY.fullmatch(day[0])):
        raise ValueError("date 要写成 YYYY-MM-DD")
    return day[0]


# Single-pass owner-chat reply index keyed by file version so scanning >32 daily
# reports never evicts the LRU or rescans the chat log per day.
@lru_cache(maxsize=8)
def owner_reply_index(path, size, mtime_ns, inode):
    by_day = {}
    with open(path, encoding="utf-8-sig", errors="replace") as handle:
        for line in handle:
            if "【" not in line and "\\u3010" not in line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict) or row.get("from") != "负责人":
                continue
            body = row.get("text")
            if not isinstance(body, str):
                continue
            # An annotated delivery failure can precede the original message.
            message = body.partition("）")[2] if body.startswith("（") else body
            match = REPLY_DAY.match(message)
            if match:
                by_day.setdefault(match.group(1), []).append(
                    (row.get("ts"), row.get("text"), row.get("status"))
                )
    return {day: tuple(items) for day, items in by_day.items()}


# The board only exposes a chat tail. The report reads its own day on demand.
def day_replies(path, day, size, mtime_ns, inode):
    return [
        {"ts": ts, "text": txt, "status": status}
        for ts, txt, status in owner_reply_index(path, size, mtime_ns, inode).get(day, ())
    ]


day_replies.cache_clear = owner_reply_index.cache_clear
day_replies.cache_info = owner_reply_index.cache_info


@lru_cache(maxsize=32)
def chat_scope(resolved_path):
    return hashlib.sha256(os.fsencode(resolved_path)).hexdigest()


def chat_state(root, demo=False):
    path = os.path.join(root, "owner-chat.jsonl")
    if not demo and fleet_root() and same_dir(root, fleet_root()):
        override = own_override(os.environ.get("FLEET_OWNER_CHAT"), root)
        if override:
            path = readable("FLEET_OWNER_CHAT", override, path)
    path = os.path.realpath(path)
    scope = chat_scope(path)
    try:
        stat = os.stat(path)
        return path, scope, (stat.st_size, stat.st_mtime_ns, stat.st_ino), "ok"
    except FileNotFoundError:
        return path, scope, None, "missing"
    except OSError:
        return path, scope, None, "error"


def with_replies(model, root, demo=False, chat=None):
    path, scope, st, status = chat if chat is not None else chat_state(root, demo)
    model["answer_scope"] = scope
    if status == "missing":
        model["replies"] = []
    elif status == "error":
        model["replies"] = None
    else:
        try:
            model["replies"] = day_replies(path, model["date"], *st)
        except FileNotFoundError:
            model["replies"] = []
        except OSError:
            # A read error must not turn a previously answered question into a fresh one.
            model["replies"] = None
    return model


def load(root, query="", demo=False):
    model = load_report(root, query, demo)
    if model.get("available") and parse_qs(query).get("matters") == ["1"]:
        # An independently opened daily report may arrive before the board. Resolve
        # its cards with the same privacy, identity and receipt rules as the owner page.
        import matters

        try:
            table = Path(root) / "fleet-table.json"
            if demo or os.path.realpath(root) == os.path.realpath(os.environ.get("FLEET_HOME", "")):
                table = Path(os.environ.get("FLEET_TABLE") or table)
            roster = matters.read(table)
            if not isinstance(roster, dict):
                raise ValueError("成员清单暂时读不了")
            snapshot = matters.snapshot(root, roster, time.time(), demo)
            model["matterCards"] = {
                key: [q for q in snapshot[key] if any(day == model["date"] for day, _ in q.get("reports", []))]
                for key in ("questions", "reportNotes")
            }
        except (OSError, ValueError, KeyError, TypeError):
            pass  # Keep the report readable while its question records are unavailable.
    return model


def load_report(root, query="", demo=False):
    """The newest report, or the one for ?date=YYYY-MM-DD, with the other days listed under earlier."""
    day = parse_query(query)
    if demo:
        # Demo data carries no date of its own: it is always today's report.
        path = os.path.join(root, "report.json")
        today = time.strftime("%Y-%m-%d")
        if day not in (None, today) or not os.path.isfile(path):
            return {"available": False, "earlier": []}
        with open(path, encoding="utf-8") as handle:
            return with_replies(shape(json.load(handle), today, time.time() - 3600, []), root, demo=True)
    folder = os.path.join(root, "reports")
    known = days(folder)
    day = day or (known[0] if known else None)
    if day not in known:
        return {"available": False, "earlier": known[:EARLIER]}
    path = os.path.join(folder, day + ".json")
    try:
        with open(path, encoding="utf-8-sig") as handle:
            data = json.load(handle)
        stamp = os.stat(path).st_mtime
    except (OSError, ValueError):
        return {"available": False, "earlier": [other for other in known if other != day][:EARLIER]}
    return with_replies(shape(data, day, stamp, [other for other in known if other != day][:EARLIER]), root)
