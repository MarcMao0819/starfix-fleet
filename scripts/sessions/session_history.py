"""Route opaque member cursors across confirmed roster bindings and native reader positions."""
import hashlib
import json
import re
import sqlite3
from dataclasses import dataclass

import fleet_features
from sessions import agy_reader, codex_desktop, opencode_reader
from sessions.transcript import iso_ns, read_page, stream_id

VENDORS = {"agy", "claude", "codex", "opencode"}
POSITION = re.compile(r"[0-9a-f]{24}:([0-9]{1,20}):(-1|[0-9]{1,10})")
SID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")


def validate_position(raw, forward):
    pos, _ = agy_reader.split_after(raw) if forward else (raw, {})
    match = POSITION.fullmatch(pos)
    if not match or int(match[1]) >= 1 << 63:
        raise ValueError("游标格式无效")


@dataclass(frozen=True)
class Segment:
    vendor: str
    sid: str
    start: str
    end: str
    desktop: bool
    resumed: bool
    token: str

    @classmethod
    def make(cls, key, row, start, end, resumed=False):
        vendor, sid = row["vendor"], row["agent_session"]
        identity = json.dumps([key, vendor, sid, start], ensure_ascii=False).encode()
        token = hashlib.sha256(identity).hexdigest()[:32]
        return cls(vendor, sid, start, end, row.get("backend") == "codex-desktop", resumed, token)

    def cursor(self, direction, raw="", identity=None):
        if identity and raw:
            raw = f"{identity}!{raw}"
        return f"h1.{self.token}.{direction}.{raw}"

    def notice(self, kind):
        text = "从这里起是新的一段对话" if kind == "segment" else "更早的记录找不到了"
        return dict(type="notice", role="assistant", kind=kind, id=f"{kind}-{self.token}",
                    text=text, time=self.end, at=self.end)


