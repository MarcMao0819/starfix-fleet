"""Bind terminal queue receipts to bytes appended to one verified Codex rollout."""
import json
import os
import stat as stat_mode
from collections import Counter, defaultdict
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from sessions import codex_cli, confirmation_files, send_confirmation, transcript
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
    with open(path, "rb") as handle:
        events = _events(handle, start, size, timed=timed)
        if _signature(os.fstat(handle.fileno())) != (dev, ino, size, mtime):
            return None
    return events


def _events(handle, start, size, *, timed=False, repair=False):
    events = []
    turn = send_confirmation.codex_prior_turn(handle, start) if repair else None
    handle.seek(start)
    while handle.tell() < size:
        offset = handle.tell()
        raw = handle.readline(size - offset)
        if not raw.endswith(b"\n"):
            if timed:
                break
            return None
        try:
            item = json.loads(raw)
            if isinstance(item, dict) and transcript.codex_hidden(item):
                continue
            if not isinstance(item, dict) or not isinstance(item.get("payload"), dict):
                raise ValueError
            if not isinstance(item.get("type"), str):
                raise ValueError
            if repair:
                turn = send_confirmation.codex_turn(item, turn, offset)
            body = codex_user_input(item, strict=not repair)
            if body:
                event = (offset, item["type"], body)
                if repair:
                    events.append((*event, handle.tell(), turn, send_confirmation.codex_stamp(item)))
                else:
                    events.append((*event, iso_ns(item.get("timestamp"))) if timed else event)
        except (UnicodeError, ValueError):
            if not timed:
                return None
    return events


def _signature(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


@dataclass
class RepairTake:
    position: dict
    taken: list
    signature: tuple
    inputs: dict
    home: Path

    def competes(self, row, peer):
        if peer.get("cli") != "codex" or not isinstance(peer.get("text"), str):
            return False
        bindings = [peer.get(k) for k in ("position", "codexMark", "sessionBinding")]
        bound = [m for m in bindings if isinstance(m, dict)
                 and type(m.get("dev")) is int and type(m.get("ino")) is int]
        if bound:
            same_file = [m for m in bound if [m["dev"], m["ino"]] == self.taken[:2]]
            if not same_file:
                return False
            # 会话绑定通常没有偏移，不能抵消同一文件中已有的提交书签。
            earliest = min((m["offset"] for m in same_file if type(m.get("offset")) is int
                            and 0 <= m["offset"] <= self.signature[2]), default=None)
            first, last = min(self.inputs), max(self.inputs)
            # 重试夹在两行之间时，缺少相同的原生时间就不能排除第二条属于重试。
            if (earliest is not None and first < earliest <= last
                    and self.inputs[first][1] > 0 and self.inputs[first][1] == self.inputs[last][1]):
                return False
            return ((earliest is None or earliest <= last)
                    and any(transcript._utterance_has(peer["text"], native) for native, _ in self.inputs.values()))
        # 没有文件身份时，同成员或同终端的回执只有明确晚到才能排除。
        same_terminal = all((peer.get(k) or "") == (row.get(k) or "") for k in ("backend", "target", "socket"))
        if peer.get("recipientKey") != self.position["member"] and not same_terminal:
            return False
        at = peer.get("at")
        return any((type(at) is not int or send_confirmation.codex_not_before(stamp, at))
                   and transcript._utterance_has(peer["text"], native)
                   for native, stamp in self.inputs.values())

    def exclusive(self, row, receipts):
        """A changed file, another owner or even an ineligible contender vetoes repair."""
        for peer in receipts:
            if peer.get("id") == row["id"]:
                continue
            if send_confirmation.codex_claimed(self.taken, self.inputs, send_confirmation.take_keys(peer),
                                                home=self.home, position=self.position):
                return False
            if self.competes(row, peer):
                return False
        return _signature(os.stat(self.position["path"], follow_symlinks=False)) == self.signature


def _repair_take(home, handle, row, events, signature):
    mark = row["position"]
    wanted = transcript.squash(row["text"])
    match = None
    for start, kind, text, end, turn, stamp in events:
        if start < mark["offset"] or not transcript._utterance_has(row["text"], text):
            continue
        if transcript.squash(text) != wanted or not send_confirmation.codex_not_before(stamp, row["at"]):
            return None
        if match is None:
            # 在原文件上核对两侧，保留书签前的镜像、夹行及没有轮号的边界。
            offsets = send_confirmation.codex_offsets(handle, start, end, signature[2], 0, kind, text, stamp,
                                                       bookmark=mark["offset"])
            if offsets is None or offsets[0] < mark["offset"]:
                return None
            taken = send_confirmation.input_take(mark, turn, start, text)
            position = dict(mark, next=max(mark["next"], end), turn=turn, aligned=True, codexOffsets=offsets)
            match = RepairTake(position, taken, signature, {start: (text, stamp)}, home)
        elif start not in offsets:
            return None
        else:
            first_stamp = match.inputs[offsets[0]][1]
            # 时间相隔过远，单凭相邻的两种格式不能证明只有一次输入。
            if stamp and first_stamp and abs(stamp - first_stamp) > send_confirmation.CODEX_MIRROR_NS:
                return None
            match.inputs[start] = text, stamp
            match.position["next"] = max(match.position["next"], end)
    if match is not None and list(match.inputs) != offsets:
        return None
    return match


def repair_matches(home, rows):
    """Replay one bound rollout to a stable EOF. Never discover another session."""
    mark = rows[0]["position"]
    path = confirmation_files.private_path(home, mark["path"])
    if path is None or not path.is_file() or Path(mark["path"]).is_symlink():
        return {}
    eligible = []
    with confirmation_files.open_record(home, mark) as handle:
        info = os.fstat(handle.fileno())
        if not stat_mode.S_ISREG(info.st_mode) or (info.st_dev, info.st_ino) != (mark["dev"], mark["ino"]):
            return {}
        try:
            header = json.loads(handle.readline(info.st_size))
        except (ValueError, RecursionError):
            return {}
        if not isinstance(header, dict) or header.get("type") != "session_meta":
            return {}
        payload = header.get("payload")
        session = payload.get("id") if isinstance(payload, dict) else None
        named = codex_cli.ROLLOUT.fullmatch(path.name)
        if not isinstance(session, str) or not session.strip() or (named and named[1] != session):
            return {}
        for row in rows:
            pos = row["position"]
            start = pos["offset"]
            if pos["next"] > info.st_size or (pos.get("registered") and pos["registered"] != session):
                continue
            if start:
                handle.seek(start - 1)
                if handle.read(1) != b"\n":
                    continue
            saved = row.get("codexMark")
            # 零偏移的指纹永远相同，不能排除原地截断后重写。
            if not (
                    isinstance(saved, dict) and type(saved.get("offset")) is int and saved["offset"] > 0
                    and send_confirmation.valid_edges(handle, info, pos, row)):
                continue
            eligible.append(row)
        if not eligible:
            return {}
        signature = _signature(info)
        first = min(row["position"]["offset"] for row in eligible)
        events = _events(handle, first, info.st_size, repair=True)
        if events is None:
            return {}
        matches = {row["id"]: proof for row in eligible
                   if (proof := _repair_take(home, handle, row, events, signature))}
        return matches if signature == _signature(os.fstat(handle.fileno())) else {}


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
