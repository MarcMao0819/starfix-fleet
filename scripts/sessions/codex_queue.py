"""Bind terminal queue receipts to bytes appended to one verified Codex rollout."""
import json
import os
from collections import Counter, defaultdict
from functools import lru_cache
from pathlib import Path

from sessions.transcript import LogWindow, codex_user_input, iso_ns


def bookmark(path):
    path = Path(path).resolve()
    with path.open("rb") as handle:
        return bookmark_open(path, handle)


def bookmark_open(path, handle):
    stat = os.fstat(handle.fileno())
    size = stat.st_size
    if size:
        handle.seek(size - 1)
        if handle.read(1) != b"\n":
            return None
    return dict(path=str(path), dev=stat.st_dev, ino=stat.st_ino, offset=size,
                edge=LogWindow.fingerprint(handle, size).hex())


def valid(handle, mark, stat):
    offset = mark["offset"]
    return ((stat.st_dev, stat.st_ino) == (mark["dev"], mark["ino"]) and 0 <= offset <= stat.st_size
            and LogWindow.fingerprint(handle, offset).hex() == mark["edge"])


@lru_cache(maxsize=16)
def read_interval(path, dev, ino, size, mtime, start, timed=False):
    """Read through a stable EOF. Any partial or undecodable record leaves absence unproved."""
    events = []
    with open(path, "rb") as handle:
        handle.seek(start)
        while handle.tell() < size:
            offset = handle.tell()
            raw = handle.readline()
            if not raw.endswith(b"\n"):
                if timed:
                    break
                return None
            try:
                item = json.loads(raw)
                if not isinstance(item, dict) or not isinstance(item.get("payload"), dict):
                    raise ValueError
                payload = item["payload"]
                if not isinstance(item.get("type"), str):
                    raise ValueError
                body = codex_user_input(item)
                if body:
                    event = (offset, item["type"], body)
                    events.append((*event, iso_ns(item.get("timestamp"))) if timed else event)
                elif (payload.get("type") == "user_message" or payload.get("role") == "user"):
                    # Includes attachments, unknown input schemas and subagent notifications.
                    raise ValueError
            except (UnicodeError, ValueError):
                if not timed:
                    return None
        end = os.fstat(handle.fileno())
        if (dev, ino, size, mtime) != (end.st_dev, end.st_ino, end.st_size, end.st_mtime_ns):
            return None
    return events


def observations(path, rows):
    with open(path, "rb") as handle:
        stat = os.fstat(handle.fileno())
        if not all(valid(handle, row["codexMark"], stat) for row in rows):
            return None
    start = min(row["codexMark"]["offset"] for row in rows)
    return read_interval(str(path), stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, start)


def decisions(rows, events):
    """One occurrence per receipt. Two distinct later exact takes in FIFO order can prove a gap."""
    from fleet_recall import contained, squash
    # Codex may echo the same input as both a response_item and an event_msg.
    # Always allocate from just one stream for each body, including on replay.
    streams = defaultdict(lambda: defaultdict(list))
    for offset, kind, body in events:
        streams[body][kind].append(offset)
    occurrences = {body: list(max(kinds.values(), key=len)) for body, kinds in streams.items()}
    counts = Counter(squash(row["text"]) for row in rows)
    results, anchors = {}, []
    for row in rows:
        body = row["text"]
        start = row["codexMark"]["offset"]
        offsets = occurrences.get(body, [])
        take = next((o for o in offsets if o >= start), None)
        if take is not None:
            offsets.remove(take)
        # Delivered receipts reserve their own occurrence on replay.
        # Only actual takes of uniquely attributable later deliveries are witnesses.
        if take is not None:
            if counts[squash(body)] == 1:
                anchors.append((row["at"], take))
            if row["status"] == "queued":
                results[row["id"]] = "delivered"
        elif counts[squash(body)] == 1 and any(offset >= start and (squash(body) == squash(text) or contained(body, text))
                                       for offset, _, text in events):
            if row["status"] == "queued":
                results[row["id"]] = "delivered"

    for row in rows:
        if row["status"] != "queued" or row["id"] in results or counts[squash(row["text"])] != 1:
            continue
        # A witness that precedes submission, an out-of-order take, or a single
        # later take does not establish that the receiver passed this message.
        later = [offset for at, offset in anchors if at > row["at"] and offset >= row["codexMark"]["offset"]]
        remaining = sum(r["at"] > row["at"] and r["status"] in ("queued", "delivered") for r in rows)
        if len(later) >= 2 and len(later) == remaining and all(a < b for a, b in zip(later, later[1:])):
            results[row["id"]] = "failed"
    return results