class Timeline:
    def __init__(self, key, row, vendor, pins, entries):
        self.entries = entries
        self.key = key
        self.pins = pins
        self.profile = row.get("profile")
        self.segments = []
        start = ""
        history = row.get("session_history")
        resumed = False
        for entry in history if isinstance(history, list) else ():
            if not isinstance(entry, dict):
                continue
            end = entry.get("ended_at")
            if (not isinstance(end, str) or not iso_ns(end) or not isinstance(entry.get("vendor"), str)
                    or not isinstance(entry.get("agent_session"), str) or not SID.fullmatch(entry["agent_session"])):
                continue
            self.segments.append(Segment.make(key, entry, entry.get("started_at") or start, end,
                                              resumed or entry.get("resumed", False)))
            resumed = entry.get("next_resumed", False)
            start = end
        self.segments.append(Segment.make(key, {**row, "vendor": vendor}, start, "", resumed))
        self.current = len(self.segments) - 1

    def file(self, seg):
        # Do not open a file also claimed by a peer, even after the peer moved on.
        for key, peer in self.entries.items():
            if key == self.key or not isinstance(peer, dict):
                continue
            history = peer.get("session_history")
            claims = [peer, *history] if isinstance(history, list) else [peer]
            if any(isinstance(claim, dict) and claim.get("agent_session") == seg.sid
                   and claim.get("vendor") in (None, seg.vendor) for claim in claims):
                return None
        if seg.vendor not in VENDORS:
            return None
        if seg.desktop:
            if not fleet_features.allows_backend("codex-desktop") or not codex_desktop.valid_id(seg.sid):
                return None
            path = codex_desktop.rollout(seg.sid)
            return ("codex", path) if path else ("codex-desktop", None)
        binding = dict(vendor=seg.vendor, agent_session=seg.sid)
        if self.profile and seg.vendor == "opencode":
            binding["profile"] = self.profile
        return self.pins(binding, unique=True)

    def legacy(self, raw):
        # Only a unique registered stream can give an old, unscoped position an owner.
        stream = raw.split(":", 1)[0]
        matches = []
        for index, seg in enumerate(self.segments):
            try:
                record = self.file(seg)
                if not record:
                    continue
                vendor, path = record
                if vendor == "codex-desktop":
                    candidate = codex_desktop.thread_stream(seg.sid)
                elif vendor == "opencode":
                    candidate = opencode_reader.stream_for(path, path.stat())
                else:
                    candidate = stream_id(vendor, path, path.stat())
                if candidate == stream:
                    if vendor == "opencode" and index != self.current:
                        # Legacy stream ids identify the shared database, never its session.
                        raise ValueError("无法确认旧数据库游标的会话归属")
                    matches.append(index)
            except (OSError, sqlite3.Error):
                continue
        if len(matches) > 1:
            raise ValueError("无法确认游标属于哪段会话")
        return matches[0] if matches else self.current

    def locate(self, value, forward):
        if value.startswith("h1."):
            parts = value.split(".", 3)
            if len(parts) != 4 or parts[2] not in (("a", "f") if forward else ("b",)):
                raise ValueError("游标格式无效")
            _, token, mode, raw = parts
            identity, separator, position = raw.rpartition("!")
            if separator and (not position or not re.fullmatch(r"[0-9a-f]{24}", identity)):
                raise ValueError("游标格式无效")
            if position:
                validate_position(position, forward)
            for index, seg in enumerate(self.segments):
                if seg.token == token:
                    if separator and index != self.current:
                        position = identity + position[position.index(":"):]
                    return index, mode, position
            raise ValueError("游标不属于成员已登记的会话段")
        validate_position(value, forward)
        index = self.legacy(value) if self.current else 0
        return index, "a" if forward else "b", value

    def visible_at(self, index):
        seg = self.segments[index]
        if not seg.resumed and not any(i != index and (other.vendor, other.sid) == (seg.vendor, seg.sid)
                                       for i, other in enumerate(self.segments)):
            return None
        # A provider may append to the same physical file after A -> B -> A.
        start, end = iso_ns(seg.start), iso_ns(seg.end)

        def contains(value):
            at = iso_ns(value)
            if isinstance(value, (float, int)) or isinstance(value, str) and value.isdigit():
                if at and abs(at) < 10**11:
                    at = int(float(value) * 10**9)
                elif at and abs(at) < 10**14:
                    at *= 10**6
                elif at and abs(at) < 10**17:
                    at *= 10**3
            return (not start or at >= start) and (not end or at < end)
        return contains

    def archived(self, index, after, before, limit):
        seg = self.segments[index]
        try:
            record = self.file(seg)
            if not record:
                raise FileNotFoundError
            vendor, path = record
            options = dict(after=after, before=before, limit=limit,
                           visible_at=self.visible_at(index), historical=True)
            if vendor == "codex-desktop":
                result = codex_desktop.page(seg.sid, **options)
            else:
                result = read_page(vendor, path, session=seg.sid, **options)
        except (OSError, sqlite3.Error):
            result = dict(messages=[seg.notice("history-missing")], has_more=False,
                          switched=False, before=None, after=None, vendor=seg.vendor)
        # An archived page is never a source of live activity, deliveries or queue state.
        result.pop("record_created", None)
        result.pop("activity", None)
        for message in result["messages"]:
            message.pop("queued", None)
        return result

    def route(self, after, before):
        index, mode, raw = self.current, "", None
        if after or before:
            index, mode, raw = self.locate(after or before, bool(after))
        crossing = bool(after and index < self.current and mode == "a")
        if crossing:
            index += 1
            raw = ""
        return index, raw, crossing

    def page(self, route, current_page, after, before, limit):
        index, raw, crossing = route
        seg = self.segments[index]
        forward = (raw or True) if after else None
        backward = raw if before and raw else None
        if index == self.current:
            result = current_page(forward, backward, self.visible_at(index))
            if result.get("switched") and not result["messages"] and not result.get("after"):
                return result  # The live CLI explicitly reported an ambiguous binding.
        else:
            result = self.archived(index, forward, backward, limit)
        identity = result.pop("_file_identity", None)
        messages = result["messages"]
        # OpenCode positions are database-wide, with zero-based ordinals per session.
        if seg.vendor == "opencode":
            for message in messages:
                if message["type"] != "notice":
                    message["id"] = f"{seg.token}.{message['id']}"
        if crossing:
            messages.insert(0, self.segments[index - 1].notice("segment"))
            result["switched"] = True
        if before and not raw and index < self.current:
            messages.append(seg.notice("segment"))
        native = result.get("before")
        if native and (result["has_more"] or not self.current and not before):
            result["before"] = seg.cursor("b", native, identity)
        else:
            result["before"] = self.segments[index - 1].cursor("b") if index else None
        if before:
            result["after"] = None
            result["has_more"] = bool(result["before"])
        elif self.current or result.get("after"):
            native = result.get("after")
            # If the roster moves again mid-page, finish this forward read before crossing.
            ongoing = after and result["has_more"] and (crossing or not result["switched"])
            result["after"] = seg.cursor("f" if ongoing else "a", native if isinstance(native, str) else "", identity)
            if index < self.current:
                result["has_more"] = True
        return result
