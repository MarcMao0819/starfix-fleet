"""Owner actions on the enrolled sessions of this Windows fleet."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import time
import uuid
from datetime import datetime, timezone

import host_send
import matters
from fleet_roster import answer_recipient
from sessions.transcript import read_page
import wezterm_backend as wez


STATUS = {"DELIVERED":"delivered", "QUEUED":"queued", "TARGET_INTERACTIVE":"target-interactive",
          "TARGET_STATE_UNKNOWN":"target-state-unknown", "COMPOSER_BUSY_ABORT":"draft-present",
          "PASTE_NOT_VERIFIED":"paste-not-verified", "UNCONFIRMED":"unconfirmed"}


def stamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def append(path, fields):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("ab") as handle:
        handle.write((json.dumps(fields, ensure_ascii=False) + "\n").encode())
        handle.flush()
        os.fsync(handle.fileno())


class LocalFleet:
    def __init__(self, home, roster):
        self.home = home
        self.roster = roster

    def members(self):
        active = self.roster.members(self.home)
        table = host_send._roster(self.home)
        members = {}
        for key, saved in table.items():
            identity = wez.member_for_key(key)
            if not identity or not isinstance(saved, dict) or saved.get("backend") != "wezterm":
                continue
            base = saved.get("base")
            if not base:
                base = (os.getenv("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") if identity["vendor"] == "claude" else (os.getenv("CODEX_HOME") or Path.home() / ".codex")
            members[key] = dict(identity, name=saved.get("name") or key, role=saved.get("role") or "crew",
                                captain=saved.get("captain", ""), main=bool(saved.get("main")), base=str(base), live=None, offline=True)
        for key, row in active.items():
            saved = table.get(key, {})
            members[key] = dict(row, role=saved.get("role", "crew"), name=saved.get("name") or row["name"],
                                captain=saved.get("captain", ""), main=bool(saved.get("main")))
        return members

    def board(self):
        members = self.members()
        known = dict(host_send._roster(self.home), **members)
        return {"members":[{k:v for k,v in row.items() if k != "base"} for row in members.values()],
                "matters":matters.snapshot(self.home, known, time.time()),
                "chat":matters.read(self.home / "owner-chat.jsonl", True)[-200:]}

    def transcript(self, members, key, after=None, before=None, limit=100):
        row = members.get(key)
        path = wez.record_path(row) if row else None
        if not path:
            return {"reason":"没有当前会话的记录", "messages":[], "after":after}
        return read_page(row["vendor"], path, after=after, before=before, limit=int(limit))

    def say(self, key, text, request_id):
        if not isinstance(text, str) or not text.strip() or len(text.encode()) > 32768:
            raise ValueError("请填写消息，每次最多 32 KiB")
        if any(ord(ch) < 32 and ch not in "\t\r\n" for ch in text):
            raise ValueError("消息中包含无法投递的控制符")
        if not isinstance(request_id, str) or not 1 <= len(request_id) <= 160:
            raise ValueError("缺少发话编号")
        members = self.members()
        if key is None:
            captains = [k for k,r in members.items() if r["role"] == "captain"]
            key = next((k for k in captains if members[k].get("main")), next(iter(sorted(captains)), ""))
        row = members.get(key)
        if not row or row.get("offline"):
            raise ValueError("收件人没有在本机打开，请在左侧选中成员")
        # Serialize with authenticated remote sends. Local authority comes from the private window.
        with host_send._lock(self.home):
            history = self.home / "owner-chat.jsonl"
            previous = next((r for r in reversed(matters.read(history, True)) if r.get("id") == request_id), None)
            if previous:
                if previous.get("to") != key or previous.get("text") != text:
                    raise ValueError("同一发话编号不可改收件人或正文")
                return {"status":previous["status"]}
            # Reserve before touching the external pane. After a crash, never press Enter a second time.
            reservation = self.home / (".local-send-" + hashlib.sha256(request_id.encode()).hexdigest())
            try:
                with reservation.open("xb") as marker:
                    marker.write(b"pending")
                    marker.flush()
                    os.fsync(marker.fileno())
            except FileExistsError:
                return {"status":"unconfirmed"}
            try:
                result = wez.send_member(self.home, row, text)
            except (OSError, ValueError, subprocess.SubprocessError):
                result = "UNCONFIRMED"
            now = stamp()
            status = STATUS.get(result, "failed")
            append(history, {"ts":now, "from":"负责人", "to":key, "text":text, "id":request_id, "status":status})
            with (self.home / "dispatch.log").open("a", encoding="utf-8") as log:
                log.write(f"{now}\t{key}\tlocal:负责人\t{result}\n")
            reservation.unlink()
            return {"status":status, "result":result}

    def role(self, msg):
        member = wez.member_for_key(msg["key"])
        current = self.members().get(msg["key"])
        if not current or current.get("offline") or not member:
            raise ValueError("这位成员已离开")
        member["base"] = current["base"]
        wez.register(self.home, member, msg["role"], current["name"])

    def matter(self, msg):
        # Hold the journal lock across reservation and final receipts so retries see the latest state.
        ident = msg["id"]
        folder = self.home / "matters"
        folder.mkdir(exist_ok=True)
        journal = folder / "owner.jsonl"
        with (folder / ".owner.lock").open("a+b") as guard:
            host_send.acquire_lock(guard)
            snap = self.board()["matters"]
            if msg["type"] == "matterAck":
                if any(a["id"] == ident for a in snap["alerts"]):
                    append(journal, dict(kind="ack", id=ident, at=stamp()))
                return
            if msg["type"] == "matterDismiss":
                question = next((q for q in snap["questions"] if q["id"] == ident), None)
                if not question:
                    raise ValueError("问题已变化，请刷新事项")
                old = question.get("answer") or {}
                if old.get("dismissed"):
                    return
                if old and old.get("token", "") != msg.get("previous", ""):
                    raise ValueError("答复已更新，请刷新事项")
                if old.get("targets") and all(v in ("delivered", "queued", "filed") for v in old["targets"].values()):
                    raise ValueError("此答复已送达")
                append(journal, dict(kind="dismiss", id=ident, token=uuid.uuid4().hex, text="负责人关掉了", at=stamp()))
                return
            question = next((q for q in snap["questions"] if q["id"] == ident), None)
            if not question:
                raise ValueError("问题已变化，请刷新事项")
            old = question.get("answer") or {}
            if old.get("token", "") != msg.get("previous", ""):
                raise ValueError("答复已更新，请刷新事项")
            text, message = msg["text"], msg["message"]
            if not isinstance(text, str) or not text.strip() or len(text) > 2000 or not message.strip():
                raise ValueError("答复内容无效")
            members = self.members()
            asker = question.get("member") or "@asker"
            # members() fills missing roles with crew for display. Keep legacy askers on their original route.
            recipient = answer_recipient(host_send._roster(self.home), asker)
            secretary = matters.secretary(members) or "@secretary"
            entry = dict(kind="answer", id=ident, text=text, message=message, token=uuid.uuid4().hex, at=stamp())
            previous = {}
            if msg.get("retry"):
                if text != old.get("text"):
                    raise ValueError("重试时不能更换答复")
                previous = old["targets"]
                if all(status in ("delivered", "queued", "filed") for status in previous.values()):
                    raise ValueError("此答复已送达")
                entry["answeredAt"] = old["at"]
            if recipient != asker:
                targets = {recipient: previous.get(recipient, "unconfirmed")} if recipient else {}
            elif msg.get("retry"):
                targets = {}
                for k,status in previous.items():
                    target = {"@asker":asker, "@secretary":secretary}.get(k, k)
                    if targets.get(target) not in ("delivered", "queued"):
                        targets[target] = status
            else:
                targets = {k:"unconfirmed" for k in (asker, secretary)}
            pending = [k for k,status in targets.items() if status not in ("delivered", "queued")]
            append(journal, dict(entry, targets=targets))
            for target in pending:
                status = "failed"
                if target in members and not members[target].get("offline"):
                    status = self.say(target, message, entry["token"] + "-" + target)["status"]
                append(journal, dict(kind="receipt", id=ident, token=entry["token"], target=target,
                                     status=status, at=stamp()))
